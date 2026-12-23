# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Deleting operations and the ad-hoc jobs they would orphan (docs/design/14-quality-and-ops.md AHM-010/015/016/021).

The deleting commands sweep the target's jobs inside the case lock and refuse what cannot go
(docs/design/07-job-scheduler.md「削除する操作との排他」); ``run`` / ``reanalyze`` sweep by the
retention each job stores (「保持期限」). Jobs arrive through the ``atoami.core.adhoc_jobs``
API directly -- the commands under test read the same fields the acceptance wrote them from --
and their age arrives through the ``now`` parameters, so only the states pinned here decide the outcomes.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from atoami.cli import main
from atoami.config import RuntimeConfig, load_runtime_config
from atoami.core.adhoc_jobs import (
    accept_lock,
    create_job,
    job_dir,
    job_lock_path,
    read_job,
    result_jsonl_path,
    update_job,
)
from atoami.core.case import CaseManifest
from atoami.core.operation_log import has_operation_entry
from atoami.core.run_lock import case_run_lock
from atoami.core.scheduler import run_case_schedule
from atoami.runners import file_lock

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE_ID = "IR-AHM-DEL"


def _runtime_config() -> RuntimeConfig:
    """The shipped mapping, so the run sees its ``memory_dir`` artifact as supported (5章)."""
    return load_runtime_config(REPO_ROOT / "config" / "config.yaml")


HOST_ID = "host-1"


def _memory_case(tmp_path: Path) -> tuple[Path, Path]:
    """A real case, built through the CLI, with one host and one ``memory_dir`` artifact."""
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--name", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
    _add_memory(tmp_path, cases_dir, "memory_dir-001")
    return cases_dir, cases_dir / CASE_ID


def _add_memory(tmp_path: Path, cases_dir: Path, artifact_id: str, *, host_id: str = HOST_ID) -> Path:
    source = tmp_path / f"{artifact_id}-src"
    source.mkdir()
    (source / "memory.raw").write_bytes(b"memory-bytes")
    rc = main(
        [
            "add-artifact",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            host_id,
            "--type",
            "memory_dir",
            "--path",
            str(source),
            "--artifact-id",
            artifact_id,
        ]
    )
    assert rc == 0
    return source


def _accept(
    case_dir: Path,
    operation_id: str,
    *,
    host_id: str = HOST_ID,
    artifact_id: str = "memory_dir-001",
    age: timedelta = timedelta(0),
    operation: str = "adhoc_analysis",
) -> None:
    """Publish a job the way acceptance does; ``age`` is how long ago it was accepted."""
    with accept_lock(case_dir):
        create_job(
            case_dir,
            operation_id=operation_id,
            host_id=host_id,
            artifact_id=artifact_id,
            operation=operation,
            tool="pslist",
            args={},
            now=datetime.now(UTC) - age,
        )


def _finish(case_dir: Path, operation_id: str, *, at: datetime | None = None) -> None:
    with accept_lock(case_dir):
        moment = at or datetime.now(UTC)
        update_job(case_dir, operation_id, started_at=moment - timedelta(seconds=5), finished_at=moment)


def _start(case_dir: Path, operation_id: str) -> None:
    with accept_lock(case_dir):
        update_job(case_dir, operation_id, started_at=datetime.now(UTC))


@contextlib.contextmanager
def _worker_alive(case_dir: Path, operation_id: str):
    """Hold the job lock the way a live worker does, across whatever the test asks the CLI to do."""
    with file_lock.exclusive(job_lock_path(case_dir, operation_id)):
        yield


def _delete_artifact(cases_dir: Path, *, dry_run: bool = False) -> int:
    argv = ["delete-artifact", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--artifact-id", "memory_dir-001"]
    return main([*argv, "--dry-run"] if dry_run else [*argv, "--confirm"])


def _snapshot(case_dir: Path, operation_id: str) -> dict[str, bytes]:
    root = job_dir(case_dir, operation_id)
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*"))}


def _unconfirmed(command: str, tmp_path: Path, cases_dir: Path) -> list[str]:
    base = [command, "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]
    if command == "delete-case":
        return base
    base += ["--host-id", HOST_ID]
    if command in {"delete-artifact", "replace-artifact"}:
        base += ["--artifact-id", "memory_dir-001"]
    if command == "replace-artifact":
        replacement = tmp_path / "replacement"
        replacement.mkdir(exist_ok=True)
        (replacement / "memory.raw").write_bytes(b"other-bytes")
        base += ["--path", str(replacement)]
    return base


def _manifest(case_dir: Path) -> CaseManifest:
    return CaseManifest.model_validate(yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8")))


def _artifact_ids(case_dir: Path) -> list[str]:
    manifest = _manifest(case_dir)
    host = next(entry for entry in manifest.hosts if entry.host_id == HOST_ID)
    return [artifact.artifact_id for artifact in host.artifacts]


class TestDeleteSideExclusion:
    """AHM-016/021: the deleting commands take their target's jobs with them, or refuse all of it."""

    def test_a_job_published_a_moment_ago_refuses_the_deletion(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """AHM-021: a deletion landing right after acceptance -- the job is active before its worker ever speaks."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-pending")

        assert _delete_artifact(cases_dir) == 1
        err = capsys.readouterr().err
        assert "E_STATE_CONFLICT_RUNNING" in err
        assert "op-pending" in err
        assert job_dir(case_dir, "op-pending").exists()
        assert _artifact_ids(case_dir) == ["memory_dir-001"]

    def test_the_worker_holding_its_job_lock_refuses_the_deletion(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-running")
        _start(case_dir, "op-running")

        with _worker_alive(case_dir, "op-running"):
            assert _delete_artifact(cases_dir) == 1
        err = capsys.readouterr().err
        assert "E_STATE_CONFLICT_RUNNING" in err
        assert "op-running" in err
        assert _artifact_ids(case_dir) == ["memory_dir-001"]

    def test_finished_and_expired_jobs_go_with_the_artifact(self, tmp_path: Path) -> None:
        """AHM-016: the sweep takes the finished and the expired, and the log keeps the abandonment."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-finished")
        _finish(case_dir, "op-finished")
        _accept(case_dir, "op-expired", age=timedelta(hours=2))

        assert _delete_artifact(cases_dir) == 0
        assert not job_dir(case_dir, "op-finished").exists()
        assert not job_dir(case_dir, "op-expired").exists()
        assert _artifact_ids(case_dir) == []
        assert has_operation_entry(case_dir=case_dir, event_type="operation_aborted", result_status="failed", operation_id="op-expired")

    def test_dry_run_refuses_on_an_active_job_and_removes_nothing(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-pending")
        _accept(case_dir, "op-finished")
        _finish(case_dir, "op-finished")

        assert _delete_artifact(cases_dir, dry_run=True) == 1
        assert "E_STATE_CONFLICT_RUNNING" in capsys.readouterr().err
        assert job_dir(case_dir, "op-pending").exists()
        assert job_dir(case_dir, "op-finished").exists()
        assert _artifact_ids(case_dir) == ["memory_dir-001"]

    def test_dry_run_reports_a_sweepable_field_and_keeps_the_job(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-finished")
        _finish(case_dir, "op-finished")

        assert _delete_artifact(cases_dir, dry_run=True) == 0
        assert "would_delete_count" in capsys.readouterr().out
        assert job_dir(case_dir, "op-finished").exists()

    @pytest.mark.parametrize("command", ["delete-artifact", "replace-artifact", "delete-host", "delete-case"])
    def test_a_request_refused_for_want_of_confirmation_touches_no_job(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
    ) -> None:
        """The sweep is the deletion's own work: a request without --confirm must leave jobs and logs exactly as they were."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-finished")
        _finish(case_dir, "op-finished")
        result_jsonl_path(case_dir, "op-finished").write_text('{"Row":1}\n', encoding="utf-8")
        _accept(case_dir, "op-expired", age=timedelta(hours=2))
        before = {op: _snapshot(case_dir, op) for op in ("op-finished", "op-expired")}

        assert main(_unconfirmed(command, tmp_path, cases_dir)) == 1
        assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
        for op, snapshot in before.items():
            assert _snapshot(case_dir, op) == snapshot
            assert not has_operation_entry(case_dir=case_dir, event_type="operation_aborted", result_status="failed", operation_id=op)

    def test_delete_host_refuses_on_a_job_beneath_any_of_its_artifacts(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        _add_memory(tmp_path, cases_dir, "memory_dir-002")
        _accept(case_dir, "op-finished", artifact_id="memory_dir-001")
        _finish(case_dir, "op-finished")
        _accept(case_dir, "op-pending", artifact_id="memory_dir-002")

        assert main(["delete-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--confirm"]) == 1
        assert "E_STATE_CONFLICT_RUNNING" in capsys.readouterr().err
        assert job_dir(case_dir, "op-finished").exists()

    def test_delete_host_sweeps_every_job_under_it_and_spares_the_other_host(self, tmp_path: Path) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "host-2", "--os", "windows"]) == 0
        _accept(case_dir, "op-h1", age=timedelta(hours=2))
        _accept(case_dir, "op-h2", host_id="host-2", age=timedelta(hours=2))

        assert main(["delete-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--confirm"]) == 0
        assert not job_dir(case_dir, "op-h1").exists()
        assert job_dir(case_dir, "op-h2").exists()

    def test_delete_case_refuses_on_an_active_job_and_leaves_the_case(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-pending", artifact_id="memory_dir-002")  # an id the manifest no longer names: the whole-case sweep names it

        assert main(["delete-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--confirm"]) == 1
        assert "E_STATE_CONFLICT_RUNNING" in capsys.readouterr().err
        assert case_dir.exists()

    def test_delete_case_sweeps_the_case_before_the_directory_goes(self, tmp_path: Path) -> None:
        """AHM-016: the expired job is gone from the withdrawn tree, its abandonment stays in the kept log."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-expired", age=timedelta(hours=2))

        assert main(["delete-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--confirm"]) == 0
        assert not case_dir.exists()
        assert list(cases_dir.rglob("op-expired")) == []

    def test_replace_artifact_refuses_on_an_active_job_and_keeps_the_definition(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-pending")
        replacement = tmp_path / "replacement"
        replacement.mkdir()
        (replacement / "memory.raw").write_bytes(b"other-bytes")

        assert (
            main(
                [
                    "replace-artifact",
                    "--case-id",
                    CASE_ID,
                    "--cases-dir",
                    str(cases_dir),
                    "--host-id",
                    HOST_ID,
                    "--artifact-id",
                    "memory_dir-001",
                    "--path",
                    str(replacement),
                    "--confirm",
                ]
            )
            == 1
        )
        err = capsys.readouterr().err
        assert "E_STATE_CONFLICT_RUNNING" in err
        assert "op-pending" in err
        manifest = _manifest(case_dir)
        artifact = next(entry for entry in manifest.hosts[0].artifacts if entry.artifact_id == "memory_dir-001")
        assert artifact.path.name == "memory_dir-001-src"
        assert job_dir(case_dir, "op-pending").exists()

    def test_replace_artifact_sweeps_the_jobs_of_the_replaced_artifact(self, tmp_path: Path) -> None:
        """The job answered for the old input; a replacement invalidates it the same way a deletion does."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-finished")
        _finish(case_dir, "op-finished")
        replacement = tmp_path / "replacement"
        replacement.mkdir()
        (replacement / "memory.raw").write_bytes(b"other-bytes")

        assert (
            main(
                [
                    "replace-artifact",
                    "--case-id",
                    CASE_ID,
                    "--cases-dir",
                    str(cases_dir),
                    "--host-id",
                    HOST_ID,
                    "--artifact-id",
                    "memory_dir-001",
                    "--path",
                    str(replacement),
                    "--confirm",
                ]
            )
            == 0
        )
        assert not job_dir(case_dir, "op-finished").exists()


class TestRunSideSweep:
    """AHM-010/015: the run sweeps the expired by the hours stored in them, and nothing else touches it."""

    @staticmethod
    def _run(case_dir: Path) -> bool:
        return run_case_schedule(
            case_id=CASE_ID,
            case_dir=case_dir,
            case_manifest=_manifest(case_dir),
            capability_mapping=_runtime_config(),
            export_normalized_json=False,
            resolved_runnable_tasks=[],
            resolved_skipped_tasks=[],
            operation_id="op-run",
        )

    def test_the_run_leaves_every_job_directory_alone(self, tmp_path: Path) -> None:
        """AHM-015/010: a run touches no job directory, however old; the run itself is unaffected."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-expired", age=timedelta(hours=2))
        _accept(case_dir, "op-running", age=timedelta(hours=2))
        _start(case_dir, "op-running")
        _accept(case_dir, "op-fresh", age=timedelta(days=30))
        _finish(case_dir, "op-fresh")

        with _worker_alive(case_dir, "op-running"):
            assert self._run(case_dir) is False

        assert job_dir(case_dir, "op-expired").exists()
        assert job_dir(case_dir, "op-running").exists()
        assert job_dir(case_dir, "op-fresh").exists()


class TestPipelineOperationsAroundARunningJob:
    """AHM-010: a Volatility job takes no run lock, so what changes the case goes ahead while its worker lives."""

    def test_add_artifact_goes_ahead_while_a_job_runs(self, tmp_path: Path) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-live")
        _start(case_dir, "op-live")

        with _worker_alive(case_dir, "op-live"):
            _add_memory(tmp_path, cases_dir, "memory_dir-002")

        assert job_dir(case_dir, "op-live").exists()
        job = read_job(case_dir, "op-live")
        assert job["started_at"] is not None
        assert "abandoned_at" not in job


class TestDeleteAdhocJob:
    """AJC-011, AJC-012, AJC-013: ``delete-adhoc-job`` refuses what it must, deletes the rest, and needs no case run lock."""

    @staticmethod
    def _delete(cases_dir: Path, *operation_ids: str, confirm: bool = True, dry_run: bool = False) -> int:
        argv = ["delete-adhoc-job", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]
        for operation_id in operation_ids:
            argv += ["--operation-id", operation_id]
        return main([*argv, *(["--confirm"] if confirm else []), *(["--dry-run"] if dry_run else [])])

    def test_active_jobs_are_refused_and_nothing_is_removed(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """AJC-011: a waiting and a running job, alone or with a finished one, leave every directory in place."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-waiting")
        _accept(case_dir, "op-running")
        _start(case_dir, "op-running")
        _accept(case_dir, "op-done", age=timedelta(minutes=5))
        _start(case_dir, "op-done")
        _finish(case_dir, "op-done")

        with _worker_alive(case_dir, "op-running"):
            assert self._delete(cases_dir, "op-waiting") == 1
            assert self._delete(cases_dir, "op-running") == 1
            assert self._delete(cases_dir, "op-done", "op-running") == 1
        assert "E_STATE_CONFLICT_RUNNING" in capsys.readouterr().err
        for name in ("op-waiting", "op-running", "op-done"):
            assert job_dir(case_dir, name).exists()

    def test_an_unknown_job_and_a_missing_confirmation_are_refused(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """AJC-011: no directory for the id is E_INPUT_NOT_FOUND, and no --confirm removes nothing."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-done", age=timedelta(minutes=5))
        _start(case_dir, "op-done")
        _finish(case_dir, "op-done")

        assert self._delete(cases_dir, "op-done", "op-nope") == 1
        assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err
        assert self._delete(cases_dir, "op-done", confirm=False) == 1
        assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
        assert job_dir(case_dir, "op-done").exists()
        assert not has_operation_entry(case_dir=case_dir, event_type="adhoc_job_delete", result_status="success", operation_id="op-done")

    def test_a_dry_run_reports_and_removes_nothing(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-done", age=timedelta(minutes=5))
        _start(case_dir, "op-done")
        _finish(case_dir, "op-done")

        assert self._delete(cases_dir, "op-done", confirm=False, dry_run=True) == 0
        assert "op-done" in capsys.readouterr().out
        assert job_dir(case_dir, "op-done").exists()

    def test_a_derivation_job_goes_without_touching_the_case_definition(self, tmp_path: Path) -> None:
        """AJC-012: only the job directory is removed; case.yaml is as it was."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-dump", age=timedelta(minutes=5), operation="adhoc_derivation")
        _start(case_dir, "op-dump")
        _finish(case_dir, "op-dump")
        before = (case_dir / "case.yaml").read_bytes()

        assert self._delete(cases_dir, "op-dump") == 0

        assert not job_dir(case_dir, "op-dump").exists()
        assert (case_dir / "case.yaml").read_bytes() == before

    def test_it_runs_while_the_case_run_lock_is_held(self, tmp_path: Path) -> None:
        """AJC-013: no case run lock is taken, so a running analysis or extraction does not refuse it."""
        cases_dir, case_dir = _memory_case(tmp_path)
        _accept(case_dir, "op-done", age=timedelta(minutes=5))
        _start(case_dir, "op-done")
        _finish(case_dir, "op-done")

        with case_run_lock(
            case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="op-run", actor_username="tester", write_hosts=[HOST_ID]
        ):
            assert self._delete(cases_dir, "op-done") == 0
        assert not job_dir(case_dir, "op-done").exists()
