# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A derivation by ``input_ref`` whose value comes from an extraction is covered by ``extract`` / ``prune-extracted`` (ADR-0201 Decisions 6 and 8; REF-010).

The job a reference makes is placed on the artifact the value came from, and the ``derived_files`` it registers hangs from that artifact, so
the exclusion over the derivation chain and its deletion with a removed definition reach it without a rule of their own. These tests are what
says so: the source here is a finished scan of an extracted ``file_collection``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.core.operation_log import append_operation_accepted, operation_log_path
from atoami.mcp import adhoc_derivation, adhoc_memory
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, extracted_case
from tests.mcp_harness import write_lock
from tests.test_file_job_exclusion import (  # noqa: PLC2701 -- the extraction fixtures and helpers
    _adhoc_extraction,
    _extract,
    _failure,
    _finished_job,
    _prune,
    _spawn_with,
)

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the 5-second start watch of the idle worker stubs from costing real time (two jobs are accepted in each case)."""
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path, str, str]:
    """An extraction with an ad-hoc ``file_collection`` and a finished scan of one of its files; returns the context, case, artifact and the scan's id."""
    context, case_dir = extracted_case(tmp_path)
    collection = _adhoc_extraction(case_dir)
    root = case_dir / next(
        a["path"]
        for a in yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))["hosts"][0]["artifacts"]
        if a["artifact_id"] == collection
    )
    first_file = next(path.relative_to(root).as_posix() for path in sorted(root.rglob("*")) if path.is_file())
    return context, case_dir, collection, _finished_job(context, case_dir, tmp_path, monkeypatch, collection, first_file)


def _by_reference(context: McpContext, source: str) -> Any:  # noqa: ANN401 -- the tool's result model
    request = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "tool": "carve.range",
        "args": {"offset": 0, "length": 2},
        "input_ref": {"adhoc": {"operation_id": source, "row": 0, "field": "match"}},
    }
    return adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, request)


def _registered(case_dir: Path) -> list[str]:
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    return [a["artifact_id"] for a in manifest["hosts"][0]["artifacts"] if a["artifact_id"].startswith("derived_files-")]


@pytest.mark.parametrize(
    ("operation", "accepted_record", "waits_by_status"),
    [("extract", True, True), ("extract", False, False), ("prune-extracted", False, False)],
    ids=["accepted-extract", "reserved-extract", "prune"],
)
def test_acceptance_refuses_a_reference_to_an_extractions_value_while_extract_or_prune_holds_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, accepted_record: bool, waits_by_status: bool
) -> None:
    context, case_dir, collection, source = _setup(tmp_path, monkeypatch)
    _spawn_with(monkeypatch, "idle")
    lock = write_lock(case_dir, operation=operation, write_hosts=[])
    if accepted_record:  # the status call knows an operation by its acceptance record, which a reservation or a CLI-only run lacks
        append_operation_accepted(case_dir=case_dir, case_id=CASE_ID, operation=operation, operation_id="op-test", actor_username="u")
    failure = _failure(lambda: _by_reference(context, source))
    assert failure.error_object.error_code == "E_STATE_CONFLICT_RUNNING"
    message = failure.error_object.message
    assert ("get_operation_status" in message) is waits_by_status  # only an id the status call answers is offered as the way to wait
    assert "wait for it" in message
    assert failure.error_object.details["running_operation_id"] == "op-test"
    assert not any(owner in message for owner in ("pid", "hostname", "actor_username", "acquired_at"))  # the lock's owner is for the operator
    lock.unlink()
    accepted = _by_reference(context, source).operation_id
    assert read_job(case_dir, accepted)["artifact_id"] == collection  # placed on the artifact the value came from


def test_an_unreadable_operations_log_keeps_the_conflict_error_and_its_details(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The refusal is decided from the lock; the hint to wait by status is best effort and falls back when the log will not open."""
    _context, case_dir, _collection, _source = _setup(tmp_path, monkeypatch)
    write_lock(case_dir, operation="delete-host", write_hosts=[HOST_ID])
    operation_log_path(case_dir).write_bytes(b"not a database" * 100)
    failure = _failure(lambda: adhoc_memory._refuse_during_deletion(case_dir, host_id=HOST_ID))  # noqa: SLF001 -- the refusal under test
    assert failure.error_object.error_code == "E_STATE_CONFLICT_RUNNING"
    assert failure.error_object.details["running_operation_id"] == "op-test"
    assert "get_operation_status" not in failure.error_object.message


@pytest.mark.parametrize(
    "argv", [("extract", "--drop-adhoc", "--confirm"), ("extract",), ("prune", "--confirm")], ids=["drop-adhoc", "reapply", "prune"]
)
def test_extract_and_prune_refuse_while_a_derivation_by_reference_is_active_on_the_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...]
) -> None:
    context, case_dir, _collection, source = _setup(tmp_path, monkeypatch)
    _spawn_with(monkeypatch, "idle")
    accepted = _by_reference(context, source).operation_id
    manifest = (case_dir / "case.yaml").read_bytes()
    capsys.readouterr()
    rc = _prune(case_dir.parent, *argv[1:]) if argv[0] == "prune" else _extract(case_dir.parent, *argv[1:])
    assert rc == 1
    err = capsys.readouterr().err
    assert "E_STATE_CONFLICT_RUNNING" in err
    assert accepted in err
    assert (case_dir / "case.yaml").read_bytes() == manifest


def test_a_definition_the_extraction_removes_takes_what_a_reference_derived_from_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, collection, source = _setup(tmp_path, monkeypatch)
    _spawn_with(monkeypatch, "idle")
    consumer = _by_reference(context, source).operation_id
    end = run_adhoc_job(
        case_dir, consumer, tools_config_path=context.tools_config_path, actor_username="t", actor_origin="api", timeout_seconds=30.0, max_rows=100
    )
    assert end.end is AdhocJobEnd.COMPLETED
    derived = _registered(case_dir)
    assert len(derived) == 1
    assert yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))  # the definition carries the source and the reference
    assert (case_dir / HOST_ID / "dumped" / collection / derived[0]).is_dir()

    assert _extract(case_dir.parent, "--drop-adhoc", "--confirm") == 0

    assert _registered(case_dir) == []
    assert not (case_dir / HOST_ID / "dumped" / collection).exists()
    assert not job_dir(case_dir, consumer).exists()
    assert not job_dir(case_dir, source).exists()


def test_the_definition_stays_with_what_a_reference_derived_when_the_extraction_keeps_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, collection, source = _setup(tmp_path, monkeypatch)
    _spawn_with(monkeypatch, "idle")
    consumer = _by_reference(context, source).operation_id
    run_adhoc_job(
        case_dir, consumer, tools_config_path=context.tools_config_path, actor_username="t", actor_origin="api", timeout_seconds=30.0, max_rows=100
    )
    assert _prune(case_dir.parent, "--confirm") == 0  # prune-extracted frees disk and keeps the definitions
    assert len(_registered(case_dir)) == 1
    assert (case_dir / HOST_ID / "dumped" / collection).exists()
    assert job_dir(case_dir, consumer).exists()
