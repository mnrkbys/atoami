# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A page ends at a bound on the response's size (docs/design/14-quality-and-ops.md 14.72, RSZ-*; ADR-0203).

``query_records`` and ``query_by_intent`` are read through the in-process client; the length that is bounded is that of the
TextContent the client receives. The bound is set in the configuration (``max_response_chars``) so that a few rows reach it.
A page boundary is placed exactly by reading a page, taking its own length as the bound and reading it again.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from atoami.config import McpQueryConfig, load_mcp_config
from tests.mcp_harness import (
    call_tool,
    error,
    host_entry,
    make_context,
    rewrite_store,
    write_case,
    write_meta,
    write_prefetch_store,
    write_registry_store,
    write_store,
)

EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
RECMD = "atoami.runners.registry.recmd.RECmdRunner"
SCCA = "atoami.runners.prefetch.scca.SccaPrefetchRunner"
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)
LIMITED = "W_QUERY_PAGE_SIZE_LIMITED"
ROWS = 8
HUGE = 10_000_000


def _stamp(seconds: int) -> dict[str, Any]:
    moment = BASE + timedelta(seconds=seconds)
    return {"timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "timestamp_unix_ms": int(moment.timestamp() * 1000)}


def _event(number: int, **columns: Any) -> dict[str, Any]:  # noqa: ANN401 -- a row sets whichever columns the test cares about
    return {
        "channel": "Security",
        "event_id": 4624,
        "record_id": number,
        "rule_title": f"title {number} " + "x" * (40 + 7 * number),
        "computer": "dc01",
        **_stamp(number),
        **columns,
    }


def _events_case(cases: Path, rows: int = ROWS, *, width: int = 0) -> Path:
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "event_timeline",
        [_event(n, **({"rule_title": f"{n:03d}".ljust(width, "x")} if width else {})) for n in range(1, rows + 1)],
        source=EVTX_DUMP,
    )
    return case_dir


def _intent_case(cases: Path, files: int = 3, *, registry_rows: int = 5, other_stores: int = 0, width: int = 0) -> Path:
    """Prefetch (pattern B) and registry rows (pattern B, one without a time) that ``program_execution`` reads together.

    ``other_stores`` registry stores of other hosts hold only rows the intent does not select; they lengthen a cursor, which names every store read.
    """
    case_dir = write_case(
        cases,
        "IR-1",
        hosts=[
            host_entry("DC01", artifacts=(("pf-001", "prefetch_dir"), ("reg-001", "registry_dir"))),
            *(host_entry(f"WS{n:02d}", artifacts=(("reg-001", "registry_dir"),)) for n in range(other_stores)),
        ],
    )
    for n in range(other_stores):
        other = {"hive_path": "SOFTWARE", "key_path": "k", "value_name": "v", "sub_category": "s", "category": "network", **_stamp(n)}
        write_registry_store(case_dir, f"WS{n:02d}", "reg-001", [other], source=RECMD)
    prefetch = [
        {
            "executable_name": f"{i:03d}".ljust(width, "x") if width else f"APP{i}.EXE",
            "pf_hash": f"h{i}",
            "source_file": f"APP{i}.pf",
            "run_count": i,
            "events": [("exec", _stamp(10 * i + n)["timestamp"], _stamp(10 * i + n)["timestamp_unix_ms"], "last_run") for n in range(2)],
        }
        for i in range(files)
    ]
    write_prefetch_store(case_dir, "DC01", "pf-001", prefetch)
    registry = [
        {
            "hive_path": "SOFTWARE",
            "key_path": f"Run/k{i}",
            "value_name": "v",
            "sub_category": "s",
            "category": "execution",
            **({} if i % 2 else _stamp(i)),
        }
        for i in range(registry_rows)
    ]
    write_registry_store(case_dir, "DC01", "reg-001", registry, source=RECMD)
    return case_dir


QUERY = {"case_id": "IR-1", "capability": "event_timeline", "source": "all"}
INTENT = {"case_id": "IR-1", "intent": "program_execution"}

#: Both tools, with the arguments that read all of their rows at once and the key of a returned row's identity.
TOOLS = pytest.mark.parametrize(
    ("tool", "arguments", "case"),
    [
        pytest.param("query_records", {**QUERY, "order": "time"}, _events_case, id="query_records"),
        pytest.param("query_by_intent", {**INTENT, "order": "time"}, _intent_case, id="query_by_intent"),
    ],
)


#: The room ``fit_page`` keeps for ``W_ACCESS_LOG_WRITE_FAILED`` (ADR-0238), which these calls never get.
ROOM = len(', "W_ACCESS_LOG_WRITE_FAILED"')


def _call(cases: Path, tool: str, arguments: dict[str, Any], bound: int | None) -> tuple[dict[str, Any], int]:
    """A successful call whose rows are fitted to ``bound`` characters: its structured result and the length of the text the client got.

    The configured bound is ``bound`` plus the room kept for the access-log warning, so ``bound`` is what the rows get.
    """
    result = call_tool(make_context(cases, max_response_chars=None if bound is None else bound + ROOM), tool, arguments)
    assert not result.is_error, result.structured_content
    assert result.structured_content is not None
    (content,) = result.content
    assert json.loads(content.text) == result.structured_content
    return result.structured_content, len(content.text)


def _row_ids(body: dict[str, Any]) -> list[str]:
    """The identity of each returned row: its ``_ref``, which names the row."""
    return [item.get("record", item)["_ref"] for item in body["items"]]


def _drain(cases: Path, tool: str, arguments: dict[str, Any], bound: int) -> tuple[list[str], list[dict[str, Any]]]:
    ids: list[str] = []
    bodies: list[dict[str, Any]] = []
    cursor = None
    for _ in range(200):
        body, _ = _call(cases, tool, {**arguments, **({"cursor": cursor} if cursor else {})}, bound)
        bodies.append(body)
        ids += _row_ids(body)
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return ids, bodies
    pytest.fail("paging did not terminate")


def _a_page_that_ends_early(cases: Path, tool: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """A page of the call cut by a bound that leaves some rows out: its body and its length."""
    whole, length = _call(cases, tool, arguments, HUGE)
    count = len(whole["items"])
    assert count >= 4
    body, size = _call(cases, tool, arguments, length * 2 // 3)
    assert 0 < len(body["items"]) < count
    return body, size


# --- RSZ-001 --------------------------------------------------------------------------------------------------------


@TOOLS
def test_rsz_001_a_page_holds_the_most_rows_that_fit_and_the_bound_is_exact(tmp_path: Path, tool: str, arguments: dict[str, Any], case) -> None:
    cases = tmp_path / "cases"
    case(cases)
    arguments = {**arguments, "limit": 100}
    whole, _ = _call(cases, tool, arguments, HUGE)
    page, size = _a_page_that_ends_early(cases, tool, arguments)
    kept = len(page["items"])

    # Read again with the page's own length as the bound: the same rows. One character less: one row fewer.
    same, same_size = _call(cases, tool, arguments, size)
    fewer, fewer_size = _call(cases, tool, arguments, size - 1)
    assert (_row_ids(same), same_size) == (_row_ids(page), size)
    assert _row_ids(fewer) == _row_ids(whole)[: kept - 1]
    assert fewer_size <= size - 1
    for body in (page, fewer):
        assert body["warnings"].count(LIMITED) == 1
        assert body["page"]["limit"] == 100
    assert _row_ids(page) == _row_ids(whole)[:kept]
    # The continuation is the row after the last returned one: the next page begins with the first row left out.
    follow, _ = _call(cases, tool, {**arguments, "cursor": page["page"]["next_cursor"]}, HUGE)
    assert _row_ids(follow)[0] == _row_ids(whole)[kept]


# --- RSZ-002 --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("order", ["provenance", "time", "time_desc"])
@TOOLS
def test_rsz_002_the_pages_together_are_the_whole_result_in_order(tmp_path: Path, tool: str, arguments: dict[str, Any], case, order: str) -> None:
    cases = tmp_path / "cases"
    case(cases)
    arguments = {**arguments, "order": order, "limit": 100}
    whole, _ = _drain(cases, tool, arguments, HUGE)
    page, size = _a_page_that_ends_early(cases, tool, arguments)
    pages_ids, bodies = _drain(cases, tool, arguments, size)
    assert pages_ids == whole
    assert len(bodies) > 1
    assert [body["page"]["next_cursor"] is None for body in bodies] == [False] * (len(bodies) - 1) + [True]


# --- RSZ-003 --------------------------------------------------------------------------------------------------------


def test_rsz_003_a_row_over_the_bound_is_returned_alone_and_paging_goes_on(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    rows = [_event(1, rule_title="a" * 3000), _event(2), _event(3, rule_title="c" * 3000)]
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", rows, source=EVTX_DUMP)
    arguments = {**QUERY, "order": "time", "max_value_chars": 4000}

    first, size = _call(cases, "query_records", arguments, 1500)
    assert [item["rule_title"][0] for item in first["items"]] == ["a"]
    assert size > 1500
    assert first["warnings"].count(LIMITED) == 1
    assert first["page"]["next_cursor"] is not None

    # The last row, over the bound: no warning, complete.
    last, _ = _call(cases, "query_records", {**arguments, "where": {"record_id": 3}}, 1500)
    assert len(last["items"]) == 1
    assert LIMITED not in last["warnings"]
    assert last["page"]["next_cursor"] is None

    # ``limit: 1`` returns its only candidate as it is, though rows follow.
    alone, _ = _call(cases, "query_records", {**arguments, "limit": 1}, 1500)
    unbounded, _ = _call(cases, "query_records", {**arguments, "limit": 1}, HUGE)
    assert alone == unbounded
    assert LIMITED not in alone["warnings"]
    assert alone["page"]["next_cursor"] is not None


# --- RSZ-004 --------------------------------------------------------------------------------------------------------


@TOOLS
def test_rsz_004_a_result_that_fits_is_what_it_is_without_the_bound(tmp_path: Path, tool: str, arguments: dict[str, Any], case) -> None:
    cases = tmp_path / "cases"
    case(cases)
    for extra in ({"limit": 100}, {"limit": 3}):
        arguments_here = {**arguments, **extra}
        whole, length = _call(cases, tool, arguments_here, HUGE)
        exact, exact_length = _call(cases, tool, arguments_here, length)
        assert (exact, exact_length) == (whole, length)
        assert LIMITED not in exact["warnings"]


# --- RSZ-005 --------------------------------------------------------------------------------------------------------


@TOOLS
def test_rsz_005_a_response_over_the_bound_whatever_the_rows_returns_one_row(tmp_path: Path, tool: str, arguments: dict[str, Any], case) -> None:
    cases = tmp_path / "cases"
    case(cases)
    body, _ = _call(cases, tool, {**arguments, "limit": 100}, 1)
    assert len(body["items"]) == 1
    assert body["warnings"].count(LIMITED) == 1
    assert body["page"]["next_cursor"] is not None


def test_rsz_005_an_empty_result_is_returned_as_it_is(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    for tool, arguments in (("query_records", QUERY), ("query_by_intent", INTENT)):
        body, _ = _call(cases, tool, arguments, 1)
        assert body["items"] == []
        assert LIMITED not in body["warnings"]
        assert body["page"]["next_cursor"] is None


def test_rsz_005_a_long_envelope_alone_does_not_stop_the_rows(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = _events_case(cases, rows=3)
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(EVTX_DUMP, "failed")])
    body, size = _call(cases, "query_records", {**QUERY, "order": "time"}, 10)
    assert len(body["items"]) == 1
    assert body["incomplete_sources"]
    assert body["warnings"].count(LIMITED) == 1
    assert size > 10


# --- RSZ-006 --------------------------------------------------------------------------------------------------------


@TOOLS
def test_rsz_006_the_bound_is_not_bound_by_the_cursor(tmp_path: Path, tool: str, arguments: dict[str, Any], case) -> None:
    cases = tmp_path / "cases"
    case(cases)
    arguments = {**arguments, "limit": 100}
    whole, _ = _call(cases, tool, arguments, HUGE)
    page, _ = _a_page_that_ends_early(cases, tool, arguments)
    cursor = page["page"]["next_cursor"]
    kept = len(page["items"])
    for change in ({"limit": 2}, {"max_value_chars": 50}, {"value_offset": 3}, *([{"fields": ["event_id"]}] if tool == "query_records" else [])):
        body, _ = _call(cases, tool, {**arguments, **change, "cursor": cursor}, HUGE)
        assert _row_ids(body)[0] == _row_ids(whole)[kept]


WIDTH = 300
WIDE_CASES = pytest.mark.parametrize(
    ("tool", "arguments", "case"),
    [
        pytest.param("query_records", {**QUERY, "order": "time"}, lambda cases: _events_case(cases, 40, width=WIDTH), id="query_records"),
        pytest.param(
            "query_by_intent",
            {**INTENT, "source": SCCA, "order": "time"},
            lambda cases: _intent_case(cases, 20, registry_rows=0, width=WIDTH),
            id="query_by_intent",
        ),
    ],
)


@WIDE_CASES
def test_rsz_006_a_page_fetched_again_from_the_same_cursor_ends_where_its_values_make_it_end(
    tmp_path: Path, tool: str, arguments: dict[str, Any], case
) -> None:
    cases = tmp_path / "cases"
    case(cases)
    arguments = {**arguments, "limit": 100, "max_value_chars": WIDTH}
    _, whole_length = _call(cases, tool, arguments, HUGE)
    first, _ = _call(cases, tool, arguments, whole_length // 4)
    cursor = first["page"]["next_cursor"]
    with_cursor = {**arguments, "cursor": cursor}
    rest, rest_length = _call(cases, tool, with_cursor, HUGE)
    # The budget of the refetches: what exactly fits of the rest when its values are whole.
    page, budget = _call(cases, tool, with_cursor, rest_length // 3)
    kept = len(page["items"])
    assert 0 < kept < len(rest["items"])

    def refetch(max_value_chars: int) -> dict[str, Any]:
        body, size = _call(cases, tool, {**with_cursor, "max_value_chars": max_value_chars}, budget)
        assert size <= budget
        assert _row_ids(body) == _row_ids(rest)[: len(body["items"])]
        return body

    # A value cut by one character gains ``_truncated`` and its warning: the page ends earlier although each value is shorter.
    cut = refetch(WIDTH - 1)
    assert "W_QUERY_VALUE_TRUNCATED" in cut["warnings"]
    assert len(cut["items"]) < kept
    whole = refetch(WIDTH)
    assert "W_QUERY_VALUE_TRUNCATED" not in whole["warnings"]
    assert _row_ids(whole) == _row_ids(page)
    # Cut harder, the values are shorter and more rows fit: the end moves later.
    assert len(refetch(WIDTH // 3)["items"]) > kept
    # The continuation of the shorter page reads the rows it left out, none twice and none missed.
    rest_ids = _row_ids(rest)
    ids, _ = _drain(cases, tool, {**arguments, "cursor": cut["page"]["next_cursor"]}, HUGE)
    assert _row_ids(cut) + ids == rest_ids


def test_rsz_fit_page_skips_the_counts_that_cannot_fit_without_building_them() -> None:
    from pydantic import BaseModel  # noqa: PLC0415

    from atoami.mcp.response_size import fit_page  # noqa: PLC0415

    class Body(BaseModel):
        items: list[str]

    built: list[int] = []
    width = [1000]

    def build(count: int) -> Body:
        built.append(count)
        return Body(items=["x" * width[0]] * count)

    # Every row alone is over the bound: besides the whole, only the one row is built, however many candidates there are.
    assert len(fit_page(100, build, 500).items) == 1
    assert built == [100, 1]
    built.clear()
    # Rows that fit six at a time: the counts above the lower bound are not built.
    width[0] = 300
    assert len(fit_page(100, build, 2000).items) == 6
    assert built == [100, 6]


def test_rsz_the_bound_is_measured_on_the_json_the_response_emits(tmp_path: Path) -> None:
    """A value that Python's ``json`` writes differently from the response (``1e999`` is ``Infinity`` raw, ``null`` in the response)."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    details = "[" + ",".join(["1e999"] * 1000) + "]"
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(1, details=details), _event(2, details=details)], source=EVTX_DUMP)
    arguments = {**QUERY, "order": "time", "fields": ["details"]}
    whole, length = _call(cases, "query_records", arguments, HUGE)
    assert len(whole["items"]) == 2
    exact, exact_length = _call(cases, "query_records", arguments, length)
    assert (exact, exact_length) == (whole, length)
    assert LIMITED not in exact["warnings"]


def test_rsz_006_a_changed_store_refuses_the_cursor_as_it_always_did(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = _events_case(cases)
    page, _ = _a_page_that_ends_early(cases, "query_records", {**QUERY, "order": "time"})
    rewrite_store(next((case_dir / "DC01" / "evtx-001" / "event_timeline").glob("*.sqlite")))
    refused = error(make_context(cases), "query_records", {**QUERY, "order": "time", "cursor": page["page"]["next_cursor"]})
    assert refused["error_code"] == "E_QUERY_STORE_CHANGED"


# --- RSZ-008 --------------------------------------------------------------------------------------------------------


def test_rsz_008_the_whole_response_is_measured_with_its_warnings_and_incomplete_sources(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(n, rule_title="t" * 3000) for n in range(1, 9)], source=EVTX_DUMP)
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(EVTX_DUMP, "failed")])
    arguments = {**QUERY, "order": "time", "fields": ["rule_title"], "max_value_chars": 500}
    body, size = _call(cases, "query_records", arguments, 6000)
    assert 1 < len(body["items"]) < 8
    assert size <= 6000
    assert {"W_QUERY_VALUE_TRUNCATED", "W_QUERY_SOURCE_NOT_COMPLETED", LIMITED} <= set(body["warnings"])
    assert body["incomplete_sources"]


# --- RSZ-009 --------------------------------------------------------------------------------------------------------


def test_rsz_009_count_only_and_errors_are_not_bound(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    _events_case(cases)
    counted, _ = _call(cases, "query_records", {**QUERY, "count_only": True}, 1)
    assert counted["count"] == ROWS
    assert counted["page"]["next_cursor"] is not None
    assert LIMITED not in counted["warnings"]
    failure = error(make_context(cases, max_response_chars=1), "query_records", {**QUERY, "capability": "no_such_capability"})
    assert failure["error_code"] == "E_QUERY_CAPABILITY_NOT_FOUND"


# --- RSZ-010 --------------------------------------------------------------------------------------------------------


def test_rsz_010_the_default_and_the_shipped_configuration_are_40000() -> None:
    assert McpQueryConfig().max_response_chars == 40000
    assert load_mcp_config(Path("config/mcp.yaml")).mcp.query.max_response_chars == 40000


@pytest.mark.parametrize("value", ["0", "-5", "1.5", "'many'", "null", "true", "40000.0", "'40000'"])
def test_rsz_010_a_value_that_is_not_a_positive_integer_is_a_validation_error(tmp_path: Path, value: str) -> None:
    path = tmp_path / "mcp.yaml"
    path.write_text(f"mcp:\n  query:\n    max_response_chars: {value}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID"):
        load_mcp_config(path)


# --- RSZ-013 --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments", "case"),
    [
        pytest.param("query_records", {**QUERY, "fields": ["event_id"]}, _events_case, id="query_records"),
        pytest.param("query_by_intent", INTENT, lambda cases, _: _intent_case(cases, 1, registry_rows=0, other_stores=12), id="query_by_intent"),
    ],
)
def test_rsz_013_a_shorter_page_that_adds_a_cursor_and_a_warning_can_be_the_longer_response(
    tmp_path: Path, tool: str, arguments: dict[str, Any], case
) -> None:
    cases = tmp_path / "cases"
    case(cases, 2)
    arguments = {**arguments, "limit": 2}
    two_rows, two_length = _call(cases, tool, arguments, HUGE)
    one_row, one_length = _call(cases, tool, arguments, 1)
    assert (len(two_rows["items"]), len(one_row["items"])) == (2, 1)
    # The precondition of the case: the response of the page that leaves a row out is the longer.
    assert one_length > two_length
    body, length = _call(cases, tool, arguments, two_length)
    assert (body, length) == (two_rows, two_length)
    assert LIMITED not in body["warnings"]
    assert body["page"]["next_cursor"] is None
