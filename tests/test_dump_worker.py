# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The worker of a dump job and the promotion of its output: MDP-004..011 and MDP-016 (docs/design/14-quality-and-ops.md 14.26).

The Volatility under test is an executable Python stub that writes the files a plan names into the ``-o`` directory it is
given, as the real dump plugins do; what the worker and the promotion do with them is real.
"""

from __future__ import annotations

import errno
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import dump_promotion
from atoami.core.adhoc_jobs import accept_lock, create_job, job_dir, job_lock_path, read_job
from atoami.core.case import _sha256_for_directory, commit_case_manifest, load_case_manifest
from atoami.core.integrity import integrity_table_path, load_integrity_table
from atoami.core.operation_control import request_cancel
from atoami.core.operation_log import append_operation_accepted, operation_log_path
from atoami.core.run_lock import case_run_lock
from atoami.runners import file_lock
from atoami.runners.memory import adhoc_worker
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, AdhocJobResult
from atoami.runners.memory.dump_job import _first_lines_not_naming, _PluginLog, output_size
from tests.mcp_harness import make_context, operation_status, write_case
from tests.test_adhoc_worker import (
    ACTOR,
    ARTIFACT_ID,
    CASE_ID,
    HOST_ID,
    _alive,
    _entries,
    _evidence,
    _gone,
    _pagefile_row,
    _pids,
    _run,
    _tools,
    _write_table,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

PLUGIN = "windows.dumpfiles.DumpFiles"
ARGS: dict[str, Any] = {"pid": 4}
MAX_BYTES = 10_000

#: The columns of ``windows.dumpfiles.DumpFiles``; ``Result`` is the column that names the file a row dumped.
DUMPFILES_HEADER = {
    "columns": [
        {"name": "Cache", "type": "builtins.str"},
        {"name": "FileObject", "type": "volatility3.framework.renderers.format_hints.Hex"},
        {"name": "FileName", "type": "builtins.str"},
        {"name": "Result", "type": "builtins.str"},
    ]
}

#: The stub: parses ``-o`` from its argv, writes what the plan says there, prints the header and rows, and ends as planned.
_FAKE_DUMP_VOL = """
import json, os, re, sys, time

plan = json.loads(open(os.environ["FAKE_VOL_PLAN"], encoding="utf-8").read())
argv = sys.argv[1:]
if "-h" in argv:
    print("Volatility 3 Framework 2.9.9")
    raise SystemExit(0)
if "vad_absent.VadAbsent" in argv:
    # The second run of a vadinfo job (ADR-0217): writes the sidecar the plan describes, or fails the way the plan says.
    if plan.get("absent_argvfile"):
        with open(plan["absent_argvfile"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\\n")
    mode = plan.get("absent_mode", "ok")
    if mode == "exit1":
        sys.stderr.write("the helper failed\\n")
        raise SystemExit(1)
    if mode == "hang":
        time.sleep(60)
    sidecar = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--coverage-file="))
    if mode == "missing":
        raise SystemExit(0)
    if mode == "bad_json":
        open(sidecar, "w", encoding="utf-8").write("{")
        raise SystemExit(0)
    entries = plan.get("absent_entries")
    if entries is None:
        entries = []
        for name, size in plan.get("files", {}).items():
            match = re.match(r"pid\\.\\d+\\.vad\\.0x([0-9a-f]+)-0x([0-9a-f]+)\\.dmp$", name)
            start, end = int(match.group(1), 16), int(match.group(2), 16)
            entries.append({"file": name, "start": start, "end": end, "pages": -(-size // 4096), "absent_pages": 0, "ranges": [], "ranges_omitted": 0})
    with open(sidecar, "w", encoding="utf-8") as handle:
        json.dump({"files": entries}, handle)
    raise SystemExit(0)
with open(plan["pidfile"], "w", encoding="utf-8") as handle:
    handle.write(str(os.getpid()))
if plan.get("argvfile"):
    with open(plan["argvfile"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps(argv) + "\\n")
out = argv[argv.index("-o") + 1]
# A region larger than --maxsize (when it is not 0) is not written, the way vadinfo skips it and prints an error row.
maxsize = next((int(arg.split("=", 1)[1]) for arg in argv if arg.startswith("--maxsize=")), 1 << 30)
if plan.get("region_size") and 0 < maxsize < plan["region_size"]:
    plan["files"] = {}
    plan["rows"] = [[*row[:-1], "Error outputting file"] for row in plan["rows"]]
print(json.dumps(plan["header"]))
for row in plan.get("rows", []):
    print(json.dumps({"depth": 1, "values": row}))
sys.stdout.flush()
for name, size in plan.get("files", {}).items():
    with open(os.path.join(out, name), "wb") as handle:
        handle.write(plan.get("fill", "x").encode() * size)
if plan.get("close_stdout"):
    sys.stdout.flush()
    os.close(1)
for text in plan.get("stderr_lines", []):
    sys.stderr.write(text + "\\n")
    sys.stderr.flush()
if plan.get("subdir"):
    os.mkdir(os.path.join(out, plan["subdir"]))
if plan.get("link"):
    os.symlink(plan["link"], os.path.join(out, "link.bin"))
if plan.get("grow"):
    # Keeps writing until the worker stops it, the way a plugin walking a huge address space does.
    deadline = time.monotonic() + 60
    with open(os.path.join(out, "grow.bin"), "ab") as handle:
        while time.monotonic() < deadline:
            handle.write(b"y" * 1000)
            handle.flush()
            time.sleep(0.01)
if plan.get("hang"):
    time.sleep(plan["hang"])
"""


def _naming_rows(plan: dict[str, Any]) -> list[list[Any]]:
    """The rows a dumpfiles run prints: one per file the plan says is named (every file it writes unless it lists them)."""
    named = plan.get("named", list(plan.get("files", {})))
    return [["DataSectionObject", index + 1, name, name] for index, name in enumerate(named)]


def _fake_dump_vol(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any]) -> Path:
    script = tmp_path / "fake-dump-vol.py"
    script.write_text(f"#!{sys.executable}\n{_FAKE_DUMP_VOL}", encoding="utf-8")
    plan_path = tmp_path / "dump-plan.json"
    full = {"header": DUMPFILES_HEADER, "rows": _naming_rows(plan), "pidfile": str(tmp_path / "pid"), **plan}
    plan_path.write_text(json.dumps(full), encoding="utf-8")
    monkeypatch.setenv("FAKE_VOL_PLAN", str(plan_path))
    if os.name == "nt":
        launcher = tmp_path / "fake-dump-vol.bat"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "%~dpn0.py" %*\r\n', encoding="utf-8")
        return launcher
    script.chmod(0o755)
    return script


def _case(tmp_path: Path, extra_hosts: bool = False) -> tuple[Path, Path]:
    root = _evidence(tmp_path)
    artifact = {
        "artifact_id": ARTIFACT_ID,
        "type": "memory_dir",
        "path": str(root),
        "sha256": _sha256_for_directory(root),
        "registered_at": "2026-01-01T00:00:00Z",
    }
    hosts = [{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact]}]
    if extra_hosts:
        hosts.append({"host_id": "host-2", "hostname": None, "os": "windows", "artifacts": []})
    case_dir = write_case(tmp_path, CASE_ID, hosts=hosts)
    _write_table(case_dir, [_pagefile_row()])
    return case_dir, root


def _accept(
    case_dir: Path,
    operation_id: str,
    *,
    max_bytes: int = MAX_BYTES,
    tool: str = PLUGIN,
    args: dict[str, Any] | None = None,
    basis: list[dict[str, Any]] | None = None,
) -> None:
    with accept_lock(case_dir):
        create_job(
            case_dir,
            operation_id=operation_id,
            host_id=HOST_ID,
            artifact_id=ARTIFACT_ID,
            operation="adhoc_derivation",
            tool=tool,
            args=ARGS if args is None else args,
            basis=basis,
            max_bytes=max_bytes,
            now=datetime.now(UTC),
        )


def _manifest(case_dir: Path):  # noqa: ANN202
    return load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)


def _dumps(case_dir: Path) -> list[str]:
    return [artifact.artifact_id for artifact in _manifest(case_dir).hosts[0].artifacts if artifact.type.value == "derived_files"]


def _dumped(case_dir: Path) -> Path:
    return case_dir / HOST_ID / "dumped" / ARTIFACT_ID


def _finish(case_dir: Path, operation_id: str) -> tuple[str, str | None, dict[str, Any]]:
    event, status, code, details = next(entry for entry in _entries(case_dir, operation_id) if entry[0] == "adhoc_derivation_finish")
    return status, code, details or {}


def _complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], *, operation_id: str = "op-1", max_bytes: int = MAX_BYTES
) -> tuple[Path, Any]:
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, plan)
    _accept(case_dir, operation_id, max_bytes=max_bytes)
    return case_dir, _run(case_dir, operation_id, tmp_path, vol)


def test_a_dump_of_three_files_is_promoted_into_one_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-004: the definition, the entity, the manifest, the hash, the integrity table, the job record."""
    plan = {"files": {"a.bin": 10, "b.bin": 20, "c.bin": 30}}
    case_dir, result = _complete(tmp_path, monkeypatch, plan)

    assert result.end is AdhocJobEnd.COMPLETED
    assert _dumps(case_dir) == ["derived_files-001"]
    entry = next(artifact for artifact in _manifest(case_dir).hosts[0].artifacts if artifact.artifact_id == "derived_files-001")
    assert entry.metadata["path_base"] == "case_root"
    assert entry.metadata["derived_from"] == {"artifact_id": ARTIFACT_ID, "operation_id": "op-1", "tool": PLUGIN, "args": ARGS}
    entity = _dumped(case_dir) / "derived_files-001"
    assert sorted(path.name for path in entity.iterdir()) == ["a.bin", "b.bin", "c.bin"]
    assert entry.sha256 == _sha256_for_directory(entity)
    assert entry.path == Path(HOST_ID) / "dumped" / ARTIFACT_ID / "derived_files-001"
    table = load_integrity_table(case_dir, HOST_ID, "derived_files-001")
    assert table is not None
    assert table.artifact_sha256 == entry.sha256
    assert sorted(table.files) == ["a.bin", "b.bin", "c.bin"]
    assert not (job_dir(case_dir, "op-1") / "files").exists()

    manifest = json.loads((_dumped(case_dir) / "derived_files-001.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "1.0"
    assert "artifact_id" not in manifest
    assert (manifest["operation_id"], manifest["source_artifact_id"], manifest["tool"], manifest["args"]) == ("op-1", ARTIFACT_ID, PLUGIN, ARGS)
    assert [column["name"] for column in manifest["columns"]] == ["cache", "file_object", "file_name", "result"]
    assert len(manifest["rows"]) == 3
    assert [row["result"] for row in manifest["rows"]] == ["a.bin", "b.bin", "c.bin"]
    assert not (job_dir(case_dir, "op-1") / "dump_manifest.json").exists()

    job = read_job(case_dir, "op-1")
    assert job["artifact_id"] == ARTIFACT_ID
    assert (job["dump_artifact_id"], job["file_count"], job["total_bytes"]) == ("derived_files-001", 3, 60)
    assert job["max_bytes"] == MAX_BYTES


def test_the_records_of_a_dump_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-016 (worker side): start and finish, with the artifact, the size and how it was numbered."""
    case_dir, _ = _complete(tmp_path, monkeypatch, {"files": {"a.bin": 5}})

    events = _entries(case_dir, "op-1")
    assert [event for event, *_ in events] == ["adhoc_derivation_start", "adhoc_derivation_finish"]
    status, code, details = _finish(case_dir, "op-1")
    assert (status, code) == ("success", None)
    assert details["tool"] == PLUGIN
    assert (details["dump_artifact_id"], details["file_count"], details["total_bytes"]) == ("derived_files-001", 1, 5)
    assert details["artifact_id_assignment"] == {"candidate": "derived_files-001", "collision_count": 0, "assigned": "derived_files-001"}
    assert details["tool_version"] == "Volatility 3 Framework 2.9.9"
    assert "result_count" not in details


def test_a_dump_that_writes_no_file_completes_and_registers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005."""
    case_dir, _ = _case(tmp_path)
    before = (case_dir / "case.yaml").read_bytes()
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {}})
    _accept(case_dir, "op-1")

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    assert (case_dir / "case.yaml").read_bytes() == before
    status, _, details = _finish(case_dir, "op-1")
    assert status == "success"
    assert details["dump_artifact_id"] is None
    assert details["file_count"] == 0
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert not (_dumped(case_dir)).exists()


def test_a_dump_over_max_bytes_while_running_stops_the_tool_and_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-006: the size is watched while Volatility runs; the tool is stopped, the output deleted, nothing registered."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"grow": True})
    _accept(case_dir, "op-1", max_bytes=20_000)
    started = time.monotonic()

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert time.monotonic() - started < 30
    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert _gone(tmp_path / "pid")
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert _dumps(case_dir) == []
    status, code, details = _finish(case_dir, "op-1")
    assert (status, code) == ("failed", "E_ADHOC_DUMP_TOO_LARGE")
    assert details["max_bytes"] == 20_000
    assert details["written_bytes"] > 20_000


def test_a_dump_that_passes_the_cap_between_two_looks_is_caught_after_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-006: written and gone before any one-second look, exit 0 -- still refused."""
    case_dir, result = _complete(tmp_path, monkeypatch, {"files": {"a.bin": 6_000, "b.bin": 6_000}})

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert _dumps(case_dir) == []
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert _finish(case_dir, "op-1")[2]["written_bytes"] == 12_000


def test_a_dump_of_exactly_max_bytes_is_registered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, result = _complete(tmp_path, monkeypatch, {"files": {"a.bin": 4_000, "b.bin": 6_000}})

    assert result.end is AdhocJobEnd.COMPLETED
    assert _dumps(case_dir) == ["derived_files-001"]


@pytest.mark.parametrize("shape", ["subdir", "link"])
def test_an_output_that_is_not_plain_files_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str) -> None:
    """MDP-007."""
    if shape == "link":
        (tmp_path / "probe").symlink_to(tmp_path)  # the stand-in makes its link in a process of its own
    plan: dict[str, Any] = {"files": {"a.bin": 5}, "subdir": "nested"} if shape == "subdir" else {"files": {"a.bin": 5}, "link": str(tmp_path)}
    case_dir, result = _complete(tmp_path, monkeypatch, plan)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_OUTPUT_INVALID")
    assert _dumps(case_dir) == []
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert not _dumped(case_dir).exists()


def test_promotion_does_not_wait_for_run_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-008: a job that completes while a run holds ``run.lock`` registers at once, and a later writer keeps the entry."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")

    with case_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="op-run", actor_username=ACTOR, write_hosts=None):
        result = _run(case_dir, "op-1", tmp_path, vol)
        assert result.end is AdhocJobEnd.COMPLETED
        assert _dumps(case_dir) == ["derived_files-001"]
        # What the run's own end does to case.yaml (an extract's commit) must not drop it.
        commit_case_manifest(case_dir / "case.yaml", lambda _fresh: None, base_dir=case_dir.parent)

    assert _dumps(case_dir) == ["derived_files-001"]


def test_a_request_to_stop_before_promotion_cancels_and_a_later_one_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-009."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")
    request_cancel(case_dir=case_dir, operation_id="op-1", actor_username=ACTOR)

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_CANCELED_BY_USER")
    assert _dumps(case_dir) == []
    assert not (job_dir(case_dir, "op-1") / "files").exists()

    # A request that arrives as the promotion starts is ignored: the job completes with its definition and its files.
    _accept(case_dir, "op-2")
    real_promote = adhoc_worker.promote_dump

    def promote_after_a_request(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        request_cancel(case_dir=case_dir, operation_id="op-2", actor_username=ACTOR)
        return real_promote(*args, **kwargs)

    monkeypatch.setattr(adhoc_worker, "promote_dump", promote_after_a_request)
    again = _run(case_dir, "op-2", tmp_path, vol)

    assert again.end is AdhocJobEnd.COMPLETED
    assert _dumps(case_dir) == ["derived_files-001"]


def test_a_promotion_that_fails_undoes_its_moves_and_the_id_is_used_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-010: the failure after the files moved leaves no definition, no files under the id, no table."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")

    def fail_to_save(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EIO, "injected write failure")

    real_save = dump_promotion.save_case_manifest
    monkeypatch.setattr(dump_promotion, "save_case_manifest", fail_to_save)
    failed = _run(case_dir, "op-1", tmp_path, vol)
    monkeypatch.setattr(dump_promotion, "save_case_manifest", real_save)

    assert failed.end is AdhocJobEnd.FAILED
    assert _dumps(case_dir) == []
    assert not (_dumped(case_dir) / "derived_files-001").exists()
    assert not integrity_table_path(case_dir, HOST_ID, "derived_files-001").exists()
    assert not (job_dir(case_dir, "op-1") / "files").exists()

    _accept(case_dir, "op-2")
    assert _run(case_dir, "op-2", tmp_path, vol).end is AdhocJobEnd.COMPLETED
    assert _dumps(case_dir) == ["derived_files-001"]
    assert _leftover_names(case_dir) == []


def _leftover_names(case_dir: Path) -> list[str]:
    """Anything under ``dumped/<memory_dir>/`` that is not a registered dump or its manifest."""
    registered = set(_dumps(case_dir))
    base = _dumped(case_dir)
    if not base.exists():
        return []
    return sorted(child.name for child in base.iterdir() if child.name.removesuffix(".json") not in registered)


def _crash_leftover(case_dir: Path, artifact_id: str) -> None:
    """What a promotion that died after moving its files left: an entity and a manifest no definition names, and a table."""
    base = _dumped(case_dir)
    (base / artifact_id).mkdir(parents=True)
    (base / artifact_id / "stale.bin").write_bytes(b"stale")
    (base / f"{artifact_id}.json").write_text("{}", encoding="utf-8")
    table = integrity_table_path(case_dir, HOST_ID, artifact_id)
    table.parent.mkdir(parents=True, exist_ok=True)
    table.write_text("{}", encoding="utf-8")


def test_the_next_promotion_clears_what_a_crashed_one_left_and_reuses_its_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-010: the leftover goes into ``.orphan-`` inside the lock and is deleted outside it; the id is free again."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _crash_leftover(case_dir, "derived_files-001")
    _accept(case_dir, "op-1")

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    assert _dumps(case_dir) == ["derived_files-001"]
    assert (_dumped(case_dir) / "derived_files-001" / "a.bin").is_file()
    assert not (_dumped(case_dir) / "derived_files-001" / "stale.bin").exists()
    assert _leftover_names(case_dir) == []


def test_an_orphan_area_is_taken_over_only_when_its_job_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-010: ``.orphan-X`` whose job lock is free is cleared; one whose job still holds its lock is left to that job."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    base = _dumped(case_dir)
    for name in ("op-dead", "op-live"):
        (base / f".orphan-{name}").mkdir(parents=True)
        (base / f".orphan-{name}" / "junk.bin").write_bytes(b"junk")
    job_dir(case_dir, "op-live").mkdir(parents=True)
    _accept(case_dir, "op-1")

    with file_lock.exclusive(job_lock_path(case_dir, "op-live")):
        result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    assert (base / ".orphan-op-live" / "junk.bin").is_file()
    assert not (base / ".orphan-op-dead").exists()
    assert not (base / ".orphan-op-1").exists()
    assert _dumps(case_dir) == ["derived_files-001"]


def test_an_orphan_area_is_not_a_dump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-010: ``.orphan-`` never takes part in numbering, however many there are."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    (_dumped(case_dir) / ".orphan-op-live" / "derived_files-009").mkdir(parents=True)
    job_dir(case_dir, "op-live").mkdir(parents=True)
    _accept(case_dir, "op-1")

    with file_lock.exclusive(job_lock_path(case_dir, "op-live")):
        assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED

    assert _dumps(case_dir) == ["derived_files-001"]


def test_numbering_follows_the_host_and_is_independent_between_hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-011: with ``derived_files-001`` and ``-003`` registered the next is ``-004``; another host starts at ``-001``."""
    case_dir, _ = _case(tmp_path, extra_hosts=True)
    manifest_path = case_dir / "case.yaml"
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    for number in (1, 3):
        directory = case_dir / HOST_ID / "dumped" / ARTIFACT_ID / f"derived_files-{number:03d}"
        directory.mkdir(parents=True)
        (directory / "f.bin").write_bytes(b"f")
        data["hosts"][0]["artifacts"].append(
            {
                "artifact_id": f"derived_files-{number:03d}",
                "type": "derived_files",
                "path": f"{HOST_ID}/dumped/{ARTIFACT_ID}/derived_files-{number:03d}",
                "sha256": _sha256_for_directory(directory),
                "registered_at": "2026-01-01T00:00:00Z",
                "metadata": {
                    "path_base": "case_root",
                    "derived_from": {"artifact_id": ARTIFACT_ID, "operation_id": "old", "tool": PLUGIN, "args": {}},
                },
            },
        )
    manifest_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")

    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED

    assert _dumps(case_dir) == ["derived_files-001", "derived_files-003", "derived_files-004"]
    assert _finish(case_dir, "op-1")[2]["artifact_id_assignment"]["assigned"] == "derived_files-004"


def test_a_source_that_is_no_longer_the_one_the_job_read_is_not_promoted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """06章「昇格」手順3: ``E_STATE_CONFLICT_RUNNING`` and the output deleted."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")
    real_measure = adhoc_worker.measure_output

    def measure_then_change_the_source(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        measured = real_measure(*args, **kwargs)
        data = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
        data["hosts"][0]["artifacts"][0]["sha256"] = "f" * 64
        (case_dir / "case.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        return measured

    monkeypatch.setattr(adhoc_worker, "measure_output", measure_then_change_the_source)

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_STATE_CONFLICT_RUNNING")
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert not (_dumped(case_dir) / "derived_files-001").exists()


def test_a_full_disk_ends_the_job_with_its_own_code_and_deletes_the_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """06章「書き出しの上限」: the filesystem filling is ``E_DISK_FULL``, and the output is deleted as for any failure."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")

    def fill(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(adhoc_worker, "promote_dump", fill)

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_DISK_FULL")
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert _dumps(case_dir) == []


def test_the_output_directory_exists_before_volatility_starts_and_is_the_jobs_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-003 (worker side): ``-o`` names the job's ``files/``, which Volatility refuses to write into unless it exists."""
    argvfile = tmp_path / "argv.jsonl"
    _, result = _complete(tmp_path, monkeypatch, {"files": {"a.bin": 5}, "argvfile": str(argvfile)})

    assert result.end is AdhocJobEnd.COMPLETED
    argv = json.loads(argvfile.read_text(encoding="utf-8").splitlines()[0])
    assert argv[argv.index("-o") + 1].endswith(str(Path("adhoc") / "op-1" / "files"))
    assert argv[argv.index(PLUGIN) :] == [PLUGIN, "--pid=4"]


def test_the_stub_is_stopped_with_its_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool of an over-large dump does not outlive the job."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"grow": True})
    _accept(case_dir, "op-1", max_bytes=5_000)

    _run(case_dir, "op-1", tmp_path, vol)

    assert _pids(tmp_path / "pid")
    assert not any(_alive(pid) for pid in _pids(tmp_path / "pid"))


def test_a_link_that_leads_the_dumped_directory_out_of_the_case_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review R1: nothing is moved, deleted or written through the link, and the case stays loadable."""
    case_dir, _ = _case(tmp_path)
    outside = tmp_path / "outside"
    (outside / ARTIFACT_ID).mkdir(parents=True)
    (outside / ARTIFACT_ID / "keep.txt").write_bytes(b"keep")
    (case_dir / HOST_ID / "dumped").symlink_to(outside, target_is_directory=True)
    before = (case_dir / "case.yaml").read_bytes()
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_CASE_SCHEMA_INVALID")
    assert sorted(path.name for path in outside.rglob("*")) == sorted([ARTIFACT_ID, "keep.txt"])
    assert (outside / ARTIFACT_ID / "keep.txt").read_bytes() == b"keep"
    assert (case_dir / "case.yaml").read_bytes() == before
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert _manifest(case_dir).hosts[0].artifacts[0].artifact_id == ARTIFACT_ID


def test_a_circular_link_in_the_way_is_refused_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, _ = _case(tmp_path)
    (case_dir / HOST_ID / "dumped").symlink_to(case_dir / HOST_ID / "dumped", target_is_directory=True)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")

    result = _run(case_dir, "op-1", tmp_path, vol)

    _assert_refused_as_outside_the_case(case_dir, result)


def test_a_circular_link_is_refused_where_resolving_it_says_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What Windows does: a non-strict ``resolve`` returns the path as it is and ``stat`` reports nothing there."""
    case_dir, _ = _case(tmp_path)
    loop = case_dir / HOST_ID / "dumped"
    loop.symlink_to(loop, target_is_directory=True)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    _accept(case_dir, "op-1")
    real_resolve, real_stat = Path.resolve, Path.stat

    def resolve(path: Path, strict: bool = False) -> Path:  # noqa: FBT001, FBT002 -- Path.resolve's signature
        return real_resolve(path, strict=True) if strict else path.absolute()

    def stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if follow_symlinks and (path == loop or loop in path.parents):
            raise FileNotFoundError(path)
        return real_stat(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(Path, "stat", stat)

    result = _run(case_dir, "op-1", tmp_path, vol)

    monkeypatch.undo()
    _assert_refused_as_outside_the_case(case_dir, result)


def _assert_refused_as_outside_the_case(case_dir: Path, result: AdhocJobResult) -> None:
    # The log's messages, as one string so that pytest does not shorten them, say where another failure came from.
    with closing(sqlite3.connect(operation_log_path(case_dir))) as log:
        messages = " | ".join(str(row[0]) for row in log.execute("SELECT message FROM operation_entries"))
    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_CASE_SCHEMA_INVALID"), messages
    assert not (job_dir(case_dir, "op-1") / "files").exists()


def test_a_tool_that_closes_stdout_and_keeps_writing_is_held_to_the_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review R2: the size look goes on after stdout's EOF, while the tool is reaped; it ends as too large, not as a timeout."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"close_stdout": True, "grow": True})
    _accept(case_dir, "op-1", max_bytes=1024)

    started = time.monotonic()
    result = _run(case_dir, "op-1", tmp_path, vol, timeout_seconds=30.0)

    assert time.monotonic() - started < 20
    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert _gone(tmp_path / "pid")
    assert not (job_dir(case_dir, "op-1") / "files").exists()


PEDUMP = "windows.pedump.PEDump"
MEMMAP = "windows.memmap.Memmap"
PEDUMP_HEADER = {
    "columns": [{"name": "PID", "type": "builtins.int"}, {"name": "Process", "type": "builtins.str"}, {"name": "File output", "type": "builtins.str"}]
}
MEMMAP_HEADER = {
    "columns": [
        {"name": "Virtual", "type": "volatility3.framework.renderers.format_hints.Hex"},
        {"name": "Physical", "type": "volatility3.framework.renderers.format_hints.Hex"},
        {"name": "Size", "type": "volatility3.framework.renderers.format_hints.Hex"},
        {"name": "Offset in File", "type": "volatility3.framework.renderers.format_hints.Hex"},
        {"name": "File output", "type": "builtins.str"},
    ]
}
PEDUMP_LOGGER = "volatility3.plugins.windows.pedump"
DUMPFILES_LOGGER = "volatility3.plugins.windows.dumpfiles"
ERROR_DUMPING = "Error dumping file"


def _log(logger: str, message: str, level: str = "DEBUG") -> str:
    """A Volatility log line at ``-vv``: the level padded to 8, then the logger and a colon."""
    return f"{level:<8} {logger}: {message}"


def _failures(case_dir: Path, operation_id: str = "op-1") -> dict[str, Any] | None:
    return _finish(case_dir, operation_id)[2]["dump_failures"]


def _status(tmp_path: Path, case_dir: Path, operation_id: str = "op-1") -> Any:  # noqa: ANN401
    """``get_operation_status`` of a job the worker ran; the acceptance record is what the server wrote when it accepted it."""
    append_operation_accepted(
        case_dir=case_dir,
        case_id=CASE_ID,
        operation="adhoc_derivation",
        operation_id=operation_id,
        actor_username=ACTOR,
        host_id=HOST_ID,
        artifact_id=ARTIFACT_ID,
    )
    return operation_status(make_context(tmp_path), CASE_ID, operation_id)


def _run_pedump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: dict[str, Any], plan: dict[str, Any]) -> tuple[Path, Any]:
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"header": PEDUMP_HEADER, "rows": [], **plan})
    _accept(case_dir, "op-1", tool=PEDUMP, args=args)
    return case_dir, _run(case_dir, "op-1", tmp_path, vol)


def test_a_job_that_wrote_nothing_and_was_asked_for_nothing_by_name_completes_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: a dumpfiles by pid or filter looks for what matches; no file and no row is a correct empty result."""
    case_dir, _ = _case(tmp_path)
    before = (case_dir / "case.yaml").read_bytes()
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {}})
    _accept(case_dir, "op-1")

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    assert (case_dir / "case.yaml").read_bytes() == before
    status, _, details = _finish(case_dir, "op-1")
    assert (status, details["dump_artifact_id"], details["dump_failures"]) == ("success", None, None)
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert not _dumped(case_dir).exists()


def test_a_pedump_that_left_an_empty_file_and_no_row_fails_naming_the_pid_and_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: the PE could not be rebuilt (the header page is not resident); the reason is in the plugin's log lines only."""
    reason = _log(PEDUMP_LOGGER, "Unable to dump PE file at offset 0x7ff6c4d40000: Page Fault at entry 0x0 in table page directory")
    name = "PE.0x9a89fd062080.848.0x7ff6c4d40000.dmp"
    case_dir, result = _run_pedump(tmp_path, monkeypatch, {"base": 0x7FF6C4D40000, "pid": [848]}, {"files": {name: 0}, "stderr_lines": [reason]})

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _dumps(case_dir) == []
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    failures = _failures(case_dir)
    assert failures == {"count": 2, "targets": [{"discarded_file": name}, {"requested": {"pid": 848}}], "tool_messages": [reason]}
    assert _finish(case_dir, "op-1")[:2] == ("failed", "E_ADHOC_DUMP_NOTHING_WRITTEN")
    body = _status(tmp_path, case_dir)
    assert (body.state, body.error_code, body.derived_artifact_ids) == ("failed", "E_ADHOC_DUMP_NOTHING_WRITTEN", None)
    assert body.dump_failures is not None
    assert body.dump_failures.model_dump() == failures
    assert body.warnings == []


def test_a_pedump_that_leaves_no_file_and_no_row_fails_with_the_log_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: a kernel_module whose base the session has no layer for: nothing on disk, nothing printed, a line in the plugin's log."""
    line = _log(PEDUMP_LOGGER, "Unable to find a layer for the kernel module base 0x0")
    case_dir, result = _run_pedump(tmp_path, monkeypatch, {"base": 0, "kernel_module": True}, {"files": {}, "stderr_lines": [line]})

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _failures(case_dir) == {"count": 1, "targets": [{"requested": {"kernel_module": True}}], "tool_messages": [line]}


def test_two_pids_of_which_one_was_written_complete_with_a_warning_naming_the_other(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: the registered file is the written one; the pid no row answers is a requested target."""
    name = "PE.0xa.4321.0x400000.dmp"
    case_dir, result = _run_pedump(
        tmp_path,
        monkeypatch,
        {"base": 0x400000, "pid": [4321, 848]},
        {"rows": [[4321, "evil.exe", name]], "files": {name: 9}, "stderr_lines": [_log(PEDUMP_LOGGER, "pid 848 failed")]},
    )

    assert result.end is AdhocJobEnd.COMPLETED
    assert _dumps(case_dir) == ["derived_files-001"]
    assert _failures(case_dir)["targets"] == [{"requested": {"pid": 848}}]
    body = _status(tmp_path, case_dir)
    assert (body.state, body.derived_artifact_ids, body.warnings) == ("completed", ["derived_files-001"], ["W_ADHOC_DUMP_PARTIAL"])
    assert body.dump_failures.count == 1


def test_a_dumpfiles_with_a_good_row_and_an_error_row_registers_the_good_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: the row that names no file is a target, with the row as the manifest would hold it."""
    good = "file.0x1.0x2.DataSectionObject.a.dll.dat"
    rows = [["DataSectionObject", 0xFA80, "a.dll", good], ["ImageSectionObject", 0xFB90, "b.dll", ERROR_DUMPING]]
    case_dir, result = _complete(tmp_path, monkeypatch, {"rows": rows, "files": {good: 12}})

    assert result.end is AdhocJobEnd.COMPLETED
    assert [path.name for path in (_dumped(case_dir) / "derived_files-001").iterdir()] == [good]
    ((target,),) = [_failures(case_dir)["targets"]]
    assert target == {
        "row": {"cache": "ImageSectionObject", "file_object": "0x000000000000fb90", "file_name": "b.dll", "result": ERROR_DUMPING, "details": {}}
    }
    assert _status(tmp_path, case_dir).warnings == ["W_ADHOC_DUMP_PARTIAL"]


def test_only_the_plugins_own_log_lines_are_kept_cut_and_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: other loggers' lines are not the plugin's; 20 lines at most; each at most 1000 characters; verbatim otherwise."""
    long_line = _log(DUMPFILES_LOGGER, "x" * 1500)
    ours = [_log(DUMPFILES_LOGGER, f"message {index}") for index in range(30)]
    other = [_log("volatility3.framework.layers.intel", "page fault"), _log("volatility3.plugins.windows.pslist", "listing"), "plain text"]
    rows = [["DataSectionObject", 1, "a", ERROR_DUMPING]]
    case_dir, result = _complete(tmp_path, monkeypatch, {"rows": rows, "files": {}, "stderr_lines": [long_line, *other, *ours]})

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    messages = _failures(case_dir)["tool_messages"]
    assert len(messages) == 20
    assert messages[0] == long_line[:1000]
    assert messages[1:] == ours[:19]


def test_more_than_a_hundred_unwritten_targets_are_all_counted_and_a_hundred_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005."""
    good = "good.dat"
    rows = [["DataSectionObject", 1, "good", good], *[["DataSectionObject", index + 2, f"f{index}", ERROR_DUMPING] for index in range(150)]]
    case_dir, result = _complete(tmp_path, monkeypatch, {"rows": rows, "files": {good: 5}})

    assert result.end is AdhocJobEnd.COMPLETED
    failures = _failures(case_dir)
    assert failures["count"] == 150
    assert len(failures["targets"]) == 100
    assert failures["targets"][0]["row"]["file_name"] == "f0"


def test_dumpfiles_by_address_fails_when_no_row_answers_it_and_a_pid_alone_does_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: a physaddr is an explicit target, a pid is a search."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {}})
    _accept(case_dir, "op-1", args={"physaddr": [0x1000]})
    _accept(case_dir, "op-2", args={"pid": 4})

    by_address, by_pid = _run(case_dir, "op-1", tmp_path, vol), _run(case_dir, "op-2", tmp_path, vol)

    assert (by_address.end, by_address.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _failures(case_dir, "op-1")["targets"] == [{"requested": {"physaddr": 0x1000}}]
    assert by_pid.end is AdhocJobEnd.COMPLETED
    assert _failures(case_dir, "op-2") is None


def test_of_two_virtual_addresses_the_one_no_row_answers_is_a_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: the row answers an address by its ``file_object``; the other address left no row and no file."""
    name = "file.0x1000.0x2000.DataSectionObject.a.dat"
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"rows": [["DataSectionObject", 0x1000, "a", name]], "files": {name: 4}})
    _accept(case_dir, "op-1", args={"virtaddr": [0x1000, 0x9000]})

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    assert _failures(case_dir)["targets"] == [{"requested": {"virtaddr": 0x9000}}]


def test_a_memmap_with_error_rows_among_written_pages_completes_with_them_as_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: the pid is answered by any row naming the written file; the ``Error outputting to file`` rows are targets."""
    name = "pid.4321.dmp"
    rows = [[0x1000, 0x2000, 0x1000, 0, name], [0x2000, 0x3000, 0x1000, 0x1000, "Error outputting to file"], [0x3000, 0x4000, 0x1000, 0x2000, name]]
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"header": MEMMAP_HEADER, "rows": rows, "files": {name: 30}})
    _accept(case_dir, "op-1", tool=MEMMAP, args={"pid": 4321})

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    failures = _failures(case_dir)
    assert failures["count"] == 1
    assert failures["targets"][0]["row"]["file_output"] == "Error outputting to file"
    assert _status(tmp_path, case_dir).warnings == ["W_ADHOC_DUMP_PARTIAL"]


def test_a_memmap_that_wrote_nothing_fails_naming_its_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"header": MEMMAP_HEADER, "rows": [], "files": {}})
    _accept(case_dir, "op-1", tool=MEMMAP, args={"pid": 4321})

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _failures(case_dir)["targets"] == [{"requested": {"pid": 4321}}]


def test_a_dump_without_failures_has_no_dump_failures_anywhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, _ = _complete(tmp_path, monkeypatch, {"files": {"a.bin": 5}})

    assert _failures(case_dir) is None
    body = _status(tmp_path, case_dir)
    assert (body.state, body.dump_failures, body.warnings) == ("completed", None, [])


def test_volatility_is_started_with_the_debug_log_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-003 (worker side): ``-vv`` sits before the plugin among the global options."""
    argvfile = tmp_path / "argv.jsonl"
    _, result = _complete(tmp_path, monkeypatch, {"files": {"a.bin": 5}, "argvfile": str(argvfile)})

    assert result.end is AdhocJobEnd.COMPLETED
    argv = json.loads(argvfile.read_text(encoding="utf-8").splitlines()[0])
    assert argv.index("-vv") < argv.index(PLUGIN)


def test_dumpfiles_by_address_is_started_at_the_detail_level_where_it_says_why_an_address_was_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MDP-003: ``virtaddr`` / ``physaddr`` name file objects, and the plugin says why one cannot be read only at ``-vvvvv``; ``pid`` and ``filter`` stay at ``-vv``."""
    argvfile = tmp_path / "argv.jsonl"
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}, "argvfile": str(argvfile), "rows": [["DataSectionObject", 1, "a", "a.bin"]]})
    _accept(case_dir, "op-1", args={"virtaddr": [0x1000]})

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    argv = json.loads(argvfile.read_text(encoding="utf-8").splitlines()[0])
    assert argv.index("-vvvvv") < argv.index(PLUGIN)
    assert "-vv" not in argv


def test_the_whole_stderr_of_volatility_reaches_the_workers_log_while_the_result_keeps_twenty_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review R1: the worker process is started with its stderr on ``.operations/<operation_id>/stderr.log``, and so is Volatility's."""
    case_dir, _ = _case(tmp_path)
    lines = [_log(DUMPFILES_LOGGER, f"plugin line {index}") for index in range(25)] + [_log("volatility3.framework.layers.intel", "another logger")]
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"rows": [["DataSectionObject", 1, "a", ERROR_DUMPING]], "files": {}, "stderr_lines": lines})
    _accept(case_dir, "op-1")
    log_dir = case_dir / ".operations" / "op-1"
    log_dir.mkdir(parents=True)
    with (log_dir / "stdout.log").open("wb") as out, (log_dir / "stderr.log").open("wb") as err:
        completed = subprocess.run(  # noqa: S603 -- the worker module, as the server starts it
            [
                sys.executable,
                "-m",
                "atoami.runners.memory.adhoc_worker",
                "--case-dir",
                str(case_dir),
                "--operation-id",
                "op-1",
                "--tools",
                str(_tools(tmp_path, vol)),
                "--actor-username",
                ACTOR,
                "--actor-origin",
                "api",
                "--timeout-seconds",
                "60",
                "--max-rows",
                "1000",
            ],
            stdout=out,
            stderr=err,
            check=False,
            timeout=120,
        )

    assert completed.returncode == 1  # the job failed: nothing was written for the one target
    logged = (log_dir / "stderr.log").read_text(encoding="utf-8").splitlines()
    assert logged == lines
    assert len(_failures(case_dir)["tool_messages"]) == 20


def test_a_failure_after_a_partial_dump_does_not_report_the_dumps_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review R2: ``dump_failures`` of the status answer is for a partial success or ``E_ADHOC_DUMP_NOTHING_WRITTEN`` only; the record keeps the fact."""
    good = "good.dat"
    rows = [["DataSectionObject", 1, "good", good], ["DataSectionObject", 2, "bad", ERROR_DUMPING]]
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"rows": rows, "files": {good: 5}})
    _accept(case_dir, "op-1")

    def fill(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(adhoc_worker, "promote_dump", fill)

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_DISK_FULL")
    assert _failures(case_dir) is not None
    body = _status(tmp_path, case_dir)
    assert (body.state, body.error_code, body.dump_failures) == ("failed", "E_DISK_FULL", None)


def test_dumpfiles_log_lines_naming_a_registered_file_do_not_crowd_out_the_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: 25 stored files each log ``Stored <name>``; the line that says why another was not written is the one returned."""
    names = [f"file.0x{index:x}.0x{index + 1:x}.DataSectionObject.f{index}.dll.dat" for index in range(25)]
    stored = [_log(DUMPFILES_LOGGER, f"Stored {name}") for name in names]
    reason = _log(DUMPFILES_LOGGER, "Unable to dump file at 0x9a89fd062080")
    rows = [["DataSectionObject", index + 1, f"f{index}.dll", name] for index, name in enumerate(names)]
    rows.append(["ImageSectionObject", 0x9A89, "ntdll.dll", ERROR_DUMPING])
    case_dir, result = _complete(
        tmp_path, monkeypatch, {"rows": rows, "files": dict.fromkeys(names, 3), "stderr_lines": [*stored[:20], reason, *stored[20:]]}
    )

    assert result.end is AdhocJobEnd.COMPLETED
    failures = _failures(case_dir)
    assert failures["tool_messages"] == [reason]


def test_a_dumpfiles_detail_level_line_is_returned_as_the_reason_an_address_was_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: at ``-vvvvv`` Volatility says ``DETAIL 3 <logger>: Cannot extract file at 0x1234``, the level followed by a number; the line is the reason."""
    reason = _log(DUMPFILES_LOGGER, "Cannot extract file at 0x1234", level="DETAIL 3")
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"rows": [], "files": {}, "stderr_lines": [reason]})
    _accept(case_dir, "op-1", args={"virtaddr": [0x1234]})

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _failures(case_dir) == {"count": 1, "targets": [{"requested": {"virtaddr": 0x1234}}], "tool_messages": [reason]}


def test_a_dumpfiles_line_naming_a_discarded_file_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the names of what was registered take a line out; a file that was left behind and deleted is part of the reason."""
    kept, left = "kept.dat", "left.dat"
    lines = [_log(DUMPFILES_LOGGER, f"Stored {kept}"), _log(DUMPFILES_LOGGER, f"Opened {left} and could not fill it")]
    case_dir, _ = _complete(
        tmp_path,
        monkeypatch,
        {"rows": [["DataSectionObject", 1, "kept", kept]], "files": {kept: 4, left: 0}, "named": [kept], "stderr_lines": lines},
    )

    assert _failures(case_dir)["tool_messages"] == [lines[1]]


def test_memmap_log_lines_naming_the_written_file_are_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005: memmap writes every page into one file, so the line saying a page could not be written names the registered file."""
    name = "pid.4321.dmp"
    reason = _log("volatility3.plugins.windows.memmap", f"Unable to write 0x2000 to {name}")
    rows = [[0x1000, 0x2000, 0x1000, 0, name], [0x2000, 0x3000, 0x1000, 0x1000, "Error outputting to file"]]
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"header": MEMMAP_HEADER, "rows": rows, "files": {name: 30}, "stderr_lines": [reason]})
    _accept(case_dir, "op-1", tool=MEMMAP, args={"pid": 4321})

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    assert _failures(case_dir)["tool_messages"] == [reason]


def test_a_reason_after_twenty_five_thousand_stored_lines_is_still_returned(tmp_path: Path) -> None:
    """Review R1: nothing caps the lines held before the files are known -- the spool is read back until twenty remain."""
    spool = tmp_path / "plugin_log.txt"
    names = {f"file.0x{index:x}.0x{index + 1:x}.DataSectionObject.f{index}.dll.dat" for index in range(25_000)}
    reason = _log(DUMPFILES_LOGGER, "Unable to dump file at 0x9a89fd062080")
    log = _PluginLog("windows.dumpfiles.DumpFiles", [], spool)
    for name in sorted(names):
        log(_log(DUMPFILES_LOGGER, f"Stored {name}") + "\n")
    log(reason + "\n")
    log(_log("volatility3.framework.layers.intel", "another logger") + "\n")
    log.close()

    assert _first_lines_not_naming(spool, names, 20) == [reason]


def test_the_spool_does_not_outlive_a_dump_that_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The spooled lines are deleted with the output on every failure path."""
    case_dir, result = _complete(tmp_path, monkeypatch, {"grow": True, "stderr_lines": [_log(DUMPFILES_LOGGER, "Stored a")]}, max_bytes=5_000)

    assert result.error_code == "E_ADHOC_DUMP_TOO_LARGE"
    assert not (job_dir(case_dir, "op-1") / "plugin_log.txt").exists()


def test_a_failure_to_write_the_spool_stops_volatility_at_once_and_ends_the_job_as_a_full_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review R2: what the stderr callback raises stops the tool and fails the run -- it is not swallowed by the reader thread."""
    case_dir, _ = _case(tmp_path)
    lines = [_log(DUMPFILES_LOGGER, f"line {index}") for index in range(5_000)]
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {}, "stderr_lines": lines, "hang": 120})
    _accept(case_dir, "op-1")

    def full(self: _PluginLog, line: str) -> None:  # noqa: ARG001 -- the replacement of ``_PluginLog.__call__``
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(_PluginLog, "__call__", full)
    started = time.monotonic()

    result = _run(case_dir, "op-1", tmp_path, vol, timeout_seconds=100.0)

    assert time.monotonic() - started < 20
    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_DISK_FULL")
    assert _gone(tmp_path / "pid")
    assert not (job_dir(case_dir, "op-1") / "files").exists()
    assert not (job_dir(case_dir, "op-1") / "plugin_log.txt").exists()
    assert _dumps(case_dir) == []


def test_the_size_is_read_from_the_file_and_not_from_the_directory_listing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-006 on Windows: the listing can keep the old size of a file the tool is still writing."""
    (tmp_path / "a.bin").write_bytes(b"x" * 10)
    real = os.scandir

    class StaleEntry:
        def __init__(self, entry: os.DirEntry[str]) -> None:
            self.path = entry.path
            self.is_dir = entry.is_dir

        def stat(self, **_kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(st_size=0)

    @contextmanager
    def stale(path: str | Path) -> Iterator[list[StaleEntry]]:
        with real(path) as entries:
            yield [StaleEntry(entry) for entry in entries]

    monkeypatch.setattr(os, "scandir", stale)

    assert output_size(tmp_path) == 10
