# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``summarize_records`` (docs/mcp/07-tool-catalog.md, docs/mcp/02-query-contract.md, ADR-0026, 14.8 TRUST-008).

An aggregate is a claim about a population, so what these tests defend is the population and the arithmetic: a
group's count, first and last time are merged across stores without double counting; the source whose rows are counted
is the one the contract names and never one chosen silently; a column nobody filled is reported as such rather than as
"no records"; the groups are paged in a total order that cannot repeat or drop one; and the number of groups held for
a request is bounded by refusing, not by truncating.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from atoami.mcp import record_sql
from atoami.mcp import summarize_records as summarize_module
from atoami.mcp.errors import ToolFailure
from tests.mcp_harness import (
    error,
    host_entry,
    make_context,
    ok,
    rewrite_store,
    write_case,
    write_lock,
    write_store,
)

HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)


def _stamp(seconds: int) -> dict[str, Any]:
    moment = BASE + timedelta(seconds=seconds)
    return {"timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "timestamp_unix_ms": int(moment.timestamp() * 1000)}


_RECORD = iter(range(1, 10**6))


def _event(seconds: int | None, **columns: Any) -> dict[str, Any]:  # noqa: ANN401 -- a row sets whichever columns the test cares about
    row = {"channel": "Security", "event_id": 4625, "record_id": next(_RECORD), "rule_title": "r", "computer": "dc01", "level": "info", **columns}
    return {**row, **(_stamp(seconds) if seconds is not None else {})}


def _context(cases: Path, *, max_groups: int | None = None) -> Any:  # noqa: ANN401 -- returns the context
    """DC01 holds EvtxDump rows in two stores (alice x3, bob x2, one without a user, in two sources of time) and Hayabusa rows."""
    case_dir = write_case(
        cases,
        "IR-1",
        hosts=[
            host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"), ("evtx-002", "evtx_dir"))),
            host_entry("WS01", artifacts=(("evtx-001", "evtx_dir"),)),
        ],
    )
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "event_timeline",
        [
            _event(10, target_user="alice", src_ip="10.0.0.1"),
            _event(20, target_user="alice", src_ip="10.0.0.1"),
            _event(30, target_user="bob", src_ip="10.0.0.2"),
            _event(40, target_user=None, src_ip="10.0.0.3"),
            _event(50, target_user="alice", src_ip=None),
        ],
        source=EVTX_DUMP,
    )
    write_store(
        case_dir,
        "DC01",
        "evtx-002",
        "event_timeline",
        [
            _event(5, target_user="alice", src_ip="10.0.0.1"),
            _event(60, target_user="bob", src_ip="10.0.0.2"),
            _event(None, target_user="carol", src_ip="10.0.0.9"),
        ],
        source=EVTX_DUMP,
    )
    write_store(case_dir, "WS01", "evtx-001", "event_timeline", [_event(15, target_user="bob", src_ip="10.0.0.2")], source=EVTX_DUMP)
    write_store(
        case_dir, "DC01", "evtx-002", "event_timeline", [_event(7, level="high"), _event(8, level="high"), _event(9, level="low")], source=HAYABUSA
    )
    context = make_context(cases)
    if max_groups is not None:
        context.mcp_config.mcp.summarize.max_groups = max_groups
    return context


@pytest.fixture
def context(tmp_path: Path):
    return _context(tmp_path / "cases")


def _summarize(context, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", **arguments})


def _users(context, **arguments: Any) -> dict[Any, int]:  # noqa: ANN401 -- the arguments are the tool's own
    return {item["target_user"]: item["count"] for item in _summarize(context, group_by=["target_user"], **arguments)["items"]}


def _drain(context, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- the arguments are the tool's own
    items: list[dict[str, Any]] = []
    cursor = arguments.pop("cursor", None)
    for _ in range(500):
        body = _summarize(context, **arguments, **({"cursor": cursor} if cursor else {}))
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return items
    pytest.fail("paging did not terminate")


# --- the aggregate --------------------------------------------------------------------------------------------------


def test_groups_carry_count_first_and_last_seen_and_a_per_source_count(context) -> None:
    body = _summarize(context, group_by=["target_user"])
    assert body["content_trust"] == "untrusted_evidence"
    assert set(body) == {"content_trust", "items", "page", "warnings"}
    by_user = {item["target_user"]: item for item in body["items"]}
    alice = by_user["alice"]
    assert (alice["count"], alice["by_source"]) == (4, {EVTX_DUMP: 4})
    assert (alice["first_seen"], alice["last_seen"]) == (_stamp(5)["timestamp"], _stamp(50)["timestamp"])  # merged over both stores
    assert set(alice) == {"target_user", "count", "first_seen", "last_seen", "by_source"}
    assert by_user["carol"]["first_seen"] is None, "a group whose only record has no time has no first or last time"


def test_null_is_one_group_and_a_composite_key_keeps_partly_null_combinations_apart(context) -> None:
    users = _users(context)
    assert users[None] == 1
    pairs = {(item["target_user"], item["src_ip"]): item["count"] for item in _summarize(context, group_by=["target_user", "src_ip"])["items"]}
    assert pairs[("alice", "10.0.0.1")] == 3
    assert pairs[("alice", None)] == 1
    assert pairs[(None, "10.0.0.3")] == 1


def test_the_default_source_is_the_summarize_one_and_there_is_no_silent_switch(context) -> None:
    """``mcp.summarize.primary_source`` (EvtxDump) before ``mcp.primary_source`` (Hayabusa)."""
    assert sum(_users(context).values()) == 9  # Hayabusa's three rows are not counted
    both = _summarize(context, group_by=["level"], source="all")
    assert {item["level"]: item["by_source"] for item in both["items"]} == {"info": {EVTX_DUMP: 9}, "high": {HAYABUSA: 2}, "low": {HAYABUSA: 1}}
    assert sum(item["count"] for item in both["items"]) == 12
    assert sum(_summarize(context, group_by=["level"], source=HAYABUSA)["items"][i]["count"] for i in range(2)) == 3
    context.mcp_config.mcp.summarize.primary_source.clear()
    # with no summarize default, mcp.primary_source (Hayabusa) is next in line: still one source, never a guess
    assert {item["level"] for item in _summarize(context, group_by=["level"])["items"]} == {"high", "low"}
    context.mcp_config.mcp.primary_source.clear()
    assert {item["level"] for item in _summarize(context, group_by=["level"])["items"]} == {"info", "high", "low"}  # no default at all: every source


def test_a_column_no_source_filled_is_reported_not_read_as_no_records(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(1), _event(2), _event(3)], source=HAYABUSA)
    body = ok(
        make_context(cases), "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user"], "source": "all"}
    )
    assert [(item["target_user"], item["count"]) for item in body["items"]] == [(None, 3)]
    assert body["warnings"] == ["W_SUMMARIZE_DIMENSION_NULL"]
    # a column that has values somewhere is not reported, and neither is one that is only partly empty
    context = _context(tmp_path / "cases2")
    assert _summarize(context, group_by=["target_user"])["warnings"] == []
    assert _summarize(context, group_by=["target_user", "src_ip"])["warnings"] == []


# --- order ----------------------------------------------------------------------------------------------------------


def test_count_descends_first_and_last_seen_ascend_and_ties_follow_the_group_columns(context) -> None:
    by_count = [(item["target_user"], item["count"]) for item in _summarize(context, group_by=["target_user"])["items"]]
    assert by_count == [("alice", 4), ("bob", 3), ("carol", 1), (None, 1)]  # equal counts by group ascending, NULL last
    first = [item["target_user"] for item in _summarize(context, group_by=["target_user"], order_by="first_seen")["items"]]
    assert first == ["alice", "bob", None, "carol"]  # alice 5, bob 15, (None) 40, carol has none -> last
    last = [item["target_user"] for item in _summarize(context, group_by=["target_user"], order_by="last_seen")["items"]]
    assert last == [None, "alice", "bob", "carol"]  # last seen 40, 50, 60, and carol has none


def test_min_count_is_applied_after_the_groups_are_merged(context) -> None:
    """Alice has 3 + 1 across two stores: no single store reaches 4, the merged group does."""
    assert _users(context, min_count=4) == {"alice": 4}
    assert _users(context, min_count=5) == {}
    assert (
        error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["level"], "min_count": 0})["error_code"]
        == "E_QUERY_INVALID_PARAM"
    )


@pytest.mark.parametrize("order_by", ["count", "first_seen", "last_seen"])
@pytest.mark.parametrize("limit", [1, 2, 3, 100])
def test_the_pages_together_are_exactly_the_whole_result(context, order_by: str, limit: int) -> None:
    arguments = {"group_by": ["target_user", "src_ip"], "order_by": order_by}
    assert _drain(context, **arguments, limit=limit) == _drain(context, **arguments, limit=100)
    assert len(_drain(context, **arguments, limit=100)) == 5


# --- what may be grouped or filtered ----------------------------------------------------------------------------------


def test_an_axis_the_sources_cannot_fill_is_refused_with_the_allowed_ones(context) -> None:
    for column, code in (
        ("timestamp", "E_QUERY_FILTER_UNSUPPORTED"),
        ("details", "E_QUERY_FILTER_UNSUPPORTED"),
        ("record_id", "E_QUERY_FILTER_UNSUPPORTED"),
        ("levl", "E_QUERY_FIELD_UNKNOWN"),
    ):
        body = error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": [column]})
        assert body["error_code"] == code, column
        allowed = body["details"].get("summarizable_fields") or body["details"]["available_fields"]
        assert "target_user" in allowed
        assert "timestamp" not in allowed
    # Both sources fill target_user, so it is an axis of either and of "all" (ADR-0268).
    assert _summarize(context, group_by=["target_user"], source=HAYABUSA)["items"]
    assert _summarize(context, group_by=["target_user"], source="all")["items"]


def test_an_unknown_group_by_or_where_column_is_refused_with_the_close_ones(context) -> None:
    for argument in ({"group_by": ["levl"]}, {"group_by": ["level"], "where": {"levl": "info"}}):
        body = error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", **argument})
        assert body["error_code"] == "E_QUERY_FIELD_UNKNOWN"
        assert body["details"]["suggested_fields"] == ["level"]


def test_group_by_must_be_a_non_empty_list_without_repeats(context) -> None:
    """Declared in the input schema, so a violation is the shared layer's protocol error (ADR-0039)."""
    from mcp.shared.exceptions import MCPError  # noqa: PLC0415

    from tests.mcp_harness import with_client  # noqa: PLC0415

    async def scenario(client: Any) -> list[int]:  # noqa: ANN401 -- the SDK client
        codes = []
        for arguments in (
            {"group_by": []},
            {"group_by": ["level", "level"]},
            {},
        ):
            with pytest.raises(MCPError) as caught:
                await client.call_tool("summarize_records", {"case_id": "IR-1", "capability": "event_timeline", **arguments})
            codes.append(caught.value.code)
        return codes

    assert with_client(context, scenario) == [-32602, -32602, -32602]


def test_where_is_an_exact_value_on_an_allowed_column(context) -> None:
    assert _users(context, where={"src_ip": "10.0.0.1"}) == {"alice": 3}
    assert _users(context, where={"src_ip": "10.0.0.1", "level": "INFO"}) == {"alice": 3}  # the shared equality ignores case
    assert _users(context, where={"src_ip": "10.0.0.99"}) == {}


@pytest.mark.parametrize(
    "where",
    [
        {"src_ip": None},
        {"src_ip": ["10.0.0.1"]},
        {"src_ip": {"prefix": "10."}},
        {"event_id": "4625"},
        {"timestamp": "x"},
        {"details": "x"},
        {"nope": 1},
    ],
)
def test_a_where_that_is_not_one_value_on_an_allowed_column_is_refused(context, where: dict[str, Any]) -> None:
    body = error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["level"], "where": where})
    assert body["error_code"] in {"E_QUERY_INVALID_PARAM", "E_QUERY_FILTER_UNSUPPORTED", "E_QUERY_FIELD_UNKNOWN"}, where


def test_time_bounds_apply_and_a_capability_without_a_time_axis_refuses_them(context) -> None:
    assert _users(context, **{"from": _stamp(25)["timestamp"]}) == {"bob": 2, None: 1, "alice": 1}
    assert _users(context, to=_stamp(14)["timestamp"]) == {"alice": 2}
    body = error(
        context, "summarize_records", {"case_id": "IR-1", "capability": "mft_entries", "group_by": ["extension"], "from": "2024-01-15T09:00:00Z"}
    )
    assert body["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"
    assert body["details"]["time_field"] is None


def test_host_and_artifact_narrow_the_stores(context) -> None:
    assert _users(context, host_id="WS01") == {"bob": 1}
    assert _users(context, host_id="DC01", artifact_id="evtx-002") == {"alice": 1, "bob": 1, "carol": 1}
    assert (
        error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["level"], "host_id": "NOPE"})[
            "error_code"
        ]
        == "E_INPUT_NOT_FOUND"
    )
    assert (
        error(context, "summarize_records", {"case_id": "IR-1", "capability": "nope", "group_by": ["level"]})["error_code"]
        == "E_QUERY_CAPABILITY_NOT_FOUND"
    )


# --- the group cap and the serialization ---------------------------------------------------------------------------------


def test_more_groups_than_the_cap_is_refused_not_truncated(tmp_path: Path) -> None:
    context = _context(tmp_path / "cases", max_groups=3)
    body = error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user"]})
    assert body["error_code"] == "E_QUERY_TOO_MANY_GROUPS"
    assert body["details"] == {"max_groups": 3, "narrow_by": ["where", "from", "to", "group_by"]}
    assert _users(context, where={"src_ip": "10.0.0.2"}) == {"bob": 3}  # narrowing brings it back under
    exactly = _context(tmp_path / "cases2", max_groups=4)
    assert len(_summarize(exactly, group_by=["target_user"])["items"]) == 4  # at the cap is allowed


def test_a_request_over_the_cap_stops_reading_stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path / "cases", max_groups=1)
    calls: list[Path] = []
    real = summarize_module.aggregate_store

    def counting(path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards aggregate_store's own signature
        calls.append(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(summarize_module, "aggregate_store", counting)
    assert (
        error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user"]})["error_code"]
        == "E_QUERY_TOO_MANY_GROUPS"
    )
    assert len(calls) < 3


def test_one_process_runs_one_aggregation_at_a_time(context, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-0026: temporary space is bounded by never aggregating two stores at once in one process."""
    active = 0
    peak = 0
    guard = threading.Lock()
    real = summarize_module.aggregate_store

    def slow(path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards aggregate_store's own signature
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        try:
            return real(path, *args, **kwargs)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(summarize_module, "aggregate_store", slow)
    arguments = {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user"]}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: summarize_module.summarize_records(context, dict(arguments)), range(4)))
    assert peak == 1
    assert all(result.items for result in results)


def test_the_temporary_b_tree_goes_to_a_file(context, monkeypatch: pytest.MonkeyPatch) -> None:
    statements: list[str] = []
    real = record_sql.open_store

    def tracing(path: Path) -> Any:  # noqa: ANN401 -- returns the connection open_store returns
        conn = real(path)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(record_sql, "open_store", tracing)
    _summarize(context, group_by=["target_user"])
    assert any("temp_store" in statement and "FILE" in statement for statement in statements)


# --- cursors and the generation protocol ------------------------------------------------------------------------------------


def test_a_cursor_does_not_carry_over_to_another_query(context) -> None:
    cursor = _summarize(context, group_by=["target_user", "src_ip"], limit=2)["page"]["next_cursor"]
    for change, names in (
        ({"group_by": ["src_ip", "target_user"]}, ["group_by"]),
        ({"order_by": "first_seen"}, ["order_by"]),
        ({"min_count": 2}, ["min_count"]),
        ({"where": {"level": "info"}}, ["where"]),
        ({"source": "all"}, ["source"]),
        ({"from": "2024-01-15T09:00:00Z"}, ["from"]),
        ({"to": "2024-01-15T09:00:00Z", "min_count": 2}, ["min_count", "to"]),
    ):
        arguments = {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user", "src_ip"], "cursor": cursor, **change}
        body = error(context, "summarize_records", arguments)
        assert body["error_code"] == "E_QUERY_CURSOR_INVALID", change
        assert body["details"] == {"reason": "arguments_differ", "mismatched_arguments": names}, change
    records = ok(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "limit": 1})["page"]["next_cursor"]
    arguments = {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user", "src_ip"]}
    assert error(context, "summarize_records", {**arguments, "cursor": records})["details"] == {"reason": "other_tool"}
    assert error(context, "summarize_records", {**arguments, "cursor": "garbage"})["details"] == {"reason": "undecodable"}
    assert _summarize(context, group_by=["target_user", "src_ip"], cursor=cursor, limit=5)["items"]  # limit may change


JUNK = [None, True, 1, 1.5, "x", "", [], {}, [None], 2**100, "\ud800"]
ALLOWED = {None, "E_QUERY_CURSOR_INVALID", "E_QUERY_STORE_CHANGED"}


def _run_edited(context, arguments: dict[str, Any], payload: dict[str, Any]) -> None:
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    try:
        summarize_module.summarize_records(context, {**arguments, "cursor": encoded})
    except ToolFailure as failure:
        assert failure.error_object.error_code in ALLOWED, (payload, failure)  # noqa: PT017


@pytest.mark.parametrize("order_by", ["count", "first_seen"])
def test_no_edit_of_a_cursor_can_reach_an_internal_failure(context, order_by: str) -> None:
    arguments = {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user", "src_ip"], "order_by": order_by}
    cursor = ok(context, "summarize_records", {**arguments, "limit": 2})["page"]["next_cursor"]
    base = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    for key in base:
        for junk in JUNK:
            _run_edited(context, arguments, {**base, key: junk})
        _run_edited(context, arguments, {name: value for name, value in base.items() if name != key})
    for index in range(len(base["position"])):
        for junk in JUNK:
            _run_edited(context, arguments, {**base, "position": [*base["position"][:index], junk, *base["position"][index + 1 :]]})
    _run_edited(context, arguments, {**base, "position": base["position"][:-1]})


def _store(cases: Path, host: str = "DC01", artifact: str = "evtx-001") -> Path:
    return cases / "IR-1" / host / artifact / "event_timeline" / "normalized.sqlite"


def test_a_store_that_changed_between_pages_is_detected(context) -> None:
    cursor = _summarize(context, group_by=["target_user", "src_ip"], limit=2)["page"]["next_cursor"]
    rewrite_store(_store(context.cases_dir))
    arguments = {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user", "src_ip"], "cursor": cursor}
    body = error(context, "summarize_records", arguments)
    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert body["details"]["detected_at"] == "page_boundary"


def test_a_write_during_the_aggregation_returns_no_groups(context, monkeypatch: pytest.MonkeyPatch) -> None:
    real = summarize_module.aggregate_store
    calls: list[Path] = []

    def aggregating_then_writing(path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards aggregate_store's own signature
        calls.append(path)
        result = real(path, *args, **kwargs)
        if len(calls) == 1:
            rewrite_store(_store(context.cases_dir, "WS01"))
        return result

    monkeypatch.setattr(summarize_module, "aggregate_store", aggregating_then_writing)
    body = error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["level"]})
    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert body["details"]["detected_at"] == "read_interval"


def test_a_lock_whose_scope_covers_the_stores_refuses_the_aggregate(context) -> None:
    write_lock(context.cases_dir / "IR-1", write_hosts=["DC01"])
    assert (
        error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["level"]})["error_code"]
        == "E_QUERY_STORE_BUSY"
    )
    assert _users(context, host_id="WS01") == {"bob": 1}


def test_what_the_server_holds_never_passes_the_group_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One store with many groups: the fold stops at the cap, it does not materialize every aggregated row first (ADR-0026)."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(i, target_user=f"user-{i:03d}") for i in range(100)], source=EVTX_DUMP)
    context = make_context(cases)
    context.mcp_config.mcp.summarize.max_groups = 2
    yielded: list[int] = []
    real = summarize_module.aggregate_store

    def counting(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards aggregate_store's own signature
        # Closed here, on the thread that opened the store: the generator's close is what closes the connection.
        with closing(real(*args, **kwargs)) as rows:
            for row in rows:
                yielded.append(1)
                yield row

    monkeypatch.setattr(summarize_module, "aggregate_store", counting)
    body = error(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["target_user"]})
    assert body["error_code"] == "E_QUERY_TOO_MANY_GROUPS"
    assert len(yielded) == 3, "the third group is the first one over the cap, and nothing after it is read"


# --- memory capabilities: integer axes (CQP-018, ADR-0180) -----------------------------------------------------------


def _memory_context(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("mem-001", "memory_dir"),))])
    source = "atoami.runners.memory.volatility.VolatilityRunner"
    malfind = {"source_plugin": "windows.malware.malfind.Malfind", "protection": "PAGE_EXECUTE_READWRITE"}
    write_store(
        case_dir,
        "DC01",
        "mem-001",
        "vol_windows_malware_malfind",
        [{**malfind, "row_index": index, "pid": pid, "process": "a.exe"} for index, pid in enumerate((4, 4, 4, 8, 8, 12))],
        source=source,
    )
    connections = {"source_plugin": "windows.netscan.NetScan", "proto": "TCPv4", "state": "ESTABLISHED"}
    write_store(
        case_dir,
        "DC01",
        "mem-001",
        "vol_windows_connections",
        [{**connections, "row_index": index, "foreign_port": port, "pid": 4} for index, port in enumerate((443, 443, 80, 443))],
        source=source,
    )
    return make_context(cases)


def test_a_memory_capability_is_summarized_by_an_integer_column(tmp_path: Path) -> None:
    """CQP-018: malfind by ``pid`` and connections by ``foreign_port``."""
    context = _memory_context(tmp_path / "cases")

    by_pid = ok(context, "summarize_records", {"case_id": "IR-1", "capability": "vol_windows_malware_malfind", "group_by": ["pid"]})
    by_port = ok(context, "summarize_records", {"case_id": "IR-1", "capability": "vol_windows_connections", "group_by": ["foreign_port"]})

    assert {item["pid"]: item["count"] for item in by_pid["items"]} == {4: 3, 8: 2, 12: 1}
    assert {item["foreign_port"]: item["count"] for item in by_port["items"]} == {443: 3, 80: 1}


def test_a_memory_address_column_is_still_refused_as_an_axis(tmp_path: Path) -> None:
    """CQP-018: ``address`` columns stay out."""
    context = _memory_context(tmp_path / "cases")

    body = error(context, "summarize_records", {"case_id": "IR-1", "capability": "vol_windows_connections", "group_by": ["offset"]})

    assert body["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"
