# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``W_QUERY_NULL_EXCLUDED`` against docs/mcp/02-query-contract.md「nullの行が外れた0件」 (14.92, NXC-001 to NXC-011)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from tests.mcp_harness import host_entry, make_context, ok, write_case, write_pattern_b_store, write_store

CODE = "W_QUERY_NULL_EXCLUDED"
EVTX = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
CASE = {"case_id": "IR-1", "capability": "event_timeline", "source": EVTX}


def _event(record_id: int, *, event_id: int = 4625, src_ip: str | None = None, target_user: str | None = "admin", day: int = 1) -> dict[str, Any]:
    return {
        "timestamp": f"2026-01-{day:02d}T00:00:00Z",
        "timestamp_unix_ms": 1767225600000 + (day - 1) * 86400000,
        "channel": "Security",
        "event_id": event_id,
        "record_id": record_id,
        "source_file": "Security.evtx",
        "src_ip": src_ip,
        "target_user": target_user,
        "details": "{}",
    }


@pytest.fixture
def context(tmp_path: Path) -> Any:  # noqa: ANN401 -- the harness's context
    hosts = [host_entry(name, artifacts=(("evtx-001", "evtx_dir"),)) for name in ("A", "B")]
    case = write_case(tmp_path / "cases", "IR-1", hosts=hosts)
    write_store(
        case,
        "A",
        "evtx-001",
        "event_timeline",
        [_event(1), _event(2, day=5), _event(3, event_id=4624, src_ip="10.0.0.1"), _event(4, event_id=4776, target_user=None)],
        source=EVTX,
    )
    write_store(case, "B", "evtx-001", "event_timeline", [_event(1)], source=EVTX)
    return make_context(case.parent)


def _query(context: Any, tool: str = "query_records", **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(context, tool, {**CASE, **arguments})


def _excluded(result: dict[str, Any]) -> list[tuple[str, int]] | None:
    assert (CODE in result["warnings"]) == ("null_excluded" in result)
    return [(entry["field"], entry["rows"]) for entry in result["null_excluded"]] if "null_excluded" in result else None


def test_nxc_001_002_009_an_empty_result_counts_the_null_rows_of_every_store(context: Any) -> None:  # noqa: ANN401
    where = {"src_ip": "192.0.2.1"}
    assert _excluded(_query(context, where=where)) == [("src_ip", 4)]
    assert _excluded(_query(context, where=where, count_only=True)) == [("src_ip", 4)]
    assert _excluded(_query(context, "summarize_records", where=where, group_by=["event_id"])) == [("src_ip", 4)]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"where": {"src_ip": "192.0.2.1", "event_id": 4625}}, [("src_ip", 3)]),
        ({"where": {"src_ip": "192.0.2.1"}, "from": "2026-01-02T00:00:00Z"}, [("src_ip", 1)]),
        ({"where": {"src_ip": "192.0.2.1"}, "host_id": "B"}, [("src_ip", 1)]),
        ({"where": {"src_ip": "192.0.2.1", "event_id": 4624}}, None),
        ({"where": {"src_ip": "192.0.2.1"}, "source": "all", "from": "2027-01-01T00:00:00Z"}, None),
    ],
)
def test_nxc_003_the_other_conditions_narrow_what_is_counted(context: Any, arguments: dict[str, Any], expected: Any) -> None:  # noqa: ANN401
    assert _excluded(_query(context, **arguments)) == expected


@pytest.mark.parametrize(
    "condition",
    [{"ne": "10.0.0.1"}, {"not_in": ["10.0.0.1"]}, {"not_contains": "10.0"}],
)
def test_nxc_004_a_negated_comparison_counts_too(context: Any, condition: dict[str, Any]) -> None:  # noqa: ANN401
    assert _excluded(_query(context, where={"src_ip": condition, "event_id": 4624})) is None
    assert _excluded(_query(context, where={"src_ip": condition, "record_id": {"in": [1, 3]}})) == [("src_ip", 2)]


@pytest.mark.parametrize(
    "where",
    [
        {"src_ip": "10.0.0.1"},
        {"src_ip": {"is_not_null": True}, "record_id": 99},
        {"src_ip": {"is_null": True}, "record_id": 99},
        {"record_id": 99},
    ],
)
def test_nxc_005_rows_null_operators_and_filled_columns_say_nothing(context: Any, where: dict[str, Any]) -> None:  # noqa: ANN401
    assert _excluded(_query(context, where=where)) is None


def test_nxc_006_each_column_is_counted_in_the_order_of_where(tmp_path: Path) -> None:
    host = host_entry("A", artifacts=(("evtx-001", "evtx_dir"),))
    case = write_case(tmp_path / "cases", "IR-1", hosts=[host])
    rows = [_event(1, target_user="x"), _event(2, src_ip="10.0.0.1", target_user=None)]
    write_store(case, "A", "evtx-001", "event_timeline", rows, source=EVTX)
    context = make_context(case.parent)
    by_address = {"src_ip": "10.0.0.1", "target_user": "x"}
    assert _excluded(_query(context, where=by_address)) == [("src_ip", 1), ("target_user", 1)]
    assert _excluded(_query(context, where=dict(reversed(by_address.items())))) == [("target_user", 1), ("src_ip", 1)]


def test_nxc_003_the_source_narrows_what_is_counted(tmp_path: Path) -> None:
    host = host_entry("A", artifacts=(("evtx-001", "evtx_dir"),))
    case = write_case(tmp_path / "cases", "IR-1", hosts=[host])
    other = {**_event(2), "_source": HAYABUSA}
    write_store(case, "A", "evtx-001", "event_timeline", [_event(1), other, {**other, "record_id": 3}], source=EVTX)
    context = make_context(case.parent)
    where = {"src_ip": "10.0.0.1"}
    assert _excluded(_query(context, where=where)) == [("src_ip", 1)]
    assert _excluded(_query(context, where=where, source=HAYABUSA)) == [("src_ip", 2)]
    assert _excluded(_query(context, where=where, source="all")) == [("src_ip", 3)]


def test_nxc_005_an_empty_continuation_page_says_nothing(tmp_path: Path) -> None:
    host = host_entry("A", artifacts=(("evtx-001", "evtx_dir"),))
    case = write_case(tmp_path / "cases", "IR-1", hosts=[host])
    rows = [_event(1, src_ip="10.0.0.1"), _event(2, src_ip="10.0.0.1", day=2), _event(3)]
    store = write_store(case, "A", "evtx-001", "event_timeline", rows, source=EVTX)
    context = make_context(case.parent)
    where = {"src_ip": "10.0.0.1"}
    first = _query(context, where=where, limit=1)
    # The rows after the position go without a new version, so the cursor stays valid and its page is empty.
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("DELETE FROM records WHERE record_id < 3")
        conn.commit()
    following = _query(context, where=where, limit=1, cursor=first["page"]["next_cursor"])
    assert following["items"] == []
    assert _excluded(following) is None


def test_nxc_007_a_row_two_comparisons_drop_is_counted_for_neither_and_is_null_counts_it(context: Any) -> None:  # noqa: ANN401
    where = {"src_ip": "192.0.2.1", "target_user": "nobody", "event_id": 4776}
    assert _excluded(_query(context, where=where)) is None
    assert _excluded(_query(context, where={**where, "target_user": {"is_null": True}})) == [("src_ip", 1)]


def test_nxc_010_groups_below_min_count_are_not_an_empty_result(context: Any) -> None:  # noqa: ANN401
    result = _query(context, "summarize_records", where={"src_ip": "10.0.0.1"}, group_by=["event_id"], min_count=5)
    assert result["items"] == []
    assert _excluded(result) is None


def test_nxc_011_the_body_read_with_the_start_cursor_warns(context: Any) -> None:  # noqa: ANN401
    where = {"src_ip": "192.0.2.1"}
    cursor = _query(context, where=where, count_only=True)["page"]["next_cursor"]
    assert _excluded(_query(context, where=where, cursor=cursor)) == [("src_ip", 4)]


def test_nxc_008_a_pattern_b_capability_counts_parent_and_child_columns(tmp_path: Path) -> None:
    host = host_entry("A", artifacts=(("amcache-001", "amcache_dir"),))
    case = write_case(tmp_path / "cases", "IR-1", hosts=[host])
    source = "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"
    write_pattern_b_store(
        case,
        "A",
        "amcache-001",
        "amcache_file_entries",
        [{"source_file": "Amcache.hve", "row_index": index, "is_associated": 0, "full_path": f"C:\\{index}.exe"} for index in range(3)],
        source=source,
    )
    context = make_context(case.parent)
    query = {"case_id": "IR-1", "capability": "amcache_file_entries", "source": source}
    assert _excluded(ok(context, "query_records", {**query, "where": {"name": "a.exe"}})) == [("name", 3)]
    assert _excluded(ok(context, "query_records", {**query, "where": {"time_kind": "link_date"}})) == [("time_kind", 3)]
