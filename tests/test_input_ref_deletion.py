# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What keeps a referenced job in place, and what takes a reference's products away (14.71 REF-009; docs/design/07-job-scheduler.md「`delete-adhoc-job`」).

The case is the one of ``test_input_ref_derivation``: a completed scan whose row 0 is the value, consumers accepted by ``adhoc`` reference,
and ``delete-adhoc-job`` / ``delete-artifact`` run through the CLI's own entry point.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import main
from atoami.core import adhoc_jobs
from atoami.core.adhoc_jobs import job_dir
from atoami.mcp import adhoc_memory
from atoami.mcp.errors import ToolFailure
from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from tests.mcp_evidence_harness import CASE_ID, HOST_ID
from tests.test_file_jobs import ARTIFACT_ID, _arguments  # noqa: PLC2701 -- the shared stub and its helpers
from tests.test_input_ref_derivation import (  # noqa: F401, PLC2701 -- the case and its helpers
    _carve,
    _definitions,
    _fast_start_watch,
    _run,
    _start,
    build_case,
)
from tests.test_mcp_adhoc_memory import _spawn_with  # noqa: PLC2701

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path]:
    return build_case(tmp_path, monkeypatch)


def _source(context: McpContext, case_dir: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A completed scan whose row 0 holds the value."""
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = str(adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments()).operation_id)
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    return operation_id


def _reference(source: str) -> dict[str, Any]:
    return {"adhoc": {"operation_id": source, "row": 0, "field": "match"}}


def _consumer(context: McpContext, monkeypatch: pytest.MonkeyPatch, source: str) -> str:
    """A carve by reference, accepted and not yet run."""
    return _start(context, monkeypatch, **_carve(0, 4, **_reference(source)))


def _delete(cases: Path, *operation_ids: str) -> int:
    argv = ["delete-adhoc-job", "--case-id", CASE_ID, "--cases-dir", str(cases)]
    return main([*argv, *(item for name in operation_ids for item in ("--operation-id", name)), "--confirm"])


def test_a_job_a_pending_consumer_refers_to_cannot_be_deleted_until_the_consumer_has_ended(
    case, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context, case_dir = case
    source = _source(context, case_dir, monkeypatch)
    consumer = _consumer(context, monkeypatch, source)
    assert _delete(case_dir.parent, source) != 0
    assert f"referenced_by: {consumer}" in capsys.readouterr().err
    assert job_dir(case_dir, source).is_dir()
    assert _run(context, case_dir, consumer).end is AdhocJobEnd.COMPLETED
    # The consumer registered a derived_files that cites the source: still refused, now through case.yaml.
    assert _delete(case_dir.parent, source) != 0
    assert "referenced_by: derived_files-" in capsys.readouterr().err
    assert job_dir(case_dir, source).is_dir()


def test_an_analysis_consumer_that_has_ended_leaves_nothing_that_refers_to_the_job(
    case, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    context, case_dir = case
    source = _source(context, case_dir, monkeypatch)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        request = {k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}
        consumer = str(adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, {**request, "input_ref": _reference(source)}).operation_id)
    assert _delete(case_dir.parent, source) != 0
    assert f"referenced_by: {consumer}" in capsys.readouterr().err
    assert _run(context, case_dir, consumer).end is AdhocJobEnd.COMPLETED
    assert _delete(case_dir.parent, source) == 0  # an analysis keeps its own copy of what it read; the source is free
    assert not job_dir(case_dir, source).exists()


def test_a_promotion_that_registers_between_the_two_observations_is_refused_only_in_the_contracts_order(
    case, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The transition of REF-009: no consumer is active when the active jobs are looked at, and case.yaml shows its registration afterwards.

    Finishing a job needs the accept lock the deleter holds, so the promotion is replayed from the hook of the first observation: case.yaml is
    put back to its state before the promotion, and the hook publishes the state after it once it has reported no active consumer. Looking at
    the active jobs first, as the contract says, reads the published manifest second and refuses; the reverse order reads the manifest before
    the registration exists, then finds nothing active, and would delete.
    """
    import yaml  # noqa: PLC0415

    context, case_dir = case
    source = _source(context, case_dir, monkeypatch)
    consumer = _consumer(context, monkeypatch, source)
    assert _run(context, case_dir, consumer).end is AdhocJobEnd.COMPLETED
    manifest_path = case_dir / "case.yaml"
    after = manifest_path.read_text(encoding="utf-8")
    before = yaml.safe_load(after)
    before["hosts"][0]["artifacts"] = [a for a in before["hosts"][0]["artifacts"] if not a["artifact_id"].startswith("derived_files-")]
    manifest_path.write_text(yaml.safe_dump(before), encoding="utf-8")  # the manifest as it was before the promotion wrote its definition

    observe = adhoc_jobs._active_consumers  # noqa: SLF001
    looked: list[str] = []

    def observe_then_publish(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the function's own arguments
        seen = observe(*args, **kwargs)
        assert seen == {}  # the consumer has ended: nothing is active
        manifest_path.write_text(after, encoding="utf-8")  # the promotion's registration becomes visible now
        looked.append("active")
        return seen

    monkeypatch.setattr(adhoc_jobs, "_active_consumers", observe_then_publish)
    assert _delete(case_dir.parent, source) != 0
    assert looked == ["active"]
    assert "referenced_by: derived_files-" in capsys.readouterr().err
    assert job_dir(case_dir, source).is_dir()


def test_a_job_whose_result_is_being_deleted_cannot_be_referred_to(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    source = _source(context, case_dir, monkeypatch)
    adhoc_jobs.result_jsonl_path(case_dir, source).unlink()  # a deletion that is part way through
    request = {"case_id": CASE_ID, "host_id": HOST_ID, "tool": "carve.range", "args": {"offset": 0, "length": 1}, "input_ref": _reference(source)}
    from atoami.mcp import adhoc_derivation  # noqa: PLC0415

    with pytest.raises(ToolFailure) as caught:
        adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, request)
    assert caught.value.error_object.details["reason"] == "not_found"


def test_deleting_the_artifact_a_value_came_from_deletes_the_jobs_and_derived_files_made_from_references(
    case, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, case_dir = case
    source = _source(context, case_dir, monkeypatch)
    consumer = _consumer(context, monkeypatch, source)
    assert _run(context, case_dir, consumer).end is AdhocJobEnd.COMPLETED
    derived = [name for name in _definitions(case_dir) if name.startswith("derived_files-")]
    assert len(derived) == 1
    argv = [
        "delete-artifact",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(case_dir.parent),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        ARTIFACT_ID,
        "--confirm",
    ]
    assert main(argv) == 0
    assert not job_dir(case_dir, source).exists()
    assert not job_dir(case_dir, consumer).exists()
    assert not [name for name in _definitions(case_dir) if name.startswith("derived_files-")]
    assert not (case_dir / HOST_ID / "dumped" / ARTIFACT_ID).exists()
