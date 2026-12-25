# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A job whose input is an ``input_ref`` runs on ``ref-input.bin`` (14.71 REF-003, REF-006, REF-008 for the ``adhoc`` form).

The first job is a real completed ``yara_x.scan`` job (the stub ``yr`` of ``test_file_jobs``) whose result holds a distinctive string; the
second is accepted by reference and run by the real worker against the same stub.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_memory, adhoc_result
from atoami.runners.files.ref_input import (  # noqa: PLC2701 -- the pointer rules are checked on their own
    REF_INPUT_FILE,
    _string_at,
    read_value,
)
from atoami.runners.memory.adhoc import AdhocJobFailure
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID
from tests.test_file_jobs import _accept_and_run, _arguments, _runs, _scan_line  # noqa: PLC2701 -- the shared stub and its helpers
from tests.test_mcp_adhoc_memory import _spawn_with  # noqa: PLC2701

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

SECRET = "SECRET-MATCH-VALUE-0123"  # noqa: S105 -- a marker that must never reach a record


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


@pytest.fixture
def finished(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path, str, Path]:
    """A case with a completed scan whose row 0 matched ``SECRET``; returns the context, case, the job's id and the stub's record of runs."""
    output = _scan_line([{"identifier": "r", "tags": ["t"], "strings": [{"identifier": "$a", "offset": 7, "match": SECRET}]}])
    context, case_dir, _root, operation_id, _end, argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": [output]})
    return context, case_dir, operation_id, argvfile


def _by_ref(  # noqa: PLR0913 -- the case, the source job, the reference and the worker's bounds
    context: McpContext,
    case_dir: Path,
    source: str,
    monkeypatch: pytest.MonkeyPatch,
    **body: Any,  # noqa: ANN401 -- the keys of the form
) -> tuple[str, Any]:
    arguments = {k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}
    arguments["input_ref"] = {"adhoc": {"operation_id": source, "row": 0, "field": "match", **body}}
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments).operation_id
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=1000,
    )
    return operation_id, end


def _finish(case_dir: Path, operation_id: str) -> dict[str, Any]:
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        status, code, details = conn.execute(
            "SELECT result_status, error_code, details FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_analysis_finish'",
            (operation_id,),
        ).fetchone()
    return {"status": status, "error_code": code, "details": json.loads(details) if details else {}}


def test_the_tool_runs_on_the_value_written_to_ref_input_and_the_file_is_gone_afterwards(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, source, argvfile = finished
    operation_id, end = _by_ref(context, case_dir, source, monkeypatch)
    assert end.end is AdhocJobEnd.COMPLETED
    scan = [run for run in _runs(argvfile) if run["argv"][1] == "scan"][-1]
    assert scan["argv"][-1].endswith(REF_INPUT_FILE)
    assert scan["cwd"] == str(job_dir(case_dir, operation_id))
    assert not (job_dir(case_dir, operation_id) / REF_INPUT_FILE).exists()
    job = read_job(case_dir, operation_id)
    assert (job["input_sha256"], job["input_length"]) == (hashlib.sha256(SECRET.encode()).hexdigest(), len(SECRET))
    assert "path" not in job


def test_the_records_hold_the_reference_and_the_hash_and_length_but_never_the_value(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, source, _argvfile = finished
    operation_id, _end = _by_ref(context, case_dir, source, monkeypatch)
    finish = _finish(case_dir, operation_id)
    assert finish["status"] == "success"
    assert finish["details"]["input_ref"] == {"adhoc": {"operation_id": source, "row": 0, "field": "match"}}
    assert (finish["details"]["input_sha256"], finish["details"]["input_length"]) == (hashlib.sha256(SECRET.encode()).hexdigest(), len(SECRET))
    job_text = json.dumps(read_job(case_dir, operation_id))
    assert SECRET not in job_text
    # The value of the first job is in its result; no record of the second one, in the operation log or the access log, holds it.
    for log in (operation_log_path(case_dir), case_dir / "access_log.sqlite"):
        assert not log.exists() or SECRET.encode() not in log.read_bytes()


def test_get_adhoc_result_returns_the_reference_input(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, source, _argvfile = finished
    operation_id, _end = _by_ref(context, case_dir, source, monkeypatch)
    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id})
    assert result.model_dump()["input"] == {
        "artifact_id": job_artifact(case_dir, operation_id),
        "source": "ref",
        "ref": {"adhoc": {"operation_id": source, "row": 0, "field": "match"}},
        "sha256": hashlib.sha256(SECRET.encode()).hexdigest(),
        "length": len(SECRET),
    }


def job_artifact(case_dir: Path, operation_id: str) -> str:
    return str(read_job(case_dir, operation_id)["artifact_id"])


def test_a_value_that_is_not_a_string_fails_the_job_before_the_tool_runs(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, source, argvfile = finished
    scans_before = len([run for run in _runs(argvfile) if run["argv"][1] == "scan"])
    operation_id, end = _by_ref(context, case_dir, source, monkeypatch, field="offset")  # an integer column
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    assert len([run for run in _runs(argvfile) if run["argv"][1] == "scan"]) == scans_before
    details = _finish(case_dir, operation_id)["details"]
    assert details["reason"] == "not_text"
    assert "input_sha256" not in details
    assert "input_length" not in details
    assert "input_length" not in read_job(case_dir, operation_id)


def test_a_value_over_the_limit_fails_the_job_as_too_large(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, source, _argvfile = finished
    context.mcp_config.mcp.adhoc.refs.max_bytes = len(SECRET) - 1
    operation_id, end = _by_ref(context, case_dir, source, monkeypatch)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    assert _finish(case_dir, operation_id)["details"]["reason"] == "too_large"
    assert not (job_dir(case_dir, operation_id) / REF_INPUT_FILE).exists()
    context.mcp_config.mcp.adhoc.refs.max_bytes = len(SECRET)
    _, again = _by_ref(context, case_dir, source, monkeypatch)
    assert again.end is AdhocJobEnd.COMPLETED  # a value of exactly the limit is read


def _reason(call: Any) -> str:  # noqa: ANN401 -- a callable
    with pytest.raises(AdhocJobFailure) as caught:
        call()
    assert caught.value.error_code == "E_ADHOC_REF_INVALID"
    return str(caught.value.details["reason"])


DETAILS = {"a": {"b~c": "tilde", "d/e": "slash"}, "list": ["zero", {"k": "one"}], "n": 1, "none": None, "text": "t"}


@pytest.mark.parametrize(
    ("pointer", "expected"),
    [("/a/b~0c", "tilde"), ("/a/d~1e", "slash"), ("/list/0", "zero"), ("/list/1/k", "one"), ("/text", "t")],
)
def test_a_pointer_selects_a_string_inside_a_json_column(pointer: str, expected: str) -> None:
    assert _string_at(DETAILS, pointer) == expected


@pytest.mark.parametrize(
    ("value", "pointer", "reason"),
    [
        (DETAILS, "/missing", "not_found"),
        (DETAILS, "/list/2", "not_found"),
        (DETAILS, "/list/01", "not_found"),
        (DETAILS, "/list/-", "not_found"),
        (DETAILS, "/list/x", "not_found"),
        (DETAILS, "/n", "not_text"),
        (DETAILS, "/none", "not_text"),
        (DETAILS, "/a", "not_text"),
        (DETAILS, "", "not_text"),
        (DETAILS, None, "not_text"),
        ("plain text", "/x", "not_found"),
        ('{"x": "nested"}', "/x", "not_found"),  # a text column is never read as a JSON document
        (DETAILS, "/list/\u0661", "not_found"),  # an Arabic-Indic digit is no index
        (DETAILS, "/list/\u00b2", "not_found"),
        (DETAILS, "/list/" + "9" * 5000, "not_found"),
        (DETAILS, "/list/" + "9" * 19, "not_found"),
        (7, None, "not_text"),
        (True, None, "not_text"),
        (None, None, "not_text"),
    ],
)
def test_a_value_that_is_not_a_string_or_a_pointer_that_selects_nothing_is_refused(value: Any, pointer: str | None, reason: str) -> None:  # noqa: ANN401
    assert _reason(lambda: _string_at(value, pointer)) == reason


def test_read_value_bounds_the_size_in_utf8_bytes(finished) -> None:
    _context, case_dir, source, _argvfile = finished
    job = {"input_ref": {"adhoc": {"operation_id": source, "row": 0, "field": "match"}}, "ref_max_bytes": len(SECRET)}
    assert read_value(case_dir, job) == SECRET.encode()
    assert _reason(lambda: read_value(case_dir, {**job, "ref_max_bytes": len(SECRET) - 1})) == "too_large"
    assert _reason(lambda: read_value(case_dir, {**job, "input_ref": {"adhoc": {"operation_id": source, "row": 5, "field": "match"}}})) == "not_found"
    assert _reason(lambda: read_value(case_dir, {**job, "input_ref": {"adhoc": {"operation_id": source, "row": 0, "field": "nope"}}})) == "not_found"


def test_host_id_is_the_jobs_own(finished, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, source, _argvfile = finished
    operation_id, _end = _by_ref(context, case_dir, source, monkeypatch)
    assert read_job(case_dir, operation_id)["host_id"] == HOST_ID


def test_a_numeric_looking_token_is_still_a_key_of_an_object() -> None:
    assert _string_at({"\u0661": "digit key", "01": "zero key", "-": "dash key"}, "/\u0661") == "digit key"
    assert _string_at({"01": "zero key"}, "/01") == "zero key"
    assert _string_at({"-": "dash key"}, "/-") == "dash key"


def test_a_value_left_behind_fails_a_job_that_was_ending_well_and_is_reported_for_one_that_was_failing(
    finished, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pathlib import Path as _Path  # noqa: PLC0415

    context, case_dir, source, _argvfile = finished
    real_unlink = _Path.unlink

    def refuse(self: _Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002 -- Path.unlink's own signature
        if self.name == REF_INPUT_FILE:
            raise PermissionError(13, "denied")
        real_unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(_Path, "unlink", refuse)
        operation_id, end = _by_ref(context, case_dir, source, monkeypatch)
        assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_INTERNAL")
        assert _finish(case_dir, operation_id)["details"]["temporary_files_left"] == 1
        # A job that fails for another reason keeps that failure, and still says the file stayed.
        context.mcp_config.mcp.adhoc.refs.max_bytes = 1
        failing, end = _by_ref(context, case_dir, source, monkeypatch)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    assert _finish(case_dir, failing)["details"]["reason"] == "too_large"


def test_a_pointer_reads_the_json_text_of_the_columns_that_are_stored_that_way_and_of_no_other() -> None:
    document = json.dumps({"ScriptBlockText": "sample", "n": 1})
    for field in ("event_data", "user_data", "args", "incomplete_fields"):
        assert _string_at(document, "/ScriptBlockText", field) == "sample"
        assert _reason(lambda field=field: _string_at(document, "/n", field)) == "not_text"
    assert _reason(lambda: _string_at("not json", "/x", "event_data")) == "not_found"
    for field in ("match", "meta", "details", ""):
        assert _reason(lambda field=field: _string_at(document, "/ScriptBlockText", field)) == "not_found"  # ordinary text is never parsed


def test_a_ref_input_that_stays_adds_to_the_count_a_tool_already_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path as _Path  # noqa: PLC0415
    from types import SimpleNamespace  # noqa: PLC0415

    from atoami.runners.files.ref_input import _remove  # noqa: PLC2701 -- the cleanup is checked on its own

    stuck = tmp_path / REF_INPUT_FILE
    stuck.write_bytes(b"x")
    progress = SimpleNamespace(facts={"temporary_files_left": 3})

    def refuse(self: _Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002 -- Path.unlink's own signature
        del self, missing_ok
        raise PermissionError(13, "denied")

    monkeypatch.setattr(_Path, "unlink", refuse)
    assert _remove(stuck, progress) is False
    assert progress.facts["temporary_files_left"] == 4
    monkeypatch.undo()
    assert _remove(stuck, progress) is True
    assert not stuck.exists()
    assert progress.facts["temporary_files_left"] == 4  # a removal that works changes nothing
