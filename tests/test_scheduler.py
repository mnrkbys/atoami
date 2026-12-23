# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING, Self

import pytest

from atoami.config import CapabilityMappingConfig
from atoami.core.case import CaseManifest, canonicalize_case_request
from atoami.core.operation_control import request_cancel
from atoami.core.resolver import ResolvedRunTask, SkippedRunTask
from atoami.core.run_lock import case_run_lock, read_lock_holder, run_lock_path
from atoami.core.scheduler import _build_context, _resolve_runner_config
from atoami.core.scheduler import run_case_schedule as _run_case_schedule_impl
from atoami.core.store import (
    CorruptCaseStatusError,
    TaskResult,
    TaskStatus,
    default_case_status,
    load_case_status,
    quarantine_corrupt_case_status,
)
from atoami.runners import regional_format, tool_exec
from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.evtx.hayabusa import HayabusaRunner
from atoami.runners.regional_format import UserLocale
from atoami.runners.registry.recmd import BatchRun
from atoami.vocabulary import ArtifactType
from tests.fake_tool import clean_run, python_script_launcher
from tests.hayabusa_support import write_verbose

if TYPE_CHECKING:
    from collections.abc import Callable

EXPECTED_FORCE_CALLS = 2
HAYABUSA_ONE_RECORD = (
    '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info",'
    '"Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n'
)
HAYABUSA_RUNNER = "atoami.runners.evtx.hayabusa.HayabusaRunner"
EXPECTED_HAYABUSA_RECORDS = 2
EXPECTED_MIXED_COMPLETED = 2
#: More tasks than workers, so a pool held across the run would have to reuse a process.
EXPECTED_ISOLATED_TASKS = 4
HAYABUSA_TOOL_PATHS = {"hayabusa": Path("C:/Tools/Hayabusa/hayabusa.exe")}
EVTX_DUMP_TOOL_PATHS = {"evtx_dump": Path("C:/Tools/evtx/evtx_dump.exe")}
PECMD_TOOL_PATHS = {"pecmd": Path("C:/Tools/EZTools/PECmd.exe")}
MIXED_TOOL_PATHS = {
    "hayabusa": Path("C:/Tools/Hayabusa/hayabusa.exe"),
    "pecmd": Path("C:/Tools/EZTools/PECmd.exe"),
}


def _default_scheduler_mapping() -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "event_timeline": {
                    "artifact_types": ["evtx_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.evtx.hayabusa.HayabusaRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
                "prefetch_execution": {
                    "artifact_types": ["prefetch_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.prefetch.pecmd.PECmdRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )


def run_case_schedule(*, capability_mapping: CapabilityMappingConfig | None = None, **kwargs: object) -> None:
    effective_mapping = capability_mapping or _default_scheduler_mapping()
    _run_case_schedule_impl(capability_mapping=effective_mapping, **kwargs)


def _write_tool_wrapper(tool_path: Path, *, script_body: str) -> Path:
    script_path = tool_path.with_suffix(".py")
    tool_path.write_text(
        f'@echo off\r\n"{sys.executable}" "%~dpn0.py" %*\r\nexit /b %ERRORLEVEL%\r\n',
        encoding="utf-8",
    )
    script_path.write_text(dedent(script_body).strip() + "\n", encoding="utf-8")
    return tool_path


def _write_hayabusa_parallel_stub(*, tool_path: Path, start_marker: Path, peer_marker: Path) -> Path:
    return _write_tool_wrapper(
        tool_path,
        script_body=f"""
        import sys
        import time
        from pathlib import Path

        tool_args = sys.argv[1:]
        output = None
        for index, value in enumerate(tool_args):
            if value == "-o" and index + 1 < len(tool_args):
                output = tool_args[index + 1]
                break
        if not output:
            raise SystemExit(2)

        Path(r'{start_marker}').write_text('started', encoding='utf-8')
        for _ in range(300):
            if Path(r'{peer_marker}').exists():
                break
            time.sleep(0.1)
        if not Path(r'{peer_marker}').exists():
            raise SystemExit(5)

        output_path = Path(output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{{}},"AllFieldInfo":{{}},"EvtxFile":' + __import__('json').dumps(sys.argv[sys.argv.index('-d') + 1] + '/Security.evtx') + '}}',
            encoding='utf-8',
        )
        """,
    )


def _write_pecmd_parallel_stub(*, tool_path: Path, start_marker: Path, peer_marker: Path) -> Path:
    return _write_tool_wrapper(
        tool_path,
        script_body=f"""
        import sys
        import time
        from pathlib import Path

        tool_args = sys.argv[1:]
        output_dir = None
        output_name = None
        for index, value in enumerate(tool_args):
            if value == "--json" and index + 1 < len(tool_args):
                output_dir = tool_args[index + 1]
            if value == "--jsonf" and index + 1 < len(tool_args):
                output_name = tool_args[index + 1]

        if not output_dir or not output_name:
            raise SystemExit(2)

        Path(r'{start_marker}').write_text('started', encoding='utf-8')
        for _ in range(300):
            if Path(r'{peer_marker}').exists():
                break
            time.sleep(0.1)
        if not Path(r'{peer_marker}').exists():
            raise SystemExit(6)

        output_path = Path(output_dir) / output_name
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '[{{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,"LastRun":"2026-04-15 01:29:30","Volume0Name":"\\\\Device\\\\HarddiskVolume3","Hash":"ABCD1234"}}]',
            encoding='utf-8',
        )
        """,
    )


def _write_hayabusa_sequential_stub(*, tool_path: Path, lock_path: Path, log_path: Path) -> Path:
    return _write_tool_wrapper(
        tool_path,
        script_body=f"""
        import sys
        import time
        from pathlib import Path

        tool_args = sys.argv[1:]
        output = None
        for index, value in enumerate(tool_args):
            if value == "-o" and index + 1 < len(tool_args):
                output = tool_args[index + 1]
                break
        if not output:
            raise SystemExit(2)

        lock_path = Path(r'{lock_path}')
        log_path = Path(r'{log_path}')
        if lock_path.exists():
            raise SystemExit(9)

        lock_path.write_text('locked', encoding='utf-8')
        try:
            with log_path.open('a', encoding='utf-8') as handle:
                handle.write('start\\n')
            time.sleep(0.25)
            output_path = Path(output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                '{{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{{}},"AllFieldInfo":{{}},"EvtxFile":' + __import__('json').dumps(sys.argv[sys.argv.index('-d') + 1] + '/Security.evtx') + '}}',
                encoding='utf-8',
            )
            with log_path.open('a', encoding='utf-8') as handle:
                handle.write('finish\\n')
        finally:
            lock_path.unlink(missing_ok=True)
        """,
    )


def _build_duplicate_hayabusa_mapping() -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "event_timeline": {
                    "artifact_types": ["evtx_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.evtx.hayabusa.HayabusaRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                        {
                            "class": "atoami.runners.evtx.hayabusa.HayabusaRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )


def _build_evtx_dump_mapping() -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "event_timeline": {
                    "artifact_types": ["evtx_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )


def _build_multi_evtx_runner_mapping() -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "event_timeline": {
                    "artifact_types": ["evtx_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.evtx.hayabusa.HayabusaRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                        {
                            "class": "atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )


def _write_dfir_timeline_stub(script_path: Path, *, script_body: str, relay: bool = False) -> Path:
    """Write the stub Hayabusa script and return the tool to configure: a launcher that runs it from any working directory."""
    script_path.write_text(dedent(script_body).strip() + "\n", encoding="utf-8")
    return python_script_launcher(script_path, python=Path(getattr(sys, "_base_executable", sys.executable)), relay=relay)


def _build_manifest(*, tmp_path: Path, case_id: str, host_os: str) -> tuple[Path, CaseManifest]:
    evtx_dir = tmp_path / f"{case_id}-evtx"
    evtx_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": host_os,
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    return evtx_dir, manifest


def _build_prefetch_manifest(*, tmp_path: Path, case_id: str, host_os: str) -> tuple[Path, CaseManifest]:
    prefetch_dir = tmp_path / f"{case_id}-prefetch"
    prefetch_dir.mkdir(parents=True)
    (prefetch_dir / "CMD.EXE-12345ABC.pf").write_text("dummy", encoding="utf-8")
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": host_os,
                    "artifacts": [
                        {
                            "artifact_id": "pf-001",
                            "type": "prefetch_dir",
                            "path": str(prefetch_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    return prefetch_dir, manifest


def test_dispatch_table_clears_the_tree_runners_write_their_raw_output_into(tmp_path: Path) -> None:
    """Every declared raw output sits under the directory ``BaseRunner.raw_dir`` builds.

    The scheduler deletes these paths before a runner executes, resolving each against
    the capability directory, while runners create the same location through
    ``raw_dir()``. A declared path outside ``raw/`` would either miss what the runner
    actually wrote or delete something it does not own (docs/design/11-entrypoints.md).
    """
    context = RunContext(
        host_id="host-1",
        artifact_id="artifact-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path,
    )
    raw_root = BaseRunner.raw_dir(context, "any-tool").parent
    capability_dir = tmp_path / context.capability

    for spec in RUNNER_DISPATCH_TABLE.values():
        for relative in spec.raw_output_paths:
            assert (capability_dir / relative).is_relative_to(raw_root), f"{spec.runner_name}: {relative}"


def test_dispatch_table_key_is_the_source_each_runner_stamps() -> None:
    """A dispatch key must equal the ``_source`` its own runner writes onto records.

    The scheduler looks a runner up by the ``class:`` value in config.yaml, while the
    store deletes and counts rows by ``BaseRunner.source_name``. Both are the class's
    import path, derived independently in two modules. If they ever diverged a task
    would dispatch correctly and then clear a different runner's rows
    (docs/design/08-runner-contract.md).
    """
    assert RUNNER_DISPATCH_TABLE

    for key, spec in RUNNER_DISPATCH_TABLE.items():
        assert key == spec.runner_name
        assert key == spec.runner_class().source_name


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_completes_task_and_updates_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-001"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    assert status.status == "completed"
    assert status.status_counts["completed"] == 1
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert runner.status == "completed"

    log_db = case_dir / "operations_log.sqlite"
    assert log_db.exists()
    with sqlite3.connect(log_db) as conn:
        events = [
            row[0]
            for row in conn.execute(
                "SELECT event_type FROM operation_entries ORDER BY timestamp ASC",
            ).fetchall()
        ]
    assert "task_run_start" in events
    assert "task_run_finish" in events


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_marks_failed_on_runner_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-002"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        msg = "simulated tool failure"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    with pytest.raises(RuntimeError):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    status = load_case_status(case_dir, case_id)
    assert status.status == "failed"
    assert status.status_counts["failed"] == 1
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert runner.status == "failed"
    assert runner.error_code == "E_TOOL_EXEC_FAILED"

    log_db = case_dir / "operations_log.sqlite"
    assert log_db.exists()
    with sqlite3.connect(log_db) as conn:
        row = conn.execute(
            "SELECT event_type, result_status, error_code FROM operation_entries ORDER BY timestamp DESC LIMIT 1",
        ).fetchone()
    assert row == ("task_run_finish", "failed", "E_TOOL_EXEC_FAILED")


def test_scheduler_marks_linux_evtx_as_skipped(tmp_path: Path) -> None:
    case_id = "IR-SCH-003"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="linux")

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    assert status.status == "completed"
    assert status.status_counts["skipped"] == 1
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert runner.status == "skipped"
    assert runner.error_code == "E_NO_ENABLED_RUNNER"

    log_db = case_dir / "operations_log.sqlite"
    assert log_db.exists()
    with sqlite3.connect(log_db) as conn:
        row = conn.execute(
            "SELECT event_type, result_status, error_code FROM operation_entries ORDER BY timestamp DESC LIMIT 1",
        ).fetchone()
    assert row == ("task_run_finish", "rejected", "E_NO_ENABLED_RUNNER")


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_skips_rerun_when_meta_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-004"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )
    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    assert calls["count"] == 1
    log_db = case_dir / "operations_log.sqlite"
    assert log_db.exists()
    with sqlite3.connect(log_db) as conn:
        row = conn.execute(
            "SELECT event_type FROM operation_entries ORDER BY timestamp DESC LIMIT 1",
        ).fetchone()
    assert row == ("task_run_finish",)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_marks_failed_when_meta_sync_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-005"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    def _broken_meta_write(**kwargs) -> None:  # noqa: ANN003
        _ = kwargs
        msg = "simulated meta write failure"
        raise OSError(msg)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
    monkeypatch.setattr("atoami.core.scheduler._write_meta_for_completed_runner", _broken_meta_write)

    with pytest.raises(RuntimeError) as excinfo:
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    assert "E_META_SYNC_FAILED" in str(excinfo.value)
    status = load_case_status(case_dir, case_id)
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert runner.status == "failed"
    assert runner.error_code == "E_META_SYNC_FAILED"
    assert runner.error == "meta_sync_failed"
    # docs/design/09-result-store.md: a meta sync failure is always retryable.
    assert runner.retryable is True

    # No completion was recorded: all the marker says is that the runner started and has not completed,
    # although the rows of the run committed before the meta sync failed.
    assert _hayabusa_runner_meta(case_dir)["status"] == "running"
    with closing(sqlite3.connect(case_dir / "host-1" / "evtx-001" / "event_timeline" / "normalized.sqlite")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_writes_meta_json_on_completion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-006"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    meta_path = case_dir / "host-1" / "evtx-001" / "event_timeline" / "_meta.json"
    assert meta_path.exists()

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["case_id"] == case_id
    assert meta["host_id"] == "host-1"
    assert meta["artifact_id"] == "evtx-001"
    assert meta["capability"] == "event_timeline"
    assert meta["path_base"] == "capability_dir"
    assert meta["normalized_output_path"] == "normalized.sqlite"
    assert isinstance(meta["record_count"], int)
    assert isinstance(meta["runners"], list)
    assert meta["runners"][0]["runner"] == "atoami.runners.evtx.hayabusa.HayabusaRunner"
    assert meta["runners"][0]["status"] == "completed"
    assert meta["runners"][0]["raw_output_paths"] == ["raw/hayabusa", "raw/hayabusa/hayabusa_timeline.jsonl"]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_force_reruns_even_when_meta_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-007"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )
    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
        force=True,
    )

    assert calls["count"] == EXPECTED_FORCE_CALLS
    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        row = conn.execute(
            "SELECT message, details FROM operation_entries WHERE event_type = 'case_run_start' ORDER BY timestamp DESC LIMIT 1",
        ).fetchone()
    assert row is not None
    assert row[0] == "case run started (force=true)"
    details = json.loads(str(row[1]))
    assert details["force"] is True


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_ignores_legacy_layout_meta_for_skip_decision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-007D"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}

    legacy_meta_path = case_dir / "host-1" / "artifacts" / "evtx-001" / "results" / "event_timeline" / "_meta.json"
    legacy_meta_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_meta_path.write_text(
        json.dumps(
            {
                "case_id": case_id,
                "host_id": "host-1",
                "artifact_id": "evtx-001",
                "capability": "event_timeline",
                "path_base": "capability_dir",
                "updated_at": "2026-01-01T00:00:00Z",
                "runners": [
                    {
                        "runner": "atoami.runners.evtx.hayabusa.HayabusaRunner",
                        "status": "completed",
                        "started_at": "2026-01-01T00:00:00Z",
                        "completed_at": "2026-01-01T00:00:01Z",
                        "raw_output_paths": ["raw/hayabusa/hayabusa_timeline.jsonl"],
                    },
                ],
                "normalized_output_path": "normalized.sqlite",
                "record_count": 1,
            },
        ),
        encoding="utf-8",
    )

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    assert calls["count"] == 1


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_updates_top_level_started_at_only_on_force(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-007C"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )
    started_at_first = str(load_case_status(case_dir, case_id).started_at)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )
    started_at_second = str(load_case_status(case_dir, case_id).started_at)
    assert started_at_second == started_at_first

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
        force=True,
    )
    started_at_force = str(load_case_status(case_dir, case_id).started_at)
    assert started_at_force != started_at_second


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_force_recreates_legacy_normalized_db_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-007A"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    capability_dir = case_dir / "host-1" / "evtx-001" / "event_timeline"
    capability_dir.mkdir(parents=True, exist_ok=True)
    legacy_db_path = capability_dir / "normalized.sqlite"
    with sqlite3.connect(legacy_db_path) as conn:
        conn.execute(
            """
            CREATE TABLE records (
                host_id TEXT,
                artifact_id TEXT,
                source TEXT,
                fingerprint TEXT,
                record_json TEXT,
                PRIMARY KEY (host_id, artifact_id, source, fingerprint)
            )
            """,
        )
        conn.commit()

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
        force=True,
    )

    with sqlite3.connect(legacy_db_path) as conn:
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(records)").fetchall()}
    assert {"_host_id", "_artifact_id", "_source"}.issubset(columns)
    assert "record_fingerprint" not in columns


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_removes_raw_output_before_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-007B"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    raw_path = case_dir / "host-1" / "evtx-001" / "event_timeline" / "raw" / "hayabusa" / "hayabusa_timeline.jsonl"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text("stale-content", encoding="utf-8")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        # Scheduler should have removed stale raw output before runner execution.
        assert not output_path.exists()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    assert raw_path.exists()
    assert "stale-content" not in raw_path.read_text(encoding="utf-8")


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_completes_prefetch_task_and_updates_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-008"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_prefetch_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_pecmd_run(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
        _ = (pecmd_path, prefetch_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '[{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,"LastRun":"2026-04-15 01:29:30","Volume0Name":"\\\\\\\\Device\\\\\\\\HarddiskVolume3","Hash":"ABCD1234"}]',
            encoding="utf-8",
        )
        return clean_run()

    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", _fake_pecmd_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=PECMD_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    assert status.status == "completed"
    assert status.status_counts["completed"] == 1
    runner = status.results["host-1"]["pf-001"]["prefetch_execution"]["atoami.runners.prefetch.pecmd.PECmdRunner"]
    assert runner.status == "completed"

    meta_path = case_dir / "host-1" / "pf-001" / "prefetch_execution" / "_meta.json"
    assert meta_path.exists()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["runners"][0]["runner"] == "atoami.runners.prefetch.pecmd.PECmdRunner"
    assert meta["runners"][0]["raw_output_paths"] == ["raw/pecmd"]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_completes_mixed_evtx_and_prefetch_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-009"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)

    evtx_dir = tmp_path / "mixed-evtx"
    evtx_dir.mkdir(parents=True)
    prefetch_dir = tmp_path / "mixed-prefetch"
    prefetch_dir.mkdir(parents=True)
    (prefetch_dir / "CMD.EXE-12345ABC.pf").write_text("dummy", encoding="utf-8")

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir),
                        },
                        {
                            "artifact_id": "pf-001",
                            "type": "prefetch_dir",
                            "path": str(prefetch_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    def _fake_pecmd_run(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
        _ = (pecmd_path, prefetch_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '[{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,"LastRun":"2026-04-15 01:29:30","Volume0Name":"\\\\\\\\Device\\\\\\\\HarddiskVolume3","Hash":"ABCD1234"}]',
            encoding="utf-8",
        )
        return clean_run()

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", _fake_pecmd_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=MIXED_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    assert status.status == "completed"
    assert status.status_counts["completed"] == EXPECTED_MIXED_COMPLETED
    assert status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"].status == "completed"
    assert status.results["host-1"]["pf-001"]["prefetch_execution"]["atoami.runners.prefetch.pecmd.PECmdRunner"].status == "completed"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_runs_remaining_tasks_after_a_task_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing task must not stop the other artifacts (docs/design/07 run-to-completion).

    Runs with max_workers=1 because the sequential path used to raise on the first
    failure while the parallel path completed every task.
    """
    case_id = "IR-SCH-RUNTOEND"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)

    evtx_dir = tmp_path / "rte-evtx"
    evtx_dir.mkdir(parents=True)
    prefetch_dir = tmp_path / "rte-prefetch"
    prefetch_dir.mkdir(parents=True)
    (prefetch_dir / "CMD.EXE-12345ABC.pf").write_text("dummy", encoding="utf-8")

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)},
                        {"artifact_id": "pf-001", "type": "prefetch_dir", "path": str(prefetch_dir)},
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    def _failing_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        msg = "E_TOOL_EXEC_FAILED: hayabusa exited with code 1: boom"
        raise RuntimeError(msg)

    def _fake_pecmd_run(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
        _ = (pecmd_path, prefetch_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '[{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,"LastRun":"2026-04-15 01:29:30","Hash":"ABCD1234"}]',
            encoding="utf-8",
        )
        return clean_run()

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _failing_hayabusa_run)
    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", _fake_pecmd_run)

    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=MIXED_TOOL_PATHS,
            export_normalized_json=False,
            max_workers=1,
        )

    status = load_case_status(case_dir, case_id)
    assert status.status_counts["failed"] == 1
    assert status.status_counts["completed"] == 1
    assert status.status_counts["pending"] == 0, "no task may be left unattempted"
    assert status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"].status == "failed"
    assert status.results["host-1"]["pf-001"]["prefetch_execution"]["atoami.runners.prefetch.pecmd.PECmdRunner"].status == "completed"


def test_scheduler_fails_fast_when_enabled_runner_not_implemented(tmp_path: Path) -> None:
    case_id = "IR-SCH-010"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    mapping = CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "event_timeline": {
                    "artifact_types": ["evtx_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.evtx.hayabusa.HayabusaCompatRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )

    with pytest.raises(ValueError, match="E_CONFIG_RUNNER_NOT_IMPLEMENTED"):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            capability_mapping=mapping,
            export_normalized_json=False,
        )


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_records_warning_when_operation_log_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_id = "IR-SCH-011"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    def _fake_append_operation_entry(**kwargs: object) -> str:
        _ = kwargs
        return "W_OPERATION_LOG_WRITE_FAILED"

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
    monkeypatch.setattr("atoami.core.scheduler.append_operation_entry", _fake_append_operation_entry)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    assert "W_OPERATION_LOG_WRITE_FAILED" in status.warnings
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert "W_OPERATION_LOG_WRITE_FAILED" in runner.warnings


def test_scheduler_runs_independent_groups_in_parallel(tmp_path: Path) -> None:
    case_id = "IR-SCH-012"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    script_path = tmp_path / "dfir-timeline"
    sync_dir = tmp_path / "sync"
    sync_dir.mkdir(parents=True)
    _write_dfir_timeline_stub(
        script_path,
        script_body=f"""
        import sys
        import time
        from pathlib import Path

        tool_args = sys.argv[1:]
        evtx_dir = None
        output = None
        for index, value in enumerate(tool_args):
            if value == '-d' and index + 1 < len(tool_args):
                evtx_dir = tool_args[index + 1]
            if value == '-o' and index + 1 < len(tool_args):
                output = tool_args[index + 1]

        if not evtx_dir or not output:
            raise SystemExit(2)

        marker = Path(r'{sync_dir}') / f"{{Path(evtx_dir).name}}.started"
        marker.write_text('started', encoding='utf-8')
        for _ in range(300):
            if len(list(Path(r'{sync_dir}').glob('*.started'))) >= 2:
                break
            time.sleep(0.1)
        if len(list(Path(r'{sync_dir}').glob('*.started'))) < 2:
            raise SystemExit(5)

        output_path = Path(output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{{}},"AllFieldInfo":{{}},"EvtxFile":' + __import__('json').dumps(sys.argv[sys.argv.index('-d') + 1] + '/Security.evtx') + '}}',
            encoding='utf-8',
        )
        """,
    )

    evtx_dir_one = tmp_path / "parallel-evtx-1"
    evtx_dir_one.mkdir(parents=True)
    evtx_dir_two = tmp_path / "parallel-evtx-2"
    evtx_dir_two.mkdir(parents=True)

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir_one),
                        },
                    ],
                },
                {
                    "host_id": "host-2",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-002",
                            "type": "evtx_dir",
                            "path": str(evtx_dir_two),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths={"hayabusa": python_script_launcher(tmp_path / "dfir-timeline")},
        export_normalized_json=False,
        max_workers=2,
    )

    status = load_case_status(case_dir, case_id)
    assert status.status == "completed"
    assert status.status_counts["completed"] == EXPECTED_MIXED_COMPLETED
    assert len(list(sync_dir.glob("*.started"))) == EXPECTED_MIXED_COMPLETED


def test_scheduler_keeps_same_group_serialized(tmp_path: Path) -> None:
    case_id = "IR-SCH-013"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    script_path = tmp_path / "dfir-timeline"
    lock_path = tmp_path / "hayabusa.lock"
    log_path = tmp_path / "hayabusa.log"
    _write_dfir_timeline_stub(
        script_path,
        script_body=f"""
        import sys
        import time
        from pathlib import Path

        tool_args = sys.argv[1:]
        output = None
        for index, value in enumerate(tool_args):
            if value == '-o' and index + 1 < len(tool_args):
                output = tool_args[index + 1]
                break

        if not output:
            raise SystemExit(2)

        lock_path = Path(r'{lock_path}')
        log_path = Path(r'{log_path}')
        if lock_path.exists():
            raise SystemExit(9)

        lock_path.write_text('locked', encoding='utf-8')
        try:
            with log_path.open('a', encoding='utf-8') as handle:
                handle.write('start\\n')
            time.sleep(0.25)
            output_path = Path(output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                '{{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{{}},"AllFieldInfo":{{}},"EvtxFile":' + __import__('json').dumps(sys.argv[sys.argv.index('-d') + 1] + '/Security.evtx') + '}}',
                encoding='utf-8',
            )
            with log_path.open('a', encoding='utf-8') as handle:
                handle.write('finish\\n')
        finally:
            lock_path.unlink(missing_ok=True)
        """,
    )

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        capability_mapping=_build_duplicate_hayabusa_mapping(),
        tool_paths={"hayabusa": python_script_launcher(tmp_path / "dfir-timeline")},
        export_normalized_json=False,
        force=True,
        max_workers=2,
    )

    assert log_path.read_text(encoding="utf-8").splitlines() == ["start", "finish", "start", "finish"]


_ISOLATION_STUB = """
import sys
import time
from pathlib import Path

args = sys.argv[1:]
evtx_dir = args[args.index('-d') + 1] if '-d' in args else None
output = args[args.index('-o') + 1] if '-o' in args else None
if not evtx_dir or not output:
    raise SystemExit(2)

control = Path(r'{control_dir}')
if 'crash' in Path(evtx_dir).name:
    # Mid-task: the test kills the task worker from outside and then releases this tool, which must not outlive the test.
    (control / 'started').write_text('x', encoding='utf-8')
    deadline = time.monotonic() + {crash_wait}
    while not (control / 'release').exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    raise SystemExit(1)

# Long enough for the watcher to see this task's worker.
time.sleep({dwell})
output_path = Path(output)
output_path.parent.mkdir(parents=True, exist_ok=True)
output_path.write_text(
    '{{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{{}},"AllFieldInfo":{{}},"EvtxFile":' + __import__('json').dumps(evtx_dir + '/Security.evtx') + '}}',
    encoding='utf-8',
)
"""


class _TaskWorkers:
    """Watches the task workers from the scheduler's side: the live child processes this process started.

    A task's worker is a ``multiprocessing`` child of the scheduler process, so it is found there and not through
    the stand-in tool's parent, which is a retained ``cmd.exe`` relay when the tool is a batch file on Windows. The pids
    are those of the workers themselves; when a run keeps its tasks in the scheduler process there are none.
    ``kill_when`` kills the live worker once it is true, and ``release`` is then written for the tool to end.
    """

    def __init__(self, *, kill_when: Callable[[], bool] | None = None, release: Path | None = None) -> None:
        self.pids: list[int] = []
        self.killed: list[int] = []
        self._kill_when = kill_when
        self._release = release
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _watch(self) -> None:
        while not self._stop.is_set():
            try:
                children = multiprocessing.active_children()
            except RuntimeError:  # the set of children changed while it was read; the next look gets it
                children = []
            for child in children:
                if child.pid is None:
                    continue
                if child.pid not in self.pids:
                    self.pids.append(child.pid)
                if self._kill_when is not None and not self.killed and self._kill_when():
                    child.kill()
                    self.killed.append(child.pid)
                    if self._release is not None:
                        self._release.write_text("x", encoding="utf-8")
            self._stop.wait(0.005)


def _isolation_run(
    tmp_path: Path,
    case_id: str,
    names: list[str],
    *,
    max_workers: int,
    dwell: float = 0.3,
    crash_wait: float = 30.0,
    relay: bool = False,
    kill: bool = False,
) -> tuple[Path, CaseManifest, _TaskWorkers, dict[str, object]]:
    """Set up a case with one evtx artifact per name and its stand-in tool; returns what a run needs and the watcher."""
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    control = tmp_path / "control"
    control.mkdir()
    script = tmp_path / "dfir-timeline"
    launcher = _write_dfir_timeline_stub(
        script,
        script_body=_ISOLATION_STUB.format(control_dir=control, dwell=dwell, crash_wait=crash_wait),
        relay=relay,
    )
    hosts = []
    for name in names:
        evtx_dir = tmp_path / f"{name}-evtx"
        evtx_dir.mkdir(parents=True)
        hosts.append(
            {"host_id": f"host-{name}", "os": "windows", "artifacts": [{"artifact_id": f"evtx-{name}", "type": "evtx_dir", "path": str(evtx_dir)}]}
        )
    manifest = canonicalize_case_request(
        {"schema_version": "1.0", "case_id": case_id, "name": case_id, "hosts": hosts}, creation_operation_id="op-create"
    )
    workers = _TaskWorkers(kill_when=(control / "started").exists, release=control / "release") if kill else _TaskWorkers()
    run_options: dict[str, object] = {
        "tool_paths": {"hayabusa": launcher},
        "export_normalized_json": False,
        "max_workers": max_workers,
    }
    return case_dir, manifest, workers, run_options


@pytest.mark.parametrize("max_workers", [1, EXPECTED_ISOLATED_TASKS // 2])
def test_each_task_gets_its_own_worker_process(tmp_path: Path, max_workers: int) -> None:
    """A task's worker must not be reused by a later task, nor be the scheduler process (CA-003 F-0068, 7章, ADR-0001).

    Four independent tasks, on one worker and on two. The workers are observed from the scheduler's side, so no tool
    relay can stand in for them. A pool held for the whole run would show fewer than four processes; a run that keeps
    its tasks in the scheduler process would show none, and the scheduler's own pid is never one of them.
    """
    names = [f"isolated-{index}" for index in range(EXPECTED_ISOLATED_TASKS)]
    case_dir, manifest, workers, options = _isolation_run(tmp_path, "IR-SCH-014", names, max_workers=max_workers)

    with workers:
        run_case_schedule(case_id="IR-SCH-014", case_dir=case_dir, case_manifest=manifest, **options)

    assert load_case_status(case_dir, "IR-SCH-014").status == "completed"
    assert len(set(workers.pids)) == EXPECTED_ISOLATED_TASKS
    assert os.getpid() not in workers.pids


@pytest.mark.parametrize("max_workers", [1, EXPECTED_ISOLATED_TASKS // 2])
def test_the_worker_oracle_fails_when_tasks_run_in_the_scheduler_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, max_workers: int) -> None:
    """Negative control: the oracle above sees no workers when the tasks run in this process, relay or not.

    The tool is started through a relay that stays alive (the shape of the Windows batch launcher), and the worker is
    the scheduler process itself, as before CA-003 F-0068. The tool's parent would then be a fresh relay for every
    task, which the earlier oracle took for a worker; the observation of the real workers finds none.
    """
    from atoami.core import scheduler  # noqa: PLC0415

    monkeypatch.setattr(scheduler, "_run_task_in_own_process", scheduler._run_runnable_task_worker)
    names = [f"isolated-{index}" for index in range(EXPECTED_ISOLATED_TASKS)]
    case_dir, manifest, workers, options = _isolation_run(tmp_path, "IR-SCH-NEG", names, max_workers=max_workers, relay=True)

    with workers:
        run_case_schedule(case_id="IR-SCH-NEG", case_dir=case_dir, case_manifest=manifest, **options)

    assert len(set(workers.pids)) != EXPECTED_ISOLATED_TASKS
    assert workers.pids == []


@pytest.mark.parametrize("relay", [False, True])
def test_a_worker_killed_mid_task_fails_only_its_task_at_one_worker(tmp_path: Path, relay: bool) -> None:
    """CA-003 F-0068: a native-extension-style crash must not take the scheduler down.

    Two tasks on the sequential path. While the first task's tool is running, the test kills that task's worker (the
    child process of the scheduler, found there) -- the way a crashing native parser ends a worker. The run must
    convert that into one failed task (``E_TOOL_EXEC_FAILED``, docs/design/07 「タスク失敗時のケース実行継続」), still
    run and complete the second task, and release ``run.lock``; the case fails with the crashed task's code, not with
    a dead scheduler. With ``relay`` the tool sits behind a process that stays alive, as a Windows batch launcher
    does, and it is still the worker that is killed.
    """
    case_dir, manifest, workers, options = _isolation_run(tmp_path, "IR-SCH-F0068-CRASH", ["crash", "healthy"], max_workers=1, relay=relay, kill=True)

    with workers, pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(case_id="IR-SCH-F0068-CRASH", case_dir=case_dir, case_manifest=manifest, **options)

    assert len(workers.killed) == 1
    assert os.getpid() not in workers.killed
    status = load_case_status(case_dir, "IR-SCH-F0068-CRASH")
    crashed = status.results["host-crash"]["evtx-crash"]["event_timeline"][HAYABUSA_RUNNER]
    assert crashed.status.value == "failed"
    assert crashed.error_code == "E_TOOL_EXEC_FAILED"
    healthy = status.results["host-healthy"]["evtx-healthy"]["event_timeline"][HAYABUSA_RUNNER]
    assert healthy.status.value == "completed", healthy.error
    assert read_lock_holder(case_dir) is None


def test_the_worker_death_oracle_fails_when_tasks_run_in_the_scheduler_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Negative control: with the tasks in the scheduler process there is no worker to kill, and the test above would fail.

    The relay is the only parent the tool has that could be killed; nothing the oracle kills is a worker.
    """
    from atoami.core import scheduler  # noqa: PLC0415

    monkeypatch.setattr(scheduler, "_run_task_in_own_process", scheduler._run_runnable_task_worker)
    case_dir, manifest, workers, options = _isolation_run(
        tmp_path, "IR-SCH-NEG-CRASH", ["crash", "healthy"], max_workers=1, relay=True, kill=True, crash_wait=2.0
    )

    with workers, pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(case_id="IR-SCH-NEG-CRASH", case_dir=case_dir, case_manifest=manifest, **options)

    assert workers.killed == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_completes_evtx_dump_runner_and_writes_raw_dir_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_id = "IR-SCH-014"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / "evtx-dump"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:13:04.893666Z"}},"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"},"EventData":{"TargetUserName":"alice"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        capability_mapping=_build_evtx_dump_mapping(),
        tool_paths=EVTX_DUMP_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    assert status.status == "completed"
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.evtx_dump.EvtxDumpRunner"]
    assert runner.status == "completed"
    assert runner.raw_output_paths == ["host-1/evtx-001/event_timeline/raw/evtx_dump"]

    meta_path = case_dir / "host-1" / "evtx-001" / "event_timeline" / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["runners"][0]["runner"] == "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
    assert meta["runners"][0]["raw_output_paths"] == ["raw/evtx_dump"]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_cleans_stale_raw_directory_for_evtx_dump(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_id = "IR-SCH-015"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / "evtx-dump"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    stale_raw = case_dir / "host-1" / "evtx-001" / "event_timeline" / "raw" / "evtx_dump" / "stale.jsonl"
    stale_raw.parent.mkdir(parents=True, exist_ok=True)
    stale_raw.write_text("stale", encoding="utf-8")

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        assert not stale_raw.exists()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:13:04.893666Z"}},"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"},"EventData":{"TargetUserName":"alice"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        capability_mapping=_build_evtx_dump_mapping(),
        tool_paths=EVTX_DUMP_TOOL_PATHS,
        export_normalized_json=False,
    )

    assert not stale_raw.exists()


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_force_cleans_normalized_once_per_capability_group(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_id = "IR-SCH-016"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / "evtx-multi"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        normalized_path = case_dir / "host-1" / "evtx-001" / "event_timeline" / "normalized.sqlite"
        assert normalized_path.exists()
        with sqlite3.connect(normalized_path) as conn:
            prior_sources = {str(row[0]) for row in conn.execute("SELECT DISTINCT _source FROM records").fetchall()}
        assert "atoami.runners.evtx.hayabusa.HayabusaRunner" in prior_sources

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:14:04.893666Z"}},"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"},"EventData":{"TargetUserName":"alice"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        capability_mapping=_build_multi_evtx_runner_mapping(),
        tool_paths={**HAYABUSA_TOOL_PATHS, **EVTX_DUMP_TOOL_PATHS},
        export_normalized_json=False,
    )

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        capability_mapping=_build_multi_evtx_runner_mapping(),
        tool_paths={**HAYABUSA_TOOL_PATHS, **EVTX_DUMP_TOOL_PATHS},
        export_normalized_json=False,
        force=True,
    )

    normalized_path = case_dir / "host-1" / "evtx-001" / "event_timeline" / "normalized.sqlite"
    with sqlite3.connect(normalized_path) as conn:
        sources = {str(row[0]) for row in conn.execute("SELECT DISTINCT _source FROM records").fetchall()}
    assert sources == {
        "atoami.runners.evtx.hayabusa.HayabusaRunner",
        "atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
    }


def _build_recmd_mapping() -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "registry_entries": {
                    "artifact_types": ["registry_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.registry.recmd.RECmdRunner",
                            "os": ["windows"],
                            "enabled": True,
                            "recmd": {
                                "maps": [
                                    {"name": "Program Execution", "category": "execution"},
                                ],
                            },
                        },
                    ],
                },
            },
        },
    )


def test_resolve_runner_config_returns_the_matching_entry(tmp_path: Path) -> None:
    task = ResolvedRunTask(
        host_id="host-1",
        artifact_id="registry-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        artifact_path=tmp_path,
        capability="registry_entries",
        runner_name="atoami.runners.registry.recmd.RECmdRunner",
    )

    runner_config = _resolve_runner_config(_build_recmd_mapping(), task)

    assert runner_config is not None
    assert runner_config.recmd is not None
    assert runner_config.recmd.category_map == {"Program Execution": "execution"}


def test_resolve_runner_config_returns_none_for_unmatched_runner(tmp_path: Path) -> None:
    task = ResolvedRunTask(
        host_id="host-1",
        artifact_id="registry-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        artifact_path=tmp_path,
        capability="registry_entries",
        runner_name="atoami.runners.registry.other.OtherRunner",
    )

    assert _resolve_runner_config(_build_recmd_mapping(), task) is None


def test_build_context_injects_runner_config_from_capability_mapping(tmp_path: Path) -> None:
    task = ResolvedRunTask(
        host_id="host-1",
        artifact_id="registry-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        artifact_path=tmp_path,
        capability="registry_entries",
        runner_name="atoami.runners.registry.recmd.RECmdRunner",
    )

    context = _build_context(
        case_dir=tmp_path,
        task=task,
        export_normalized_json=False,
        capability_mapping=_build_recmd_mapping(),
    )

    assert context.runner_config is not None
    assert context.runner_config.recmd is not None
    assert context.runner_config.recmd.category_map == {"Program Execution": "execution"}


def test_build_context_leaves_runner_config_none_without_capability_mapping(tmp_path: Path) -> None:
    task = ResolvedRunTask(
        host_id="host-1",
        artifact_id="registry-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        artifact_path=tmp_path,
        capability="registry_entries",
        runner_name="atoami.runners.registry.recmd.RECmdRunner",
    )

    context = _build_context(case_dir=tmp_path, task=task, export_normalized_json=False)

    assert context.runner_config is None


def _build_registry_manifest(*, tmp_path: Path, case_id: str, host_os: str) -> tuple[Path, CaseManifest]:
    registry_dir = tmp_path / f"{case_id}-registry"
    registry_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": host_os,
                    "artifacts": [
                        {
                            "artifact_id": "registry-001",
                            "type": "registry_dir",
                            "path": str(registry_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    return registry_dir, manifest


RECMD_TOOL_PATHS = {"recmd": Path("C:/Tools/EZTools/RECmd.exe")}


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_single_worker_surfaces_runner_warnings_to_status_and_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """context.warnings raised by a runner must reach status.json and operations_log.sqlite

    under the default single-worker (max_workers=1) execution path, matching the
    parallel-worker path's behavior in _apply_worker_result.
    """
    case_id = "IR-SCH-RECMD-001"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_registry_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_run_recmd_on_registry_input(
        *,
        recmd_path: Path,
        registry_input: Path,
        output_dir: Path,
        batch_filenames=("DFIRBatch.reb",),
        batch_dir=None,
    ) -> list[BatchRun]:
        _ = (recmd_path, registry_input, batch_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{Path(batch_filenames[0]).stem}.json"
        output_path.write_text(
            json.dumps(
                [
                    {
                        "LastWriteTimestamp": "2024-01-15 10:30:00",
                        "Category": "Something Unmapped",
                        "HivePath": str(registry_input / "SOFTWARE"),
                        "KeyPath": "HKLM\\SOFTWARE\\Test",
                        "ValueName": "TestVal",
                    },
                ],
            ),
            encoding="utf-8",
        )
        log_path = output_dir / f"{Path(batch_filenames[0]).stem}.log"
        log_path.write_text("", encoding="utf-8")
        return [BatchRun(batch=batch_filenames[0], output_path=output_path, log_path=log_path)]

    monkeypatch.setattr(
        "atoami.runners.registry.recmd.run_recmd_on_registry_input",
        _fake_run_recmd_on_registry_input,
    )

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        capability_mapping=_build_recmd_mapping(),
        tool_paths=RECMD_TOOL_PATHS,
        export_normalized_json=False,
        max_workers=1,
    )

    status = load_case_status(case_dir, case_id)
    assert status.status == "completed"
    runner = status.results["host-1"]["registry-001"]["registry_entries"]["atoami.runners.registry.recmd.RECmdRunner"]
    assert runner.status == "completed"
    assert any("W_RECMD_UNKNOWN_CATEGORY" in warning for warning in runner.warnings)
    assert any("W_RECMD_UNKNOWN_CATEGORY" in warning for warning in status.warnings)

    log_db = case_dir / "operations_log.sqlite"
    with sqlite3.connect(log_db) as conn:
        row = conn.execute(
            """
            SELECT details FROM operation_entries
            WHERE event_type = 'task_run_finish' AND result_status = 'success'
            ORDER BY id DESC LIMIT 1
            """,
        ).fetchone()
    details = json.loads(row[0])
    assert details["warnings_count"] == 1
    assert details["warning_capability"] == "registry_entries"
    assert details["warning_source"] == "atoami.runners.registry.recmd.RECmdRunner"
    # A warned task still reports where it wrote: the warning keys are added to the
    # completion entry, not substituted for it.
    assert details["normalized_output_path"].endswith("normalized.sqlite")
    assert "raw_output_paths" in details


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_registry_store_of_the_flat_layout_marked_version_3_is_run_again_into_parent_and_child_tables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REG-013: a ``registry_entries`` store of one flat ``records`` table with a version-3 completion marker is run again by the next ordinary run."""
    case_id = "IR-SCH-RECMD-FLAT"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_registry_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}

    def _fake_run_recmd_on_registry_input(
        *,
        recmd_path: Path,
        registry_input: Path,
        output_dir: Path,
        batch_filenames=("DFIRBatch.reb",),
        batch_dir=None,
    ) -> list[BatchRun]:
        _ = (recmd_path, registry_input, batch_dir)
        calls["count"] += 1
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{Path(batch_filenames[0]).stem}.json"
        output_path.write_text(
            json.dumps(
                [
                    {
                        "LastWriteTimestamp": "2024-01-15 10:30:00",
                        "Category": "Autoruns",
                        "HivePath": str(registry_input / "SOFTWARE"),
                        "KeyPath": "HKLM\\SOFTWARE\\Test",
                        "ValueName": "TestVal",
                    },
                ],
            ),
            encoding="utf-8",
        )
        log_path = output_dir / f"{Path(batch_filenames[0]).stem}.log"
        log_path.write_text("", encoding="utf-8")
        return [BatchRun(batch=batch_filenames[0], output_path=output_path, log_path=log_path)]

    monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_run_recmd_on_registry_input)
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "capability_mapping": _build_recmd_mapping(),
        "tool_paths": RECMD_TOOL_PATHS,
        "export_normalized_json": False,
        "max_workers": 1,
    }
    run_case_schedule(**run_kwargs)
    (meta_path,) = case_dir.rglob("registry_entries/_meta.json")
    (store_path,) = meta_path.parent.glob("normalized.sqlite")
    with sqlite3.connect(store_path) as conn:
        conn.execute("DROP TABLE records")
        conn.execute("DROP TABLE registry_items")
        conn.execute(
            "CREATE TABLE records (id INTEGER PRIMARY KEY, _host_id TEXT, _artifact_id TEXT, _source TEXT, hive_path TEXT, batch TEXT, "
            "row_index INTEGER, key_path TEXT, value_name TEXT, timestamp TEXT, timestamp_unix_ms INTEGER, details TEXT)"
        )
        conn.execute("INSERT INTO records (_host_id, key_path, timestamp) VALUES ('host-1', 'stale', '2020-01-01T00:00:00.000000Z')")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    for entry in meta["runners"]:
        entry["runner_version"] = 3
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    run_case_schedule(**run_kwargs)

    assert calls["count"] == 2
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert [entry["runner_version"] for entry in meta["runners"]] == [5]
    with sqlite3.connect(store_path) as conn:
        parents = conn.execute("SELECT key_path FROM registry_items").fetchall()
        children = conn.execute("SELECT time_kind FROM records WHERE registry_item_id IN (SELECT id FROM registry_items)").fetchall()
    assert parents == [("HKLM\\SOFTWARE\\Test",)]
    assert children == [("key_last_write_timestamp",)]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_drops_warnings_the_rerun_no_longer_emits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A re-run whose runner emits nothing must clear the previous run's warnings.

    Otherwise a fixed defect keeps being reported and status.json disagrees with what
    is actually in normalized.sqlite (docs/design/14-quality-and-ops.md).
    """
    case_id = "IR-SCH-RECMD-002"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_registry_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    unmapped = {"Category": "Something Unmapped"}

    def _fake_run_recmd_on_registry_input(
        *,
        recmd_path: Path,
        registry_input: Path,
        output_dir: Path,
        batch_filenames=("DFIRBatch.reb",),
        batch_dir=None,
    ) -> list[BatchRun]:
        _ = (recmd_path, registry_input, batch_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{Path(batch_filenames[0]).stem}.json"
        output_path.write_text(
            json.dumps(
                [
                    {
                        "LastWriteTimestamp": "2024-01-15 10:30:00",
                        "HivePath": str(registry_input / "SOFTWARE"),
                        "KeyPath": "HKLM\\SOFTWARE\\Test",
                        "ValueName": "TestVal",
                        **unmapped,
                    },
                ],
            ),
            encoding="utf-8",
        )
        log_path = output_dir / f"{Path(batch_filenames[0]).stem}.log"
        log_path.write_text("", encoding="utf-8")
        return [BatchRun(batch=batch_filenames[0], output_path=output_path, log_path=log_path)]

    monkeypatch.setattr(
        "atoami.runners.registry.recmd.run_recmd_on_registry_input",
        _fake_run_recmd_on_registry_input,
    )

    def _run() -> None:
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            capability_mapping=_build_recmd_mapping(),
            tool_paths=RECMD_TOOL_PATHS,
            export_normalized_json=False,
            max_workers=1,
            force=True,
        )

    _run()
    target = ("host-1", "registry-001", "registry_entries", "atoami.runners.registry.recmd.RECmdRunner")
    first = load_case_status(case_dir, case_id)
    assert any("W_RECMD_UNKNOWN_CATEGORY" in warning for warning in first.results[target[0]][target[1]][target[2]][target[3]].warnings)

    # The cause is gone on the next run: the category now resolves through the map.
    unmapped["Category"] = "Program Execution"
    _run()

    second = load_case_status(case_dir, case_id)
    assert second.results[target[0]][target[1]][target[2]][target[3]].warnings == []
    assert second.warnings == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_records_execution_window_and_record_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """status.json holds the runner's measured window and its own row count (03-data-model 3.4)."""
    case_id = "IR-SCH-020"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n'
            '{"Timestamp":"2026-03-31T23:14:04.893666Z","RuleTitle":"Rule B","Level":"info","Computer":"h1","Channel":"Security","EventID":2,"RuleID":"rid-2","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert runner.status == "completed"
    assert runner.record_count == EXPECTED_HAYABUSA_RECORDS
    assert runner.retryable is None
    assert runner.started_at is not None
    assert runner.completed_at is not None
    assert runner.started_at <= runner.completed_at

    # The runner-scoped count and the capability total agree while only one runner ran.
    meta_path = case_dir / "host-1" / "evtx-001" / "event_timeline" / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["record_count"] == runner.record_count


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_records_record_count_for_parent_child_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The parent/child store counts through its parent table, since `records` has no _source."""
    case_id = "IR-SCH-021"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_prefetch_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_pecmd_run(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
        _ = (pecmd_path, prefetch_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '[{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,"LastRun":"2026-04-15 01:29:30","Volume0Name":"\\\\\\\\Device\\\\\\\\HarddiskVolume3","Hash":"ABCD1234"}]',
            encoding="utf-8",
        )
        return clean_run()

    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", _fake_pecmd_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=PECMD_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    runner = status.results["host-1"]["pf-001"]["prefetch_execution"]["atoami.runners.prefetch.pecmd.PECmdRunner"]
    assert runner.status == "completed"
    assert runner.record_count is not None
    assert runner.record_count > 0

    meta_path = case_dir / "host-1" / "pf-001" / "prefetch_execution" / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["record_count"] == runner.record_count


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_restamps_started_at_on_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A re-run replaces the previous execution window instead of keeping the first one."""
    case_id = "IR-SCH-022"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{},"AllFieldInfo":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_kwargs = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }

    runner_key = "atoami.runners.evtx.hayabusa.HayabusaRunner"

    run_case_schedule(**run_kwargs)
    first = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][runner_key]

    run_case_schedule(force=True, **run_kwargs)
    second = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][runner_key]

    assert first.started_at is not None
    assert first.completed_at is not None
    assert second.started_at is not None
    assert second.completed_at is not None
    # The window must describe the second run, not span both of them.
    assert second.started_at >= first.completed_at


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_records_retryable_on_runner_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A runner failure is recorded with its retry classification (03-data-model 3.4)."""
    case_id = "IR-SCH-023"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _failing_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        msg = "simulated hayabusa failure"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _failing_hayabusa_run)

    with pytest.raises(RuntimeError):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    status = load_case_status(case_dir, case_id)
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert runner.status == "failed"
    assert runner.retryable is True
    assert runner.record_count is None
    assert runner.started_at is not None
    assert runner.completed_at is not None


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_classifies_a_coded_runner_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An input problem is recorded under its own code and is not re-submitted (14.2)."""
    case_id = "IR-SCH-024"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _failing_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        msg = "E_INPUT_NOT_FOUND: evtx_dir not found or not directory: D:/missing"
        raise FileNotFoundError(msg)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _failing_hayabusa_run)

    with pytest.raises(RuntimeError):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    status = load_case_status(case_dir, case_id)
    runner = status.results["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert runner.status == "failed"
    assert runner.error_code == "E_INPUT_NOT_FOUND"
    assert runner.retryable is False

    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        row = conn.execute(
            "SELECT error_code, retryable FROM operation_entries WHERE error_code IS NOT NULL ORDER BY timestamp DESC LIMIT 1",
        ).fetchone()
    assert row[0] == "E_INPUT_NOT_FOUND"
    assert row[1] == 0


def _log_task_ids(case_dir: Path) -> set[str]:
    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        rows = conn.execute("SELECT DISTINCT task_id FROM operation_entries WHERE task_id IS NOT NULL").fetchall()
    return {row[0] for row in rows}


def _stub_hayabusa(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_task_id_matches_between_status_and_operations_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The two writers must agree, or a status.json entry cannot be traced in the log."""
    case_id = "IR-SCH-024"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _stub_hayabusa(monkeypatch)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    status = load_case_status(case_dir, case_id)
    status_task_ids = {result.task_id for result in status.iter_results()}

    assert status_task_ids
    assert status_task_ids <= _log_task_ids(case_dir)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_skipped_task_id_matches_between_status_and_operations_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The skipped path writes its log entry separately; it must use the same key."""
    case_id = "IR-SCH-025"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _stub_hayabusa(monkeypatch)

    skipped = SkippedRunTask(
        host_id="host-1",
        artifact_id="evtx-001",
        capability="event_timeline",
        runner_name="atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
        error_code="E_CONFIG_RUNNER_DISABLED",
        error="runner disabled in config",
    )
    runnable = [
        ResolvedRunTask(
            host_id="host-1",
            artifact_id="evtx-001",
            artifact_type=ArtifactType.EVTX_DIR,
            artifact_path=manifest.hosts[0].artifacts[0].path,
            capability="event_timeline",
            runner_name="atoami.runners.evtx.hayabusa.HayabusaRunner",
        ),
    ]

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
        resolved_runnable_tasks=runnable,
        resolved_skipped_tasks=[skipped],
    )

    status = load_case_status(case_dir, case_id)
    skipped_result = status.results["host-1"]["evtx-001"]["event_timeline"][skipped.runner_name]

    assert skipped_result.status == "skipped"
    assert skipped_result.task_id in _log_task_ids(case_dir)


def test_scheduler_refuses_to_start_when_the_case_is_locked(tmp_path: Path) -> None:
    """7章「ケース実行ロック」: 同一ケースに対する2つ目のSchedulerを開始させない。"""
    case_id = "IR-SCH-LOCK"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    with case_run_lock(
        case_dir=case_dir,
        case_id=case_id,
        operation="run",
        operation_id="op-holder",
        actor_username="other",
    ):
        with pytest.raises(RuntimeError, match="E_STATE_CONFLICT_RUNNING"):
            run_case_schedule(
                case_id=case_id,
                case_dir=case_dir,
                case_manifest=manifest,
                tool_paths=HAYABUSA_TOOL_PATHS,
                export_normalized_json=False,
            )

        # 拒否された実行は status.json を作らない
        assert not (case_dir / "status.json").exists()


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_releases_the_lock_after_a_completed_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ロックは実行中のみ保持する。完了後は次の run が取得できる。"""
    case_id = "IR-SCH-LOCK-2"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    assert not run_lock_path(case_dir).exists()


def test_load_case_status_rejects_a_corrupt_file(tmp_path: Path) -> None:
    case_dir = tmp_path / "cases" / "IR-SCH-CORRUPT-1"
    case_dir.mkdir(parents=True)
    (case_dir / "status.json").write_text('{"case_id": ', encoding="utf-8")

    with pytest.raises(CorruptCaseStatusError, match="E_STORE_STATUS_CORRUPT"):
        load_case_status(case_dir, "IR-SCH-CORRUPT-1")


def _foreign_status(case_dir: Path, foreign_case_id: str) -> None:
    """Write a valid status.json recording another case's identity and its results."""
    case_dir.mkdir(parents=True, exist_ok=True)
    state = default_case_status(foreign_case_id)
    state.results = {
        "OTHER-HOST": {
            "OTHER-ARTIFACT": {
                "event_timeline": {
                    HAYABUSA_RUNNER: TaskResult(
                        task_id="OTHER-HOST-OTHER-ARTIFACT-event_timeline-hayabusa",
                        runner=HAYABUSA_RUNNER,
                        capability="event_timeline",
                        artifact_id="OTHER-ARTIFACT",
                        host_id="OTHER-HOST",
                        status=TaskStatus.COMPLETED,
                    ),
                },
            },
        },
    }
    (case_dir / "status.json").write_text(json.dumps(state.model_dump(mode="json")), encoding="utf-8")


def test_load_case_status_rejects_a_status_that_belongs_to_another_case(tmp_path: Path) -> None:
    """9章「status.jsonの読み出し規約」: 別ケースの識別子は破損と同じ扱いとする。

    The file parses, so nothing else would have stopped it being published as this
    case's current state and then updated in place by the next writer.
    """
    case_dir = tmp_path / "cases" / "IR-SCH-FOREIGN-1"
    _foreign_status(case_dir, "IR-SCH-OTHER")

    with pytest.raises(CorruptCaseStatusError, match="E_STORE_STATUS_CORRUPT") as excinfo:
        load_case_status(case_dir, "IR-SCH-FOREIGN-1")

    assert "IR-SCH-OTHER" in str(excinfo.value)


def test_a_status_belonging_to_another_case_is_quarantined_like_a_corrupt_one(tmp_path: Path) -> None:
    """The single explicit recovery has to cover a foreign file as well as a broken one."""
    case_dir = tmp_path / "cases" / "IR-SCH-FOREIGN-2"
    _foreign_status(case_dir, "IR-SCH-OTHER")

    quarantined = quarantine_corrupt_case_status(case_dir, "IR-SCH-FOREIGN-2")

    assert quarantined is not None
    assert quarantined.name.startswith("status.json.corrupt-")
    assert not (case_dir / "status.json").exists()
    # Kept rather than deleted: it is the only record of which case it came from.
    assert json.loads(quarantined.read_text(encoding="utf-8"))["case_id"] == "IR-SCH-OTHER"
    assert load_case_status(case_dir, "IR-SCH-FOREIGN-2").results == {}


def test_this_cases_own_status_is_left_alone_by_the_quarantine(tmp_path: Path) -> None:
    case_dir = tmp_path / "cases" / "IR-SCH-FOREIGN-3"
    _foreign_status(case_dir, "IR-SCH-FOREIGN-3")

    assert quarantine_corrupt_case_status(case_dir, "IR-SCH-FOREIGN-3") is None
    assert (case_dir / "status.json").exists()


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_quarantines_a_corrupt_status_json(tmp_path: Path) -> None:
    case_id = "IR-SCH-CORRUPT-2"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    damaged = '{"case_id": "IR-SCH-CORRUPT-2", "results": '
    (case_dir / "status.json").write_text(damaged, encoding="utf-8")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    status = load_case_status(case_dir, case_id)
    assert any(warning.startswith("W_STORE_STATUS_CORRUPT") for warning in status.case_warnings)

    # The damaged file is evidence of what the interrupted run had written, so it is
    # kept beside the case rather than overwritten.
    quarantined = sorted(case_dir.glob("status.json.corrupt-*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == damaged


def test_a_run_rejected_before_it_starts_leaves_the_corrupt_status_json_alone(tmp_path: Path) -> None:
    """Recovery belongs to a run that actually starts (docs/design/09-result-store.md)."""
    case_id = "IR-SCH-CORRUPT-3"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    damaged = '{"case_id": "IR-SCH-CORRUPT-3", "results": '
    (case_dir / "status.json").write_text(damaged, encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_TOOL_HAYABUSA_REQUIRED"):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths={},
            export_normalized_json=False,
        )

    # Quarantining here would move the case's only status record aside without writing
    # a replacement or the warning explaining it, so the damaged bytes stay put.
    assert (case_dir / "status.json").read_text(encoding="utf-8") == damaged
    assert not list(case_dir.glob("status.json.corrupt-*"))


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_task_skipped_from_meta_rebuilds_its_status_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recovery republishes what `_meta.json` records (docs/design/07-job-scheduler.md「障害時の扱い」)."""
    case_id = "IR-SCH-CORRUPT-4"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )
    executed = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]

    # What an interrupted run leaves behind: `_meta.json` committed, status.json not.
    (case_dir / "status.json").write_text('{"case_id": "IR-SCH-CORRUPT-4", "results": ', encoding="utf-8")

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    assert calls["count"] == 1
    status = load_case_status(case_dir, case_id)
    recovered = status.results["host-1"]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert recovered.status == "completed"
    assert recovered.normalized_output_path == executed.normalized_output_path
    assert recovered.raw_output_paths == executed.raw_output_paths
    assert recovered.record_count == executed.record_count
    assert recovered.started_at == executed.started_at
    assert recovered.completed_at == executed.completed_at
    # The case is done, not pending: the outputs it is reporting on all exist.
    assert status.status == "completed"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_rebuilt_status_entry_omits_the_capability_wide_record_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`_meta.json` counts the capability, `TaskResult` counts one runner (docs/design/09)."""
    case_id = "IR-SCH-CORRUPT-5"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / f"{case_id}-evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:14:04.893666Z"}},'
            '"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"},"EventData":{"TargetUserName":"alice"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        capability_mapping=_build_multi_evtx_runner_mapping(),
        tool_paths={**HAYABUSA_TOOL_PATHS, **EVTX_DUMP_TOOL_PATHS},
        export_normalized_json=False,
    )
    (case_dir / "status.json").write_text('{"case_id": "IR-SCH-CORRUPT-5", "results": ', encoding="utf-8")

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        capability_mapping=_build_multi_evtx_runner_mapping(),
        tool_paths={**HAYABUSA_TOOL_PATHS, **EVTX_DUMP_TOOL_PATHS},
        export_normalized_json=False,
    )

    results = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"]
    assert {runner.status for runner in results.values()} == {"completed"}
    # Two runners share the capability total, so neither may claim it as its own count.
    assert [runner.record_count for runner in results.values()] == [None, None]


CAPABILITY_DIR_PARTS = ("host-1", "evtx-001", "event_timeline")


def _capability_dir(case_dir: Path) -> Path:
    return case_dir.joinpath(*CAPABILITY_DIR_PARTS)


def _rewrite_meta(case_dir: Path, **fields: object) -> None:
    """Change top-level `_meta.json` fields the way a damaged case can leave them."""
    meta_path = _capability_dir(case_dir) / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(fields)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _delete_normalized_store(case_dir: Path) -> None:
    (_capability_dir(case_dir) / "normalized.sqlite").unlink()


def _delete_raw_output(case_dir: Path) -> None:
    """Only the timeline: the raw directory, and any error log in it, stays."""
    (_capability_dir(case_dir) / "raw" / "hayabusa" / "hayabusa_timeline.jsonl").unlink()


def _delete_raw_directory(case_dir: Path) -> None:
    shutil.rmtree(_capability_dir(case_dir) / "raw" / "hayabusa")


def _point_normalized_outside(case_dir: Path) -> None:
    _rewrite_meta(case_dir, normalized_output_path="../../normalized.sqlite")


def _point_normalized_at_another_name(case_dir: Path) -> None:
    capability_dir = _capability_dir(case_dir)
    (capability_dir / "other.sqlite").write_bytes((capability_dir / "normalized.sqlite").read_bytes())
    _rewrite_meta(case_dir, normalized_output_path="other.sqlite")


def _point_normalized_below_the_capability_dir(case_dir: Path) -> None:
    """A store of the right name in the wrong place is still not this capability's own."""
    capability_dir = _capability_dir(case_dir)
    nested = capability_dir / "sub"
    nested.mkdir()
    (nested / "normalized.sqlite").write_bytes((capability_dir / "normalized.sqlite").read_bytes())
    _rewrite_meta(case_dir, normalized_output_path="sub/normalized.sqlite")


def _delete_every_row(case_dir: Path) -> None:
    """Logical loss: the file, the table and `_meta.json` survive; the evidence does not."""
    with closing(sqlite3.connect(_capability_dir(case_dir) / "normalized.sqlite")) as conn:
        conn.execute("DELETE FROM records")
        conn.commit()


def _drop_a_declared_column(case_dir: Path) -> None:
    """A `records` table that is no longer this capability's shape."""
    with closing(sqlite3.connect(_capability_dir(case_dir) / "normalized.sqlite")) as conn:
        conn.execute("ALTER TABLE records DROP COLUMN _partition")
        conn.commit()


def _corrupt_a_page(case_dir: Path) -> None:
    """Damage past the first page: the store still opens and still names its tables."""
    normalized_path = _capability_dir(case_dir) / "normalized.sqlite"
    with closing(sqlite3.connect(normalized_path)) as conn:
        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    assert page_count > 1, "the fixture must span more than the header page for this damage to be past it"
    with normalized_path.open("r+b") as handle:
        handle.seek((page_count - 1) * page_size)
        handle.write(b"\xde\xad\xbe\xef" * (page_size // 4))


def _clear_record_count(case_dir: Path) -> None:
    """A marker that no longer says how many rows it was written with cannot be checked."""
    _rewrite_meta(case_dir, record_count=None)


def _clear_the_runners_own_count(case_dir: Path) -> None:
    """The shared total is not evidence about one runner, so its own count is required."""
    meta_path = _capability_dir(case_dir) / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    for entry in meta["runners"]:
        entry.pop("record_count", None)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _name_another_capability(case_dir: Path) -> None:
    """The layout the store is checked against is chosen by this field."""
    _rewrite_meta(case_dir, capability="vol_windows_processes")


def _clear_the_capability(case_dir: Path) -> None:
    _rewrite_meta(case_dir, capability=None)


def _name_another_case(case_dir: Path) -> None:
    """A marker carried in from another case still describes that case."""
    _rewrite_meta(case_dir, case_id="other-case")


def _name_another_host(case_dir: Path) -> None:
    _rewrite_meta(case_dir, host_id="other-host")


def _clear_the_artifact_id(case_dir: Path) -> None:
    _rewrite_meta(case_dir, artifact_id=None)


def _point_the_rows_at_another_artifact(case_dir: Path) -> None:
    """Another artifact's store: same schema, same counts, different provenance.

    What a partial backup restore or a hand recovery puts in place. The marker and the
    rows agree with each other; they just describe somewhere else.
    """
    with closing(sqlite3.connect(_capability_dir(case_dir) / "normalized.sqlite")) as conn:
        conn.execute("UPDATE records SET _host_id = 'other-host', _artifact_id = 'other-evtx'")
        conn.commit()


def _rejected_reconcile_messages(case_dir: Path) -> list[str]:
    """Reconcile entries that refused a completion marker.

    Filtered on ``rejected``: the same event type also records the raw outputs a run
    cleared before executing, which is an ordinary success.
    """
    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        return [
            str(row[0])
            for row in conn.execute(
                "SELECT message FROM operation_entries WHERE event_type = 'scheduler_reconcile' AND result_status = 'rejected' ORDER BY timestamp ASC",
            ).fetchall()
        ]


def _fake_hayabusa_writing(payload: str, calls: dict[str, int]):
    """Return a Hayabusa stand-in that writes ``payload`` and counts its executions."""

    def _run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, payload, encoding="utf-8")

    return _run


@pytest.mark.parametrize(
    ("damage", "expected_reason"),
    [
        (_delete_normalized_store, "normalized output is missing"),
        (_delete_raw_output, "raw output is missing: raw/hayabusa/hayabusa_timeline.jsonl"),
        (_delete_raw_directory, "raw output is missing: raw/hayabusa"),
        (_point_normalized_outside, "does not name this capability's normalized.sqlite"),
        (_point_normalized_at_another_name, "does not name this capability's normalized.sqlite"),
        (_point_normalized_below_the_capability_dir, "does not name this capability's normalized.sqlite"),
        (_delete_every_row, f"holds 0 rows for {HAYABUSA_RUNNER} but its completed entry records 1"),
        (_drop_a_declared_column, "missing the columns 'event_timeline' declares on 'records': _partition"),
        (_clear_record_count, "no usable record_count"),
        (_clear_the_runners_own_count, f"the completed entry for {HAYABUSA_RUNNER} records no usable count of its own rows"),
        (_name_another_capability, "_meta.json describes capability 'vol_windows_processes', not 'event_timeline'"),
        (_clear_the_capability, "_meta.json describes capability None, not 'event_timeline'"),
        (_name_another_case, "_meta.json describes case_id 'other-case'"),
        (_name_another_host, "_meta.json describes host_id 'other-host', not 'host-1'"),
        (_clear_the_artifact_id, "_meta.json describes artifact_id None, not 'evtx-001'"),
        (_point_the_rows_at_another_artifact, f"holds 1 rows for {HAYABUSA_RUNNER} that do not name host 'host-1' artifact 'evtx-001'"),
    ],
    ids=[
        "missing-db",
        "missing-raw",
        "missing-raw-dir",
        "escaping-path",
        "wrong-name",
        "nested-name",
        "rows-gone",
        "missing-column",
        "uncountable-marker",
        "uncountable-runner-entry",
        "another-capability",
        "no-capability",
        "another-case",
        "another-host",
        "no-artifact",
        "another-artifacts-rows",
    ],
)
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_completed_meta_entry_whose_output_is_gone_is_analyzed_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    damage,
    expected_reason: str,
) -> None:
    """7章「完了マーカーの検証」: 成果物を確認できない完了マーカーではスキップしない。

    `_meta.json`は当該Capability配下の局所メタデータであり、それが指す成果物が
    削除・破損しても残る。マーカーだけでスキップすると、解析を行わないまま
    `task_run_finish`を成功として記録し、証拠の欠損が成功した実行結果に化ける。
    """
    case_id = "IR-SCH-META-RECONCILE"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(
        "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir",
        _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls),
    )

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )
    assert calls["count"] == 1

    damage(case_dir)

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )

    # The runner went back on the run list rather than being skipped ...
    assert calls["count"] == EXPECTED_FORCE_CALLS
    # ... the rejection says which check failed ...
    messages = _rejected_reconcile_messages(case_dir)
    assert len(messages) == 1
    assert expected_reason in messages[0]
    # ... and the outputs the completed status claims are there again.
    runner = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert runner.status == "completed"
    assert (case_dir / runner.normalized_output_path).is_file()
    assert all((case_dir / raw_path).exists() for raw_path in runner.raw_output_paths)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_completed_meta_entry_over_an_unreadable_store_fails_visibly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """壊れた`normalized.sqlite`は黙って作り直さない。

    Runnerが`normalized.sqlite`の唯一の書き手である以上 (7章「状態ファイルの責務分離」)、
    Schedulerが壊れたストアを退避・再作成することはしない。再実行へ戻した結果として
    Runnerが明示的に失敗する。成功に見える`completed`を返すよりも、失敗として見える
    ことのほうが重要である。
    """
    case_id = "IR-SCH-META-UNREADABLE"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(
        "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir",
        _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls),
    )

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )
    (_capability_dir(case_dir) / "normalized.sqlite").write_bytes(b"not a database")

    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    assert calls["count"] == EXPECTED_FORCE_CALLS
    messages = _rejected_reconcile_messages(case_dir)
    assert len(messages) == 1
    assert "cannot be read as a result store" in messages[0]
    runner = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert runner.status == "failed"
    assert runner.error_code == "E_NORMALIZED_WRITE_FAILED"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_completed_meta_entry_over_a_store_damaged_past_its_header_fails_visibly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """先頭から読めることは健全性の証明ではない。ページ破損も完了マーカーを覆す。

    SQLiteのヘッダとスキーマだけが無事なストアは、接続でき、`records`表も名乗り、
    列も揃う。行を読んだ時点で初めて壊れていることが分かるため、完了判定は
    `PRAGMA quick_check`まで行わなければ、破損したストアを成功として引き継ぐ。
    """
    case_id = "IR-SCH-META-PAGE-DAMAGE"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(
        "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir",
        _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls),
    )

    run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
    )
    _corrupt_a_page(case_dir)
    # The damage is invisible to every check the marker used to get: the store opens,
    # names its table, and still declares this capability's columns.
    with closing(sqlite3.connect(_capability_dir(case_dir) / "normalized.sqlite")) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'records'").fetchone() is not None
        assert "_partition" in {str(row[1]) for row in conn.execute("PRAGMA table_info(records)").fetchall()}

    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    assert calls["count"] == EXPECTED_FORCE_CALLS
    messages = _rejected_reconcile_messages(case_dir)
    assert len(messages) == 1
    assert "fails its integrity check" in messages[0]


EVTX_DUMP_RUNNER = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
SHARED_CAPABILITY_SOURCES = frozenset({HAYABUSA_RUNNER, EVTX_DUMP_RUNNER})


def _stored_sources(case_dir: Path) -> set[str]:
    with closing(sqlite3.connect(_capability_dir(case_dir) / "normalized.sqlite")) as conn:
        return {str(row[0]) for row in conn.execute("SELECT DISTINCT _source FROM records").fetchall()}


def _shared_evtx_case(tmp_path: Path, case_id: str) -> CaseManifest:
    """A case whose one artifact both EVTX runners write into one store."""
    evtx_dir = tmp_path / f"{case_id}-evtx"
    evtx_dir.mkdir(parents=True)
    # EvtxDumpRunner works file by file, so the directory has to hold one before the
    # manifest is built: canonicalization hashes the artifact as it stands.
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    return canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}],
                },
            ],
        },
        creation_operation_id="op-create",
    )


def _patch_both_evtx_tools(monkeypatch: pytest.MonkeyPatch, calls: dict[str, int]) -> None:
    """Stand in for both EVTX tools in this process, counting each execution."""

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls[HAYABUSA_RUNNER] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        calls[EVTX_DUMP_RUNNER] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:14:04.893666Z"}},'
            '"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"},"EventData":{"TargetUserName":"alice"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)


def _drop_one_runners_rows(case_dir: Path, source: str) -> None:
    """Lose one runner's evidence. The file, the table, the columns and the other
    runner's rows all survive."""
    with closing(sqlite3.connect(_capability_dir(case_dir) / "normalized.sqlite")) as conn:
        conn.execute("DELETE FROM records WHERE _source = ?", (source,))
        conn.commit()


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_losing_one_runners_rows_from_a_shared_store_re_runs_every_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """7章「完了マーカーの検証」: 共有ストアでは総件数だけでは各Runnerを検証できない。

    `_meta.json.record_count`はCapability全体の総件数であり、検証とスキップ判定はRunner単位で
    逐次行われる。総件数の不一致で先頭Runnerが再実行されると、その完了処理は欠損後の総件数を
    新しい`record_count`として保存する。各entryが自身の`_source`の件数を持たなければ、行を失った
    後続Runnerは更新後の総件数と一致してスキップされ、欠損した証拠が`completed`のまま残る。
    """
    case_id = "IR-SCH-SHARED"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    manifest = _shared_evtx_case(tmp_path, case_id)
    calls: dict[str, int] = {HAYABUSA_RUNNER: 0, EVTX_DUMP_RUNNER: 0}
    _patch_both_evtx_tools(monkeypatch, calls)

    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "capability_mapping": _build_multi_evtx_runner_mapping(),
        "tool_paths": {**HAYABUSA_TOOL_PATHS, **EVTX_DUMP_TOOL_PATHS},
        "export_normalized_json": False,
        "max_workers": 1,
    }

    run_case_schedule(**run_kwargs)
    assert calls == {HAYABUSA_RUNNER: 1, EVTX_DUMP_RUNNER: 1}
    assert _stored_sources(case_dir) == SHARED_CAPABILITY_SOURCES
    total_before = _capability_record_total(case_dir)

    _drop_one_runners_rows(case_dir, EVTX_DUMP_RUNNER)

    run_case_schedule(**run_kwargs)

    # Both runners went back on the run list: the one whose rows are gone because its
    # own count no longer matches, and the other because the shared total does not.
    assert calls == {HAYABUSA_RUNNER: 2, EVTX_DUMP_RUNNER: 2}
    assert _stored_sources(case_dir) == SHARED_CAPABILITY_SOURCES
    assert _capability_record_total(case_dir) == total_before
    status = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"]
    assert {runner.status for runner in status.values()} == {"completed"}


def _capability_record_total(case_dir: Path) -> int:
    with closing(sqlite3.connect(_capability_dir(case_dir) / "normalized.sqlite")) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])


def test_the_parallel_dispatcher_rejects_every_completed_runner_of_a_damaged_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """並列実行でも完了マーカーの検証結果は変わらない。

    タスクを子プロセスへ渡すのはdispatcherであり、マーカーの検証は`max_workers`に関わらず
    親プロセスで行われる。並列側だけがスキップ判定を通してしまえば、同じ欠損が実行形態に
    よって成功へ化ける。ここで確認するのはdispatcherの判定そのものであり、Runnerの実行結果
    ではない。子プロセスは本物のツールを必要とするため、この実行自体は失敗して終わる。
    """
    case_id = "IR-SCH-SHARED-PARALLEL"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    manifest = _shared_evtx_case(tmp_path, case_id)
    calls: dict[str, int] = {HAYABUSA_RUNNER: 0, EVTX_DUMP_RUNNER: 0}
    _patch_both_evtx_tools(monkeypatch, calls)

    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "capability_mapping": _build_multi_evtx_runner_mapping(),
        "tool_paths": {**HAYABUSA_TOOL_PATHS, **EVTX_DUMP_TOOL_PATHS},
        "export_normalized_json": False,
    }

    # Built in this process, where the tool stand-ins apply. The dedicated child every
    # task gets (CA-003 F-0068) cannot see them, so this build keeps its workers in
    # process; the max_workers=2 run below must spawn for real.
    from atoami.core import scheduler  # noqa: PLC0415

    with monkeypatch.context() as in_process:
        in_process.setattr(scheduler, "_run_task_in_own_process", scheduler._run_runnable_task_worker)
        run_case_schedule(max_workers=1, **run_kwargs)
    assert _stored_sources(case_dir) == SHARED_CAPABILITY_SOURCES

    _drop_one_runners_rows(case_dir, EVTX_DUMP_RUNNER)

    # The task processes this path spawns do not inherit the stand-ins, so the run
    # itself cannot finish. The dispatcher's decisions are made before that.
    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(max_workers=2, **run_kwargs)

    messages = _rejected_reconcile_messages(case_dir)
    assert len(messages) == EXPECTED_MIXED_COMPLETED
    # Neither runner was skipped: the one that lost its rows is named by its own count.
    assert any(f"holds 0 rows for {EVTX_DUMP_RUNNER}" in message for message in messages)
    assert any(HAYABUSA_RUNNER in message or "but _meta.json records" in message for message in messages)


PREFETCH_RUNNER = "atoami.runners.prefetch.pecmd.PECmdRunner"
PREFETCH_CAPABILITY_DIR_PARTS = ("host-1", "pf-001", "prefetch_execution")


def _prefetch_store(case_dir: Path) -> Path:
    return case_dir.joinpath(*PREFETCH_CAPABILITY_DIR_PARTS) / "normalized.sqlite"


def _drop_the_parent_table(case_dir: Path) -> None:
    """The rows the records refer to. `records` keeps its shape and its row count."""
    with closing(sqlite3.connect(_prefetch_store(case_dir))) as conn:
        conn.execute("DROP TABLE pf_files")
        conn.commit()


def _drop_the_link_column(case_dir: Path) -> None:
    """`records` without the column that ties an event to its file."""
    with closing(sqlite3.connect(_prefetch_store(case_dir))) as conn:
        conn.execute("DROP TABLE records")
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, action TEXT, timestamp TEXT, timestamp_unix_ms INTEGER)")
        conn.commit()


def _drop_a_declared_parent_column(case_dir: Path) -> None:
    with closing(sqlite3.connect(_prefetch_store(case_dir))) as conn:
        conn.execute("ALTER TABLE pf_files DROP COLUMN run_count")
        conn.commit()


def _delete_the_parent_rows(case_dir: Path) -> None:
    """Referential loss: every event survives, pointing at a file row that is gone."""
    with closing(sqlite3.connect(_prefetch_store(case_dir))) as conn:
        conn.execute("DELETE FROM pf_files")
        conn.commit()


def _clear_the_runners_own_parent_count(case_dir: Path) -> None:
    """Pattern B: the event count says nothing about a parent row carrying no events."""
    meta_path = case_dir.joinpath(*PREFETCH_CAPABILITY_DIR_PARTS) / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    for entry in meta["runners"]:
        entry.pop("parent_record_count", None)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _point_the_parent_rows_at_another_artifact(case_dir: Path) -> None:
    """Provenance lives on the parent row, so this is where another artifact shows.

    `records` is untouched: the link column, the event columns and every count stay as
    they were, and only the file rows now name somewhere else.
    """
    with closing(sqlite3.connect(_prefetch_store(case_dir))) as conn:
        conn.execute("UPDATE pf_files SET _host_id = 'other-host', _artifact_id = 'other-pf'")
        conn.commit()


@pytest.mark.parametrize(
    ("damage", "expected_reason"),
    [
        (_drop_the_parent_table, "has no 'pf_files' table, which 'prefetch_execution' declares"),
        (_drop_the_link_column, "missing the columns 'prefetch_execution' declares on 'records': pf_file_id"),
        (_drop_a_declared_parent_column, "missing the columns 'prefetch_execution' declares on 'pf_files': run_count"),
        (_delete_the_parent_rows, f"holds 0 rows for {PREFETCH_RUNNER}"),
        (_point_the_parent_rows_at_another_artifact, f"rows for {PREFETCH_RUNNER} that do not name host 'host-1' artifact 'pf-001'"),
        (_clear_the_runners_own_parent_count, f"the completed entry for {PREFETCH_RUNNER} records no usable count of its own parent rows"),
    ],
    ids=[
        "parent-table-gone",
        "link-column-gone",
        "parent-column-gone",
        "parent-rows-gone",
        "another-artifacts-parent-rows",
        "uncountable-parent-rows",
    ],
)
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_pattern_b_store_missing_its_parent_table_is_analyzed_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    damage,
    expected_reason: str,
) -> None:
    """10章「パターンB」: 正規化レコードの実体は親テーブルにある。

    `records`はタイムスタンプイベントだけを持ち、レコードの内容そのものはRunner所有の
    親テーブルが保持する。`records`の形と件数だけを見る検証は、親テーブルを失ったストアを
    健全と判定する。残るのは参照先を持たないイベント行であり、正規化結果の読み出しは
    JOINで何も返さない。
    """
    case_id = "IR-SCH-PATTERN-B"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_prefetch_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}

    def _fake_pecmd_run(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
        _ = (pecmd_path, prefetch_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '[{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,'
            '"LastRun":"2026-04-15 01:29:30","Volume0Name":"\\\\\\\\Device\\\\\\\\HarddiskVolume3","Hash":"ABCD1234"}]',
            encoding="utf-8",
        )
        return clean_run()

    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", _fake_pecmd_run)

    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": PECMD_TOOL_PATHS,
        "export_normalized_json": False,
    }

    run_case_schedule(**run_kwargs)
    assert calls["count"] == 1

    damage(case_dir)

    run_case_schedule(**run_kwargs)

    assert calls["count"] == EXPECTED_FORCE_CALLS
    messages = _rejected_reconcile_messages(case_dir)
    assert len(messages) == 1
    assert expected_reason in messages[0]
    # The parent rows the records describe are back.
    with closing(sqlite3.connect(_prefetch_store(case_dir))) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM pf_files WHERE _source = ?", (PREFETCH_RUNNER,)).fetchone()[0]) > 0


#: Two Prefetch files, one of which PECmd reports without a single run timestamp.
#: The second record is a real one -- a Prefetch file whose run times could not be
#: read is still evidence that the executable has an entry -- and it becomes a parent
#: row with an empty event list.
PECMD_ONE_RECORD_WITHOUT_EVENTS = (
    '[{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,'
    '"LastRun":"2026-04-15 01:29:30","Volume0Name":"\\\\Device\\\\HarddiskVolume3","Hash":"ABCD1234"},'
    '{"ExecutableName":"idle.exe","SourceFilename":"IDLE.EXE-DEADBEEF.pf","RunCount":0,'
    '"Volume0Name":"\\\\Device\\\\HarddiskVolume3","Hash":"DEADBEEF"}]'
)


def _pf_counts(case_dir: Path) -> tuple[int, int]:
    """Return (parent rows, event rows) currently in the prefetch store."""
    with closing(sqlite3.connect(_prefetch_store(case_dir))) as conn:
        parents = int(conn.execute("SELECT COUNT(*) FROM pf_files").fetchone()[0])
        events = int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])
    return (parents, events)


def _delete_the_parent_row_that_has_no_events(case_dir: Path) -> None:
    """Lose one record without touching a single row of ``records``."""
    with closing(sqlite3.connect(_prefetch_store(case_dir))) as conn:
        conn.execute("DELETE FROM pf_files WHERE id NOT IN (SELECT pf_file_id FROM records)")
        conn.commit()


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_pattern_b_record_with_no_events_is_not_lost_behind_the_event_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """10章「パターンB」: 正規化レコードの実体は親テーブルにあり、イベントは0件でありうる。

    イベントを持たない親行は`records`に何も足さないため、その行だけが失われても
    Runner別のイベント件数もCapability総件数も動かない。件数を`records`からしか
    取らない検証は、この欠損を健全と判定してRunnerをスキップし、失われた証拠を
    再解析しないまま`completed`として`status.json`と操作ログを再構築する。
    """
    case_id = "IR-SCH-PATTERN-B-EVENTLESS"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_prefetch_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}

    def _fake_pecmd_run(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
        _ = (pecmd_path, prefetch_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(PECMD_ONE_RECORD_WITHOUT_EVENTS, encoding="utf-8")
        return clean_run()

    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", _fake_pecmd_run)

    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": PECMD_TOOL_PATHS,
        "export_normalized_json": False,
    }

    run_case_schedule(**run_kwargs)
    assert calls["count"] == 1
    # The fixture only means anything if one of the two records really has no events.
    assert _pf_counts(case_dir) == (2, 1)

    _delete_the_parent_row_that_has_no_events(case_dir)

    # Nothing that is counted through `records` moved, which is why this loss used to
    # pass the completion check: one record of evidence is gone, and every number the
    # marker was compared against still agrees.
    assert _pf_counts(case_dir) == (1, 1)

    run_case_schedule(**run_kwargs)

    assert calls["count"] == EXPECTED_FORCE_CALLS
    messages = _rejected_reconcile_messages(case_dir)
    assert len(messages) == 1
    assert f"holds 1 parent rows for {PREFETCH_RUNNER} but its completed entry records 2" in messages[0]
    # The record that was lost is back, and the re-run did not duplicate the other one.
    assert _pf_counts(case_dir) == (2, 1)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_an_intact_completed_meta_entry_is_still_skipped_without_a_reconcile_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """検証は差分実行そのものを止めない。健全な完了マーカーは従来どおりスキップする。"""
    case_id = "IR-SCH-META-INTACT"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(
        "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir",
        _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls),
    )

    for _ in range(2):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    assert calls["count"] == 1
    assert _rejected_reconcile_messages(case_dir) == []


def _hayabusa_meta_entry(case_dir: Path) -> dict[str, object]:
    meta = json.loads((_capability_dir(case_dir) / "_meta.json").read_text(encoding="utf-8"))
    return next(entry for entry in meta["runners"] if entry["runner"] == HAYABUSA_RUNNER)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_completed_entry_records_the_runner_version_and_is_skipped_while_it_matches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CST-011: 完了時に版を記録し、現在の版と一致する`completed`はスキップする。"""
    case_id = "IR-SCH-RULES-MATCH"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))

    for _ in range(2):
        run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)

    assert calls["count"] == 1
    assert _hayabusa_meta_entry(case_dir)["runner_version"] == HayabusaRunner.runner_version == 4
    assert _rejected_reconcile_messages(case_dir) == []


# 1 and 2 are what stores completed before the four-digit year change and before the event_timeline columns recorded: both are
# out of date and run again.
@pytest.mark.parametrize("recorded", [None, 0, 1, 2, 3, 5])
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_completed_entry_with_another_or_no_runner_version_runs_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recorded: int | None,
) -> None:
    """CST-012: 版が違う、または欠落した`completed`は再実行し、`scheduler_reconcile`を記録する。"""
    case_id = "IR-SCH-RULES-STALE"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)

    meta_path = _capability_dir(case_dir) / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    (entry,) = meta["runners"]
    if recorded is None:
        del entry["runner_version"]
    else:
        entry["runner_version"] = recorded
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    run_case_schedule(**run_kwargs)

    assert calls["count"] == EXPECTED_FORCE_CALLS
    (message,) = _rejected_reconcile_messages(case_dir)
    assert f"runner_version {recorded!r}" in message
    assert "current version is 4" in message
    assert _hayabusa_meta_entry(case_dir)["runner_version"] == 4
    assert not [warning for warning in load_case_status(case_dir, case_id).case_warnings if "runner_version" in warning]

    run_case_schedule(**run_kwargs)

    assert calls["count"] == EXPECTED_FORCE_CALLS


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_only_the_runner_whose_runner_version_changed_runs_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CST-013: 同じCapabilityの複数Runnerのうち、版が上がったRunnerだけを再実行する。"""
    case_id = "IR-SCH-RULES-ONE-OF-TWO"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / "evtx-two"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}]}],
        },
        creation_operation_id="op-create",
    )
    calls = {"hayabusa": 0, "evtx_dump": 0}

    def _fake_hayabusa(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["hayabusa"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    def _fake_evtx_dump(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        calls["evtx_dump"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:14:04.893666Z"}},"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"},"EventData":{"TargetUserName":"alice"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa)
    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump)
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "capability_mapping": _build_multi_evtx_runner_mapping(),
        "tool_paths": {**HAYABUSA_TOOL_PATHS, **EVTX_DUMP_TOOL_PATHS},
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)
    assert calls == {"hayabusa": 1, "evtx_dump": 1}

    monkeypatch.setattr(HayabusaRunner, "runner_version", 5)
    run_case_schedule(**run_kwargs)

    assert calls == {"hayabusa": 2, "evtx_dump": 1}
    (message,) = _rejected_reconcile_messages(case_dir)
    assert "runner_version 4" in message
    assert "current version is 5" in message
    assert _hayabusa_meta_entry(case_dir)["runner_version"] == 5


def _fixed_rules_digest(value: str | None) -> classmethod:
    """A ``current_rules_digest`` override that ignores its arguments and always returns ``value``."""

    def _digest(cls: type, *, tool_path: Path, runner_config: object) -> str | None:  # noqa: ARG001 -- stand-in matches the real signature
        return value

    return classmethod(_digest)


def _fixed_rules_digest_reading(state: dict[str, str]) -> classmethod:
    """A ``current_rules_digest`` override that reads ``state["value"]`` live, so a caller can mutate it between calls."""

    def _digest(cls: type, *, tool_path: Path, runner_config: object) -> str | None:  # noqa: ARG001 -- stand-in matches the real signature
        return state["value"]

    return classmethod(_digest)


def test_base_runner_declares_no_external_rules_by_default() -> None:
    """RDG-003: a runner that does not override ``current_rules_digest`` always reports ``None``."""
    assert BaseRunner.current_rules_digest(tool_path=Path("C:/Tools/does-not-exist.exe"), runner_config=None) is None


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_only_the_runner_whose_rules_digest_is_stale_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RDG-005: a Capability with two Runners warns on the one whose rules_digest is stale, not the other."""
    case_id = "IR-SCH-RULES-DIGEST-ONE-OF-TWO"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / "evtx-two"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}]}],
        },
        creation_operation_id="op-create",
    )

    def _fake_hayabusa(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    def _fake_evtx_dump(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:14:04.893666Z"}},"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"},"EventData":{"TargetUserName":"alice"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa)
    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump)
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("X"))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "capability_mapping": _build_multi_evtx_runner_mapping(),
        "tool_paths": {**HAYABUSA_TOOL_PATHS, **EVTX_DUMP_TOOL_PATHS},
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("Y"))
    run_case_schedule(**run_kwargs)

    hayabusa_target = ("host-1", "evtx-001", "event_timeline", HAYABUSA_RUNNER)
    evtx_dump_target = ("host-1", "evtx-001", "event_timeline", EVTX_DUMP_RUNNER)
    (warning,) = _warnings_of(case_dir, case_id, hayabusa_target)
    assert warning.startswith("W_RULES_DIGEST_STALE: ")
    assert _warnings_of(case_dir, case_id, evtx_dump_target) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_completed_run_records_the_observed_rules_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RDG-001/010: the recorded ``rules_digest`` is what ``current_rules_digest`` returned for this run."""
    case_id = "IR-SCH-RULES-DIGEST-RECORDED"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("a" * 40))

    run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)

    assert _hayabusa_meta_entry(case_dir)["rules_digest"] == "a" * 40


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_an_undeterminable_rules_digest_is_recorded_as_null(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RDG-001: ``current_rules_digest`` returning ``None`` (no ``.git``, etc.) is recorded as ``null``, not omitted."""
    case_id = "IR-SCH-RULES-DIGEST-NULL"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest(None))

    run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)

    assert _hayabusa_meta_entry(case_dir)["rules_digest"] is None


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_the_recorded_rules_digest_is_observed_before_the_runner_executes_not_after(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RDG-010: a rule change made by the external tool invocation itself is not what gets recorded.

    ``current_rules_digest`` is read once, immediately before ``HayabusaRunner`` is invoked; the fake
    Hayabusa stand-in mutates the value a later read would see, simulating an ``update-rules`` that lands
    while the tool is running. The recorded value must be the one observed before that mutation.
    """
    case_id = "IR-SCH-RULES-DIGEST-TIMING"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    digest_state = {"value": "before-the-run"}
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest_reading(digest_state))

    def _run_and_then_update_rules(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        digest_state["value"] = "after-the-run"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr(_HAYABUSA_FUNC, _run_and_then_update_rules)

    run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)

    assert digest_state["value"] == "after-the-run"  # the mutation did happen
    assert _hayabusa_meta_entry(case_dir)["rules_digest"] == "before-the-run"  # but it is not what was recorded


def _warnings_of(case_dir: Path, case_id: str, task_target: tuple[str, str, str, str]) -> list[str]:
    status = load_case_status(case_dir, case_id)
    host_id, artifact_id, capability, runner_name = task_target
    return status.results[host_id][artifact_id][capability][runner_name].warnings


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_stale_rules_digest_is_still_skipped_but_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RDG-004: a recorded/current mismatch does not rerun the Runner; it warns on the skip instead."""
    case_id = "IR-SCH-RULES-DIGEST-STALE"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("first-digest"))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)
    assert calls["count"] == 1

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("second-dgst"))
    run_case_schedule(**run_kwargs)

    assert calls["count"] == 1  # still skipped, not rerun
    assert _rejected_reconcile_messages(case_dir) == []  # not a rejection: nothing was rerun
    target = ("host-1", "evtx-001", "event_timeline", HAYABUSA_RUNNER)
    (warning,) = _warnings_of(case_dir, case_id, target)
    assert warning.startswith("W_RULES_DIGEST_STALE: ")
    assert "recorded=first-digest" in warning
    assert "current=second-dgst" in warning


@pytest.mark.parametrize("recorded_missing", [False, True])
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_matching_or_unrecorded_or_undeterminable_rules_digest_does_not_warn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recorded_missing: bool,
) -> None:
    """RDG-004: a matching digest, a missing record, or an undeterminable current value never warns."""
    case_id = f"IR-SCH-RULES-DIGEST-OK-{recorded_missing}"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest(None if recorded_missing else "same-digest"))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)

    if not recorded_missing:
        monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("same-digest"))
    else:
        # The current value is now undeterminable, exactly as it was recorded (both None).
        monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest(None))
    run_case_schedule(**run_kwargs)

    assert calls["count"] == 1
    target = ("host-1", "evtx-001", "event_timeline", HAYABUSA_RUNNER)
    assert _warnings_of(case_dir, case_id, target) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_case_status_carries_the_rules_digest_warning_until_the_runner_matches_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RDG-006: CaseStatus.warnings reflects the stale skip, then loses it once the Runner completes again under a matching digest."""
    case_id = "IR-SCH-RULES-DIGEST-CASESTATUS"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("v1"))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("v2"))
    run_case_schedule(**run_kwargs)

    status = load_case_status(case_dir, case_id)
    assert any(w.startswith("W_RULES_DIGEST_STALE: ") for w in status.warnings)
    assert status.status == "completed"

    monkeypatch.setattr(HayabusaRunner, "runner_version", 5)  # force the Runner to actually complete again
    run_case_schedule(**run_kwargs)

    status = load_case_status(case_dir, case_id)
    assert not [w for w in status.warnings if w.startswith("W_RULES_DIGEST_STALE")]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_repeated_skips_replace_the_rules_digest_warning_rather_than_accumulate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RDG-011: a current value that keeps changing while staying stale leaves exactly one warning, not one per value seen."""
    case_id = "IR-SCH-RULES-DIGEST-REPEATED"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("X"))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)
    target = ("host-1", "evtx-001", "event_timeline", HAYABUSA_RUNNER)

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("Y"))
    run_case_schedule(**run_kwargs)
    (warning,) = _warnings_of(case_dir, case_id, target)
    assert "current=Y" in warning

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("Z"))
    run_case_schedule(**run_kwargs)
    (warning,) = _warnings_of(case_dir, case_id, target)  # still exactly one, not two
    assert "current=Z" in warning
    assert "current=Y" not in warning


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_rollback_to_the_recorded_digest_clears_the_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RDG-012: the current value returning to match the recorded one removes the warning on the next skip."""
    case_id = "IR-SCH-RULES-DIGEST-ROLLBACK"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("X"))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)
    target = ("host-1", "evtx-001", "event_timeline", HAYABUSA_RUNNER)

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("Y"))
    run_case_schedule(**run_kwargs)
    assert _warnings_of(case_dir, case_id, target) != []

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("X"))  # rolled back to the recorded value
    run_case_schedule(**run_kwargs)

    assert _warnings_of(case_dir, case_id, target) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_warning_from_an_earlier_skip_clears_even_when_the_recorded_value_later_disappears(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RDG-012 (reviewer regression): dropping _meta.json's rules_digest while the current value is also undeterminable must still clear a prior warning.

    An early-return shortcut once skipped the whole comparison whenever both sides were ``None`` at the
    moment of the check, reasoning that neither side could ever have produced a warning -- which is true
    only as long as ``_meta.json``'s recorded value never changes between skips. Editing it directly (as
    this test does, standing in for an older ``_meta.json`` being restored) breaks that assumption: the
    shortcut left a stale ``W_RULES_DIGEST_STALE`` behind forever. The Runner itself never reruns in this
    test (``calls["count"]`` stays 1 throughout) -- only the warning must change.
    """
    case_id = "IR-SCH-RULES-DIGEST-RECORD-DISAPPEARS"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("X"))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)
    target = ("host-1", "evtx-001", "event_timeline", HAYABUSA_RUNNER)

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("Y"))
    run_case_schedule(**run_kwargs)
    assert _warnings_of(case_dir, case_id, target) != []  # the warning exists, same as RDG-004/011

    # _meta.json's own recorded value disappears (an older _meta.json restored, or a manual edit), and
    # the current value is also, independently, now undeterminable.
    meta_path = _capability_dir(case_dir) / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    (entry,) = meta["runners"]
    del entry["rules_digest"]
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest(None))

    run_case_schedule(**run_kwargs)

    assert calls["count"] == 1  # the Runner never reran
    assert _warnings_of(case_dir, case_id, target) == []
    assert not [w for w in load_case_status(case_dir, case_id).warnings if w.startswith("W_RULES_DIGEST_STALE")]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_the_rules_digest_warning_coexists_with_another_warning_on_the_same_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RDG-013: refreshing W_RULES_DIGEST_STALE leaves another warning code on the same TaskResult untouched."""
    case_id = "IR-SCH-RULES-DIGEST-SIBLING"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    monkeypatch.setattr(_HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))
    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("X"))
    run_kwargs: dict[str, object] = {
        "case_id": case_id,
        "case_dir": case_dir,
        "case_manifest": manifest,
        "tool_paths": HAYABUSA_TOOL_PATHS,
        "export_normalized_json": False,
    }
    run_case_schedule(**run_kwargs)
    target = ("host-1", "evtx-001", "event_timeline", HAYABUSA_RUNNER)

    # A warning that belongs to the completion itself, unrelated to rules_digest, planted directly
    # (the mechanism that writes it during a real run is out of scope here).
    other_warning = "W_HOST_VALUE_CONFLICT: capability=event_timeline source=HayabusaRunner group=example count=1 first=k"
    from atoami.core.store import append_runner_warnings

    append_runner_warnings(case_dir=case_dir, case_id=case_id, target=target, warnings=[other_warning])

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("Y"))
    run_case_schedule(**run_kwargs)
    assert sorted(_warnings_of(case_dir, case_id, target)) == sorted(
        [other_warning, "W_RULES_DIGEST_STALE: capability=event_timeline source=" + HAYABUSA_RUNNER + " recorded=X current=Y"],
    )

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", _fixed_rules_digest("X"))  # rolls back to match
    run_case_schedule(**run_kwargs)
    assert _warnings_of(case_dir, case_id, target) == [other_warning]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_runner_that_stored_no_rows_keeps_being_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """行の不在は欠損の証明にならない。0行で完了したRunnerを毎回再実行してはならない。"""
    case_id = "IR-SCH-META-EMPTY"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = {"count": 0}
    # A log holding nothing this capability models: a real completion with no rows.
    monkeypatch.setattr(
        "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir",
        _fake_hayabusa_writing("", calls),
    )

    for _ in range(2):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths=HAYABUSA_TOOL_PATHS,
            export_normalized_json=False,
        )

    with sqlite3.connect(_capability_dir(case_dir) / "normalized.sqlite") as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    assert calls["count"] == 1
    assert _rejected_reconcile_messages(case_dir) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_scheduler_hands_tools_dotnet_to_a_runner_whose_tool_is_a_dll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """08「外部ツールの起動」: the runtime reaches the launch through RunContext, with no runner code of its own."""
    case_id = "IR-SCH-DOTNET"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    seen: dict[str, object] = {}

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (evtx_dir, output_path)
        seen["tool"] = hayabusa_path
        seen["dotnet"] = tool_exec._DOTNET_HOST.get()
        msg = "E_TOOL_EXEC_FAILED: stop after observing the launch settings"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
    tool_paths = {"hayabusa": tmp_path / "hayabusa.dll", "dotnet": tmp_path / "dotnet" / "dotnet"}

    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=tool_paths, export_normalized_json=False)

    assert seen == {"tool": tmp_path / "hayabusa.dll", "dotnet": tmp_path / "dotnet" / "dotnet"}


def test_scheduler_refuses_a_dll_tool_without_tools_dotnet_before_running_anything(tmp_path: Path) -> None:
    """07 fail-fast on configuration: the backstop for a caller that builds tool_paths itself."""
    case_id = "IR-SCH-NO-DOTNET"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    with pytest.raises(ValueError, match=r"^E_CONFIG_TOOL_DOTNET_REQUIRED"):
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths={"hayabusa": tmp_path / "hayabusa.dll"},
            export_normalized_json=False,
        )


def test_scheduler_refuses_ez_tools_on_an_unsupported_windows_regional_format_before_running_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """07 fail-fast, 08「.NETツールのカルチャ」: a Japanese-era calendar would shift every EZ Tools year."""
    case_id = "IR-SCH-REGIONAL"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_prefetch_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    monkeypatch.setattr(regional_format, "_IS_WINDOWS", True)
    monkeypatch.setattr(regional_format, "read_user_locale", lambda: UserLocale(name="ja-JP", calendar_type=3))
    started: list[object] = []
    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", lambda **kwargs: started.append(kwargs))

    with pytest.raises(ValueError, match=r"^E_SYSTEM_REGIONAL_FORMAT_UNSUPPORTED: .*ja-JP.*Japanese era"):
        run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=PECMD_TOOL_PATHS, export_normalized_json=False)

    assert started == []


def test_scheduler_leaves_the_regional_format_alone_for_a_run_without_ez_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-REGIONAL-NONE"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    monkeypatch.setattr(regional_format, "_IS_WINDOWS", True)
    reads: list[object] = []
    monkeypatch.setattr(regional_format, "read_user_locale", lambda: reads.append("read"))

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        msg = "E_TOOL_EXEC_FAILED: stop once the task has started"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)

    assert reads == []


# ---------------------------------------------------------------------------
# Cancellation leaves no stale completion marker and keeps its own verdict
# ---------------------------------------------------------------------------

CANCEL_OP = "op-cancel"
_HAYABUSA_FUNC = "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir"


def _hayabusa_runner_meta(case_dir: Path) -> dict[str, object]:
    meta = json.loads((case_dir / "host-1" / "evtx-001" / "event_timeline" / "_meta.json").read_text(encoding="utf-8"))
    (entry,) = meta["runners"]
    return entry


def _complete_once(*, case_id: str, case_dir: Path, manifest: CaseManifest, monkeypatch: pytest.MonkeyPatch) -> None:
    def _complete(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr(_HAYABUSA_FUNC, _complete)
    run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)
    assert _hayabusa_runner_meta(case_dir)["status"] == "completed"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_task_canceled_mid_run_is_run_again_by_the_next_differential_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-CANCEL-1"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _complete_once(case_id=case_id, case_dir=case_dir, manifest=manifest, monkeypatch=monkeypatch)

    def _canceled(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        # The runner has begun: the partial raw output replaces the earlier one.
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, "", encoding="utf-8")
        msg = "E_CANCELED_DURING_TOOL_RUN: cancellation requested while hayabusa was running"
        raise RuntimeError(msg)

    monkeypatch.setattr(_HAYABUSA_FUNC, _canceled)
    run_case_schedule(
        case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, force=True
    )

    # docs/design/07 "部分出力の扱い": the canceled runner is not a completed one.
    assert _hayabusa_runner_meta(case_dir)["status"] == "canceled"
    calls: list[int] = []

    def _complete_again(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls.append(1)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr(_HAYABUSA_FUNC, _complete_again)
    run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)

    assert calls == [1]
    assert _hayabusa_runner_meta(case_dir)["status"] == "completed"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_task_that_failed_after_starting_is_run_again_by_the_next_differential_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-CANCEL-2"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _complete_once(case_id=case_id, case_dir=case_dir, manifest=manifest, monkeypatch=monkeypatch)

    def _failed(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        msg = "simulated tool failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(_HAYABUSA_FUNC, _failed)
    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(
            case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, force=True
        )

    assert _hayabusa_runner_meta(case_dir)["status"] == "failed"


def _fail_meta_writes(monkeypatch: pytest.MonkeyPatch, *, after: int) -> None:
    """Make every ``_meta.json`` write fail once ``after`` of them have gone through."""
    from atoami.core import scheduler  # noqa: PLC0415

    real = scheduler.atomic_write_json  # noqa: SLF001
    writes: list[int] = []

    def _write(path: Path, payload: object) -> None:
        if path.name == "_meta.json":
            writes.append(1)
            if len(writes) > after:
                msg = "simulated disk error"
                raise OSError(msg)
        real(path, payload)

    monkeypatch.setattr(scheduler, "atomic_write_json", _write)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_task_whose_marker_cannot_be_retired_is_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-CANCEL-5"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _complete_once(case_id=case_id, case_dir=case_dir, manifest=manifest, monkeypatch=monkeypatch)
    calls: list[int] = []

    def _tool(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        calls.append(1)

    monkeypatch.setattr(_HAYABUSA_FUNC, _tool)
    _fail_meta_writes(monkeypatch, after=0)
    with pytest.raises(RuntimeError, match="E_META_SYNC_FAILED"):
        run_case_schedule(
            case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, force=True
        )

    # Nothing ran, so the earlier result and its raw output are untouched and the marker still describes them.
    assert calls == []
    assert _hayabusa_runner_meta(case_dir)["status"] == "completed"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_canceled_task_is_run_again_even_when_its_final_marker_write_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-CANCEL-6"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _complete_once(case_id=case_id, case_dir=case_dir, manifest=manifest, monkeypatch=monkeypatch)

    def _canceled(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = hayabusa_path, evtx_dir
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, "", encoding="utf-8")
        msg = "E_CANCELED_DURING_TOOL_RUN: cancellation requested while hayabusa was running"
        raise RuntimeError(msg)

    monkeypatch.setattr(_HAYABUSA_FUNC, _canceled)
    # The write that retires the marker before the run goes through; the one that records the verdict fails.
    _fail_meta_writes(monkeypatch, after=1)
    run_case_schedule(
        case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, force=True
    )
    monkeypatch.undo()
    calls: list[int] = []

    def _complete_again(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls.append(1)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr(_HAYABUSA_FUNC, _complete_again)
    run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)

    assert calls == [1]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_first_run_that_is_canceled_leaves_a_marker_the_next_run_does_not_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-CANCEL-7"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _canceled(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        msg = "E_CANCELED_DURING_TOOL_RUN: cancellation requested while hayabusa was running"
        raise RuntimeError(msg)

    monkeypatch.setattr(_HAYABUSA_FUNC, _canceled)
    run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)

    capability_dir = case_dir / "host-1" / "evtx-001" / "event_timeline"
    meta = json.loads((capability_dir / "_meta.json").read_text(encoding="utf-8"))
    # The skeleton says the runner ran and did not complete; there is no store to point at.
    assert (meta["host_id"], meta["artifact_id"], meta["capability"], meta["normalized_output_path"], meta["record_count"]) == (
        "host-1",
        "evtx-001",
        "event_timeline",
        None,
        None,
    )
    assert _hayabusa_runner_meta(case_dir)["status"] == "canceled"
    assert not (capability_dir / "normalized.sqlite").exists()

    _complete_once(case_id=case_id, case_dir=case_dir, manifest=manifest, monkeypatch=monkeypatch)
    completed = json.loads((capability_dir / "_meta.json").read_text(encoding="utf-8"))
    assert completed["normalized_output_path"] == "normalized.sqlite"
    assert completed["record_count"] == 1


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_an_unfinished_runner_entry_is_added_beside_a_completed_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-CANCEL-8"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _complete_once(case_id=case_id, case_dir=case_dir, manifest=manifest, monkeypatch=monkeypatch)
    meta_path = case_dir / "host-1" / "evtx-001" / "event_timeline" / "_meta.json"
    before = json.loads(meta_path.read_text(encoding="utf-8"))

    # A second runner of the capability starts and never finishes (a crash leaves its `running` entry).
    from atoami.core import scheduler  # noqa: PLC0415

    other = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
    task = ResolvedRunTask(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        artifact_path=tmp_path,
        capability="event_timeline",
        runner_name=other,
    )
    scheduler._mark_runner_unfinished_in_meta(  # noqa: SLF001
        case_id=case_id, task=task, context=_build_context(case_dir=case_dir, task=task, export_normalized_json=False), status="running"
    )

    after = json.loads(meta_path.read_text(encoding="utf-8"))
    by_runner = {entry["runner"]: entry for entry in after["runners"]}
    assert by_runner[other]["status"] == "running"
    assert by_runner[HAYABUSA_RUNNER] == before["runners"][0]
    assert (after["normalized_output_path"], after["record_count"]) == (before["normalized_output_path"], before["record_count"])


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_run_that_fails_after_its_rows_committed_leaves_them_under_an_unfinished_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-CANCEL-9"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _complete(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    def _export_fails(*args: object, **kwargs: object) -> None:
        _ = (args, kwargs)
        msg = "simulated export failure"
        raise OSError(msg)

    monkeypatch.setattr(_HAYABUSA_FUNC, _complete)
    monkeypatch.setattr("atoami.runners.base.BaseRunner.export_db_to_json", _export_fails)
    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=True)

    # The merge transaction committed before the export failed, so the store holds the run's own row, and the
    # marker says the run did not complete: what a query reads is the last committed rows, not a completed result.
    assert _hayabusa_runner_meta(case_dir)["status"] == "failed"
    store = case_dir / "host-1" / "evtx-001" / "event_timeline" / "normalized.sqlite"
    with closing(sqlite3.connect(store)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    runner = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert runner.status == "failed"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_cancellation_does_not_overwrite_the_outcome_the_operation_already_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-CANCEL-4"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def _canceled_during_the_tool(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir, output_path)
        request_cancel(case_dir=case_dir, operation_id=CANCEL_OP, actor_username="tester")
        msg = "E_CANCELED_DURING_TOOL_RUN: cancellation requested while hayabusa was running"
        raise RuntimeError(msg)

    monkeypatch.setattr(_HAYABUSA_FUNC, _canceled_during_the_tool)
    canceled = _run_case_schedule_impl(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        capability_mapping=_default_scheduler_mapping(),
        export_normalized_json=False,
        operation_id=CANCEL_OP,
    )

    assert canceled is True
    runner = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert runner.status == "canceled"
    assert runner.error_code == "E_CANCELED_DURING_TOOL_RUN"
    with closing(sqlite3.connect(case_dir / "operations_log.sqlite")) as conn:
        (logged,) = conn.execute("SELECT error_code FROM operation_entries WHERE event_type = 'task_run_finish'").fetchone()
    assert logged == runner.error_code


# ---------------------------------------------------------------------------
# Reconciliation inside the skip decision (docs/design/07 「障害時の扱い」「整合」, ADR-0051)
# ---------------------------------------------------------------------------


def _reconcile_entries(case_dir: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(case_dir / "operations_log.sqlite")) as conn:
        # The cleanup of a rerun's raw outputs is also a `scheduler_reconcile`; only the skip decision's records are meant here.
        return conn.execute(
            "SELECT result_status, message FROM operation_entries WHERE event_type = 'scheduler_reconcile' AND message LIKE '_meta.json%' ORDER BY id"
        ).fetchall()


def _calls_and_runner(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def _complete(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls.append(1)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr(_HAYABUSA_FUNC, _complete)
    return calls


def _run(case_id: str, case_dir: Path, manifest: CaseManifest, **kwargs: object) -> None:
    run_case_schedule(
        case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, **kwargs
    )


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_lost_meta_json_next_to_the_rows_runs_the_runner_again_and_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-RECON-1"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = _calls_and_runner(monkeypatch)
    _run(case_id, case_dir, manifest)
    (case_dir / "host-1" / "evtx-001" / "event_timeline" / "_meta.json").unlink()

    _run(case_id, case_dir, manifest)

    assert calls == [1, 1]
    (entry,) = _reconcile_entries(case_dir)
    assert entry[0] == "rejected"
    assert "no completion marker" in entry[1]
    assert "holds 1 rows" in entry[1]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_first_run_records_no_reconciliation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-RECON-2"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _calls_and_runner(monkeypatch)

    _run(case_id, case_dir, manifest)

    assert _reconcile_entries(case_dir) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_forced_run_records_no_reconciliation_for_a_lost_meta_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SCH-RECON-3"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _calls_and_runner(monkeypatch)
    _run(case_id, case_dir, manifest)
    (case_dir / "host-1" / "evtx-001" / "event_timeline" / "_meta.json").unlink()

    _run(case_id, case_dir, manifest, force=True)

    assert _reconcile_entries(case_dir) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_runner_joining_a_store_another_runner_wrote_is_no_disagreement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The store holds EvtxDump's rows and `_meta.json` records them; Hayabusa has none yet and needs no entry."""
    case_id = "IR-SCH-RECON-4"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _calls_and_runner(monkeypatch)
    from tests.mcp_harness import write_store  # noqa: PLC0415

    other = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
    row = {
        "channel": "Security",
        "event_id": 1,
        "record_id": 1,
        "rule_title": "r",
        "computer": "h",
        "timestamp": "2026-01-01T00:00:00.000000Z",
        "timestamp_unix_ms": 1,
    }
    write_store(case_dir, "host-1", "evtx-001", "event_timeline", [row], source=other)

    _run(case_id, case_dir, manifest)

    assert _reconcile_entries(case_dir) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_status_json_that_is_gone_is_rebuilt_from_meta_json_by_the_skip_decision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CST-009: `_meta.json` was written, `status.json` is not there; the next run restores the status without re-running."""
    case_id = "IR-SCH-RECON-5"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    calls = _calls_and_runner(monkeypatch)
    _run(case_id, case_dir, manifest)
    (case_dir / "status.json").unlink()

    _run(case_id, case_dir, manifest)

    assert calls == [1]
    status = load_case_status(case_dir, case_id)
    runner = status.results["host-1"]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert runner.status == "completed"
    assert status.status == "completed"
    assert status.status_counts["completed"] == 1


@pytest.mark.parametrize("lose", ["marker", "raw_output"])
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_failed_reconcile_append_survives_the_start_of_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lose: str) -> None:
    """The task starting clears its own warnings, so the one for the lost record is kept with the case."""
    case_id = f"IR-SCH-RECON-6-{lose}"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    _calls_and_runner(monkeypatch)
    _run(case_id, case_dir, manifest)
    capability_dir = case_dir / "host-1" / "evtx-001" / "event_timeline"
    if lose == "marker":
        (capability_dir / "_meta.json").unlink()
    else:
        (capability_dir / "raw" / "hayabusa" / "hayabusa_timeline.jsonl").unlink()

    from atoami.core import scheduler  # noqa: PLC0415

    real = scheduler.append_operation_entry

    def _fail_for_reconcile(**kwargs: object) -> str | None:
        if kwargs.get("event_type") == "scheduler_reconcile" and str(kwargs.get("message", "")).startswith("_meta.json"):
            return "W_OPERATION_LOG_WRITE_FAILED: simulated"
        return real(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(scheduler, "append_operation_entry", _fail_for_reconcile)
    _run(case_id, case_dir, manifest)

    assert "W_OPERATION_LOG_WRITE_FAILED: simulated" in load_case_status(case_dir, case_id).case_warnings
