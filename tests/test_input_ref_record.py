# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``record`` form of ``input_ref``: a column of a row ``query_records`` returned (14.71 REF-002, REF-008 for this form).

The store is laid out as the runners lay it out under the artifact of a file job's case, the ``_ref`` is the one ``query_records``
returns, and the second job is accepted by reference and run by the real worker against the stub ``yr`` of ``test_file_jobs``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_memory, row_value
from atoami.mcp.errors import ToolFailure
from atoami.mcp.row_ref import decode_row_ref
from atoami.runners.files.ref_input import REF_INPUT_FILE
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID
from tests.mcp_harness import ok, rewrite_store, write_pattern_b_store, write_store
from tests.test_file_jobs import ARTIFACT_ID, _arguments, _fake_yr, _file_case  # noqa: PLC2701 -- the shared stub and its helpers
from tests.test_mcp_adhoc_memory import _access_rows, _spawn_with  # noqa: PLC2701

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

SCRIPT = "Write-Host SCRIPT-0123456789"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
AMCACHE = "atoami.runners.amcache.amcacheparser.AmcacheParserRunner"
TIME = {"timestamp": "2024-01-15T09:00:00.000000Z", "timestamp_unix_ms": 1705309200000}


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_memory, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_memory, "_START_POLL_SECONDS", 0.02)


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path]:
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _file_case(tmp_path, yr)
    details = json.dumps({"EventData": {"ScriptBlockText": SCRIPT, "MessageNumber": 1}})
    rows = [
        {
            "channel": "Microsoft-Windows-PowerShell/Operational",
            "event_id": 4104,
            "record_id": 1,
            "rule_title": "r",
            "computer": "dc01",
            "details": details,
            **TIME,
        },
        {"channel": "Security", "event_id": 4624, "record_id": 2, "rule_title": "r", "computer": "dc01", "details": "{}", **TIME},
    ]
    write_store(case_dir, HOST_ID, ARTIFACT_ID, "event_timeline", rows, source=EVTX_DUMP)
    write_pattern_b_store(
        case_dir,
        HOST_ID,
        ARTIFACT_ID,
        "amcache_file_entries",
        [
            {
                "source_file": "A.hve",
                "row_index": 0,
                "full_path": "C:/with-children.exe",
                "events": [(None, TIME["timestamp"], TIME["timestamp_unix_ms"], "t"), (None, TIME["timestamp"], 1, "u")],
            },
            {"source_file": "A.hve", "row_index": 1, "full_path": "C:/alone.exe"},
        ],
        source=AMCACHE,
    )
    return context, case_dir


def _ref_of(context: McpContext, capability: str = "event_timeline", **where: Any) -> str:  # noqa: ANN401 -- the where of the query
    body = ok(
        context,
        "query_records",
        {"case_id": CASE_ID, "capability": capability, "source": "all", "fields": ["_source"], **({"where": where} if where else {})},
    )
    assert body["items"]
    return str(body["items"][0]["_ref"])


def _request(**input_ref: Any) -> dict[str, Any]:  # noqa: ANN401 -- the form
    arguments = {k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}
    return {**arguments, "input_ref": input_ref}


def _accept(context: McpContext, monkeypatch: pytest.MonkeyPatch, **input_ref: Any) -> str:  # noqa: ANN401 -- the form
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return str(adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _request(**input_ref)).operation_id)


def _run(context: McpContext, case_dir: Path, operation_id: str) -> Any:  # noqa: ANN401 -- the worker's end
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="t",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=1000,
    )


def _refused(context: McpContext, **input_ref: Any) -> tuple[str, dict[str, Any]]:  # noqa: ANN401 -- the form
    with pytest.raises(ToolFailure) as caught:
        adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _request(**input_ref))
    return caught.value.error_object.error_code, caught.value.error_object.details


def _finish(case_dir: Path, operation_id: str) -> dict[str, Any]:
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        details = conn.execute(
            "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_analysis_finish'", (operation_id,)
        ).fetchone()[0]
    return json.loads(details)


def test_a_json_column_of_a_row_not_in_the_default_projection_is_read_through_a_pointer(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    ref = _ref_of(context, event_id=4104)
    operation_id = _accept(context, monkeypatch, record={"ref": ref, "field": "details", "pointer": "/EventData/ScriptBlockText"})
    end = _run(context, case_dir, operation_id)
    assert end.end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, operation_id)
    assert (job["input_sha256"], job["input_length"]) == (hashlib.sha256(SCRIPT.encode()).hexdigest(), len(SCRIPT))
    assert (job["host_id"], job["artifact_id"]) == (HOST_ID, ARTIFACT_ID)
    assert not (job_dir(case_dir, operation_id) / REF_INPUT_FILE).exists()


def test_the_records_hold_the_parts_of_the_ref_and_no_value(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    ref = _ref_of(context, event_id=4104)
    parts = decode_row_ref(ref)
    operation_id = _accept(context, monkeypatch, record={"ref": ref, "field": "details", "pointer": "/EventData/ScriptBlockText"})
    _run(context, case_dir, operation_id)
    stored = read_job(case_dir, operation_id)["input_ref"]["record"]
    assert (stored["ref"]["host_id"], stored["ref"]["capability"], stored["ref"]["row_id"], stored["ref"]["generation"]) == (
        parts.host_id,
        parts.capability,
        parts.row_id,
        parts.generation,
    )
    assert ref not in json.dumps(read_job(case_dir, operation_id))  # the raw string is replaced by its parts
    assert _finish(case_dir, operation_id)["input_ref"]["record"]["ref"] == stored["ref"]
    for log in (operation_log_path(case_dir), case_dir / "access_log.sqlite"):
        assert not log.exists() or SCRIPT.encode() not in log.read_bytes()


def test_a_declared_source_is_kept_by_its_full_name_after_resolution(case, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRF-002: the ``_ref`` names the class; the record, the access log and the job keep the full source."""
    context, case_dir = case
    ref = _ref_of(context, event_id=4104)
    assert ref.split("/")[4] == "EvtxDumpRunner"
    operation_id = _accept(context, monkeypatch, record={"ref": ref, "field": "channel"})
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    assert read_job(case_dir, operation_id)["input_ref"]["record"]["ref"]["source"] == EVTX_DUMP
    assert _finish(case_dir, operation_id)["input_ref"]["record"]["ref"]["source"] == EVTX_DUMP


def test_the_access_log_keeps_the_ref_as_parts(case, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_mcp_adhoc_memory import _dispatched  # noqa: PLC0415

    context, case_dir = case
    ref = _ref_of(context, event_id=4104)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        _dispatched(
            adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _request(record={"ref": ref, "field": "details", "pointer": "/EventData/ScriptBlockText"})
        )
    logged = _access_rows(case_dir)[-1]["args"]["input_ref"]["record"]
    assert logged["ref"]["row_id"] == decode_row_ref(ref).row_id
    assert logged["ref"]["source"] == EVTX_DUMP
    assert ref not in json.dumps(logged)


def test_a_column_that_is_not_published_is_not_found(case) -> None:
    context, _case_dir = case
    code, details = _refused(context, record={"ref": _ref_of(context), "field": "no_such_column"})
    assert (code, details["reason"]) == ("E_ADHOC_REF_INVALID", "not_found")


def test_a_ref_from_before_a_reanalysis_is_stale(case) -> None:
    context, case_dir = case
    ref = _ref_of(context)
    rewrite_store(case_dir / HOST_ID / ARTIFACT_ID / "event_timeline" / "normalized.sqlite")  # a run advances the store's generation
    code, details = _refused(context, record={"ref": ref, "field": "computer"})
    assert (code, details["reason"]) == ("E_ADHOC_REF_INVALID", "stale")


@pytest.mark.parametrize("edit", ["host", "case"])
def test_a_ref_of_another_host_or_case_is_not_found(case, edit: str) -> None:
    context, _case_dir = case
    ref = decode_row_ref(_ref_of(context))
    from dataclasses import replace  # noqa: PLC0415

    from atoami.mcp.row_ref import encode_row_ref  # noqa: PLC0415

    other = replace(ref, host_id="OTHER") if edit == "host" else replace(ref, case_id="OTHER-CASE")
    code, details = _refused(context, record={"ref": encode_row_ref(other), "field": "computer"})
    assert (code, details["reason"]) == ("E_ADHOC_REF_INVALID", "not_found")


def test_a_ref_that_is_not_one_is_undecodable_at_acceptance(case) -> None:
    context, _case_dir = case
    code, details = _refused(context, record={"ref": "not-a-ref", "field": "computer"})
    assert (code, details["reason"]) == ("E_ADHOC_REF_INVALID", "undecodable")


def test_a_ref_edited_to_another_row_reads_that_row_and_one_with_no_row_fails_the_job_as_not_found(case, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace  # noqa: PLC0415

    from atoami.mcp.row_ref import encode_row_ref  # noqa: PLC0415

    context, case_dir = case
    ref = decode_row_ref(_ref_of(context, event_id=4104))
    other_row = _accept(context, monkeypatch, record={"ref": encode_row_ref(replace(ref, row_id=ref.row_id + 1)), "field": "channel"})
    assert _run(context, case_dir, other_row).end is AdhocJobEnd.COMPLETED
    assert read_job(case_dir, other_row)["input_sha256"] == hashlib.sha256(b"Security").hexdigest()
    missing = _accept(context, monkeypatch, record={"ref": encode_row_ref(replace(ref, row_id=999)), "field": "channel"})
    end = _run(context, case_dir, missing)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    assert _finish(case_dir, missing)["reason"] == "not_found"


def test_a_store_that_changes_while_the_value_is_read_ends_the_job_as_stale_without_writing_the_bytes(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    ref = _ref_of(context, event_id=4104)
    operation_id = _accept(context, monkeypatch, record={"ref": ref, "field": "details", "pointer": "/EventData/ScriptBlockText"})
    real_read = row_value.read_store
    store = case_dir / HOST_ID / ARTIFACT_ID / "event_timeline" / "normalized.sqlite"

    def changing(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- read_store's own arguments
        rows = real_read(*args, **kwargs)
        rewrite_store(store)  # a reanalysis commits between the generation check and the end of the read
        return rows

    monkeypatch.setattr(row_value, "read_store", changing)
    end = _run(context, case_dir, operation_id)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    details = _finish(case_dir, operation_id)
    assert details["reason"] == "stale"
    assert "input_sha256" not in details
    assert "input_sha256" not in {key for key, value in read_job(case_dir, operation_id).items() if value}
    assert not (job_dir(case_dir, operation_id) / REF_INPUT_FILE).exists()


def test_a_pattern_b_ref_reads_the_parent_column_of_the_row_it_names(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    refs = {}
    cursor = None
    while True:
        body = ok(
            context,
            "query_records",
            {
                "case_id": CASE_ID,
                "capability": "amcache_file_entries",
                "source": "all",
                "fields": ["full_path"],
                **({"cursor": cursor} if cursor else {}),
            },
        )
        for item in body["items"]:
            refs.setdefault(item["full_path"], []).append(item["_ref"])
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break
    assert {path: len(found) for path, found in refs.items()} == {"C:/with-children.exe": 2, "C:/alone.exe": 1}
    for path, found in refs.items():
        for ref in found:
            operation_id = _accept(context, monkeypatch, record={"ref": ref, "field": "full_path"})
            assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
            assert read_job(case_dir, operation_id)["input_sha256"] == hashlib.sha256(path.encode()).hexdigest()
    assert decode_row_ref(refs["C:/alone.exe"][0]).child_id is None


def _edited(context: McpContext, **changes: Any) -> str:  # noqa: ANN401 -- the parts to change
    from dataclasses import replace  # noqa: PLC0415

    from atoami.mcp.row_ref import encode_row_ref  # noqa: PLC0415

    return encode_row_ref(replace(decode_row_ref(_ref_of(context, event_id=4104)), **changes))


def test_a_ref_whose_source_is_not_the_rows_reads_nothing(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    operation_id = _accept(context, monkeypatch, record={"ref": _edited(context, source="unrelated.runner"), "field": "channel"})
    end = _run(context, case_dir, operation_id)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    assert _finish(case_dir, operation_id)["reason"] == "not_found"


def test_a_pattern_b_ref_with_the_wrong_parent_source_reads_nothing(case, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace  # noqa: PLC0415

    from atoami.mcp.row_ref import encode_row_ref  # noqa: PLC0415

    context, case_dir = case
    ref = replace(decode_row_ref(_ref_of(context, "amcache_file_entries")), source="unrelated.runner")
    operation_id = _accept(context, monkeypatch, record={"ref": encode_row_ref(ref), "field": "full_path"})
    assert _run(context, case_dir, operation_id).error_code == "E_ADHOC_REF_INVALID"
    assert _finish(case_dir, operation_id)["reason"] == "not_found"


def test_a_flat_capability_ref_with_a_child_id_is_not_found_at_acceptance(case) -> None:
    context, _case_dir = case
    code, details = _refused(context, record={"ref": _edited(context, child_id=1), "field": "channel"})
    assert (code, details["reason"]) == ("E_ADHOC_REF_INVALID", "not_found")


def test_a_row_that_vanishes_with_a_generation_change_is_stale_not_missing(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    operation_id = _accept(context, monkeypatch, record={"ref": _ref_of(context, event_id=4104), "field": "channel"})
    store = case_dir / HOST_ID / ARTIFACT_ID / "event_timeline" / "normalized.sqlite"
    real_read = row_value.read_store

    def vanish(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- read_store's own arguments
        with closing(sqlite3.connect(store)) as conn:
            conn.execute("DELETE FROM records")  # a reanalysis replaced the rows ...
            conn.commit()
        rewrite_store(store)  # ... and advanced the generation
        return real_read(*args, **kwargs)

    monkeypatch.setattr(row_value, "read_store", vanish)
    assert _run(context, case_dir, operation_id).error_code == "E_ADHOC_REF_INVALID"
    assert _finish(case_dir, operation_id)["reason"] == "stale"


def test_an_unreadable_store_is_the_stores_failure_not_a_missing_artifact(case) -> None:
    context, case_dir = case
    ref = _ref_of(context, event_id=4104)
    (case_dir / HOST_ID / ARTIFACT_ID / "event_timeline" / "normalized.sqlite").write_bytes(b"this is not an sqlite database" * 100)
    code, _details = _refused(context, record={"ref": ref, "field": "channel"})
    assert code == "E_INTERNAL"


def test_the_logged_ref_is_bounded_and_marked_whether_it_decodes_or_not() -> None:

    from atoami.mcp import input_ref  # noqa: PLC0415
    from atoami.mcp.row_ref import RowRef, encode_row_ref  # noqa: PLC0415

    long_source = "s." * 2500
    ref = encode_row_ref(RowRef("IR", "H", "A", "event_timeline", long_source, 1, None, "g"))
    logged = input_ref.logged({"record": {"ref": ref, "field": "f"}})["record"]["ref"]
    assert len(logged["source"]) == 1024
    assert logged["source_sha256"] == hashlib.sha256(long_source.encode()).hexdigest()
    assert "source_sha256" in logged
    assert "case_id_sha256" not in logged  # what the bound did not change carries no mark
    junk = "x" * 5000
    kept = input_ref.logged({"record": {"ref": junk, "field": "f"}})["record"]
    assert len(kept["ref"]) == 1024
    assert kept["ref_sha256"] == hashlib.sha256(junk.encode()).hexdigest()


def test_a_row_of_a_source_the_capability_no_longer_declares_is_read_by_its_full_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRF-006: a retired runner that shares a declared runner's class name; its row's ``_ref`` writes the source in full and names that row."""
    retired = EVTX_DUMP.replace("runners.evtx.evtx_dump", "runners.retired.evtx_dump")
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _file_case(tmp_path, yr)
    rows = [{"channel": "Retired", "event_id": 1, "record_id": 1, "rule_title": "r", "computer": "dc01", "details": "{}", **TIME}]
    write_store(case_dir, HOST_ID, ARTIFACT_ID, "event_timeline", rows, source=retired)
    ref = _ref_of(context)
    assert ref.split("/")[4] == retired
    assert decode_row_ref(ref).source == retired
    operation_id = _accept(context, monkeypatch, record={"ref": ref, "field": "channel"})
    end = _run(context, case_dir, operation_id)
    assert end.end == AdhocJobEnd.COMPLETED
    assert read_job(case_dir, operation_id)["input_ref"]["record"]["ref"]["source"] == retired


def test_a_pointer_reads_the_stored_column_whichever_array_offset_and_filter_the_ref_came_from(case, monkeypatch: pytest.MonkeyPatch) -> None:
    """AIB-014: ``_truncated`` keys count the array as returned (after ``files_loaded_filter``, in the whole array); an ``input_ref`` pointer counts the stored column."""
    from tests.mcp_harness import write_prefetch_store  # noqa: PLC0415

    context, case_dir = case
    loaded = ["\\VOLUME{01dc}\\WINDOWS\\a.dll", "\\VOLUME{01dc}\\USERS\\b.dll", "\\VOLUME{01dc}\\USERS\\" + "c" * 2000]
    row = {
        "executable_name": "A.EXE",
        "pf_hash": "h",
        "source_file": "A.pf",
        "files_loaded": json.dumps(loaded),
        "events": [("exec", TIME["timestamp"], TIME["timestamp_unix_ms"], "last_run")],
    }
    write_prefetch_store(case_dir, HOST_ID, ARTIFACT_ID, [row])

    def read(mode: str) -> dict[str, Any]:
        arguments = {
            "case_id": CASE_ID,
            "capability": "prefetch_execution",
            "fields": ["files_loaded"],
            "array_offset": 1,
            "files_loaded_filter": mode,
        }
        return ok(context, "query_records", arguments)["items"][0]

    filtered, everything = read("user_writable"), read("all")
    assert filtered["files_loaded"][0] != everything["files_loaded"][0]  # the same index names different items in the two views
    assert filtered["_truncated"] == {"/files_loaded": 2, "/files_loaded/1": 2000 + len("\\VOLUME{01dc}\\USERS\\")}
    assert everything["files_loaded"][0] == loaded[1]
    ref = everything["_ref"]
    right = _accept(context, monkeypatch, record={"ref": ref, "field": "files_loaded", "pointer": "/1"})
    assert _run(context, case_dir, right).end is AdhocJobEnd.COMPLETED
    assert read_job(case_dir, right)["input_sha256"] == hashlib.sha256(loaded[1].encode()).hexdigest()
    wrong = _accept(context, monkeypatch, record={"ref": ref, "field": "files_loaded", "pointer": "/files_loaded/1"})
    end = _run(context, case_dir, wrong)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    assert _finish(case_dir, wrong)["reason"] == "not_found"
