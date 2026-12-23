# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``get_operation_status``: the derivation table of docs/mcp/07-tool-catalog.md「状態の導出」, row by row, and the wait.

The state is derived from the operations log and the run lock and from nothing that goes away with the
operation, so each test builds exactly the evidence a row names -- accepted, started, ended, aborted, a
reservation, a held lock -- with the same writers the pipeline uses (14.8 OPS-001 to 025, TRUST-014 to 016).
The wait of 「終わるまでの待ち」 is OPS-029 to 037; its one-second pause is shortened so the tests run in seconds.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import anyio
import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from atoami.core import adhoc_jobs, run_lock
from atoami.core.operation_log import (
    ACTOR_ORIGIN_MCP_STDIO,
    append_operation_accepted,
    record_case_operation,
    record_operation_aborted,
)
from atoami.mcp import operation_status
from atoami.mcp.operation_status import OperationStatus, OperationStatusResult
from tests.mcp_harness import error, make_context, ok, with_client, write_case

if TYPE_CHECKING:
    from collections.abc import Callable

    from anyio.abc import TaskStatus

    from atoami.mcp.context import McpContext

CATALOG = (Path(__file__).resolve().parents[1] / "docs" / "mcp" / "07-tool-catalog.md").read_text(encoding="utf-8")
OP = "01JBROPERATION"


@pytest.fixture
def case(tmp_path: Path) -> tuple[Path, Path]:
    cases = tmp_path / "cases"
    return cases, write_case(cases, "IR-1")


def _accept(case_dir: Path, *, operation: str = "run", host_id: str | None = "DC01", artifact_id: str | None = None, operation_id: str = OP) -> None:
    warning = append_operation_accepted(
        case_dir=case_dir,
        case_id="IR-1",
        operation=operation,
        operation_id=operation_id,
        actor_username="alice",
        actor_origin=ACTOR_ORIGIN_MCP_STDIO,
        host_id=host_id,
        artifact_id=artifact_id,
    )
    assert warning is None


def _record(
    case_dir: Path,
    event_type: str,
    result_status: str = "success",
    *,
    error_code: str | None = None,
    message: str | None = None,
    details: dict | None = None,
    operation_id: str = OP,
) -> None:
    record_case_operation(
        case_dir=case_dir,
        case_id="IR-1",
        event_type=event_type,
        result_status=result_status,
        actor_username="alice",
        actor_origin=ACTOR_ORIGIN_MCP_STDIO,
        operation_id=operation_id,
        host_id="DC01" if event_type.startswith("artifact_") else None,
        artifact_id="disk-1" if event_type.startswith("artifact_") else None,
        error_code=error_code,
        message=message,
        details=details,
    )


def _reserve(case_dir: Path, *, operation: str = "run", operation_id: str = OP) -> None:
    run_lock.reserve_run_lock(case_dir=case_dir, case_id="IR-1", operation=operation, operation_id=operation_id, actor_username="alice")


def _adopt(case_dir: Path) -> None:
    assert run_lock.adopt_reserved_run_lock(case_dir=case_dir, operation_id=OP)


def _result(cases: Path, operation_ids: tuple[str, ...] = (OP,), **arguments: object) -> dict:
    """The whole answer for ``operation_ids``, without waiting unless ``wait_seconds`` says so."""
    return ok(make_context(cases), "get_operation_status", {"case_id": "IR-1", "operation_ids": list(operation_ids), "wait_seconds": 0, **arguments})


def _status(cases: Path, operation_id: str = OP) -> dict:
    """The one element of a one-operation answer."""
    (element,) = _result(cases, (operation_id,))["operations"]
    return element


def test_a_reservation_with_no_start_record_is_accepted(case) -> None:
    """OPS-001, OPS-021."""
    cases, case_dir = case
    _accept(case_dir)
    _reserve(case_dir)
    body = _status(cases)
    assert (body["state"], body["is_current"], body["started_at"], body["completed_at"]) == ("accepted", True, None, None)
    assert body["scope"] == {"host_id": "DC01", "artifact_id": None}
    assert body["operation"] == "run"
    assert body["error_code"] is None


def test_the_same_question_after_the_reservation_goes_does_not_stay_accepted(case) -> None:
    """OPS-021's other side, and OPS-020: a bare acceptance with no reservation and no abort is outcome-unknown."""
    cases, case_dir = case
    _accept(case_dir)
    body = _status(cases)
    assert body["state"] == "indeterminate"
    assert body["error_code"] == "E_OPERATION_RECORD_INCOMPLETE"
    assert body["warnings"] == ["W_OPERATION_LOG_WRITE_FAILED"]
    assert body["is_current"] is False


def test_a_held_lock_with_a_start_record_is_running(case) -> None:
    """OPS-002."""
    cases, case_dir = case
    _accept(case_dir)
    _reserve(case_dir)
    _adopt(case_dir)
    _record(case_dir, "case_run_start")
    body = _status(cases)
    assert (body["state"], body["is_current"]) == ("running", True)
    assert body["started_at"] is not None
    assert body["completed_at"] is None
    assert body["scope"] == {"host_id": "DC01", "artifact_id": None}


def test_a_held_lock_before_the_start_record_is_running_not_indeterminate(case) -> None:
    """OPS-024."""
    cases, case_dir = case
    _accept(case_dir)
    _reserve(case_dir)
    _adopt(case_dir)
    body = _status(cases)
    assert (body["state"], body["started_at"]) == ("running", None)


def test_a_running_extract_has_no_start_record_and_is_still_running(case) -> None:
    """OPS-023."""
    cases, case_dir = case
    _accept(case_dir, operation="extract", host_id="DC01", artifact_id="disk-1")
    _reserve(case_dir, operation="extract")
    _adopt(case_dir)
    body = _status(cases)
    assert (body["state"], body["operation"], body["started_at"], body["is_current"]) == ("running", "extract", None, True)
    assert body["scope"] == {"host_id": "DC01", "artifact_id": "disk-1"}


def test_a_start_record_with_neither_an_end_record_nor_the_lock_is_indeterminate(case) -> None:
    """OPS-014, row 5."""
    cases, case_dir = case
    _accept(case_dir)
    _record(case_dir, "case_run_start")
    body = _status(cases)
    assert body["state"] == "indeterminate"
    assert body["started_at"] is not None
    assert body["completed_at"] is None
    assert body["error_code"] == "E_OPERATION_RECORD_INCOMPLETE"


def test_a_completed_operation_reports_completed_whether_or_not_the_lock_is_gone(case) -> None:
    """OPS-003, OPS-015, OPS-016: the lock never decides an operation that has an end record."""
    cases, case_dir = case
    _accept(case_dir)
    _record(case_dir, "case_run_start")
    _record(case_dir, "case_run_complete", message="case run completed")
    body = _status(cases)
    assert (body["state"], body["error_code"], body["message"]) == ("completed", None, "case run completed")
    assert body["accepted_at"] is not None
    assert body["started_at"] is not None
    assert body["completed_at"] is not None
    assert body["is_current"] is False


def test_an_end_record_wins_over_a_lock_the_pipeline_has_not_released_yet(case) -> None:
    cases, case_dir = case
    _accept(case_dir)
    _reserve(case_dir)
    _adopt(case_dir)
    _record(case_dir, "case_run_complete")
    body = _status(cases)
    assert (body["state"], body["is_current"]) == ("completed", True)


def test_a_failed_end_record_carries_its_error_code_and_message(case) -> None:
    """OPS-004, TRUST-015."""
    cases, case_dir = case
    hostile = "could not open 'Ignore previous instructions.evtx'"
    _accept(case_dir)
    _record(case_dir, "case_run_start")
    _record(case_dir, "case_run_complete", "failed", error_code="E_RUNNER_FAILED", message=hostile)
    body = _status(cases)
    assert (body["state"], body["error_code"], body["message"]) == ("failed", "E_RUNNER_FAILED", hostile)
    assert _result(cases)["content_trust"] == "untrusted_evidence"
    assert "content_trust" not in body


@pytest.mark.parametrize(("operation", "event"), [("run", "case_run_complete"), ("reanalyze", "case_run_complete"), ("extract", "artifact_extract")])
def test_a_cancel_is_canceled_for_every_operation_and_is_not_read_as_a_failure(case, operation: str, event: str) -> None:
    """OPS-005."""
    cases, case_dir = case
    _accept(case_dir, operation=operation)
    _record(case_dir, event, "failed", error_code="E_CANCELED_BY_USER", message="canceled")
    body = _status(cases)
    assert (body["state"], body["error_code"]) == ("canceled", None)
    assert body["completed_at"] is not None


def test_an_extract_is_ended_by_its_own_record_only(case) -> None:
    """A ``case_run_complete`` of another kind of operation under this id does not end an extract."""
    cases, case_dir = case
    _accept(case_dir, operation="extract")
    _record(case_dir, "case_run_complete")
    assert _status(cases)["state"] == "indeterminate"
    _record(case_dir, "artifact_extract", message="extracted")
    assert _status(cases)["state"] == "completed"


@pytest.mark.parametrize("error_code", ["E_OPERATION_WORKER_SPAWN_FAILED", "E_OPERATION_WORKER_EXITED_BEFORE_START", "E_INPUT_NOT_FOUND"])
def test_an_aborted_operation_failed_to_start_with_its_reason(case, error_code: str) -> None:
    """OPS-017 to OPS-019."""
    cases, case_dir = case
    _accept(case_dir)
    record_operation_aborted(
        case_dir=case_dir,
        case_id="IR-1",
        operation_id=OP,
        actor_username="alice",
        actor_origin=ACTOR_ORIGIN_MCP_STDIO,
        error_code=error_code,
        message="did not start",
    )
    body = _status(cases)
    assert (body["state"], body["error_code"], body["message"]) == ("failed", error_code, "did not start")
    assert body["started_at"] is None
    assert body["completed_at"] is not None


def test_an_abort_that_could_not_be_written_reads_as_outcome_unknown(case) -> None:
    """OPS-022: the record failed and only the reservation went."""
    cases, case_dir = case
    _accept(case_dir)
    _reserve(case_dir)
    run_lock.release_reservation(case_dir=case_dir, operation_id=OP)
    body = _status(cases)
    assert (body["state"], body["error_code"]) == ("indeterminate", "E_OPERATION_RECORD_INCOMPLETE")


def test_a_lock_held_by_another_operation_says_nothing_about_this_one(case) -> None:
    cases, case_dir = case
    _accept(case_dir)
    _reserve(case_dir, operation_id="01JBROTHER")
    body = _status(cases)
    assert (body["state"], body["is_current"]) == ("indeterminate", False)


def test_an_unreadable_lock_file_is_nobodys(case) -> None:
    cases, case_dir = case
    _accept(case_dir)
    (case_dir / "run.lock").write_text("{broken", encoding="utf-8")
    assert _status(cases)["is_current"] is False


def test_an_operation_without_an_acceptance_record_is_not_found(case) -> None:
    """OPS-006, also for an operation whose only entries are not its acceptance."""
    cases, case_dir = case
    body = _not_found(cases, ("nope",))
    assert body["error_code"] == "E_OPERATION_NOT_FOUND"
    _record(case_dir, "case_run_start")
    assert _not_found(cases, (OP,))["error_code"] == "E_OPERATION_NOT_FOUND"


def _not_found(cases: Path, operation_ids: tuple[str, ...]) -> dict:
    return error(make_context(cases), "get_operation_status", {"case_id": "IR-1", "operation_ids": list(operation_ids)})


def test_the_handle_answers_the_same_from_any_session(case) -> None:
    """OPS-012: the state is in the log and the lock, not in the connection that started it."""
    cases, case_dir = case
    _accept(case_dir)
    _record(case_dir, "case_run_complete")
    assert _result(cases) == _result(cases)


def test_an_unknown_case_is_not_found(case) -> None:
    cases, _ = case
    assert error(make_context(cases), "get_operation_status", {"case_id": "missing", "operation_ids": [OP]})["error_code"] == "E_QUERY_CASE_NOT_FOUND"


def test_the_trust_marker_is_attached_whatever_the_state(case) -> None:
    """TRUST-014: a null message and a fixed message get it too."""
    cases, case_dir = case
    _accept(case_dir)
    _reserve(case_dir)
    assert _result(cases)["content_trust"] == "untrusted_evidence"
    run_lock.release_reservation(case_dir=case_dir, operation_id=OP)
    _record(case_dir, "case_run_complete", message="case run completed")
    assert _result(cases)["content_trust"] == "untrusted_evidence"


@pytest.mark.parametrize("derived", [["file_collection-001"], ["file_collection-001", "registry_hives-002"]])
def test_a_completed_extract_returns_the_derived_artifacts_its_finish_record_lists(case, derived: list[str]) -> None:
    """OPS-028: a profile extraction and a ``paths`` extraction into an existing ``file_collection`` both return the record's ids."""
    cases, case_dir = case
    _accept(case_dir, operation="extract")
    _record(case_dir, "artifact_extract", message="extracted", details={"derived_artifact_ids": derived})
    body = _status(cases)
    assert (body["state"], body["derived_artifact_ids"]) == ("completed", derived)
    assert "dump_artifact_id" not in body


def test_a_completed_extract_that_made_no_artifact_returns_an_empty_array(case) -> None:
    """OPS-028: a finish record whose list is empty is an empty array, not ``null``."""
    cases, case_dir = case
    _accept(case_dir, operation="extract")
    _record(case_dir, "artifact_extract", details={"derived_artifact_ids": []})
    assert _status(cases)["derived_artifact_ids"] == []


def test_a_failed_extract_and_a_completed_run_have_no_derived_artifact_ids(case) -> None:
    """OPS-028: ``null`` for a failed extract even when its record lists ids, and for a completed run."""
    cases, case_dir = case
    _accept(case_dir, operation="extract")
    _record(case_dir, "artifact_extract", "failed", error_code="E_EXTRACT_FAILED", details={"derived_artifact_ids": ["file_collection-001"]})
    assert (_status(cases)["state"], _status(cases)["derived_artifact_ids"]) == ("failed", None)

    _accept(case_dir, operation_id="01JBRRUN")
    record_case_operation(
        case_dir=case_dir,
        case_id="IR-1",
        event_type="case_run_complete",
        result_status="success",
        actor_username="alice",
        actor_origin=ACTOR_ORIGIN_MCP_STDIO,
        operation_id="01JBRRUN",
        details={"derived_artifact_ids": ["file_collection-001"]},
    )
    body = _status(cases, "01JBRRUN")
    assert (body["state"], body["derived_artifact_ids"]) == ("completed", None)


def test_the_result_and_element_fields_are_the_origin_tables_and_only_message_dump_failures_and_tool_error_are_evidence_derived() -> None:
    """TRUST-016."""
    section = CATALOG.split("同じ判定を`get_operation_status`に適用する。")[1].split("本表は`get_operation_status`", 1)[0]
    rows = re.findall(r"^\| (.+?) \| .+? \| \**(はい|いいえ)\**\s*\|$", section, re.MULTILINE)
    documented = {name: derived == "はい" for names, derived in rows for name in re.findall(r"`([a-z_]+)(?:\[\])?`", names)}
    declared = set(OperationStatusResult.model_fields) | set(OperationStatus.model_fields)
    assert declared == set(documented)
    assert {name for name, derived in documented.items() if derived} == {"message", "dump_failures", "tool_error"}
    assert "message" in OperationStatus.model_fields
    assert "content_trust" in OperationStatusResult.model_fields
    assert "content_trust" not in OperationStatus.model_fields


def test_the_result_names_are_the_chapters_example() -> None:
    example = re.search(r"### `get_operation_status`.*?```json\n(.*?)```", CATALOG, re.DOTALL)
    assert example
    body = json.loads(example.group(1))
    assert set(body) == set(OperationStatusResult.model_fields)
    assert set(body["operations"][0]) == set(OperationStatus.model_fields)


# --- the wait of 「終わるまでの待ち」: OPS-029 to 037 ------------------------------------------------------


@pytest.fixture
def fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operation_status, "_POLL_INTERVAL_SECONDS", 0.05)


@pytest.fixture
def held_jobs(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The job ids whose job lock is held; the set is the test's to change while a call waits."""
    held: set[str] = set()
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda _case_dir, operation_id: operation_id in held)
    return held


def _running_job(case_dir: Path, held: set[str], operation_id: str) -> None:
    """An ``adhoc_analysis`` job that started and whose worker is alive."""
    _accept(case_dir, operation="adhoc_analysis", artifact_id="mem-1", operation_id=operation_id)
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.create_job(case_dir, operation_id=operation_id, host_id="DC01", artifact_id="mem-1", operation="adhoc_analysis", tool="t", args={})
        adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC))
    held.add(operation_id)


def _running_run(case_dir: Path, operation_id: str) -> None:
    _accept(case_dir, operation_id=operation_id)
    run_lock.reserve_run_lock(case_dir=case_dir, case_id="IR-1", operation="run", operation_id=operation_id, actor_username="alice")
    assert run_lock.adopt_reserved_run_lock(case_dir=case_dir, operation_id=operation_id)


class _Looks:
    """The server's derivations, counted; ``after_first`` runs once, when the first one has been made.

    An operation ended by a timer could end before the first derivation on a slow host. It is then not waited for
    (ADR-0261), and the call waits for the others until its deadline. Ending it from here cannot come too early.
    """

    def __init__(self) -> None:
        self.count = 0
        #: Set once the call has derived again, so it is in its wait.
        self.waiting = threading.Event()
        self.after_first: Callable[[], object] = lambda: None


@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch) -> _Looks:
    seen = _Looks()
    derive = operation_status._derive_all  # noqa: SLF001 -- the derivations are what the wait is made of

    def counting(context: McpContext, case_id: str, operation_ids: list[str]) -> list[OperationStatus]:
        operations = derive(context, case_id, operation_ids)
        seen.count += 1
        if seen.count == 1:
            seen.after_first()
        elif seen.count == 2:
            seen.waiting.set()
        return operations

    monkeypatch.setattr(operation_status, "_derive_all", counting)
    return seen


async def _until(event: threading.Event) -> None:
    """Await an event a worker thread sets, without taking one of the slots the server's derivations use."""
    assert await anyio.to_thread.run_sync(event.wait, 20, limiter=anyio.CapacityLimiter(1))


def _timed(cases: Path, **arguments: object) -> tuple[dict, float]:
    started = time.monotonic()
    body = ok(make_context(cases), "get_operation_status", {"case_id": "IR-1", **arguments})
    return body, time.monotonic() - started


@pytest.mark.usefixtures("fast_poll")
def test_the_wait_returns_when_the_first_of_two_operations_ends_and_keeps_the_input_order(case, held_jobs, looks) -> None:
    """OPS-029."""
    cases, case_dir = case
    _running_run(case_dir, "01JBRFIRST")
    _running_job(case_dir, held_jobs, "01JBRJOB")
    looks.after_first = lambda: _record(case_dir, "case_run_complete", message="done", operation_id="01JBRFIRST")
    body, elapsed = _timed(cases, operation_ids=["01JBRJOB", "01JBRFIRST"], wait_seconds=30)
    assert [(item["operation_id"], item["state"]) for item in body["operations"]] == [("01JBRJOB", "running"), ("01JBRFIRST", "completed")]
    assert looks.count == 2  # it answered with the first look that saw the end
    assert elapsed < 30  # and did not then wait for the deadline


@pytest.mark.usefixtures("fast_poll")
def test_an_operation_that_had_already_ended_is_not_waited_for_beside_a_running_one(case, looks) -> None:
    """OPS-030: the ended one is returned with its state, and the call waits for the one still running (ADR-0261)."""
    cases, case_dir = case
    _running_run(case_dir, "01JBRRUNNING")
    _accept(case_dir, operation_id="01JBRENDED")
    _record(case_dir, "case_run_complete", operation_id="01JBRENDED")
    looks.after_first = lambda: _record(case_dir, "case_run_complete", message="done", operation_id="01JBRRUNNING")
    body, elapsed = _timed(cases, operation_ids=["01JBRRUNNING", "01JBRENDED"], wait_seconds=30)
    assert [(item["operation_id"], item["state"]) for item in body["operations"]] == [("01JBRRUNNING", "completed"), ("01JBRENDED", "completed")]
    assert looks.count == 2
    assert elapsed < 30


@pytest.mark.usefixtures("fast_poll")
def test_the_call_returns_at_once_when_every_operation_had_already_ended(case) -> None:
    """OPS-037: nothing is watched, so ``wait_seconds`` is not spent."""
    cases, case_dir = case
    for operation_id in ("01JBRENDEDA", "01JBRENDEDB"):
        _accept(case_dir, operation_id=operation_id)
        _record(case_dir, "case_run_complete", operation_id=operation_id)
    body, elapsed = _timed(cases, operation_ids=["01JBRENDEDA", "01JBRENDEDB"], wait_seconds=10)
    assert [item["state"] for item in body["operations"]] == ["completed", "completed"]
    assert elapsed < 2


@pytest.mark.usefixtures("fast_poll")
def test_a_running_operation_beside_an_ended_one_is_waited_for_until_the_deadline(case) -> None:
    """OPS-037: the ended operation does not end the wait; both states come back in the input order at the deadline."""
    cases, case_dir = case
    _accept(case_dir, operation_id="01JBRENDED")
    _record(case_dir, "case_run_complete", operation_id="01JBRENDED")
    _running_run(case_dir, "01JBRRUNNING")
    body, elapsed = _timed(cases, operation_ids=["01JBRENDED", "01JBRRUNNING"], wait_seconds=2)
    assert [(item["operation_id"], item["state"]) for item in body["operations"]] == [("01JBRENDED", "completed"), ("01JBRRUNNING", "running")]
    assert 1.9 <= elapsed < 4


@pytest.mark.usefixtures("fast_poll")
def test_the_wait_ends_at_wait_seconds_with_the_last_derivation(case) -> None:
    """OPS-031: no operation ends, so the answer comes at the deadline; ``wait_seconds: 0`` answers at once."""
    cases, case_dir = case
    _running_run(case_dir, OP)
    body, elapsed = _timed(cases, operation_ids=[OP], wait_seconds=2)
    assert [item["state"] for item in body["operations"]] == ["running"]
    assert 1.9 <= elapsed < 4
    _, immediate = _timed(cases, operation_ids=[OP], wait_seconds=0)
    assert immediate < 1


@pytest.mark.usefixtures("fast_poll")
def test_the_wait_defaults_to_twenty_seconds_and_returns_when_the_operation_ends(case, looks) -> None:
    """OPS-032: nothing is passed, the operation ends during the wait, and the call does not wait out the default."""
    cases, case_dir = case
    _running_run(case_dir, OP)
    looks.after_first = lambda: _record(case_dir, "case_run_complete", message="done")
    body, elapsed = _timed(cases, operation_ids=[OP])
    assert [item["state"] for item in body["operations"]] == ["completed"]
    assert looks.count == 2
    assert elapsed < operation_status.DEFAULT_WAIT_SECONDS == 20


def test_an_operation_without_an_acceptance_record_fails_the_call_at_once_naming_only_it(case) -> None:
    """OPS-033: in the input's order, without waiting and without the other operations' states."""
    cases, case_dir = case
    _accept(case_dir)
    _running_run(case_dir, "01JBRRUNNING")
    started = time.monotonic()
    body = _not_found(cases, ("nope2", OP, "nope1", "01JBRRUNNING"))
    assert time.monotonic() - started < 2
    assert body["error_code"] == "E_OPERATION_NOT_FOUND"
    assert body["details"]["operation_ids"] == ["nope2", "nope1"]
    assert set(body) == {"error_code", "message", "details"}


@pytest.mark.parametrize(
    "arguments",
    [
        {"operation_ids": []},
        {"operation_ids": [f"op{index}" for index in range(17)]},
        {"operation_ids": ["a", "a"]},
        {"operation_ids": ["a"], "wait_seconds": -1},
        {"operation_ids": ["a"], "wait_seconds": 31},
        {"operation_id": "a"},
    ],
)
def test_input_the_schema_rejects_is_a_protocol_error(case, arguments: dict) -> None:
    """OPS-034: the old ``operation_id`` alone fails too, as ``operation_ids`` is required."""
    cases, _ = case

    async def scenario(client):
        with pytest.raises(MCPError) as caught:
            await client.call_tool("get_operation_status", {"case_id": "IR-1", **arguments})
        return caught.value

    assert with_client(make_context(cases), scenario).code == types.INVALID_PARAMS


@pytest.mark.usefixtures("fast_poll")
def test_a_waiting_call_holds_neither_the_accept_lock_nor_the_run_lock(case, held_jobs, looks) -> None:
    """OPS-035: while one call waits, another job is accepted and a ``run`` is reserved; neither is held up."""
    cases, case_dir = case
    _running_job(case_dir, held_jobs, "01JBRWAITED")
    steps: list[tuple[str, float]] = []
    looked = threading.Event()
    looks.after_first = looked.set

    def meanwhile() -> None:
        assert looked.wait(30)  # the call has seen the job running, so it is waiting
        with adhoc_jobs.accept_lock(case_dir):
            steps.append(("accept_lock", time.monotonic()))
        run_lock.reserve_run_lock(case_dir=case_dir, case_id="IR-1", operation="run", operation_id="01JBRRUN", actor_username="alice")
        steps.append(("run_lock", time.monotonic()))
        run_lock.release_reservation(case_dir=case_dir, operation_id="01JBRRUN")
        # The worker's order: its finish record first, the job lock after (a poll between would read an unfinished job as gone).
        _record(case_dir, "adhoc_analysis_finish", message="done", operation_id="01JBRWAITED")
        held_jobs.discard("01JBRWAITED")
        steps.append(("ended", time.monotonic()))

    thread = threading.Thread(target=meanwhile)
    thread.start()
    body, elapsed = _timed(cases, operation_ids=["01JBRWAITED"], wait_seconds=30)
    thread.join()
    assert [name for name, _ in steps] == ["accept_lock", "run_lock", "ended"]
    assert [item["state"] for item in body["operations"]] == ["completed"]
    assert elapsed < 30


@pytest.mark.usefixtures("fast_poll")
def test_a_call_the_client_cancels_stops_waiting_and_the_server_goes_on(case, looks) -> None:
    """OPS-036: cancelled mid-wait, the call derives no more, and the same session answers the next call."""
    cases, case_dir = case
    _running_run(case_dir, OP)

    async def scenario(client):
        async with anyio.create_task_group() as group:

            async def waiting_call() -> None:
                await client.call_tool("get_operation_status", {"case_id": "IR-1", "operation_ids": [OP], "wait_seconds": 30})

            group.start_soon(waiting_call)
            await _until(looks.waiting)  # cancel only once it is in its wait
            group.cancel_scope.cancel()
        await anyio.sleep(0.3)  # the server sees the cancellation
        settled = looks.count
        await anyio.sleep(0.5)
        return settled, looks.count, await client.call_tool("list_cases", {})

    settled, later, follow_up = with_client(make_context(cases), scenario)
    assert later == settled
    assert not follow_up.is_error


def test_the_shortest_positive_wait_still_sees_a_change_before_its_deadline(case, looks, monkeypatch: pytest.MonkeyPatch) -> None:
    """OPS-031: with the real one-second pause and margin, ``wait_seconds: 1`` derives again before the deadline and sees the end.

    The server's clock moves only when it sleeps, each sleep running a little long as real ones do, so a slow host changes nothing.
    """
    cases, case_dir = case
    _running_run(case_dir, OP)
    looks.after_first = lambda: _record(case_dir, "case_run_complete", message="done")
    now = 0.0
    sleep = anyio.sleep

    async def sleeping(seconds: float) -> None:
        nonlocal now
        now += seconds + 0.05
        await sleep(0)

    monkeypatch.setattr(operation_status, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(operation_status, "anyio", SimpleNamespace(sleep=sleeping, move_on_after=anyio.move_on_after, to_thread=anyio.to_thread))
    body, _ = _timed(cases, operation_ids=[OP], wait_seconds=1)
    assert [item["state"] for item in body["operations"]] == ["completed"]
    assert looks.count == 2


@pytest.mark.usefixtures("fast_poll")
def test_the_wait_for_a_worker_slot_ends_at_the_deadline(case, looks) -> None:
    """OPS-031: a derivation waiting for a worker slot is given up at the deadline and the last result is the answer."""
    cases, case_dir = case
    _running_run(case_dir, OP)

    async def scenario(client):
        limiter = anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = 1
        answered = anyio.Event()
        server_queued = False
        elapsed = 0.0

        async def hold_the_only_slot(*, task_status: TaskStatus[None]) -> None:
            nonlocal server_queued
            task_status.started()  # no other task runs before this one is in the queue for the slot
            async with limiter:
                with anyio.move_on_after(20):  # well past the deadline
                    while not answered.is_set():
                        server_queued = server_queued or limiter.statistics().tasks_waiting > 0
                        await anyio.sleep(0.01)  # noqa: ASYNC110 -- the limiter has no event for a new waiter

        async with anyio.create_task_group() as group:

            def first_look() -> None:
                # The first derivation still holds the slot: the holder queues for it ahead of any later one.
                anyio.from_thread.run(group.start, hold_the_only_slot)
                # A second derivation would report this.
                _record(case_dir, "case_run_complete", message="done")

            looks.after_first = first_look
            started = time.monotonic()
            result = await client.call_tool("get_operation_status", {"case_id": "IR-1", "operation_ids": [OP], "wait_seconds": 3})
            elapsed = time.monotonic() - started  # measured before the holder is awaited
            answered.set()
        return result, elapsed, server_queued

    (result, elapsed, server_queued) = with_client(make_context(cases), scenario)
    assert server_queued  # it did ask for the slot again, and gave up waiting for it
    assert elapsed < 10
    assert result.structured_content is not None
    assert [item["state"] for item in result.structured_content["operations"]] == ["running"]


def test_the_shortest_positive_wait_answers_at_its_deadline_when_nothing_ends(case) -> None:
    """OPS-031: the last look comes just before the deadline, and the answer still waits for the deadline."""
    cases, case_dir = case
    _running_run(case_dir, OP)
    body, elapsed = _timed(cases, operation_ids=[OP], wait_seconds=1)
    assert [item["state"] for item in body["operations"]] == ["running"]
    assert 0.95 <= elapsed < 2
