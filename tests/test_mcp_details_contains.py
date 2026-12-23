# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``contains`` / ``not_contains`` on ``details`` against docs/mcp/02-query-contract.md「``details``の値への部分一致」 (14.93, DTC-001 to DTC-010)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_pattern_b_store, write_store

if TYPE_CHECKING:
    from pathlib import Path

EVTX = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
CASE = {"case_id": "IR-1", "capability": "event_timeline", "source": EVTX}
#: record_id to the stored cell of ``details``.
CELLS: dict[int, str | None] = {
    1: json.dumps({"EventData": {"IpAddress": "203.0.113.5", "Path": "C:\\Windows\\Evil.EXE", "Nested": [{"User": "Jürgen"}]}}),
    2: json.dumps({"EventData": {"LogonType": 3, "Elevated": True, "Empty": None, "Name": "benign"}}),
    3: None,
    4: "null",
    5: "{}",
    6: '{"Truncated": "cut',
    7: '{"Small": 0.000001, "Huge": 1E400}',
}


@pytest.fixture
def context(tmp_path: Path) -> Any:  # noqa: ANN401 -- the harness's context
    case = write_case(tmp_path / "cases", "IR-1", hosts=[host_entry("A", artifacts=(("evtx-001", "evtx_dir"),))])
    rows = [
        {
            "timestamp": f"2026-01-0{record_id}T00:00:00Z",
            "timestamp_unix_ms": 1767225600000 + record_id * 86400000,
            "channel": "Security",
            "event_id": 4624,
            "record_id": record_id,
            "source_file": "Security.evtx",
            "details": cell,
        }
        for record_id, cell in CELLS.items()
    ]
    write_store(case, "A", "evtx-001", "event_timeline", rows, source=EVTX)
    return make_context(case.parent)


def _found(context: Any, condition: Any, **arguments: Any) -> list[int]:  # noqa: ANN401 -- the arguments are the tool's own
    result = ok(context, "query_records", {**CASE, "where": {"details": condition}, "fields": ["record_id"], **arguments})
    return [item["record_id"] for item in result["items"]]


@pytest.mark.parametrize(
    ("needle", "expected"),
    [
        ("evil", [1]),
        ("EVIL.exe", [1]),
        (["203.0.113", "benign"], [1, 2]),
        ("IpAddress", []),
        ("EventData", []),
        ("C:\\Windows\\", [1]),
        ("jürgen", [1]),
        ("3", [1, 2]),
        ("true", [2]),
        ("null", []),
        ("truncated", [6]),
        ("0.000001", [7]),
        ("1e400", [7]),
        ("1e-06", []),
        ("infinity", []),
    ],
)
def test_dtc_001_to_004_values_match_and_keys_do_not(context: Any, needle: Any, expected: list[int]) -> None:  # noqa: ANN401
    assert _found(context, {"contains": needle}) == expected


def test_dtc_005_the_two_nulls_the_empty_object_and_a_cell_that_is_not_json(context: Any) -> None:  # noqa: ANN401
    assert _found(context, {"not_contains": "benign"}) == [1, 4, 5, 6, 7]
    assert _found(context, {"is_null": True}) == [3]
    assert _found(context, {"is_not_null": True}) == [1, 2, 4, 5, 6, 7]


def test_dtc_006_count_only_and_the_cursor_follow_the_same_condition(context: Any) -> None:  # noqa: ANN401
    where = {"details": {"contains": ["benign", "evil"]}}
    counted = ok(context, "query_records", {**CASE, "where": where, "count_only": True})
    assert counted["count"] == 2  # noqa: PLR2004 -- rows 1 and 2
    first = ok(context, "query_records", {**CASE, "where": where, "limit": 1})
    again = {"details": {"contains": ["EVIL", "Benign"]}}
    second = ok(context, "query_records", {**CASE, "where": again, "limit": 1, "cursor": first["page"]["next_cursor"]})
    assert [item["record_id"] for item in first["items"] + second["items"]] == [1, 2]


def test_dtc_007_a_pattern_b_capability_matches_the_parent_details(tmp_path: Path) -> None:
    case = write_case(tmp_path / "cases", "IR-1", hosts=[host_entry("A", artifacts=(("amcache-001", "amcache_dir"),))])
    source = "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"
    parents = [
        {"source_file": "Amcache.hve", "row_index": index, "is_associated": 0, "details": json.dumps({"undeclared_columns": {"ProgramName": name}})}
        for index, name in enumerate(("VMware Tools", "Other"))
    ]
    write_pattern_b_store(case, "A", "amcache-001", "amcache_file_entries", parents, source=source)
    query = {"case_id": "IR-1", "capability": "amcache_file_entries", "source": source, "count_only": True}
    assert ok(make_context(case.parent), "query_records", {**query, "where": {"details": {"contains": "vmware"}}})["count"] == 1


@pytest.mark.parametrize("condition", ["x", {"eq": "x"}, {"prefix": "x"}, {"in": ["x"]}])
def test_dtc_008_the_other_operators_stay_refused(context: Any, condition: Any) -> None:  # noqa: ANN401
    body = error(context, "query_records", {**CASE, "where": {"details": condition}})
    assert body["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"
    assert body["details"]["supported_operators"] == ["contains", "not_contains", "is_null", "is_not_null"]


def test_dtc_008_other_json_columns_and_summarize_stay_refused(context: Any) -> None:  # noqa: ANN401
    query = {"case_id": "IR-1", "capability": "registry_entries", "where": {"_partition": {"contains": "x"}}}
    assert error(context, "query_records", query)["details"]["supported_operators"] == []
    summary = {**CASE, "group_by": ["event_id"], "where": {"details": "x"}}
    assert error(context, "summarize_records", summary)["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"


def test_dtc_009_list_capabilities_shows_the_operators(context: Any) -> None:  # noqa: ANN401
    result = ok(context, "list_capabilities", {"capability": "event_timeline"})
    text = json.dumps(result)
    assert '"details": ["contains", "not_contains", "is_null", "is_not_null"]' in text


def test_dtc_010_an_empty_result_counts_the_sql_nulls_only(context: Any) -> None:  # noqa: ANN401
    result = ok(context, "query_records", {**CASE, "where": {"details": {"contains": "nowhere"}}})
    assert result["null_excluded"] == [{"field": "details", "rows": 1}]


def test_a_malformed_needle_is_refused(context: Any) -> None:  # noqa: ANN401
    for condition in ({"contains": []}, {"contains": [1]}, {"contains": 1}):
        assert error(context, "query_records", {**CASE, "where": {"details": condition}})["error_code"] == "E_QUERY_INVALID_PARAM"
