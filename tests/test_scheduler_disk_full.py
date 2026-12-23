# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101
"""How the Worker classifies a full disk (docs/design/14-quality-and-ops.md 14.25 DSK-002, DSK-003, DSK-007)."""

from __future__ import annotations

import errno
import os
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from atoami.core import scheduler
from atoami.core.resolver import ResolvedRunTask
from atoami.core.scheduler import WorkerRunRequest, WorkerRunResult
from atoami.core.store import load_case_status
from atoami.vocabulary import ArtifactType
from tests.test_scheduler import (
    EVTX_DUMP_TOOL_PATHS,
    HAYABUSA_RUNNER,
    HAYABUSA_TOOL_PATHS,
    _build_evtx_dump_mapping,
    _build_manifest,
    _default_scheduler_mapping,
    _stub_hayabusa,
    run_case_schedule,
)

HAYABUSA_RUN = "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir"
EVTX_DUMP_RUNNER = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
#: Reported by the patched probe, well under the 16 MiB threshold.
LOW_FREE_BYTES = 1024


def _request(tmp_path: Path, *, runner_name: str = HAYABUSA_RUNNER, mapping=None) -> WorkerRunRequest:
    case_dir = tmp_path / "cases" / "IR-DSK"
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    task = ResolvedRunTask(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        artifact_path=evtx_dir,
        capability="event_timeline",
        runner_name=runner_name,
        host_os="windows",
    )
    return WorkerRunRequest(
        case_dir=case_dir,
        task=task,
        resolved_tool_paths=HAYABUSA_TOOL_PATHS,
        export_normalized_json=False,
        force=False,
        capability_mapping=mapping or _default_scheduler_mapping(),
    )


def _set_free_space(monkeypatch: pytest.MonkeyPatch, free_bytes: int) -> None:
    monkeypatch.setattr(scheduler, "free_space_below_threshold", lambda _path: (free_bytes < 16 * 1024 * 1024, free_bytes))


def _work(request: WorkerRunRequest) -> WorkerRunResult:
    return scheduler._run_runnable_task_worker(request)  # noqa: SLF001 -- the Worker is the unit under test


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("E_NORMALIZED_WRITE_FAILED: could not write the store"),
        OSError(errno.ENOSPC, "No space left on device"),
    ],
    ids=["stage-code-with-cause", "bare-oserror"],
)
def test_a_full_disk_in_the_runner_outranks_the_stage_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    """DSK-002: the cause decides the code, and the message keeps the text of the stage that reported it."""
    if isinstance(exc, RuntimeError):
        exc.__cause__ = sqlite3.OperationalError("database or disk is full")
        exc.__cause__.sqlite_errorcode = sqlite3.SQLITE_FULL
    _set_free_space(monkeypatch, 1 << 40)

    def _failing(**_kwargs: object) -> None:
        raise exc

    monkeypatch.setattr(HAYABUSA_RUN, _failing)

    result = _work(_request(tmp_path))

    assert result.status == "failed"
    assert result.error_code == "E_DISK_FULL"
    assert result.retryable is False
    assert result.error == str(exc)


def test_a_failure_that_is_not_a_full_disk_keeps_its_own_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_free_space(monkeypatch, 1 << 40)

    def _failing(**_kwargs: object) -> None:
        msg = "E_INPUT_NOT_FOUND: evtx_dir not found"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(HAYABUSA_RUN, _failing)

    result = _work(_request(tmp_path))

    assert (result.status, result.error_code) == ("failed", "E_INPUT_NOT_FOUND")


def test_a_successful_run_on_a_nearly_full_disk_fails_and_keeps_the_outcome_unfinished(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """DSK-003: the tool may have stopped writing and exited 0, so the output cannot be trusted."""
    _stub_hayabusa(monkeypatch)
    _set_free_space(monkeypatch, LOW_FREE_BYTES)

    result = _work(_request(tmp_path))

    assert result.status == "failed"
    assert result.error_code == "E_DISK_FULL"
    assert result.retryable is False
    assert str(LOW_FREE_BYTES) in (result.error or "")
    assert "cut short" in (result.error or "")
    assert result.normalized_output_path is None
    assert result.started_at is not None, "the marker is retired like any failed task's"


def test_a_failed_run_on_a_nearly_full_disk_keeps_the_original_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_free_space(monkeypatch, LOW_FREE_BYTES)

    def _failing(**_kwargs: object) -> None:
        msg = "E_TOOL_EXEC_FAILED: hayabusa exited with code 1: boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(HAYABUSA_RUN, _failing)

    result = _work(_request(tmp_path))

    assert result.error_code == "E_DISK_FULL"
    assert "boom" in (result.error or "")
    assert str(LOW_FREE_BYTES) in (result.error or "")


def test_a_run_with_enough_free_space_is_not_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_hayabusa(monkeypatch)
    _set_free_space(monkeypatch, 16 * 1024 * 1024)

    assert _work(_request(tmp_path)).status == "completed"


def test_a_canceled_task_is_not_judged_by_free_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_free_space(monkeypatch, LOW_FREE_BYTES)

    def _canceled(**_kwargs: object) -> None:
        msg = "E_CANCELED_BY_USER: canceled"
        raise RuntimeError(msg)

    monkeypatch.setattr(HAYABUSA_RUN, _canceled)

    assert _work(_request(tmp_path)).status == "canceled"


@pytest.mark.parametrize(
    ("errno_value", "code", "retryable"),
    [(errno.ENOSPC, "E_DISK_FULL", False), (errno.EACCES, "E_RAW_WRITE_FAILED", True)],
)
def test_a_failed_removal_of_the_previous_raw_output_fails_the_task_without_starting_the_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    errno_value: int,
    code: str,
    retryable: bool,  # noqa: FBT001
) -> None:
    """DSK-007, in the Worker's own process: the failure is the task's, never an exception out of the Worker."""
    _set_free_space(monkeypatch, 1 << 40)
    started: list[str] = []
    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", lambda **_kw: started.append("run"))
    stale = _request(tmp_path, runner_name=EVTX_DUMP_RUNNER, mapping=_build_evtx_dump_mapping())
    stale = replace(stale, resolved_tool_paths=EVTX_DUMP_TOOL_PATHS)

    def _unremovable(**_kwargs: object) -> None:
        raise OSError(errno_value, os.strerror(errno_value))

    monkeypatch.setattr(scheduler, "_cleanup_runner_outputs_before_execution", _unremovable)

    result = _work(stale)

    assert (result.status, result.error_code, result.retryable) == ("failed", code, retryable)
    assert started == []


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a directory the process cannot write to")
@pytest.mark.parametrize("max_workers", [1, 2])
def test_a_raw_output_that_cannot_be_removed_fails_the_task_not_the_run(tmp_path: Path, max_workers: int) -> None:
    """DSK-007: with ``max_workers=1`` the Worker runs in the scheduler's process, and the run still ends normally."""
    case_id = "IR-DSK-007"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")
    raw_dir = case_dir / "host-1" / "evtx-001" / "event_timeline" / "raw" / "evtx_dump"
    raw_dir.mkdir(parents=True)
    (raw_dir / "stale.jsonl").write_text("stale", encoding="utf-8")
    raw_dir.chmod(0o500)
    try:
        with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
            run_case_schedule(
                case_id=case_id,
                case_dir=case_dir,
                case_manifest=manifest,
                capability_mapping=_build_evtx_dump_mapping(),
                tool_paths=EVTX_DUMP_TOOL_PATHS,
                export_normalized_json=False,
                max_workers=max_workers,
            )
    finally:
        raw_dir.chmod(0o700)

    runner = load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][EVTX_DUMP_RUNNER]
    assert runner.status == "failed"
    assert runner.error_code == "E_RAW_WRITE_FAILED"
