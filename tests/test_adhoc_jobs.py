# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Job states, worker start decisions and removal for ad-hoc jobs (docs/design/14-quality-and-ops.md AHM-008/015/022).

The clock is injected through the ``now`` parameters everywhere, so deadline edges and retention
origins are pinned rather than raced. The lock rules those tests sit inside are the real ones:
``file_lock`` is the same OS lock the worker and the accept side use, held here through the same
helpers.
"""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import rmtree

import pytest

from atoami.core import adhoc_jobs
from atoami.core.adhoc_jobs import (
    E_OPERATION_RECORD_INCOMPLETE,
    E_OPERATION_WORKER_EXITED_BEFORE_START,
    WorkerStart,
    accept_lock,
    accept_lock_path,
    adhoc_dir,
    adhoc_job_status,
    create_job,
    delete_job_dir,
    find_active_jobs,
    job_dir,
    job_json_path,
    job_lock_held,
    job_lock_path,
    purge_expired_jobs,
    purge_target_jobs,
    result_jsonl_path,
    update_job,
    worker_start_check,
)
from atoami.core.operation_log import operation_log_path
from atoami.runners import file_lock

CASE_ID = "IR-ADHOC-001"
ACTOR = "tester"
T0 = datetime(2026, 10, 21, 12, 0, 0, tzinfo=UTC)


def _case(tmp_path: Path) -> Path:
    case_dir = tmp_path / CASE_ID
    case_dir.mkdir()
    return case_dir


def _accept(
    case_dir: Path,
    operation_id: str,
    *,
    accepted_at: datetime = T0,
    host_id: str = "host-1",
    artifact_id: str = "art-1",
    operation: str = "adhoc_analysis",
) -> None:
    with accept_lock(case_dir):
        create_job(
            case_dir,
            operation_id=operation_id,
            host_id=host_id,
            artifact_id=artifact_id,
            operation=operation,
            tool="pslist",
            args=[],
            now=accepted_at,
        )


@contextmanager
def _worker_alive(case_dir: Path, operation_id: str):
    """Hold the job lock the way a live worker does; a no-wait try from here answers held=True."""
    with file_lock.exclusive(job_lock_path(case_dir, operation_id)):
        yield


def _start_worker(case_dir: Path, operation_id: str, *, now: datetime = T0) -> WorkerStart:
    with accept_lock(case_dir):
        return worker_start_check(case_dir, case_id=CASE_ID, operation_id=operation_id, actor_username=ACTOR, now=now)


def _status(case_dir: Path, operation_id: str, *, now: datetime = T0):
    with accept_lock(case_dir):
        return adhoc_job_status(case_dir, operation_id, now=now)


def _aborted_count(case_dir: Path, operation_id: str) -> int:
    log_path = operation_log_path(case_dir)
    if not log_path.exists():
        return 0
    with closing(sqlite3.connect(log_path)) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM operation_entries WHERE event_type = 'operation_aborted' AND operation_id = ?", (operation_id,)
        ).fetchone()[0]


class TestStates:
    """AHM-008: the states that ``job.json`` and the job lock decide, and their answers to ``get_operation_status``."""

    def test_just_accepted_is_pending_and_answered_accepted(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        with accept_lock(case_dir):
            status = adhoc_job_status(case_dir, "op-1", now=T0 + timedelta(seconds=59))
        assert status.state == "accepted"
        assert status.error_code is None

    def test_deadline_boundary_is_inclusive(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        with accept_lock(case_dir):
            assert adhoc_job_status(case_dir, "op-1", now=T0 + timedelta(seconds=60)).state == "accepted"
            overdue = adhoc_job_status(case_dir, "op-1", now=T0 + timedelta(seconds=61))
        assert overdue.state == "failed"
        assert overdue.error_code == E_OPERATION_WORKER_EXITED_BEFORE_START

    def test_started_and_alive_is_running(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        with _worker_alive(case_dir, "op-1"), accept_lock(case_dir):
            assert worker_start_check(case_dir, case_id=CASE_ID, operation_id="op-1", actor_username=ACTOR, now=T0) is WorkerStart.STARTED
            status = adhoc_job_status(case_dir, "op-1", now=T0 + timedelta(seconds=1))
        assert status.state == "running"

    def test_started_and_dead_without_finish_is_indeterminate(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        assert _start_worker(case_dir, "op-1") is WorkerStart.STARTED
        status = _status(case_dir, "op-1", now=T0 + timedelta(seconds=1))
        assert status.state == "indeterminate"
        assert status.error_code == E_OPERATION_RECORD_INCOMPLETE

    def test_abandoned_is_failed(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        assert _start_worker(case_dir, "op-1", now=T0 + timedelta(seconds=61)) is WorkerStart.ABANDONED
        status = _status(case_dir, "op-1", now=T0 + timedelta(seconds=62))
        assert status.state == "failed"
        assert status.error_code == E_OPERATION_WORKER_EXITED_BEFORE_START

    def test_missing_job_directory_is_indeterminate(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        rmtree(job_dir(case_dir, "op-1"))
        status = _status(case_dir, "op-1")
        assert status.state == "indeterminate"
        assert status.error_code == E_OPERATION_RECORD_INCOMPLETE

    def test_started_right_before_the_deadline_is_not_answered_expired(self, tmp_path):
        """AHM-008: worker writes ``started_at`` at the last moment; the query judges after the deadline anyway."""
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        with _worker_alive(case_dir, "op-1"), accept_lock(case_dir):
            assert (
                worker_start_check(case_dir, case_id=CASE_ID, operation_id="op-1", actor_username=ACTOR, now=T0 + timedelta(seconds=59))
                is WorkerStart.STARTED
            )
            status = adhoc_job_status(case_dir, "op-1", now=T0 + timedelta(seconds=61))
        assert status.state == "running"

    def test_job_lock_held_answers_held_only_while_locked(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        with _worker_alive(case_dir, "op-1"):
            assert job_lock_held(case_dir, "op-1")
        assert not job_lock_held(case_dir, "op-1")

    def test_active_jobs_cover_pending_and_running(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-pending", accepted_at=T0 + timedelta(seconds=50))
        _accept(case_dir, "op-running", accepted_at=T0)
        _accept(case_dir, "op-expired", accepted_at=T0 - timedelta(seconds=61))
        _accept(case_dir, "op-finished", accepted_at=T0)
        assert _start_worker(case_dir, "op-running") is WorkerStart.STARTED
        assert _start_worker(case_dir, "op-finished") is WorkerStart.STARTED
        with _worker_alive(case_dir, "op-running"), accept_lock(case_dir):
            assert find_active_jobs(case_dir, now=T0 + timedelta(seconds=1)) == ["op-pending", "op-running"]
            assert find_active_jobs(case_dir, host_id="host-9", now=T0) == []


class TestWorkerStart:
    """AHM-022: a worker that wakes up too late starts neither, and leaves ``operation_aborted`` exactly once."""

    def test_worker_past_the_deadline_abandons_without_duplicates(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        assert _start_worker(case_dir, "op-1", now=T0 + timedelta(seconds=61)) is WorkerStart.ABANDONED
        assert _start_worker(case_dir, "op-1", now=T0 + timedelta(seconds=62)) is WorkerStart.ABANDONED
        assert _aborted_count(case_dir, "op-1") == 1

    def test_worker_after_the_deleting_side_expired_its_job_starts_nothing(self, tmp_path):
        """The worker holds the job lock while it waits; whichever way the removal went, it starts neither.

        Linux lets the removal clear the directory around the open ``job.lock`` and the worker
        finds it gone; Windows refuses the removal at the locked file -- and since ``rmtree`` is
        not atomic, possibly only after taking ``job.json`` with it. The worker there finds the
        ``abandoned_at`` the deleting side wrote or an emptied directory, and starts nothing
        either way, with one ``operation_aborted`` left behind.
        """
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1", accepted_at=T0 - timedelta(seconds=120))
        with _worker_alive(case_dir, "op-1"), accept_lock(case_dir):
            deleted = delete_job_dir(case_dir, case_id=CASE_ID, operation_id="op-1", actor_username=ACTOR, now=T0)
        if sys.platform == "win32":
            assert not deleted
            assert job_dir(case_dir, "op-1").exists()
            assert _start_worker(case_dir, "op-1", now=T0 + timedelta(seconds=1)) in {WorkerStart.GONE, WorkerStart.ABANDONED}
        else:
            assert deleted
            assert not job_dir(case_dir, "op-1").exists()
            assert _start_worker(case_dir, "op-1", now=T0 + timedelta(seconds=1)) is WorkerStart.GONE
        assert _aborted_count(case_dir, "op-1") == 1

    def test_worker_of_an_absent_job_starts_nothing(self, tmp_path):
        case_dir = _case(tmp_path)
        assert _start_worker(case_dir, "op-ghost") is WorkerStart.GONE
        assert _aborted_count(case_dir, "op-ghost") == 0

    def test_worker_of_a_started_job_restarts_nothing(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        with _worker_alive(case_dir, "op-1"), accept_lock(case_dir):
            assert worker_start_check(case_dir, case_id=CASE_ID, operation_id="op-1", actor_username=ACTOR, now=T0) is WorkerStart.STARTED
            first_started_at = update_job(case_dir, "op-1")["started_at"]
            assert (
                worker_start_check(case_dir, case_id=CASE_ID, operation_id="op-1", actor_username=ACTOR, now=T0 + timedelta(seconds=1))
                is WorkerStart.STARTED
            )
            assert update_job(case_dir, "op-1")["started_at"] == first_started_at


class TestRetention:
    """AHM-015: only jobs past retention and not active lose their directory; origins follow 09章."""

    def test_only_expired_directories_go(self, tmp_path):
        """AHM-015: a finished job keeps its directory however long ago it finished; only a job that never started goes."""
        case_dir = _case(tmp_path)
        long_ago = T0 - timedelta(days=100)
        _accept(case_dir, "op-finished-old", accepted_at=long_ago)
        assert _start_worker(case_dir, "op-finished-old", now=long_ago) is WorkerStart.STARTED
        with accept_lock(case_dir):
            update_job(case_dir, "op-finished-old", finished_at=long_ago)
        _accept(case_dir, "op-running-old", accepted_at=long_ago)
        assert _start_worker(case_dir, "op-running-old", now=long_ago) is WorkerStart.STARTED
        _accept(case_dir, "op-expired", accepted_at=T0 - timedelta(hours=2))
        _accept(case_dir, "op-pending", accepted_at=T0)
        with _worker_alive(case_dir, "op-running-old"):
            purge_expired_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, now=T0)
        assert job_dir(case_dir, "op-finished-old").exists()
        assert job_dir(case_dir, "op-running-old").exists()
        assert job_dir(case_dir, "op-pending").exists()
        assert not job_dir(case_dir, "op-expired").exists()

    def test_expired_never_started_is_recorded_before_it_goes(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1", accepted_at=T0 - timedelta(hours=25))
        purge_expired_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, now=T0)
        assert not job_dir(case_dir, "op-1").exists()
        assert _aborted_count(case_dir, "op-1") == 1

    def test_a_write_failure_leaves_the_job_and_the_caller_alive(self, tmp_path, monkeypatch):
        """AHM-015: the expiry sweep must not fail the acceptance it serves, so an unwriteable job.json is left, not raised."""
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1", accepted_at=T0 - timedelta(hours=25))

        def refuse(path, data):  # noqa: ANN001, ARG001 -- stands in for atomic_write_json
            msg = "simulated disk full"
            raise PermissionError(msg)

        monkeypatch.setattr(adhoc_jobs, "atomic_write_json", refuse)
        purge_expired_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, now=T0)
        assert job_dir(case_dir, "op-1").exists()

    def test_a_refused_lock_sweeps_nothing_and_returns_cleanly(self, tmp_path, monkeypatch):
        """AHM-015: the sweep may not decide the outcome of its acceptance even when the accept lock itself refuses."""
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1", accepted_at=T0 - timedelta(hours=25))

        def refuse(*args: object, **kwargs: object) -> None:  # noqa: ARG001 -- stands in for file_lock.exclusive
            msg = "simulated EACCES on accept.lock"
            raise PermissionError(msg)

        monkeypatch.setattr(file_lock, "exclusive", refuse)
        purge_expired_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, now=T0)
        assert job_dir(case_dir, "op-1").exists()

    def test_whole_case_purge_removes_leftovers_without_job_json(self, tmp_path):
        case_dir = _case(tmp_path)
        job_dir(case_dir, "op-remnant").mkdir(parents=True)
        with accept_lock(case_dir):
            result = purge_target_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, now=T0)
        assert result.active == []
        assert result.undeleted == []
        assert not job_dir(case_dir, "op-remnant").exists()


class TestDeletingOperations:
    """The deleting operations' step 2: refuse over active jobs, remove the rest of the target."""

    def test_scoped_purge_touches_only_the_target(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-old", accepted_at=T0 - timedelta(seconds=120))
        _accept(case_dir, "op-1", host_id="host-1", artifact_id="art-2")
        _accept(case_dir, "op-2", host_id="host-2", artifact_id="art-1")
        with accept_lock(case_dir):
            result = purge_target_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, host_id="host-1", artifact_id="art-1", now=T0)
        assert result.active == []
        assert result.undeleted == []
        assert not job_dir(case_dir, "op-old").exists()
        assert job_dir(case_dir, "op-1").exists()
        assert job_dir(case_dir, "op-2").exists()

    def test_active_job_in_scope_blocks_and_stays(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-running")
        assert _start_worker(case_dir, "op-running") is WorkerStart.STARTED
        with _worker_alive(case_dir, "op-running"), accept_lock(case_dir):
            result = purge_target_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, host_id="host-1", now=T0)
        assert result.active == ["op-running"]
        assert job_dir(case_dir, "op-running").exists()
        assert _aborted_count(case_dir, "op-running") == 0

    def test_refused_purge_leaves_the_finished_jobs_it_scanned(self, tmp_path):
        """One active job refuses the whole purge, and the refusal takes none of the target's finished jobs with it."""
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-expired", accepted_at=T0 - timedelta(seconds=120))
        _accept(case_dir, "op-running", accepted_at=T0)
        assert _start_worker(case_dir, "op-running") is WorkerStart.STARTED
        with _worker_alive(case_dir, "op-running"), accept_lock(case_dir):
            result = purge_target_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, host_id="host-1", artifact_id="art-1", now=T0)
        assert result.active == ["op-running"]
        assert result.undeleted == []
        assert job_dir(case_dir, "op-expired").exists()
        assert job_dir(case_dir, "op-running").exists()
        assert _aborted_count(case_dir, "op-expired") == 0

    def test_a_job_that_cannot_be_expired_is_reported_undeleted(self, tmp_path, monkeypatch):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1", accepted_at=T0 - timedelta(seconds=120))

        def refuse(path, data):  # noqa: ANN001, ARG001 -- stands in for atomic_write_json
            msg = "simulated disk full"
            raise PermissionError(msg)

        monkeypatch.setattr(adhoc_jobs, "atomic_write_json", refuse)
        with accept_lock(case_dir):
            result = purge_target_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, now=T0)
        assert result.undeleted == ["op-1"]
        assert job_dir(case_dir, "op-1").exists()


class TestPathBoundary:
    """``operation_id`` names one job directory under ``adhoc/`` and nothing outside it."""

    @pytest.mark.parametrize("operation_id", [".", ".."])
    def test_helpers_refuse_bare_directory_elements(self, tmp_path, operation_id):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1")
        for helper in (job_dir, job_json_path, job_lock_path, result_jsonl_path):
            with pytest.raises(ValueError, match="directory name"):
                helper(case_dir, operation_id)
        with accept_lock(case_dir), pytest.raises(ValueError, match="directory name"):
            delete_job_dir(case_dir, case_id=CASE_ID, operation_id=operation_id, actor_username=ACTOR, now=T0)
        assert job_dir(case_dir, "op-1").exists()
        assert accept_lock_path(case_dir).exists()
        assert adhoc_dir(case_dir).exists()

    def test_accept_lock_does_not_recreate_a_deleted_case(self, tmp_path):
        """A late acceptance or delayed worker arriving at a deleted case must not re-grow it (AHM-021)."""
        case_dir = tmp_path / CASE_ID
        with pytest.raises(FileNotFoundError), accept_lock(case_dir):
            pass
        assert not case_dir.exists()

    def test_dry_run_reports_without_touching(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-expired", accepted_at=T0 - timedelta(seconds=120))
        with accept_lock(case_dir):
            result = purge_target_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, dry_run=True, now=T0)
        assert result.active == []
        assert job_dir(case_dir, "op-expired").exists()
        assert _aborted_count(case_dir, "op-expired") == 0


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to delete a directory whose job.lock is still open")
class TestWindowsLockedDirectory:
    """AHM-015: on Windows the delayed worker's open job.lock fails the removal; the directory stays for the next occasion."""

    def test_open_job_lock_keeps_the_directory_for_the_next_occasion(self, tmp_path):
        case_dir = _case(tmp_path)
        _accept(case_dir, "op-1", accepted_at=T0 - timedelta(hours=25))
        with _worker_alive(case_dir, "op-1"):
            purge_expired_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, now=T0)
        assert job_dir(case_dir, "op-1").exists()
        assert _aborted_count(case_dir, "op-1") == 1
        purge_expired_jobs(case_dir, case_id=CASE_ID, actor_username=ACTOR, now=T0 + timedelta(hours=25))
        assert not job_dir(case_dir, "op-1").exists()
