# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``status``'s ad-hoc job section and ``cancel --operation-id`` (docs/design/14-quality-and-ops.md ACL-001..007).

The jobs are written the way acceptance and the worker write them, and a live worker is a held job lock.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from atoami.cli import case_commands, main
from atoami.core import adhoc_cancel, adhoc_jobs, run_lock
from atoami.core.operation_control import cancel_request_path, is_cancel_requested
from atoami.core.operation_log import append_operation_accepted, append_operation_entry, read_operation_entries
from atoami.mcp.errors import ToolFailure
from atoami.mcp.operations import CANCEL_ANALYSIS_TOOL
from atoami.runners import file_lock
from tests.mcp_harness import make_context

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

CASE_ID = "IR-ACL-001"
OPERATION = "adhoc_analysis"


def _case(tmp_path: Path) -> Path:
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    return cases_dir / CASE_ID


def _cli(case_dir: Path, command: str, *extra: str) -> int:
    return main([command, "--case-id", CASE_ID, "--cases-dir", str(case_dir.parent), *extra])


def _job(case_dir: Path, operation_id: str, *, age_seconds: float = 1, **fields: object) -> None:
    """Accept a job; ``fields`` are what the worker adds to ``job.json`` later."""
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.create_job(
            case_dir,
            operation_id=operation_id,
            host_id="mem01",
            artifact_id="mem",
            operation=OPERATION,
            tool="windows.mftscan.MFTScan",
            args={},
            now=datetime.now(UTC) - timedelta(seconds=age_seconds),
        )
        if fields:
            adhoc_jobs.update_job(case_dir, operation_id, **fields)
    append_operation_accepted(
        case_dir=case_dir, case_id=CASE_ID, operation=OPERATION, operation_id=operation_id, actor_username="alice", host_id="mem01", artifact_id="mem"
    )


@contextmanager
def _running(case_dir: Path, operation_id: str) -> Iterator[None]:
    """A started job whose worker is alive for the block."""
    _job(case_dir, operation_id, age_seconds=120, started_at=datetime.now(UTC))
    with file_lock.exclusive(adhoc_jobs.job_lock_path(case_dir, operation_id)):
        yield


def _finish(case_dir: Path, operation_id: str, *, result_status: str = "success", error_code: str | None = None) -> None:
    append_operation_entry(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type=f"{OPERATION}_finish",
        result_status=result_status,
        actor_username="alice",
        actor_origin="mcp_stdio",
        operation_id=operation_id,
        host_id="mem01",
        artifact_id="mem",
        error_code=error_code,
        retryable=None if error_code is None else False,
    )


def _status_json(case_dir: Path, capsys: pytest.CaptureFixture[str]) -> tuple[dict, str]:
    capsys.readouterr()
    assert _cli(case_dir, "status", "--json") == 0
    out, err = capsys.readouterr()
    return json.loads(out), err


def _status_table(case_dir: Path, capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    assert _cli(case_dir, "status") == 0
    return capsys.readouterr().out


def _when_waiting(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    """Run ``action`` once, at the CLI's first poll of its wait."""
    pending = [action]
    monkeypatch.setattr(case_commands.time, "sleep", lambda _seconds: pending.pop()() if pending else None)


def _cancel_entries(case_dir: Path, operation_id: str) -> list[object]:
    return [entry for entry in read_operation_entries(case_dir, operation_id) if entry.event_type == "case_cancel"]


def test_status_lists_the_waiting_and_running_jobs_oldest_first(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """ACL-001."""
    case_dir = _case(tmp_path)
    before = _status_table(case_dir, capsys)
    with _running(case_dir, "b-running"):
        _job(case_dir, "a-accepted")
        _job(case_dir, "c-ended", started_at=datetime.now(UTC))
        _job(case_dir, "d-expired", age_seconds=adhoc_jobs.START_DEADLINE_SECONDS + 5)
        with _running(case_dir, "e-finishing"):
            with adhoc_jobs.accept_lock(case_dir):
                adhoc_jobs.update_job(case_dir, "e-finishing", finished_at=datetime.now(UTC))
            asked_from = datetime.now(UTC)
            table = _status_table(case_dir, capsys)
            asked_until = datetime.now(UTC)
            document, err = _status_json(case_dir, capsys)

    assert err == ""
    assert [(job["operation_id"], job["state"]) for job in document["adhoc_jobs"]] == [("b-running", "running"), ("a-accepted", "accepted")]
    assert set(document["adhoc_jobs"][0]) == {"operation_id", "operation", "tool", "host_id", "artifact_id", "state", "accepted_at"}
    lines = table.splitlines()
    header = lines.index("Active ad-hoc jobs (2)")
    assert lines[header - 1] == ""
    assert lines[header - 2].startswith("Tasks ")
    assert lines[header + 1].split() == ["OPERATION", "ID", "STATE", "HOST", "ARTIFACT", "TOOL", "ACCEPTED", "ELAPSED"]
    assert lines[header + 2].split()[:5] == ["b-running", "running", "mem01", "mem", "windows.mftscan.MFTScan"]
    # ELAPSED counts from acceptance, up to whenever the table was made: the job was accepted 120 s before it started.
    minutes, seconds = re.fullmatch(r"(\d+)m (\d{2})s", " ".join(lines[header + 2].split()[-2:])).groups()
    accepted = datetime.fromisoformat(document["adhoc_jobs"][0]["accepted_at"])
    assert int((asked_from - accepted).total_seconds()) <= int(minutes) * 60 + int(seconds) <= int((asked_until - accepted).total_seconds())
    assert int(minutes) >= 2
    assert lines[header + 4] == f"  Stop one with: atoami cancel --case-id {CASE_ID} --operation-id <OPERATION ID>"
    assert lines[: header - 1] + lines[header + 5 :] == before.splitlines()
    status_json = case_dir / "status.json"
    assert not status_json.exists() or "adhoc_jobs" not in status_json.read_text("utf-8")


def test_status_of_a_case_without_jobs_is_unchanged_and_creates_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """ACL-002, ACL-003."""
    case_dir = _case(tmp_path)
    contents = sorted(path.name for path in case_dir.rglob("*"))
    table = _status_table(case_dir, capsys)
    document, err = _status_json(case_dir, capsys)
    assert (document["adhoc_jobs"], err) == ([], "")
    assert "ad-hoc" not in table
    assert sorted(path.name for path in case_dir.rglob("*")) == contents

    adhoc_jobs.adhoc_dir(case_dir).mkdir()
    document, err = _status_json(case_dir, capsys)
    assert (document["adhoc_jobs"], err) == ([], "")
    assert list(adhoc_jobs.adhoc_dir(case_dir).iterdir()) == []


def test_status_adds_no_file_beside_the_operation_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """ACL-003: reading a WAL log would create its -wal and -shm files, so status does not open it."""
    case_dir = _case(tmp_path)
    _job(case_dir, "a-accepted")
    before = sorted(path.name for path in case_dir.rglob("*"))
    document, _ = _status_json(case_dir, capsys)
    assert len(document["adhoc_jobs"]) == 1
    assert sorted(path.name for path in case_dir.rglob("*")) == before


@pytest.mark.parametrize("content", ["not json", "[]", "{}", '{"accepted_at": "yesterday"}'])
def test_a_damaged_job_is_left_out_with_a_warning(tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str) -> None:
    """ACL-003."""
    case_dir = _case(tmp_path)
    _job(case_dir, "a-accepted")
    _job(case_dir, "b-damaged")
    adhoc_jobs.job_json_path(case_dir, "b-damaged").write_text(content, encoding="utf-8")
    adhoc_jobs.job_dir(case_dir, "a-accepted").parent.joinpath("c-leftover").mkdir()

    document, err = _status_json(case_dir, capsys)

    assert [job["operation_id"] for job in document["adhoc_jobs"]] == ["a-accepted"]
    assert err.startswith("warning: ad-hoc job b-damaged could not be checked: ")
    assert err.count("\n") == 1


@pytest.mark.parametrize("broken", ["naive time", "directory"])
def test_a_job_that_cannot_be_compared_or_read_does_not_take_the_others_with_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], broken: str
) -> None:
    """ACL-003."""
    case_dir = _case(tmp_path)
    _job(case_dir, "a-accepted")
    _job(case_dir, "b-damaged", started_at=datetime.now(UTC))
    path = adhoc_jobs.job_json_path(case_dir, "b-damaged")
    if broken == "directory":
        path.unlink()
        path.mkdir()
    else:
        job = json.loads(path.read_text("utf-8"))
        path.write_text(json.dumps({**job, "accepted_at": "2026-12-26T00:00:00"}), encoding="utf-8")

    with file_lock.exclusive(adhoc_jobs.job_lock_path(case_dir, "b-damaged")):
        document, err = _status_json(case_dir, capsys)

    assert [job["operation_id"] for job in document["adhoc_jobs"]] == ["a-accepted"]
    assert err.startswith("warning: ad-hoc job b-damaged could not be checked: ")


def test_status_warns_when_the_jobs_cannot_be_judged(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """ACL-003: a lock file that cannot be opened for writing, as in a read-only case."""
    case_dir = _case(tmp_path)
    _job(case_dir, "a-accepted")

    def refuse(*_args: object, **_kwargs: object) -> None:
        msg = "read-only"
        raise PermissionError(msg)

    monkeypatch.setattr(file_lock, "exclusive", refuse)
    document, err = _status_json(case_dir, capsys)
    assert document["adhoc_jobs"] == []
    assert err == "warning: active ad-hoc jobs could not be checked: read-only\n"


@pytest.mark.parametrize("remove", [adhoc_jobs.accept_lock_path, lambda case_dir: adhoc_jobs.job_lock_path(case_dir, "a-running")])
def test_a_lock_file_that_is_gone_is_not_made_again(tmp_path: Path, capsys: pytest.CaptureFixture[str], remove: Callable[[Path], Path]) -> None:
    """ACL-003."""
    case_dir = _case(tmp_path)
    _job(case_dir, "a-running", started_at=datetime.now(UTC))
    path = remove(case_dir)
    path.unlink(missing_ok=True)

    document, err = _status_json(case_dir, capsys)

    assert (document["adhoc_jobs"], err) == ([], "")
    assert not path.exists()


def test_cancel_stops_a_running_job_and_leaves_the_run_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ACL-004: the record matches what ``cancel_analysis`` leaves, but for the actor's origin."""
    case_dir = _case(tmp_path)
    run_lock.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="a-run", actor_username="alice")
    context = make_context(case_dir.parent)
    with _running(case_dir, "by-mcp"):
        CANCEL_ANALYSIS_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": "by-mcp"})
    _job(case_dir, "by-cli", age_seconds=120, started_at=datetime.now(UTC))
    worker = file_lock.exclusive(adhoc_jobs.job_lock_path(case_dir, "by-cli"))
    worker.__enter__()

    def stop() -> None:
        assert is_cancel_requested(case_dir=case_dir, operation_id="by-cli")
        _finish(case_dir, "by-cli", result_status="failed", error_code="E_CANCELED_BY_USER")
        worker.__exit__(None, None, None)

    _when_waiting(monkeypatch, stop)
    capsys.readouterr()

    assert _cli(case_dir, "cancel", "--operation-id", "by-cli") == 0

    assert capsys.readouterr().out == f"Canceled operation by-cli for case '{CASE_ID}'.\n"
    (from_mcp,), (from_cli,) = _cancel_entries(case_dir, "by-mcp"), _cancel_entries(case_dir, "by-cli")
    assert (from_cli.result_status, from_cli.message, from_cli.host_id, from_cli.artifact_id, from_cli.details) == (
        from_mcp.result_status,
        from_mcp.message,
        from_mcp.host_id,
        from_mcp.artifact_id,
        from_mcp.details,
    )
    assert (from_cli.host_id, from_cli.artifact_id) == ("mem01", "mem")
    assert run_lock.read_lock_holder(case_dir)["operation_id"] == "a-run"
    assert not is_cancel_requested(case_dir=case_dir, operation_id="a-run")


def test_a_job_deleted_right_after_the_cancel_request_is_still_recorded_with_its_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _case(tmp_path)
    _job(case_dir, "deleted", age_seconds=120, started_at=datetime.now(UTC))
    worker = file_lock.exclusive(adhoc_jobs.job_lock_path(case_dir, "deleted"))
    worker.__enter__()
    real = adhoc_cancel.request_cancel

    def request_then_end_and_delete(**kwargs: object) -> bool:
        filed = real(**kwargs)  # type: ignore[arg-type]
        _finish(case_dir, "deleted")
        worker.__exit__(None, None, None)
        with adhoc_jobs.accept_lock(case_dir):
            assert adhoc_jobs.delete_job_dir(case_dir, case_id=CASE_ID, operation_id="deleted", actor_username="alice")
        return filed

    monkeypatch.setattr(adhoc_cancel, "request_cancel", request_then_end_and_delete)
    adhoc_cancel.cancel_job(case_dir, case_id=CASE_ID, operation_id="deleted", operation=OPERATION, actor_username="alice", actor_origin="cli")

    assert not adhoc_jobs.job_dir(case_dir, "deleted").exists()
    assert not is_cancel_requested(case_dir=case_dir, operation_id="deleted")
    (entry,) = _cancel_entries(case_dir, "deleted")
    assert (entry.host_id, entry.artifact_id) == ("mem01", "mem")


@pytest.mark.parametrize("state", ["completed", "failed", "indeterminate"])
def test_a_job_that_ends_another_way_during_the_wait_is_said_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """ACL-006."""
    case_dir = _case(tmp_path)
    _job(case_dir, "a-job", started_at=datetime.now(UTC))
    worker = file_lock.exclusive(adhoc_jobs.job_lock_path(case_dir, "a-job"))
    worker.__enter__()

    def end() -> None:
        if state == "completed":
            _finish(case_dir, "a-job")
        elif state == "failed":
            _finish(case_dir, "a-job", result_status="failed", error_code="E_TOOL_EXEC_FAILED")
        worker.__exit__(None, None, None)

    _when_waiting(monkeypatch, end)
    capsys.readouterr()

    assert _cli(case_dir, "cancel", "--operation-id", "a-job") == 0
    assert capsys.readouterr().out == f"Operation a-job for case '{CASE_ID}' ended before the cancellation took effect: {state}.\n"


def test_a_job_that_does_not_end_times_out_with_the_request_standing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ACL-006: no ``unlock`` is suggested, a job holds no run lock."""
    case_dir = _case(tmp_path)
    monkeypatch.setattr(case_commands, "CANCEL_WAIT_SECONDS", 0.0)
    with _running(case_dir, "a-job"):
        capsys.readouterr()
        assert _cli(case_dir, "cancel", "--operation-id", "a-job") == 1
    err = capsys.readouterr().err
    assert "E_STATE_CANCEL_TIMEOUT: operation a-job" in err
    assert "unlock" not in err
    assert cancel_request_path(case_dir, "a-job").is_file()


@pytest.mark.parametrize("ends", [False, True])
def test_the_wait_is_not_held_up_by_another_holding_the_accept_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, ends: bool
) -> None:
    """ACL-006: an ended job is seen to have ended, and one that has not still times out."""
    case_dir = _case(tmp_path)
    monkeypatch.setattr(case_commands, "CANCEL_WAIT_SECONDS", 0.05)
    _job(case_dir, "a-job", started_at=datetime.now(UTC))
    worker = file_lock.exclusive(adhoc_jobs.job_lock_path(case_dir, "a-job"))
    worker.__enter__()
    other = file_lock.exclusive(adhoc_jobs.accept_lock_path(case_dir))
    filed = case_commands.cancel_job

    def file_then_contend(*args: object, **kwargs: object) -> str:
        requested_at = filed(*args, **kwargs)
        other.__enter__()
        if ends:
            _finish(case_dir, "a-job", result_status="failed", error_code="E_CANCELED_BY_USER")
            worker.__exit__(None, None, None)
        return requested_at

    monkeypatch.setattr(case_commands, "cancel_job", file_then_contend)
    capsys.readouterr()
    try:
        assert _cli(case_dir, "cancel", "--operation-id", "a-job") == (0 if ends else 1)
    finally:
        other.__exit__(None, None, None)
        if not ends:
            worker.__exit__(None, None, None)
    out, err = capsys.readouterr()
    if ends:
        assert out == f"Canceled operation a-job for case '{CASE_ID}'.\n"
    else:
        assert "E_STATE_CANCEL_TIMEOUT" in err


@pytest.mark.parametrize(
    ("operation_id", "holder", "code"),
    [
        ("a-accepted", None, "E_STATE_NOT_RUNNING"),
        ("b-ended", None, "E_STATE_NOT_RUNNING"),
        ("c-expired", None, "E_STATE_NOT_RUNNING"),
        ("unknown", None, "E_STATE_NOT_RUNNING"),
        ("unknown", "run", "E_OPERATION_NOT_CURRENT"),
        ("../../escape", "run", "E_OPERATION_NOT_CURRENT"),
        ("..", None, "E_STATE_NOT_RUNNING"),
        ("a-run", "create-case", "E_STATE_CONFLICT_RUNNING"),
    ],
)
def test_cancel_refuses_what_cancel_analysis_refuses_with_the_same_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], operation_id: str, holder: str | None, code: str
) -> None:
    """ACL-005."""
    case_dir = _case(tmp_path)
    _job(case_dir, "a-accepted")
    _job(case_dir, "b-ended", started_at=datetime.now(UTC))
    _job(case_dir, "c-expired", age_seconds=adhoc_jobs.START_DEADLINE_SECONDS + 5)
    if holder is not None:
        run_lock.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation=holder, operation_id="a-run", actor_username="alice")
    capsys.readouterr()

    assert _cli(case_dir, "cancel", "--operation-id", operation_id) == 1
    assert capsys.readouterr().err.startswith(f"ERROR: {code}: ")
    context = make_context(case_dir.parent)
    with pytest.raises(ToolFailure) as refused:
        CANCEL_ANALYSIS_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id})
    assert refused.value.error_object.error_code == code
    assert not list(case_dir.parent.rglob("cancel.*"))
    assert not [entry for name in ("a-accepted", "b-ended", "c-expired", "a-run") for entry in _cancel_entries(case_dir, name)]


@pytest.mark.parametrize("successor", [None, "b-run"])
def test_cancel_by_id_of_the_holder_waits_for_that_operation_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, successor: str | None
) -> None:
    """ACL-007."""
    case_dir = _case(tmp_path)
    run_lock.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="a-run", actor_username="alice")

    def hand_over() -> None:
        run_lock.release_run_lock(case_dir)
        if successor is not None:
            run_lock.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id=successor, actor_username="alice")

    _when_waiting(monkeypatch, hand_over)
    capsys.readouterr()

    assert _cli(case_dir, "cancel", "--operation-id", "a-run") == 0
    assert capsys.readouterr().out == f"Canceled operation a-run for case '{CASE_ID}'.\n"


@pytest.mark.parametrize("damaged", [["a-run"], "", "  ", None])
def test_a_holder_that_names_no_usable_operation_is_waited_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, damaged: object
) -> None:
    """ACL-007: a damaged lock names nobody, so it does not count as handed over."""
    case_dir = _case(tmp_path)
    run_lock.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="a-run", actor_username="alice")
    monkeypatch.setattr(case_commands, "CANCEL_WAIT_SECONDS", 0.05)
    lock = run_lock.run_lock_path(case_dir)

    def damage() -> None:
        lock.write_text(json.dumps({"operation_id": damaged}), encoding="utf-8")

    _when_waiting(monkeypatch, damage)
    capsys.readouterr()

    assert _cli(case_dir, "cancel", "--operation-id", "a-run") == 1
    assert "E_STATE_CANCEL_TIMEOUT" in capsys.readouterr().err
