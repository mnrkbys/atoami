# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The number of items of a returned array (docs/design/14-quality-and-ops.md 14.74, AIB-*; ADR-0205).

The cutting function and ``query_records`` are checked here, with ``query_by_intent`` and ``get_adhoc_result`` for the rules they share.
AIB-012 uses real data outside the repository and is the leader's.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from atoami.config import McpQueryConfig, load_mcp_config
from atoami.core import adhoc_jobs
from atoami.mcp.value_length import ValueWindow, cut_row
from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_prefetch_store, write_store
from tests.test_adhoc_result_filter import _call, _job
from tests.test_mcp_adhoc_memory import _fast_start_watch  # noqa: F401 -- an autouse fixture the module under test needs

EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)
CALL = {"case_id": "IR-1", "capability": "event_timeline", "source": "all"}


def _window(items: int = 100, array_offset: int = 0, chars: int = 1024, offset: int = 0) -> ValueWindow:
    return ValueWindow(chars=chars, offset=offset, array_items=items, array_offset=array_offset)


def _stamp(seconds: int) -> dict[str, Any]:
    moment = BASE + timedelta(seconds=seconds)
    return {"timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "timestamp_unix_ms": int(moment.timestamp() * 1000)}


def _event(seconds: int, **columns: Any) -> dict[str, Any]:  # noqa: ANN401 -- a row sets whichever columns the test cares about
    return {"channel": "Security", "event_id": 4624, "record_id": seconds, "rule_title": "r", "computer": "dc01", **columns, **_stamp(seconds)}


def _context(tmp_path: Path, *rows: dict[str, Any]) -> Any:  # noqa: ANN401 -- an McpContext
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", list(rows), source=EVTX_DUMP)
    return make_context(cases)


def _query(context: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return ok(context, "query_records", {**CALL, **arguments})


# --- the cutting function ----------------------------------------------------------------------------------------------


def test_aib_001_an_array_without_an_array_ancestor_is_bounded_and_the_rest_is_not() -> None:
    row = {
        "column": list(range(150)),
        "details": {
            "inside_object": [f"i{n}" for n in range(150)],
            "outer": [list(range(150)), "x"],
            "exact": list(range(100)),
            "empty": [],
            "wide": {str(n): n for n in range(500)},
        },
    }
    assert cut_row(row, window=_window()) is True
    assert row["column"] == list(range(100))
    assert row["details"]["inside_object"] == [f"i{n}" for n in range(100)]
    assert row["details"]["outer"] == [list(range(150)), "x"]  # an array inside an array is returned whole
    assert (row["details"]["exact"], row["details"]["empty"]) == (list(range(100)), [])
    assert len(row["details"]["wide"]) == 500  # keys are not counted
    assert row["_truncated"] == {"/column": 150, "/details/inside_object": 150}


def test_aib_002_an_array_is_read_in_parts_that_join_to_the_whole() -> None:
    whole = list(range(250))
    parts: list[Any] = []
    for start in (0, 100, 200):
        row = {"a": list(whole)}
        cut_row(row, window=_window(items=100, array_offset=start))
        parts += row["a"]
        assert row["_truncated"] == {"/a": 250}
    assert parts == whole
    row = {"a": list(whole)}
    cut_row(row, window=_window(array_offset=250))
    assert row["a"] == []
    assert row["_truncated"] == {"/a": 250}
    short = {"a": []}
    assert cut_row(short, window=_window(array_offset=5)) is False  # nothing was left out of an empty array


def test_aib_003_the_array_is_bounded_first_and_the_strings_of_the_items_returned_are_cut_with_their_numbers_in_the_whole_array() -> None:
    row = {"a": ["z" * 50 if n in (3, 150, 151) else "s" for n in range(200)]}
    cut_row(row, window=_window(items=5, array_offset=150, chars=10))
    assert row["a"] == ["z" * 10, "z" * 10, "s", "s", "s"]
    assert row["_truncated"] == {"/a": 200, "/a/150": 50, "/a/151": 50}  # item 3 was not returned and is not listed


def test_aib_013_a_long_array_inside_an_array_is_returned_whole_whatever_the_offset() -> None:
    row = {"outer": [list(range(10_001))]}
    cut_row(row, window=_window(array_offset=0))
    assert row["outer"] == [list(range(10_001))]
    assert "_truncated" not in row
    row = {"outer": [list(range(10_001))]}
    cut_row(row, window=_window(array_offset=1))
    assert row["outer"] == []
    assert row["_truncated"] == {"/outer": 1}


def test_aib_005_a_json_text_is_a_string_and_the_added_items_are_kept() -> None:
    row = {"event_data": json.dumps(list(range(500))), "_ref": "r2:" + "x" * 2000, "details": [1, 2, 3]}
    cut_row(row, window=_window(items=2, chars=20), keep=("_ref",))
    assert row["event_data"] == json.dumps(list(range(500)))[:20]
    assert row["_ref"] == "r2:" + "x" * 2000
    assert row["details"] == [1, 2]
    assert row["_truncated"] == {"/event_data": len(json.dumps(list(range(500)))), "/details": 3}


# --- query_records -----------------------------------------------------------------------------------------------------


def test_aib_001_query_records_bounds_a_details_array_and_warns_once(tmp_path: Path) -> None:
    details = {"list": list(range(150)), "keep": [list(range(150))], "small": [1]}
    context = _context(tmp_path, _event(1, details=json.dumps(details)), _event(2, details=json.dumps({"list": list(range(150))})))
    body = _query(context, fields=["record_id", "details"])
    first, second = body["items"]
    assert first["details"]["list"] == list(range(100))
    assert first["details"]["keep"] == [list(range(150))]
    assert first["details"]["small"] == [1]
    assert (first["_truncated"], second["_truncated"]) == ({"/details/list": 150}, {"/details/list": 150})
    assert body["warnings"] == ["W_QUERY_VALUE_TRUNCATED"]


def test_aib_002_query_records_reads_an_array_in_parts(tmp_path: Path) -> None:
    context = _context(tmp_path, _event(1, details=json.dumps({"list": list(range(250))})))
    parts: list[int] = []
    for start in (0, 100, 200):
        item = _query(context, fields=["details"], array_offset=start)["items"][0]
        parts += item["details"]["list"]
        assert item["_truncated"] == {"/details/list": 250}
    assert parts == list(range(250))


def test_aib_008_zero_items_returns_each_bounded_array_empty_with_its_length(tmp_path: Path) -> None:
    context = _context(tmp_path, _event(1, details=json.dumps({"list": [1, 2], "empty": [], "outer": [[1], [2], [3]]})))
    body = _query(context, fields=["record_id", "details"], max_array_items=0)
    item = body["items"][0]
    assert item["details"] == {"list": [], "empty": [], "outer": []}
    assert item["_truncated"] == {"/details/list": 2, "/details/outer": 3}
    assert body["warnings"] == ["W_QUERY_VALUE_TRUNCATED"]


def test_aib_007_the_two_arguments_are_not_bound_by_a_continuation_cursor(tmp_path: Path) -> None:
    context = _context(tmp_path, *(_event(n, details=json.dumps({"list": list(range(100))})) for n in range(1, 6)))
    start = _query(context, count_only=True)["page"]["next_cursor"]
    middle = _query(context, cursor=start, limit=2, fields=["record_id"])["page"]["next_cursor"]
    read = {"cursor": middle, "limit": 2, "fields": ["record_id", "details"]}
    first = _query(context, **read, max_array_items=4, array_offset=10)
    again = _query(context, **read, max_array_items=2, array_offset=40)
    assert [item["record_id"] for item in first["items"]] == [item["record_id"] for item in again["items"]] == [3, 4]
    assert [item["details"]["list"] for item in first["items"]] == [[10, 11, 12, 13]] * 2
    assert [item["details"]["list"] for item in again["items"]] == [[40, 41]] * 2
    assert first["page"]["next_cursor"] == again["page"]["next_cursor"]
    assert _query(context, **read)["items"][0]["details"]["list"] == list(range(100))


def _prefetch_context(tmp_path: Path, loaded: list[str], **columns: Any) -> Any:  # noqa: ANN401 -- an McpContext
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("pf-001", "prefetch_dir"),))])
    row = {
        "executable_name": "A.EXE",
        "pf_hash": "h",
        "source_file": "A.pf",
        "files_loaded": json.dumps(loaded),
        **columns,
        "events": [("exec", _stamp(1)["timestamp"], _stamp(1)["timestamp_unix_ms"], "last_run")],
    }
    write_prefetch_store(case_dir, "DC01", "pf-001", [row])
    return make_context(cases)


def test_aib_004_files_loaded_is_bounded_after_the_filter_and_the_total_is_the_unfiltered_count(tmp_path: Path) -> None:
    loaded = [f"\\VOLUME{{01dc}}\\WINDOWS\\SYSTEM32\\D{n}.DLL" for n in range(40)] + [
        f"\\VOLUME{{01dc}}\\USERS\\A\\APPDATA\\F{n}.DLL" for n in range(130)
    ]
    context = _prefetch_context(tmp_path, loaded)
    call = {"case_id": "IR-1", "capability": "prefetch_execution", "fields": ["files_loaded"]}
    filtered = ok(context, "query_records", call)
    (item,) = filtered["items"]
    assert item["files_loaded"] == loaded[40:140]
    assert item["files_loaded_total"] == 170
    assert item["_truncated"] == {"/files_loaded": 130}
    assert set(filtered["warnings"]) == {"W_QUERY_FILES_LOADED_FILTERED", "W_QUERY_VALUE_TRUNCATED"}
    everything = ok(context, "query_records", {**call, "files_loaded_filter": "all"})["items"][0]
    assert everything["files_loaded"] == loaded[:100]
    assert everything["_truncated"] == {"/files_loaded": 170}
    assert everything["files_loaded_total"] == 170


def test_aib_006_query_by_intent_cuts_each_record_with_the_requests_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.mcp import query_by_intent  # noqa: PLC0415

    # No default projection of an intent holds an array, so the window the tool hands to the shared function is what is checked.
    context = _prefetch_context(tmp_path, [])
    seen: list[ValueWindow] = []
    real = query_by_intent.cut_row

    def spy(row: dict[str, Any], *, window: ValueWindow, keep: Any = ()) -> bool:  # noqa: ANN401 -- cut_row's own argument
        seen.append(window)
        return real(row, window=window, keep=keep)

    monkeypatch.setattr(query_by_intent, "cut_row", spy)
    ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution"})
    ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution", "max_array_items": 7, "array_offset": 3})
    assert seen == [ValueWindow(1024, 0, 100, 0), ValueWindow(1024, 0, 7, 3)]


def test_aib_006_get_adhoc_result_bounds_an_array_a_row_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"pid": 1, "name": [f"n{n}" for n in range(150)]}, {"pid": 2, "name": ["a"]}]
    context, case_dir, operation_id = _job(tmp_path, monkeypatch, rows)
    adhoc_jobs.update_job(case_dir, operation_id, columns=[{"name": "pid", "type": "integer"}, {"name": "name", "type": "text"}])
    result = _call(context, operation_id)
    first, second = result.items
    assert first["name"] == [f"n{n}" for n in range(100)]
    assert first["_truncated"] == {"/name": 150}
    assert second["name"] == ["a"]
    assert result.warnings.count("W_QUERY_VALUE_TRUNCATED") == 1
    rest = _call(context, operation_id, array_offset=100, max_array_items=100)
    assert rest.items[0]["name"] == [f"n{n}" for n in range(100, 150)]


# --- arguments, configuration and the schema ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "field"),
    [({"max_array_items": -1}, "max_array_items"), ({"max_array_items": 10001}, "max_array_items"), ({"array_offset": -1}, "array_offset")],
)
def test_aib_008_arguments_out_of_range_are_refused_by_the_three_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any], field: str
) -> None:
    context = _context(tmp_path, _event(1))
    for tool, call in (("query_records", CALL), ("query_by_intent", {"case_id": "IR-1", "intent": "program_execution"})):
        refused = error(context, tool, {**call, **arguments})
        assert (refused["error_code"], refused["details"]["field"]) == ("E_QUERY_INVALID_PARAM", field)
        if field == "max_array_items":
            assert refused["details"]["max_array_items"] == 10000
    adhoc_context, _case_dir, operation_id = _job(tmp_path / "adhoc", monkeypatch)
    with pytest.raises(Exception) as caught:  # noqa: PT011, B017 -- a ToolFailure, read below
        _call(adhoc_context, operation_id, **arguments)
    assert caught.value.error_object.details["field"] == field  # type: ignore[attr-defined]


def test_aib_009_the_default_is_checked_against_the_maximum_and_follows_a_lowered_one() -> None:
    for bad in ({"default_array_items": 10001}, {"default_array_items": 0}, {"max_array_items": 0}):
        with pytest.raises(ValidationError):
            McpQueryConfig(**bad)
    assert McpQueryConfig(max_array_items=50).effective_default_array_items == 50
    assert McpQueryConfig().effective_default_array_items == 100


@pytest.mark.parametrize("name", ["default_array_items", "max_array_items"])
@pytest.mark.parametrize("value", ["0", "-5", "1.5", "50.0", "'50'", "'many'", "true"])
def test_aib_009_a_value_that_is_not_a_positive_integer_is_a_validation_error(tmp_path: Path, name: str, value: str) -> None:
    path = tmp_path / "mcp.yaml"
    path.write_text(f"mcp:\n  query:\n    {name}: {value}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID"):
        load_mcp_config(path)


def test_aib_009_the_shipped_configuration_loads() -> None:
    query = load_mcp_config(Path("config/mcp.yaml")).mcp.query
    assert (query.effective_default_array_items, query.max_array_items) == (100, 10000)


def test_aib_009_a_lowered_maximum_alone_bounds_what_an_omitted_argument_returns(tmp_path: Path) -> None:
    context = _context(tmp_path, _event(1, details=json.dumps({"list": list(range(80))})))
    settings = context.mcp_config.mcp.query
    settings.max_array_items, settings.default_array_items = 50, None
    assert len(_query(context, fields=["details"])["items"][0]["details"]["list"]) == 50


def test_aib_011_the_response_is_measured_on_the_bounded_rows(tmp_path: Path) -> None:
    big = json.dumps({"list": ["p" * 100 for _ in range(400)]})
    context = _context(tmp_path, *(_event(n, details=big) for n in range(1, 6)))
    context.mcp_config.mcp.query.max_response_chars = 30_000
    body = _query(context, fields=["record_id", "details"], max_array_items=100)
    # Each row is about 10,500 characters once its array is bounded, so a page holds two of them; unbounded, none would fit with others.
    assert len(body["items"]) == 2
    assert "W_QUERY_PAGE_SIZE_LIMITED" in body["warnings"]


def test_aib_014_pointers_name_an_item_by_its_number_in_the_array_read(tmp_path: Path) -> None:
    long = "\\VOLUME{01dc}\\USERS\\A\\" + "c" * 2000
    loaded = ["\\VOLUME{01dc}\\WINDOWS\\a.dll", "\\VOLUME{01dc}\\USERS\\B.DLL", long]
    context = _prefetch_context(tmp_path, loaded)
    call = {"case_id": "IR-1", "capability": "prefetch_execution", "fields": ["files_loaded"]}
    filtered = ok(context, "query_records", call)["items"][0]
    assert filtered["files_loaded"] == [loaded[1], long[:1024]]
    assert filtered["_truncated"] == {"/files_loaded/1": len(long)}  # the number after the filter: c is the second item
    everything = ok(context, "query_records", {**call, "files_loaded_filter": "all"})["items"][0]
    assert everything["_truncated"] == {"/files_loaded/2": len(long)}  # in the stored column it is the third
    later = ok(context, "query_records", {**call, "files_loaded_filter": "all", "array_offset": 2})["items"][0]
    assert later["files_loaded"] == [long[:1024]]
    assert later["_truncated"] == {"/files_loaded": 3, "/files_loaded/2": len(long)}  # the number in the whole array, not in the slice
