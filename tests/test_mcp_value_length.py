# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The length of a returned string (docs/mcp/02-query-contract.md「値の長さ」, ADR-0192, 14.63 QVC-*).

``query_records`` and ``query_by_intent`` are checked here; ``get_adhoc_result`` shares the cutting function and is
checked with the ad-hoc result tests.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from atoami.config import McpQueryConfig
from atoami.mcp.value_length import ValueWindow, cut_row
from tests.mcp_harness import error, host_entry, make_context, ok, rewrite_store, write_case, write_prefetch_store, write_store

EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)


def _stamp(seconds: int) -> dict[str, Any]:
    moment = BASE + timedelta(seconds=seconds)
    return {"timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "timestamp_unix_ms": int(moment.timestamp() * 1000)}


def _event(seconds: int, **columns: Any) -> dict[str, Any]:  # noqa: ANN401 -- a row sets whichever columns the test cares about
    return {"channel": "Security", "event_id": 4624, "record_id": seconds, "rule_title": "r", "computer": "dc01", **columns, **_stamp(seconds)}


def _context(tmp_path: Path, *rows: dict[str, Any]) -> Any:  # noqa: ANN401 -- an McpContext
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"), ("pf-001", "prefetch_dir")))])
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", list(rows), source=EVTX_DUMP)
    return make_context(cases)


def _query(context: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return ok(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", **arguments})


def _refused(context: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", **arguments})


def _window(chars: int, offset: int = 0, items: int = 100, array_offset: int = 0) -> ValueWindow:
    return ValueWindow(chars=chars, offset=offset, array_items=items, array_offset=array_offset)


# --- the cutting function ----------------------------------------------------------------------------------------------


def test_qvc_001_every_string_is_cut_and_nothing_else_is() -> None:
    row = {
        "_host_id": "H" * 50,
        "text": "a" * 2000,
        "number": 7,
        "flag": True,
        "nothing": None,
        "details": {"name": {"deep": "b" * 2000, "n": 1}, "list": ["c" * 2000, 3, None, ["d" * 5]], "K" * 2000: "short"},
    }
    cut = cut_row(row, window=_window(1024, 0), keep=("_host_id",))
    assert cut is True
    assert row["_host_id"] == "H" * 50
    assert row["text"] == "a" * 1024
    assert (row["number"], row["flag"], row["nothing"]) == (7, True, None)
    assert row["details"]["name"] == {"deep": "b" * 1024, "n": 1}
    assert row["details"]["list"] == ["c" * 1024, 3, None, ["d" * 5]]
    assert row["details"]["K" * 2000] == "short"
    assert row["_truncated"] == {"/text": 2000, "/details/name/deep": 2000, "/details/list/0": 2000}


def test_qvc_002_a_row_with_nothing_to_cut_has_no_truncated() -> None:
    row = {"text": "a" * 1024, "empty": "", "details": {"x": "y"}}
    assert cut_row(row, window=_window(1024, 0)) is False
    assert "_truncated" not in row


def test_qvc_003_json_pointer_escapes_the_slash_and_the_tilde() -> None:
    row = {"details": {"a/b~c": "x" * 20, "files": ["p", "q" * 20]}}
    cut_row(row, window=_window(10, 0))
    assert row["_truncated"] == {"/details/a~1b~0c": 20, "/details/files/1": 20}


def test_qvc_005_characters_are_code_points_and_a_start_is_a_fragment() -> None:
    row = {"emoji": "\U0001f600" * 5, "short": "abc"}
    cut_row(row, window=_window(2, 1))
    assert row["emoji"] == "\U0001f600" * 2
    assert row["short"] == "bc"
    assert row["_truncated"] == {"/emoji": 5, "/short": 3}


# --- query_records ------------------------------------------------------------------------------------------------------


def test_qvc_001_query_records_cuts_columns_and_nested_strings_and_warns_once(tmp_path: Path) -> None:
    details = {"EventData": {"ScriptBlockText": "s" * 2000, "Count": 3}, "list": ["l" * 2000]}
    context = _context(tmp_path, _event(1, rule_title="t" * 2000, details=json.dumps(details)), _event(2, rule_title="u" * 2000))
    body = _query(context, fields=["event_id", "rule_title", "details"])
    first, second = body["items"]
    assert first["rule_title"] == "t" * 1024
    assert first["details"]["EventData"] == {"ScriptBlockText": "s" * 1024, "Count": 3}
    assert first["_truncated"] == {"/rule_title": 2000, "/details/EventData/ScriptBlockText": 2000, "/details/list/0": 2000}
    assert second["_truncated"] == {"/rule_title": 2000}
    assert (first["event_id"], first["_host_id"], first["_artifact_id"], first["_source"]) == (4624, "DC01", "evtx-001", EVTX_DUMP)
    assert body["warnings"] == ["W_QUERY_VALUE_TRUNCATED"]


def test_qvc_002_a_value_of_exactly_the_default_is_whole(tmp_path: Path) -> None:
    context = _context(tmp_path, _event(1, rule_title="t" * 1024))
    body = _query(context, fields=["rule_title"])
    assert "_truncated" not in body["items"][0]
    assert body["warnings"] == []


def test_qvc_004_a_long_value_is_read_in_two_parts_that_join_to_the_whole(tmp_path: Path) -> None:
    whole = "".join(chr(ord("a") + index % 26) for index in range(70_000))
    context = _context(tmp_path, _event(1, rule_title=whole))
    first = _query(context, fields=["rule_title"], max_value_chars=65536)["items"][0]
    second = _query(context, fields=["rule_title"], max_value_chars=65536, value_offset=65536)["items"][0]
    assert first["rule_title"] + second["rule_title"] == whole
    assert (first["_truncated"], second["_truncated"]) == ({"/rule_title": 70_000}, {"/rule_title": 70_000})
    past = _query(context, fields=["rule_title"], value_offset=70_000)["items"][0]
    assert past["rule_title"] == ""


def test_qvc_007_filters_order_and_count_work_on_the_stored_value(tmp_path: Path) -> None:
    # The record ids run against the times, so the time order differs from the default one; every row but the last matches.
    context = _context(
        tmp_path,
        _event(3, record_id=1, rule_title="a" * 2000 + "needle"),
        _event(1, record_id=2, rule_title="b" * 2000 + "needle"),
        _event(2, record_id=3, rule_title="c" * 2000 + "needle"),
        _event(4, rule_title="plain"),
    )
    where = {"rule_title": {"contains": "needle"}}
    by_default = [item["record_id"] for item in _query(context, fields=["record_id"], where=where)["items"]]
    assert by_default == [1, 2, 3]
    uncut = _query(context, fields=["record_id", "timestamp"], where=where, order="time", max_value_chars=65536)
    # A window that leaves the returned timestamps empty or as fragments does not move or drop a row.
    cut = _query(context, fields=["record_id", "timestamp"], where=where, order="time", max_value_chars=1, value_offset=5000)
    assert [item["record_id"] for item in uncut["items"]] == [item["record_id"] for item in cut["items"]] == [2, 3, 1]
    assert {item["timestamp"] for item in cut["items"]} == {""}
    narrow = _query(context, fields=["record_id", "timestamp"], where=where, order="time_desc", max_value_chars=2, value_offset=3)
    assert [item["record_id"] for item in narrow["items"]] == [1, 3, 2]
    counted = _query(context, count_only=True, where=where, max_value_chars=1)
    assert counted["count"] == 3


def test_qvc_008_the_two_arguments_are_not_bound_by_a_cursor_and_a_page_is_read_again_from_its_cursor(tmp_path: Path) -> None:
    context = _context(tmp_path, *(_event(index, rule_title=f"{index}" * 3000) for index in range(1, 6)))
    start = _query(context, count_only=True)["page"]["next_cursor"]
    first = _query(context, cursor=start, limit=2, fields=["record_id", "rule_title"])
    middle = first["page"]["next_cursor"]
    second = _query(context, cursor=middle, limit=2, fields=["record_id", "rule_title"], max_value_chars=10, value_offset=3000)
    assert [item["record_id"] for item in second["items"]] == [3, 4]
    # Reading a page again with only the window changed returns the same rows in the same order.
    again = _query(context, cursor=middle, limit=2, fields=["record_id", "rule_title"], max_value_chars=4000)
    assert [item["record_id"] for item in again["items"]] == [3, 4]
    assert [item["rule_title"] for item in again["items"]] == ["3" * 3000, "4" * 3000]
    restart = _query(context, cursor=start, limit=2, fields=["record_id", "rule_title"], max_value_chars=4000)
    assert [item["rule_title"] for item in restart["items"]] == ["1" * 3000, "2" * 3000]
    # The store changing in between is still caught.
    store = tmp_path / "cases" / "IR-1" / "DC01" / "evtx-001" / "event_timeline" / "normalized.sqlite"
    rewrite_store(store)
    for cursor in (start, middle):
        assert _refused(context, cursor=cursor, limit=2, max_value_chars=4000)["error_code"] == "E_QUERY_STORE_CHANGED"


@pytest.mark.parametrize(
    ("arguments", "field"),
    [({"max_value_chars": 0}, "max_value_chars"), ({"max_value_chars": 65537}, "max_value_chars"), ({"value_offset": -1}, "value_offset")],
)
def test_qvc_009_arguments_out_of_range_are_refused(tmp_path: Path, arguments: dict[str, Any], field: str) -> None:
    context = _context(tmp_path, _event(1))
    refused = _refused(context, **arguments)
    assert refused["error_code"] == "E_QUERY_INVALID_PARAM"
    assert refused["details"]["field"] == field
    if field == "max_value_chars":
        assert refused["details"]["max_value_chars"] == 65536
    intent = error(context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution", **arguments})
    assert (intent["error_code"], intent["details"]["field"]) == ("E_QUERY_INVALID_PARAM", field)


def test_qvc_011_files_loaded_elements_are_cut_one_by_one_and_the_filter_is_unchanged(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("pf-001", "prefetch_dir"),))])
    loaded = ["\\VOLUME{01dc}\\WINDOWS\\SYSTEM32\\NTDLL.DLL", "\\VOLUME{01dc}\\USERS\\ALICE\\APPDATA\\" + "p" * 2000, "d:\\tools\\custom.exe"]
    write_prefetch_store(
        case_dir,
        "DC01",
        "pf-001",
        [
            {
                "executable_name": "A.EXE",
                "pf_hash": "h",
                "source_file": "A.pf",
                "files_loaded": json.dumps(loaded),
                "events": [("exec", _stamp(1)["timestamp"], _stamp(1)["timestamp_unix_ms"], "last_run")],
            }
        ],
    )
    body = ok(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "prefetch_execution", "fields": ["files_loaded"]})
    (item,) = body["items"]
    assert item["files_loaded_total"] == 3
    assert item["files_loaded"] == [loaded[1][:1024], loaded[2]]
    assert item["_truncated"] == {"/files_loaded/0": len(loaded[1])}
    assert set(body["warnings"]) == {"W_QUERY_FILES_LOADED_FILTERED", "W_QUERY_VALUE_TRUNCATED"}


def test_qvc_012_the_default_is_checked_against_the_maximum_and_follows_a_lowered_one() -> None:
    for bad in ({"default_value_chars": 65537}, {"default_value_chars": 0}, {"max_value_chars": 0}):
        with pytest.raises(ValidationError):
            McpQueryConfig(**bad)
    assert McpQueryConfig(max_value_chars=100).effective_default_value_chars == 100
    assert McpQueryConfig().effective_default_value_chars == 1024


def test_qvc_012_a_lowered_maximum_alone_bounds_what_an_omitted_argument_returns(tmp_path: Path) -> None:
    context = _context(tmp_path, _event(1, rule_title="t" * 300))
    settings = context.mcp_config.mcp.query
    settings.max_value_chars, settings.default_value_chars = 100, None
    assert len(_query(context, fields=["rule_title"])["items"][0]["rule_title"]) == 100


# --- query_by_intent ----------------------------------------------------------------------------------------------------


def test_qvc_006_query_by_intent_puts_truncated_inside_the_record_and_leaves_the_capability(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("pf-001", "prefetch_dir"),))])
    write_prefetch_store(
        case_dir,
        "DC01",
        "pf-001",
        [
            {
                "executable_name": "E" * 2000,
                "pf_hash": "h",
                "source_file": "A.pf",
                "events": [("exec", _stamp(1)["timestamp"], _stamp(1)["timestamp_unix_ms"], "last_run")],
            }
        ],
    )
    context = make_context(cases)
    body = ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution"})
    (item,) = body["items"]
    assert item["capability"] == "prefetch_execution"
    assert item["record"]["executable_name"] == "E" * 1024
    assert item["record"]["_truncated"] == {"/executable_name": 2000}
    assert (item["record"]["_host_id"], item["record"]["_artifact_id"]) == ("DC01", "pf-001")
    assert "_truncated" not in item
    assert "W_QUERY_VALUE_TRUNCATED" in body["warnings"]
    whole = ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution", "max_value_chars": 4096})
    assert whole["items"][0]["record"]["executable_name"] == "E" * 2000
    assert "_truncated" not in whole["items"][0]["record"]
    assert "W_QUERY_VALUE_TRUNCATED" not in whole["warnings"]


# --- the tool definitions and the examples (QVC-013, QVC-014) -------------------------------------------------------------


def test_qvc_013_both_tools_offer_the_two_arguments() -> None:
    from atoami.mcp.query_by_intent import QUERY_BY_INTENT_TOOL  # noqa: PLC0415
    from atoami.mcp.query_records import QUERY_RECORDS_TOOL  # noqa: PLC0415

    for spec in (QUERY_RECORDS_TOOL, QUERY_BY_INTENT_TOOL):
        assert {"max_value_chars", "value_offset"} <= set(spec.input_schema["properties"])


def test_qvc_014_the_long_value_example_in_the_walkthrough_behaves_as_shown(tmp_path: Path) -> None:
    """docs/mcp/04-examples.md「長い値を読む」: the same two calls, against a 3,250-character script block."""
    script = "if([IntPtr]::Size -eq 4){" + "x" * 3225
    assert len(script) == 3250
    details = {"raw_event_level": "5 (Verbose)", "EventData": {"MessageNumber": 1, "MessageTotal": 1, "ScriptBlockText": script}}
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-2024-001", hosts=[host_entry("DC01", artifacts=(("evtx_dir-001", "evtx_dir"),))])
    write_store(
        case_dir,
        "DC01",
        "evtx_dir-001",
        "event_timeline",
        [_event(9, event_id=4104, record_id=9, source_file="Microsoft-Windows-PowerShell%4Operational.evtx", details=json.dumps(details))],
        source=EVTX_DUMP,
    )
    context = make_context(cases)
    first = ok(
        context,
        "query_records",
        {
            "case_id": "IR-2024-001",
            "capability": "event_timeline",
            "host_id": "DC01",
            "source": EVTX_DUMP,
            "where": {"event_id": 4104},
            "fields": ["timestamp", "source_file", "record_id", "details"],
            "limit": 5,
        },
    )
    (row,) = first["items"]
    assert row["details"]["EventData"]["ScriptBlockText"] == script[:1024]
    assert row["_truncated"] == {"/details/EventData/ScriptBlockText": 3250}
    assert first["warnings"] == ["W_QUERY_VALUE_TRUNCATED"]
    second = ok(
        context,
        "query_records",
        {
            "case_id": "IR-2024-001",
            "capability": "event_timeline",
            "host_id": "DC01",
            "artifact_id": "evtx_dir-001",
            "source": EVTX_DUMP,
            "where": {"source_file": "Microsoft-Windows-PowerShell%4Operational.evtx", "record_id": 9},
            "fields": ["details"],
            "max_value_chars": 4096,
        },
    )
    (whole,) = second["items"]
    assert whole["details"]["EventData"]["ScriptBlockText"] == script
    assert "_truncated" not in whole
