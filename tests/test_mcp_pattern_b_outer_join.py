# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MTR-005 / MTR-006: the MCP tools read pattern B with a parent-to-child outer join (docs/mcp/02-query-contract.md「パターンBの読み取り」, ADR-0082).

A parent without a child row is a record with no time. It must be returned once, with the child columns null, by every
read; a parent with children must come out exactly as it did under the inner join.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.mcp_harness import host_entry, make_context, ok, write_case, write_pattern_b_store, write_prefetch_store

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

UAL_CHILD_RUNNER = "atoami.runners.ual.ual.UalChildTableRunner"
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)
FIELDS = ["role_name", "timestamp", "time_kind"]


def _stamp(seconds: int) -> tuple[str, int]:
    moment = BASE + timedelta(seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), int(moment.timestamp() * 1000)


def _event(seconds: int, kind: str) -> tuple[None, str, int, str]:
    timestamp, unix_ms = _stamp(seconds)
    return (None, timestamp, unix_ms, kind)


@pytest.fixture
def context(tmp_path: Path) -> McpContext:
    """Two UAL role stores: three parents with times (four child rows) and three without any."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("ual-001", "ual_dir"), ("ual-002", "ual_dir")))])
    first = [
        {"role_guid": "g-a", "role_name": "A", "source_file": "a.mdb", "row_index": 0, "events": [_event(10, "first_seen"), _event(30, "last_seen")]},
        {"role_guid": "g-b", "role_name": "B", "source_file": "a.mdb", "row_index": 1},
        {"role_guid": "g-c", "role_name": "C", "source_file": "a.mdb", "row_index": 2, "events": [_event(20, "first_seen")]},
        {"role_guid": "g-d", "role_name": "D", "source_file": "a.mdb", "row_index": 3},
    ]
    second = [
        {"role_guid": "g-e", "role_name": "E", "source_file": "b.mdb", "row_index": 0, "events": [_event(25, "first_seen")]},
        {"role_guid": "g-f", "role_name": "F", "source_file": "b.mdb", "row_index": 1},
    ]
    write_pattern_b_store(case_dir, "DC01", "ual-001", "ual_role_access", first, source=UAL_CHILD_RUNNER)
    write_pattern_b_store(case_dir, "DC01", "ual-002", "ual_role_access", second, source=UAL_CHILD_RUNNER)
    return make_context(cases)


def _query(context: McpContext, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(context, "query_records", {"case_id": "IR-1", "capability": "ual_role_access", "fields": FIELDS, "limit": 100, **arguments})


def _pairs(body: dict[str, Any]) -> list[tuple[str, str | None]]:
    return [(item["role_name"], item["time_kind"]) for item in body["items"]]


UNTIMED = [("B", None), ("D", None), ("F", None)]


def test_a_parent_without_a_child_is_one_row_with_null_child_columns(context: McpContext) -> None:
    items = _query(context)["items"]

    assert len(items) == 7
    untimed = [item for item in items if item["time_kind"] is None]
    assert sorted(item["role_name"] for item in untimed) == ["B", "D", "F"]
    assert all(item["timestamp"] is None for item in untimed)
    assert sorted((item["role_name"], item["time_kind"]) for item in items if item["time_kind"]) == [
        ("A", "first_seen"),
        ("A", "last_seen"),
        ("C", "first_seen"),
        ("E", "first_seen"),
    ]


def test_a_missing_time_is_last_in_time_order_and_first_in_time_desc(context: McpContext) -> None:
    ascending = _pairs(_query(context, order="time"))
    descending = _pairs(_query(context, order="time_desc"))

    assert [pair[0] for pair in ascending[:4]] == ["A", "C", "E", "A"]
    assert sorted(ascending[4:]) == UNTIMED
    assert sorted(descending[:3]) == UNTIMED
    assert [pair[0] for pair in descending[3:]] == ["A", "E", "C", "A"]


def test_from_and_to_do_not_select_a_row_with_no_time(context: McpContext) -> None:
    after = _pairs(_query(context, order="time", **{"from": "2024-01-15T09:00:00Z"}))
    window = _pairs(_query(context, order="time", **{"from": "2024-01-15T09:00:15Z", "to": "2024-01-15T09:00:26Z"}))

    assert len(after) == 4
    assert window == [("C", "first_seen"), ("E", "first_seen")]


def test_a_row_with_no_time_is_counted_once_and_a_row_with_times_once_per_time(context: McpContext) -> None:
    assert _query(context, count_only=True)["count"] == 7
    assert _query(context, count_only=True, where={"time_kind": {"is_null": True}})["count"] == 3
    assert _pairs(_query(context, where={"time_kind": {"is_null": True}}, order="provenance")) == [("B", None), ("D", None), ("F", None)]


def test_summarize_counts_a_row_with_no_time_as_one(context: McpContext) -> None:
    body = ok(context, "summarize_records", {"case_id": "IR-1", "capability": "ual_role_access", "group_by": ["role_name"]})

    counts = {group["role_name"]: group["count"] for group in body["items"]}
    assert counts == {"A": 2, "B": 1, "C": 1, "D": 1, "E": 1, "F": 1}


@pytest.mark.parametrize("order", ["provenance", "time", "time_desc"])
@pytest.mark.parametrize("limit", [1, 2, 3])
def test_pages_together_are_the_whole_result_with_no_repeat_and_no_gap(context: McpContext, order: str, limit: int) -> None:
    everything = _query(context, order=order)["items"]
    cursor, paged = None, []
    for _ in range(50):
        body = _query(context, order=order, limit=limit, **({"cursor": cursor} if cursor else {}))
        paged += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break
    else:
        pytest.fail("paging did not terminate")

    assert paged == everything
    assert len(paged) == 7


def test_an_existing_pattern_b_capability_returns_a_parent_without_events_once(tmp_path: Path) -> None:
    """MTR-006: prefetch is the oldest pattern B; a file with no run time was invisible before."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("pf-001", "prefetch_dir"),))])
    timestamp, unix_ms = _stamp(5)
    write_prefetch_store(
        case_dir,
        "DC01",
        "pf-001",
        [
            {"executable_name": "TIMED.EXE", "pf_hash": "h1", "source_file": "TIMED.pf", "events": [("EXECUTE", timestamp, unix_ms, "last_run")]},
            {"executable_name": "NEVER.EXE", "pf_hash": "h2", "source_file": "NEVER.pf"},
        ],
    )
    context = make_context(cases)

    body = ok(
        context, "query_records", {"case_id": "IR-1", "capability": "prefetch_execution", "fields": ["executable_name", "timestamp"], "order": "time"}
    )

    assert [(item["executable_name"], item["timestamp"]) for item in body["items"]] == [("TIMED.EXE", timestamp), ("NEVER.EXE", None)]
