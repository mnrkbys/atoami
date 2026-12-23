# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101
"""A run that cannot write its state, or whose task met a full disk, stops submitting tasks.

docs/design/14-quality-and-ops.md 14.25 DSK-004, DSK-005, DSK-006, DSK-010 and DSK-011;
docs/design/07-job-scheduler.md「状態を書けないときの停止」.  The parent process does every write these tests
fail, so patching the scheduler module reaches both ``max_workers=1`` and the one-process-per-task path.
"""

from __future__ import annotations

import errno
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.core import scheduler
from atoami.core.case import CaseManifest, canonicalize_case_request
from atoami.core.operation_control import request_cancel
from atoami.core.run_lock import run_lock_path
from atoami.core.store import load_case_status
from tests.test_scheduler import HAYABUSA_RUNNER, _write_dfir_timeline_stub, run_case_schedule

if TYPE_CHECKING:
    from collections.abc import Callable

CASE_ID = "IR-STOP"
HOSTS = ("host-0", "host-1", "host-2")
WORKERS = pytest.mark.parametrize("max_workers", [1, 2])
#: errno -> the code a run stopped by it ends with.
FULL = (errno.ENOSPC, "E_DISK_FULL")
OTHER = (errno.EACCES, "E_STATUS_SYNC_FAILED")


class _Case:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.case_dir = tmp_path / "cases" / CASE_ID
        self.case_dir.mkdir(parents=True)
        self.ran_dir = tmp_path / "ran"
        self.ran_dir.mkdir()
        tool = _write_dfir_timeline_stub(
            tmp_path / "dfir-timeline",
            script_body=f"""
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            evtx_dir = args[args.index('-d') + 1]
            output = Path(args[args.index('-o') + 1])
            (Path(r'{self.ran_dir}') / Path(evtx_dir).name).write_text('ran', encoding='utf-8')
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                '{{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{{}},"AllFieldInfo":{{}},"EvtxFile":' + __import__('json').dumps(sys.argv[sys.argv.index('-d') + 1] + '/Security.evtx') + '}}',
                encoding='utf-8',
            )
            """,
        )
        hosts = []
        for host in HOSTS:
            evtx_dir = tmp_path / host
            evtx_dir.mkdir()
            hosts.append({"host_id": host, "os": "windows", "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}]})
        self.manifest: CaseManifest = canonicalize_case_request(
            {"schema_version": "1.0", "case_id": CASE_ID, "name": CASE_ID, "hosts": hosts},
            creation_operation_id="op-create",
        )
        self.tool_paths = {"hayabusa": tool}

    def run(self, **kwargs: object) -> None:
        run_case_schedule(
            case_id=CASE_ID,
            case_dir=self.case_dir,
            case_manifest=self.manifest,
            tool_paths=self.tool_paths,
            export_normalized_json=False,
            **kwargs,
        )

    def tasks_started(self) -> int:
        return len(list(self.ran_dir.iterdir()))

    def statuses(self) -> dict[str, str]:
        results = load_case_status(self.case_dir, CASE_ID).results
        # A task never submitted has no entry in status.json: nothing was written for it.
        entries = {host: results.get(host, {}).get("evtx-001", {}).get("event_timeline", {}).get(HAYABUSA_RUNNER) for host in HOSTS}
        return {host: "pending" if entry is None else entry.status.value for host, entry in entries.items()}

    def meta_status(self, host: str) -> str:
        meta = json.loads((self.case_dir / host / "evtx-001" / "event_timeline" / "_meta.json").read_text(encoding="utf-8"))
        return meta["runners"][0]["status"]


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Case:
    return _Case(tmp_path, monkeypatch)


def _raise(errno_value: int) -> OSError:
    return OSError(errno_value, "injected")


def _patch_once_failing(monkeypatch: pytest.MonkeyPatch, name: str, errno_value: int, when: Callable[..., bool]) -> list[int]:
    """Make ``scheduler.<name>`` fail from the first call ``when`` accepts on (the disk stays full); returns the calls seen."""
    real = getattr(scheduler, name)
    seen: list[int] = []
    failing = False

    def _wrapper(*args: object, **kwargs: object) -> object:
        nonlocal failing
        seen.append(1)
        failing = failing or when(*args, **kwargs)
        if failing:
            raise _raise(errno_value)
        return real(*args, **kwargs)

    monkeypatch.setattr(scheduler, name, _wrapper)
    return seen


def _assert_run_over(case: _Case) -> None:
    assert not run_lock_path(case.case_dir).exists()


@WORKERS
def test_a_task_that_ends_on_a_full_disk_stops_the_run_and_the_next_run_resumes(
    case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int
) -> None:
    """DSK-004 (and DSK-010 for the completion sync): nothing more is submitted, the rest is left as it was."""
    _patch_once_failing(monkeypatch, "_write_meta_for_completed_runner", errno.ENOSPC, lambda **_kw: True)

    with pytest.raises(RuntimeError, match="E_DISK_FULL"):
        case.run(max_workers=max_workers)

    statuses = case.statuses()
    assert case.tasks_started() == max_workers, "only the tasks in flight when the disk filled ran"
    assert list(statuses.values()).count("failed") == max_workers
    assert list(statuses.values()).count("pending") == len(HOSTS) - max_workers, "the tasks never submitted keep their state"
    failed = load_case_status(case.case_dir, CASE_ID).results[HOSTS[0]]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert (failed.error_code, failed.retryable) == ("E_DISK_FULL", False)
    _assert_run_over(case)

    monkeypatch.undo()
    case.run(max_workers=max_workers)
    assert set(case.statuses().values()) == {"completed"}


@WORKERS
def test_a_failed_completion_sync_for_another_reason_does_not_stop_the_run(case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int) -> None:
    _patch_once_failing(monkeypatch, "_write_meta_for_completed_runner", errno.EACCES, lambda **_kw: True)

    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        case.run(max_workers=max_workers)

    assert case.tasks_started() == len(HOSTS)
    failed = load_case_status(case.case_dir, CASE_ID).results[HOSTS[0]]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert (failed.error_code, failed.retryable) == ("E_META_SYNC_FAILED", True)


@WORKERS
def test_a_task_start_whose_marker_cannot_be_retired_on_a_full_disk_stops_the_run(
    case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int
) -> None:
    """DSK-010: the marker that has to say ``running`` before the raw output goes."""
    _patch_once_failing(
        monkeypatch, "_mark_runner_unfinished_in_meta", errno.ENOSPC, lambda **kw: kw["status"] == "running" and kw["task"].host_id == HOSTS[0]
    )

    with pytest.raises(RuntimeError, match="E_DISK_FULL"):
        case.run(max_workers=max_workers)

    assert case.tasks_started() == 0, "a task whose marker could not be retired is not run"
    failed = load_case_status(case.case_dir, CASE_ID).results[HOSTS[0]]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert (failed.error_code, failed.retryable) == ("E_DISK_FULL", False)
    _assert_run_over(case)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_marker_update_for_a_failed_task_on_a_full_disk_keeps_the_outcome_and_stops_the_run(case: _Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """DSK-010: the task's own code stays; the full disk is what stops the run."""

    def _fail_the_run(**_kw: object) -> None:
        msg = "E_TOOL_EXEC_FAILED: boom"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.HayabusaRunner.run", lambda *_a, **_kw: _fail_the_run())
    # The failed task's marker is the only non-``running`` one written for a task that did not complete.
    _patch_once_failing(monkeypatch, "_mark_runner_unfinished_in_meta", errno.ENOSPC, lambda **kw: kw["status"] == "failed")

    with pytest.raises(RuntimeError, match="E_DISK_FULL"):
        case.run(max_workers=1)

    failed = load_case_status(case.case_dir, CASE_ID).results[HOSTS[0]]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]
    assert failed.error_code == "E_TOOL_EXEC_FAILED"
    assert list(case.statuses().values()) == ["failed", "pending", "pending"]


@WORKERS
@pytest.mark.parametrize("stage", ["start", "finish"])
@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
def test_a_status_json_that_cannot_be_written_during_the_run_stops_it_without_a_traceback(
    case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int, stage: str, errno_value: int, code: str
) -> None:
    """DSK-005: results go to ``_meta.json`` only, and the next differential run rebuilds ``status.json`` from it."""
    wanted = "running" if stage == "start" else "completed"
    _patch_once_failing(monkeypatch, "update_runner_status", errno_value, lambda **kw: kw["update"].get("status") == wanted)

    with pytest.raises(RuntimeError, match=code):
        case.run(max_workers=max_workers)

    if stage == "start":
        assert case.tasks_started() == 0, "a task whose start could not be recorded is not run"
    else:
        assert case.tasks_started() < len(HOSTS)
    if stage == "finish":
        assert case.meta_status(HOSTS[0]) == "completed", "the result reached _meta.json although status.json could not take it"
    _assert_run_over(case)

    monkeypatch.undo()
    case.run(max_workers=max_workers)
    assert set(case.statuses().values()) == {"completed"}


@WORKERS
@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
@pytest.mark.parametrize("target", ["quarantine_corrupt_case_status", "reset_case_warnings"])
def test_a_state_that_cannot_be_written_before_the_first_task_starts_no_task(
    case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int, errno_value: int, code: str, target: str
) -> None:
    """DSK-006."""
    _patch_once_failing(monkeypatch, target, errno_value, lambda *_a, **_kw: True)

    with pytest.raises(RuntimeError, match=code):
        case.run(max_workers=max_workers)

    assert case.tasks_started() == 0
    _assert_run_over(case)


def test_a_forced_run_that_cannot_record_its_start_starts_no_task(case: _Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """DSK-006: the ``--force`` start time is written before any task."""
    case.run()
    _patch_once_failing(monkeypatch, "_refresh_case_started_at_for_force", errno.ENOSPC, lambda **_kw: True)
    before = case.tasks_started()

    with pytest.raises(RuntimeError, match="E_DISK_FULL"):
        case.run(force=True)

    assert case.tasks_started() == before


def test_a_skip_decision_that_cannot_be_written_back_starts_no_task(case: _Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """DSK-006: the status a skipped runner is rebuilt into is written before dispatch."""
    case.run()
    before = case.tasks_started()
    _patch_once_failing(monkeypatch, "update_runner_status", errno.ENOSPC, lambda **_kw: True)

    with pytest.raises(RuntimeError, match="E_DISK_FULL"):
        case.run()

    assert case.tasks_started() == before
    _assert_run_over(case)


@WORKERS
@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
def test_a_scope_that_cannot_be_published_before_the_first_task_starts_no_task(
    case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int, errno_value: int, code: str
) -> None:
    """DSK-011: the first publication of the write scope."""
    _patch_once_failing(monkeypatch, "rewrite_write_hosts", errno_value, lambda **_kw: True)

    with pytest.raises(RuntimeError, match=code):
        case.run(max_workers=max_workers)

    assert case.tasks_started() == 0
    _assert_run_over(case)


@WORKERS
@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
def test_a_scope_that_cannot_be_published_after_a_task_stops_submission_and_keeps_the_lock_scope(
    case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int, errno_value: int, code: str
) -> None:
    """DSK-011: the lock keeps the set published before, no store outside it is written, and the lock goes at the end."""
    published: list[list[str]] = []
    real = scheduler.rewrite_write_hosts

    def _publish(**kwargs: object) -> bool:
        if published:
            raise _raise(errno_value)
        published.append(list(kwargs["write_hosts"]))  # type: ignore[arg-type]
        return real(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(scheduler, "rewrite_write_hosts", _publish)

    with pytest.raises(RuntimeError, match=code):
        case.run(max_workers=max_workers)

    assert published == [list(HOSTS)]
    started = {path.name for path in case.ran_dir.iterdir()}
    assert started <= set(HOSTS), "only hosts inside the published scope were written"
    assert len(started) < len(HOSTS)
    _assert_run_over(case)


def _lose_log_entries(monkeypatch: pytest.MonkeyPatch, event_type: str) -> None:
    """Make the operation log fail to take ``event_type``, so the scheduler has to keep a warning in status.json."""
    real = scheduler.append_operation_entry

    def _append(**kwargs: object) -> str | None:
        if kwargs["event_type"] == event_type:
            return f"W_OPERATION_LOG_WRITE_FAILED: could not record {event_type}"
        return real(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(scheduler, "append_operation_entry", _append)


@WORKERS
@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
def test_a_warning_for_the_run_that_cannot_reach_status_json_stops_the_run_before_its_first_task(
    case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int, errno_value: int, code: str
) -> None:
    """DSK-005/006: the fallback append for a lost ``case_run_start`` entry is a write of status.json like any other."""
    _lose_log_entries(monkeypatch, "case_run_start")
    _patch_once_failing(monkeypatch, "append_case_warnings", errno_value, lambda **_kw: True)

    with pytest.raises(RuntimeError, match=code):
        case.run(max_workers=max_workers)

    assert case.tasks_started() == 0
    _assert_run_over(case)


@WORKERS
@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
def test_a_warning_for_a_task_that_cannot_reach_status_json_stops_submission(
    case: _Case, monkeypatch: pytest.MonkeyPatch, max_workers: int, errno_value: int, code: str
) -> None:
    """DSK-005: the fallback append for a lost ``task_run_finish`` entry stops the run; the result stays in ``_meta.json``."""
    _lose_log_entries(monkeypatch, "task_run_finish")
    _patch_once_failing(monkeypatch, "append_runner_warnings", errno_value, lambda **_kw: True)

    with pytest.raises(RuntimeError, match=code):
        case.run(max_workers=max_workers)

    assert case.tasks_started() < len(HOSTS)
    assert case.meta_status(HOSTS[0]) == "completed"
    _assert_run_over(case)


@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
def test_a_warning_appended_after_the_last_task_that_cannot_be_written_ends_the_run_as_stopped(
    case: _Case, monkeypatch: pytest.MonkeyPatch, errno_value: int, code: str
) -> None:
    """DSK-005: the warning about an unextracted disk image is written at the end of the run."""

    def _warn(**_kwargs: object) -> None:
        raise _raise(errno_value)

    monkeypatch.setattr(scheduler, "_warn_about_unextracted_disk_image", _warn)

    with pytest.raises(RuntimeError, match=code):
        case.run()

    assert case.tasks_started() == len(HOSTS)
    _assert_run_over(case)


CANCEL_OP = "op-cancel"


@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
def test_a_cancellation_whose_state_cannot_be_written_fails_instead_of_reporting_a_cancel(
    case: _Case, monkeypatch: pytest.MonkeyPatch, errno_value: int, code: str
) -> None:
    """DSK-005: a canceled run returns normally only when what it changed was recorded."""
    request_cancel(case_dir=case.case_dir, operation_id=CANCEL_OP, actor_username="tester")
    _patch_once_failing(monkeypatch, "update_runner_status", errno_value, lambda **kw: kw["update"].get("status") == "canceled")

    with pytest.raises(RuntimeError, match=code):
        case.run(operation_id=CANCEL_OP)

    assert case.tasks_started() == 0
    _assert_run_over(case)


@pytest.mark.parametrize(("errno_value", "code"), [FULL, OTHER])
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_cancellation_does_not_hide_a_stop_raised_while_a_task_ended(
    case: _Case,
    monkeypatch: pytest.MonkeyPatch,
    errno_value: int,
    code: str,
) -> None:
    """DSK-010: the marker of a canceled task cannot be updated; the run ends as stopped, not as canceled."""

    def _canceled(*_args: object, **_kwargs: object) -> None:
        request_cancel(case_dir=case.case_dir, operation_id=CANCEL_OP, actor_username="tester")
        msg = "E_CANCELED_DURING_TOOL_RUN: canceled"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.HayabusaRunner.run", _canceled)
    _patch_once_failing(monkeypatch, "_mark_runner_unfinished_in_meta", errno_value, lambda **kw: kw["status"] == "canceled")

    if errno_value == errno.ENOSPC:
        with pytest.raises(RuntimeError, match=code):
            case.run(operation_id=CANCEL_OP)
    else:
        # A marker write failing for another reason never stopped the run: it is still the cancellation.
        case.run(operation_id=CANCEL_OP)
