# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``input_ref`` at acceptance: arguments, the ``adhoc`` form, and what the acceptance keeps (14.71 REF-005 and the acceptance half of REF-003, REF-008).

The job a reference points at is a real completed analysis job (the stub ``yr`` of ``test_file_jobs``); the worker of the new job is
not started, since what is checked here is what acceptance decides.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import adhoc_jobs, adhoc_launch
from atoami.core.adhoc_jobs import read_job
from atoami.mcp import adhoc_memory
from atoami.mcp.errors import ToolFailure
from tests.mcp_evidence_harness import CASE_ID, HOST_ID
from tests.test_file_jobs import ARTIFACT_ID, _accept_and_run, _arguments, _scan_line  # noqa: PLC2701 -- the shared stub and its helpers
from tests.test_mcp_adhoc_memory import _access_rows, _dispatched, _record, _spawn_with  # noqa: PLC2701

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

RULES = 'rule hello { strings: $a = "hello" condition: $a }'


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


@pytest.fixture
def finished(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path, str]:
    """A case with a completed ``yara_x.scan`` job of two rows; returns the context, the case directory and the job's id."""
    output = _scan_line([{"identifier": "hello", "tags": ["t"], "strings": [{"identifier": "$a", "offset": 0, "match": "hello"}]}])
    context, case_dir, _root, operation_id, _end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": [output]})
    return context, case_dir, operation_id


def _by_ref(context: McpContext, **overrides: Any) -> Any:  # noqa: ANN401 -- the tool's result model
    arguments = {key: value for key, value in _arguments(**overrides).items() if key not in {"artifact_id", "path"}}
    return adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)


def _adhoc(operation_id: str, **body: Any) -> dict[str, Any]:  # noqa: ANN401 -- the keys of the form
    return {"adhoc": {"operation_id": operation_id, "row": 0, "field": "match", **body}}


def _refused(call: Any) -> tuple[str, dict[str, Any]]:  # noqa: ANN401 -- a callable
    with pytest.raises(ToolFailure) as caught:
        call()
    error = caught.value.error_object
    return error.error_code, error.details


def test_an_adhoc_reference_is_accepted_and_the_job_records_the_reference_not_a_value(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, source = finished
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        accepted = _by_ref(context, input_ref=_adhoc(source))
    job = read_job(case_dir, accepted.operation_id)
    assert job["input_ref"] == _adhoc(source)
    assert (job["host_id"], job["artifact_id"]) == (HOST_ID, ARTIFACT_ID)  # the artifact the value comes from places the job
    assert "path" not in job
    assert "hello" not in json.dumps({key: value for key, value in job.items() if key != "args"})


def test_a_reference_is_kept_by_the_acceptance_record_and_the_access_log(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3  # noqa: PLC0415
    from contextlib import closing  # noqa: PLC0415

    from atoami.core.operation_log import operation_log_path  # noqa: PLC0415

    context, case_dir, source = finished
    reference = _adhoc(source, pointer="/x")
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        accepted = _dispatched(
            adhoc_memory.START_MEMORY_PLUGIN_TOOL,
            context,
            {**{k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}, "input_ref": reference},
        )
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        details = conn.execute(
            "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'operation_accepted'", (accepted.operation_id,)
        ).fetchone()[0]
    assert json.loads(details)["input_ref"] == reference
    row = _access_rows(case_dir)[-1]
    assert row["args"]["input_ref"] == reference
    # The reference names no artifact, so none is requested; the one acceptance placed the job on is recorded as verified.
    assert (row["requested_artifact_id"], row["artifact_id"], row["host_id"]) == (None, ARTIFACT_ID, HOST_ID)


def test_the_acceptance_record_keeps_a_long_reference_whole_and_the_access_log_marks_what_it_cut(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib  # noqa: PLC0415
    import sqlite3  # noqa: PLC0415
    from contextlib import closing  # noqa: PLC0415

    from atoami.core.operation_log import operation_log_path  # noqa: PLC0415

    context, case_dir, source = finished
    pointer = "/" + "k" * 1100
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        accepted = _dispatched(
            adhoc_memory.START_MEMORY_PLUGIN_TOOL,
            context,
            {**{k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}, "input_ref": _adhoc(source, pointer=pointer)},
        )
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        details = conn.execute(
            "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'operation_accepted'", (accepted.operation_id,)
        ).fetchone()[0]
    assert json.loads(details)["input_ref"]["adhoc"]["pointer"] == pointer
    assert read_job(case_dir, accepted.operation_id)["input_ref"]["adhoc"]["pointer"] == pointer
    logged = _access_rows(case_dir)[-1]["args"]["input_ref"]["adhoc"]
    assert len(logged["pointer"]) == 1024
    assert logged["pointer_sha256"] == hashlib.sha256(pointer.encode()).hexdigest()
    assert "operation_id_sha256" not in logged  # what the bound did not change carries no mark


@pytest.mark.parametrize(
    "pointer", ["bad", "/bad~2", "/ending~", "~0", "/a~"], ids=["no slash", "~2", "trailing ~", "no slash tilde", "tilde at end"]
)
def test_a_pointer_with_malformed_syntax_is_a_parameter_error(finished, pointer: str) -> None:
    context, _case_dir, source = finished
    assert _refused(lambda: _by_ref(context, input_ref=_adhoc(source, pointer=pointer)))[0] == "E_ADHOC_PARAM_INVALID"


@pytest.mark.parametrize(
    "pointer", ["", "/", "/a/b", "/a~0b", "/a~1b", "//x", "/0"], ids=["empty", "slash", "path", "~0", "~1", "empty token", "index"]
)
def test_a_well_formed_pointer_is_accepted(finished, monkeypatch: pytest.MonkeyPatch, pointer: str) -> None:
    context, _case_dir, source = finished
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        assert _by_ref(context, input_ref=_adhoc(source, pointer=pointer)).operation_id


@pytest.mark.parametrize(
    ("extra", "conflict"),
    [({"path": "dir/sample.bin"}, "path"), ({"artifact_id": ARTIFACT_ID}, "artifact_id")],
    ids=["path", "artifact_id"],
)
def test_a_reference_cannot_be_combined_with_a_path_or_an_artifact(finished, extra: dict[str, Any], conflict: str) -> None:
    context, _case_dir, source = finished
    arguments = {**{k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}, "input_ref": _adhoc(source), **extra}
    code, details = _refused(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments))
    assert (code, details["field"], details["conflicts_with"]) == ("E_ADHOC_PARAM_INVALID", "input_ref", conflict)


@pytest.mark.parametrize(
    "reference",
    [
        {},
        {"adhoc": {"operation_id": "x", "row": 0, "field": "f"}, "record": {"ref": "r", "field": "f"}},
        {"other": {}},
        {"adhoc": {"operation_id": "x", "row": 0}},
        {"adhoc": {"operation_id": "x", "row": -1, "field": "f"}},
        {"adhoc": {"operation_id": "x", "row": True, "field": "f"}},
        {"adhoc": {"operation_id": "x", "row": 0, "field": "f", "extra": "y"}},
        {"adhoc": {"operation_id": 1, "row": 0, "field": "f"}},
        {"adhoc": {"operation_id": "x", "row": 0, "field": "f", "pointer": "no-slash"}},
        {"registry": {"artifact_id": "a", "key_path": "k"}},
        "adhoc",
        None,
    ],
)
def test_a_reference_of_the_wrong_shape_is_a_parameter_error(finished, reference: Any) -> None:  # noqa: ANN401 -- whatever the request held
    context, _case_dir, _source = finished
    assert _refused(lambda: _by_ref(context, input_ref=reference))[0] == "E_ADHOC_PARAM_INVALID"


def test_a_reference_replaces_the_input_of_cyberchef_so_its_own_input_and_range_are_refused(finished) -> None:
    context, _case_dir, source = finished
    for name in ("input", "offset", "length"):
        args = {"recipe": [{"op": "To Hex"}], name: "00" if name == "input" else 1}
        code, details = _refused(lambda args=args: _by_ref(context, tool="cyberchef.bake", args=args, input_ref=_adhoc(source)))
        assert (code, details.get("conflicts_with")) == ("E_ADHOC_PARAM_INVALID", f"args.{name}")


def test_a_tool_that_reads_a_memory_image_takes_no_reference(finished) -> None:
    context, _case_dir, source = finished
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "tool": "windows.pslist.PsList", "input_ref": _adhoc(source)}
    code, details = _refused(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments))
    assert (code, details["field"]) == ("E_ADHOC_PARAM_INVALID", "input_ref")


def test_without_a_reference_the_artifact_is_still_required(finished) -> None:
    context, _case_dir, _source = finished
    arguments = {k: v for k, v in _arguments().items() if k != "artifact_id"}
    code, details = _refused(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments))
    assert (code, details["field"]) == ("E_ADHOC_PARAM_INVALID", "artifact_id")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"operation_id": "no-such-job"}, "not_found"),
        ({"operation_id": "../escape"}, "not_found"),
        ({"row": 1}, "not_found"),
        ({"field": "nothing"}, "not_found"),
    ],
)
def test_an_adhoc_reference_that_names_nothing_is_not_found(finished, change: dict[str, Any], reason: str) -> None:
    context, _case_dir, source = finished
    body = {"operation_id": source, "row": 0, "field": "match", **change}
    code, details = _refused(lambda: _by_ref(context, input_ref={"adhoc": body}))
    assert (code, details["reason"]) == ("E_ADHOC_REF_INVALID", reason)


def test_a_job_that_is_not_completed_cannot_be_referred_to(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _case_dir, _source = finished
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        running = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments()).operation_id
    code, details = _refused(lambda: _by_ref(context, input_ref=_adhoc(running)))
    assert (code, details["reason"]) == ("E_ADHOC_REF_INVALID", "not_completed")


@pytest.mark.parametrize(("state", "end_code"), [("failed", "E_TOOL_EXEC_FAILED"), ("canceled", "E_CANCELED_BY_USER"), ("indeterminate", None)])
def test_a_job_that_ended_without_a_result_is_not_waited_for(finished, monkeypatch: pytest.MonkeyPatch, state: str, end_code: str | None) -> None:
    context, case_dir, _source = finished
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        ended = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments()).operation_id
    if end_code is None:
        # Started, no end record, no lock.
        with adhoc_jobs.accept_lock(case_dir):
            adhoc_jobs.update_job(case_dir, ended, started_at=datetime.now(UTC))
        monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    else:
        _record(context, case_dir, ended, "adhoc_analysis_finish", end_code, "a message")
    code, details = _refused(lambda: _by_ref(context, input_ref=_adhoc(ended)))
    assert (code, details["reason"], details["state"]) == ("E_ADHOC_REF_INVALID", "no_result", state)


def test_a_job_without_an_acceptance_record_is_not_found(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3  # noqa: PLC0415
    from contextlib import closing  # noqa: PLC0415

    from atoami.core.operation_log import operation_log_path  # noqa: PLC0415

    context, case_dir, _source = finished
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        left = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments()).operation_id
    # What a failed acceptance leaves when its cleanup cannot remove job.json.
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn, conn:
        conn.execute("DELETE FROM operation_entries WHERE operation_id = ?", (left,))
    assert read_job(case_dir, left) is not None
    code, details = _refused(lambda: _by_ref(context, input_ref=_adhoc(left)))
    assert (code, details["reason"]) == ("E_ADHOC_REF_INVALID", "not_found")


def test_a_job_of_another_host_is_not_found(finished) -> None:
    context, _case_dir, source = finished
    code, details = _refused(lambda: _by_ref(context, host_id="OTHER", input_ref=_adhoc(source)))
    assert code in {"E_ADHOC_REF_INVALID", "E_INPUT_NOT_FOUND"}
    assert details.get("reason", "not_found") == "not_found"


def test_the_verified_artifact_reaches_the_access_entry_even_when_the_job_is_gone_and_is_not_in_the_result(
    finished, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil  # noqa: PLC0415

    from atoami.core.adhoc_jobs import job_dir  # noqa: PLC0415

    context, case_dir, source = finished
    arguments = {**{k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}, "input_ref": _adhoc(source)}
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        accepted = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)
    shutil.rmtree(job_dir(case_dir, accepted.operation_id))  # a delete-adhoc-job between the handler's return and its audit entry
    entry = adhoc_memory.audit_memory_start(context, arguments, accepted)
    assert (entry.requested_artifact_id, entry.artifact_id) == (None, ARTIFACT_ID)
    assert "artifact_id" not in accepted.model_dump()
    assert set(accepted.model_dump()) == {"operation_id", "accepted_at", "warnings"}
