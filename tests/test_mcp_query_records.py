# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``query_records`` against docs/mcp/02-query-contract.md and 14.8 (PAGE-*, where, files_loaded, ANN-004/005).

Stores are real SQLite files laid out the way the runners lay them out (``write_store``), and every call
goes through the in-process MCP client, so what is checked is what a client would see. The property that
matters most is the one a paged read can silently break: *the pages together are exactly the whole result,
in order, with nothing repeated and nothing missing* -- for every order, with ties on the sort key, with
NULLs in the key, and across several stores.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from atoami.config import load_mcp_config
from atoami.mcp import query_records as query_module
from atoami.mcp import read_scope
from atoami.mcp.record_sql import Condition, binding_of, compile_condition, open_store
from tests.mcp_harness import (
    error,
    host_entry,
    make_context,
    ok,
    rewrite_store,
    write_case,
    write_lock,
    write_meta_for_store,
    write_prefetch_store,
    write_registry_store,
    write_store,
)

HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
RECMD = "atoami.runners.registry.recmd.RECmdRunner"
SCCA = "atoami.runners.prefetch.scca.SccaPrefetchRunner"
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)


def _stamp(seconds: int) -> dict[str, Any]:
    moment = BASE + timedelta(seconds=seconds)
    return {"timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "timestamp_unix_ms": int(moment.timestamp() * 1000)}


def _event(seconds: int | None, **columns: Any) -> dict[str, Any]:  # noqa: ANN401 -- a row sets whichever columns the test cares about
    row = {"channel": "Security", "event_id": 4624, "record_id": seconds or 0, "rule_title": "r", "computer": "dc01", **columns}
    return {**row, **(_stamp(seconds) if seconds is not None else {})}


@pytest.fixture
def cases(tmp_path: Path) -> Path:
    return tmp_path / "cases"


def _case(cases: Path, *hosts: tuple[str, tuple[tuple[str, str], ...]], case_id: str = "IR-1") -> Path:
    return write_case(cases, case_id, hosts=[host_entry(host_id, artifacts=artifacts) for host_id, artifacts in hosts])


def _evtx_case(cases: Path) -> Path:
    return _case(cases, ("DC01", (("evtx-001", "evtx_dir"), ("evtx-002", "evtx_dir"))), ("WS01", (("evtx-001", "evtx_dir"),)))


def _query(context, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", **arguments})


def _drain(context, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- see _query
    """Read every page of a query and return all items; fails if paging does not terminate."""
    items: list[dict[str, Any]] = []
    cursor = arguments.pop("cursor", None)
    for _ in range(500):
        body = _query(context, **arguments, **({"cursor": cursor} if cursor else {}))
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return items
    pytest.fail("paging did not terminate")


def _ids(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(item["_host_id"], item["_artifact_id"], item["_source"], item.get("record_id")) for item in items]


# --- shape of the answer -------------------------------------------------------------------------------


def test_the_default_projection_carries_provenance_and_says_so(cases: Path) -> None:
    case_dir = _evtx_case(cases)
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(1, details=json.dumps({"k": "v"}))], source=EVTX_DUMP)
    body = _query(make_context(cases))
    assert body["content_trust"] == "untrusted_evidence"
    assert body["applied_fields"] == [
        "timestamp",
        "level",
        "channel",
        "event_id",
        "computer",
        "rule_title",
        "subject_user",
        "target_user",
        "src_ip",
        "src_host",
        "dst_ip",
        "dst_host",
        "target_resource",
        "record_id",
    ]
    assert body["warnings"] == ["W_QUERY_FIELDS_OMITTED"]
    (item,) = body["items"]
    assert set(item) == {"_host_id", "_artifact_id", "_source", "_ref", *body["applied_fields"]}
    assert (item["_host_id"], item["_artifact_id"], item["_source"]) == ("DC01", "evtx-001", EVTX_DUMP)
    assert "details" not in item
    assert set(body) == {"content_trust", "items", "applied_fields", "page", "warnings"}


def test_requested_fields_are_returned_with_json_columns_decoded(cases: Path) -> None:
    case_dir = _evtx_case(cases)
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(1, details=json.dumps({"k": ["v"]}))], source=EVTX_DUMP)
    body = _query(make_context(cases), fields=["event_id", "details", "_source"])
    assert body["applied_fields"] == ["event_id", "details", "_source", "record_id"]
    assert body["warnings"] == []
    assert body["items"][0]["details"] == {"k": ["v"]}
    assert set(body["items"][0]) == {"_host_id", "_artifact_id", "_source", "_ref", "event_id", "details", "record_id"}


def test_ref_in_fields_is_accepted_and_changes_nothing(cases: Path) -> None:
    case_dir = _evtx_case(cases)
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(1)], source=EVTX_DUMP)
    body = _query(make_context(cases), fields=["event_id", "_ref"])
    assert body["applied_fields"] == ["event_id", "record_id"]  # the identifying column is added (ADR-0263)
    assert set(body["items"][0]) == {"_host_id", "_artifact_id", "_source", "_ref", "event_id", "record_id"}
    only = _query(make_context(cases), fields=["_ref"])
    assert only["applied_fields"] == ["record_id"]
    assert set(only["items"][0]) == {"_host_id", "_artifact_id", "_source", "_ref", "record_id"}


def test_an_unknown_field_is_refused_with_the_valid_ones(cases: Path) -> None:
    _evtx_case(cases)
    body = error(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "event_timeline", "fields": ["event_id", "evnt_id"]})
    assert body["error_code"] == "E_QUERY_FIELD_UNKNOWN"
    assert "event_id" in body["details"]["available_fields"]
    assert body["details"]["suggested_fields"] == ["event_id"]


def test_an_unknown_where_field_is_refused_with_the_close_ones_and_nothing_when_none_is_close(cases: Path) -> None:
    context = _where_case(cases)
    for name, suggested in (("evnt_id", ["event_id"]), ("zzzz", [])):
        body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "where": {name: 1}})
        assert body["error_code"] == "E_QUERY_FIELD_UNKNOWN"
        assert body["details"]["suggested_fields"] == suggested


def test_no_store_is_an_empty_complete_result(cases: Path) -> None:
    _evtx_case(cases)
    body = _query(make_context(cases))
    assert body["items"] == []
    assert body["page"] == {"limit": 20, "next_cursor": None}


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"case_id": "NOPE", "capability": "event_timeline"}, "E_QUERY_CASE_NOT_FOUND"),
        ({"case_id": "IR-1", "capability": "no_such"}, "E_QUERY_CAPABILITY_NOT_FOUND"),
        ({"case_id": "IR-1", "capability": "event_timeline", "host_id": "NOPE"}, "E_INPUT_NOT_FOUND"),
        ({"case_id": "IR-1", "capability": "event_timeline", "artifact_id": "nope-9"}, "E_INPUT_NOT_FOUND"),
        ({"case_id": "IR-1", "capability": "event_timeline", "limit": 101}, "E_QUERY_INVALID_PARAM"),
        ({"case_id": "IR-1", "capability": "event_timeline", "limit": 0}, "E_QUERY_INVALID_PARAM"),
        ({"case_id": "IR-1", "capability": "event_timeline", "source": "no.such.Runner"}, "E_QUERY_INVALID_PARAM"),
    ],
)
def test_a_request_that_cannot_be_served_names_why(cases: Path, arguments: dict[str, Any], code: str) -> None:
    _evtx_case(cases)
    assert error(make_context(cases), "query_records", arguments)["error_code"] == code


def test_an_unknown_source_lists_the_valid_ones(cases: Path) -> None:
    _evtx_case(cases)
    body = error(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "nope"})
    assert body["details"]["available_sources"] == [EVTX_DUMP, HAYABUSA, "all"]


def test_the_default_limit_and_the_ceiling_are_the_configured_ones(cases: Path) -> None:
    case_dir = _evtx_case(cases)
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(index) for index in range(130)], source=EVTX_DUMP)
    context = make_context(cases, max_response_chars=1_000_000)  # so that only the row limits end a page
    body = _query(context)
    assert len(body["items"]) == 20 == body["page"]["limit"]
    assert len(_query(context, limit=100)["items"]) == 100
    assert len(_drain(context, limit=100)) == 130


# --- sources -------------------------------------------------------------------------------------------


def test_the_default_source_is_the_configured_primary_without_falling_back(cases: Path) -> None:
    case_dir = _evtx_case(cases)
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(1, record_id=1, _source=HAYABUSA), _event(2, record_id=2, _source=EVTX_DUMP)])
    context = make_context(cases)

    def run(**extra: Any) -> set[str]:  # noqa: ANN401 -- the arguments are the tool's own
        return {item["_source"] for item in ok(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", **extra})["items"]}

    assert run() == {HAYABUSA}  # mcp.primary_source: event_timeline -> Hayabusa
    assert run(source="all") == {HAYABUSA, EVTX_DUMP}
    assert run(source=EVTX_DUMP) == {EVTX_DUMP}
    context.mcp_config.mcp.primary_source.clear()
    assert run() == {HAYABUSA, EVTX_DUMP}  # no default configured: every source


# --- where ---------------------------------------------------------------------------------------------


def _where_case(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    case_dir = _evtx_case(cases)
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "event_timeline",
        [
            _event(1, record_id=1, channel="Security", event_id=4624, src_ip="10.1.2.3", target_user="Alice"),
            _event(2, record_id=2, channel="System", event_id=7045, src_ip="192.168.0.9", target_user=None),
            _event(3, record_id=3, channel="security", event_id=4625, src_ip="10.1.9.9", target_user="bob"),
            _event(None, record_id=4, channel="Application", event_id=1000, src_ip=None, target_user="Alice"),
        ],
        source=EVTX_DUMP,
    )
    return make_context(cases)


def _matching(context, where: dict[str, Any], **extra: Any) -> list[int]:  # noqa: ANN401 -- see _query
    return sorted(item["record_id"] for item in _query(context, where=where, fields=["record_id"], **extra)["items"])


def test_where_compares_text_ignoring_case_and_numbers_as_numbers(cases: Path) -> None:
    context = _where_case(cases)
    assert _matching(context, {"channel": "SECURITY"}) == [1, 3]
    assert _matching(context, {"channel": ["system", "APPLICATION"]}) == [2, 4]
    assert _matching(context, {"event_id": {"gte": 4624, "lt": 7000}}) == [1, 3]
    assert _matching(context, {"src_ip": {"prefix": "10.1."}}) == [1, 3]
    assert _matching(context, {"target_user": {"contains": "LI"}}) == [1, 4]
    assert _matching(context, {"channel": "Security", "event_id": 4625}) == [3]  # AND across columns
    assert _matching(context, {"event_id": {"gt": 4000, "lte": 4624}}) == [1]  # AND across operators


def test_not_equal_does_not_match_a_missing_value_and_null_has_its_own_operators(cases: Path) -> None:
    """ "Observed as something else" and "not observed" are different facts (docs/mcp/08「演算子の語彙」)."""
    context = _where_case(cases)
    assert _matching(context, {"target_user": {"ne": "alice"}}) == [3]
    assert _matching(context, {"target_user": {"not_in": ["alice"]}}) == [3]
    assert _matching(context, {"target_user": {"is_null": True}}) == [2]
    assert _matching(context, {"target_user": {"is_not_null": True}}) == [1, 3, 4]


def test_negated_text_operators_skip_null_ignore_case_and_split_the_non_null_rows(cases: Path) -> None:
    """not_prefix / not_contains are the exact complement of prefix / contains over the rows that have a value (ADR-0176)."""
    context = _where_case(cases)
    for field, positive, negative, operand, other_case in (
        ("src_ip", "prefix", "not_prefix", "10.1.", "10.1."),
        ("target_user", "contains", "not_contains", "li", "LI"),
        ("channel", "prefix", "not_prefix", "sec", "SEC"),
    ):
        matching = _matching(context, {field: {positive: operand}})
        excluded = _matching(context, {field: {negative: operand}})
        non_null = _matching(context, {field: {"is_not_null": True}})
        assert sorted(matching + excluded) == non_null, (field, positive)
        assert not set(matching) & set(excluded)
        assert _matching(context, {field: {negative: other_case}}) == excluded  # case does not matter
    # Row 2 has no target_user and row 4 no src_ip: a null is "not observed", so it matches neither side.
    assert _matching(context, {"target_user": {"not_contains": "li"}}) == [3]
    assert 2 not in _matching(context, {"target_user": {"not_contains": "zzz"}})
    assert _matching(context, {"src_ip": {"not_prefix": "10.1."}}) == [2]
    assert _matching(context, {"target_user": {"not_contains": "zzz", "is_null": True}}) == []
    assert _matching(context, {"target_user": {"not_prefix": "al"}, "channel": {"not_contains": "app"}}) == [3]


def test_a_negated_text_operator_takes_an_array_and_excludes_every_value(cases: Path) -> None:
    """ADR-0220: a row matches when it matches none of the values; a null still matches neither way."""
    context = _where_case(cases)
    for field, operator, values in (("channel", "not_prefix", ["SEC", "app"]), ("target_user", "not_contains", ["li", "zzz"])):
        each = [set(_matching(context, {field: {operator: value}})) for value in values]
        assert _matching(context, {field: {operator: values}}) == sorted(each[0] & each[1])
        assert _matching(context, {field: {operator: values[:1]}}) == _matching(context, {field: {operator: values[0]}})
    assert _matching(context, {"channel": {"not_prefix": ["sec", "app"]}}) == [2]
    assert 2 not in _matching(context, {"target_user": {"not_contains": ["zzz", "yyy"]}})


def test_a_cursor_takes_one_string_and_any_order_of_an_array_as_the_same_condition(cases: Path) -> None:
    context = _where_case(cases)
    for issued, same in (("zzz", ["ZZZ"]), (["yyy", "zzz"], ["zzz", "yyy"])):
        first = _query(context, where={"channel": {"not_contains": issued}}, limit=1)
        rest = _query(context, where={"channel": {"not_contains": same}}, limit=1, cursor=first["page"]["next_cursor"])
        assert rest["items"]
    first = _query(context, where={"channel": {"prefix": ["sec", "sys"]}}, limit=1)
    assert _query(context, where={"channel": {"prefix": ["SYS", "sec"]}}, limit=1, cursor=first["page"]["next_cursor"])["items"]


@pytest.mark.parametrize("operator", ["prefix", "contains", "not_prefix", "not_contains"])
@pytest.mark.parametrize("operand", [5, [], [5], ["a", None], True, None, {"x": 1}])
def test_a_text_operator_takes_a_string_or_strings(cases: Path, operator: str, operand: object) -> None:
    body = error(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "event_timeline", "where": {"channel": {operator: operand}}})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["field"] == "channel"
    assert body["details"]["operator"] == operator


def test_prefix_and_contains_with_an_array_match_any_of_the_values(cases: Path) -> None:
    """ADR-0220: the OR of the single matches; a null matches no array either."""
    context = _where_case(cases)
    for field, operator, values in (("channel", "prefix", ["SEC", "app"]), ("target_user", "contains", ["li", "zzz"])):
        each = [set(_matching(context, {field: {operator: value}})) for value in values]
        assert _matching(context, {field: {operator: values}}) == sorted(each[0] | each[1])
        assert _matching(context, {field: {operator: values[:1]}}) == _matching(context, {field: {operator: values[0]}})
    assert _matching(context, {"channel": {"prefix": ["sec", "app"]}}) == [1, 3, 4]
    assert 2 not in _matching(context, {"target_user": {"contains": ["a", "b", "l"]}})


def test_a_text_operator_takes_more_values_than_sqlite_has_parameters(cases: Path) -> None:
    context = _where_case(cases)
    values = [f"nothing{n}" for n in range(40_000)]
    assert _matching(context, {"channel": {"contains": [*values, "sec"]}}) == [1, 3]
    assert _matching(context, {"channel": {"not_contains": [*values, "sec"]}}) == [2, 4]
    assert _matching(context, {"channel": {"prefix": [*values, "sec"]}}) == [1, 3]
    assert _matching(context, {"channel": {"not_prefix": [*values, "sec"]}}) == [2, 4]


def test_in_and_not_in_take_more_values_than_sqlite_has_parameters(cases: Path) -> None:
    context = _where_case(cases)
    texts = [f"nothing{n}" for n in range(40_000)]
    assert _matching(context, {"channel": {"in": [*texts, "SECURITY"]}}) == [1, 3]
    assert _matching(context, {"channel": {"not_in": [*texts, "SECURITY"]}}) == [2, 4]
    numbers = list(range(100_000, 140_000))
    assert _matching(context, {"event_id": {"in": [*numbers, 4624]}}) == [1]
    assert _matching(context, {"event_id": {"not_in": [*numbers, 4624]}}) == [2, 3, 4]
    assert _matching(context, {"target_user": {"not_in": ["a\x00b", "ALICE"]}}) == [3]  # a null matches no not_in


def test_a_value_holding_a_nul_is_compared_whole(cases: Path) -> None:
    """A registry value can hold a NUL (ADR-0150). SQLite before the version that keeps it in JSON text must not cut a member of in / not_in there."""
    case_dir = _evtx_case(cases)
    users = ["", "a", "a\x00b", "a\x00", None, "bob"]
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "event_timeline",
        [_event(1, record_id=number, target_user=user) for number, user in enumerate(users, start=1)],
        source=EVTX_DUMP,
    )
    context = make_context(cases)

    def users_in(operator: str, value: Any) -> list[int]:  # noqa: ANN401 -- an operand of the operator
        return _matching(context, {"target_user": {operator: value}})

    assert users_in("in", ["A\x00B"]) == [3]
    assert users_in("in", ["a\x00"]) == [4]
    assert users_in("in", ["\x00x"]) == []
    assert users_in("in", ["a\x00b", "BOB"]) == [3, 6]
    assert users_in("not_in", ["a\x00b"]) == [1, 2, 4, 6]  # a null matches no not_in
    assert users_in("not_in", ["\x00x"]) == [1, 2, 3, 4, 6]
    assert users_in("not_in", ["a\x00b", "BOB"]) == [1, 2, 4]
    many = [*(f"nothing\x00{number}" for number in range(40_000)), "a\x00b"]
    assert users_in("in", many) == [3]
    assert users_in("not_in", many) == [1, 2, 4, 6]
    assert users_in("eq", "a\x00b") == [3]
    assert users_in("ne", "a\x00b") == [1, 2, 4, 6]
    assert users_in("contains", "\x00b") == [3]
    assert users_in("prefix", "a\x00") == [3, 4]


def test_a_member_with_a_nul_and_an_unpaired_surrogate_equals_no_stored_text(tmp_path: Path) -> None:
    """Such a string is not UTF-8 text. It must not be rewritten into one that a row does hold."""
    path = tmp_path / "store.sqlite"
    stored = ["a\x00\ufffd\ufffd\ufffd", "a\x00\ufffd", "a\x00?", "a"]
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE records (v TEXT)")
        conn.executemany("INSERT INTO records VALUES (?)", [(value,) for value in stored])
        conn.commit()

    with closing(open_store(path)) as conn:

        def selected(operator: str, members: list[str]) -> list[str]:
            sql, parameters = compile_condition("v", Condition("v", operator, members))
            return [row[0] for row in conn.execute(f"SELECT v FROM records WHERE {sql} ORDER BY rowid", parameters)]  # noqa: S608 -- compiled predicate

        assert selected("in", ["a\x00\ud800"]) == []
        assert selected("not_in", ["a\x00\ud800"]) == stored
        assert selected("in", ["a\x00\ud800", "a"]) == ["a"]
        assert selected("not_in", ["a\x00\ud800", "a\x00?"]) == [value for value in stored if value != "a\x00?"]


@pytest.mark.parametrize("column", ["event_id", "timestamp_unix_ms"])
@pytest.mark.parametrize("beyond", [2**63, -(2**63) - 1, 10**400], ids=["above", "below", "far_above"])
def test_an_integer_beyond_64_bits_compares_as_the_number_it_is(cases: Path, column: str, beyond: int) -> None:
    context = _where_case(cases)
    non_null = [1, 2, 3, 4] if column == "event_id" else [1, 2, 3]  # the fourth row has no time, and matches no comparison
    smaller = non_null if beyond > 0 else []  # the rows whose value is less than the operand
    larger = [] if beyond > 0 else non_null
    expected = {"eq": [], "ne": non_null, "lt": smaller, "lte": smaller, "gt": larger, "gte": larger}
    for operator, records in expected.items():
        assert _matching(context, {column: {operator: beyond}}) == records, operator
    assert _matching(context, {column: beyond}) == []
    assert _query(context, where={column: {"ne": beyond}}, count_only=True)["count"] == len(non_null)


def test_a_condition_on_an_integer_beyond_64_bits_pages_and_summarizes(cases: Path) -> None:
    context = _where_case(cases)
    assert sorted(item["record_id"] for item in _drain(context, where={"event_id": {"lt": 2**63}}, fields=["record_id"], limit=1)) == [1, 2, 3, 4]
    body = ok(
        context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["channel"], "where": {"event_id": 2**63}}
    )
    assert body["items"] == []


@pytest.mark.parametrize(("stored", "beyond"), [(-(2**63), -(2**63) - 1), (2**63 - 1, 2**63)], ids=["below", "above"])
def test_an_integer_beyond_64_bits_is_no_member_of_in_or_not_in(stored: int, beyond: int) -> None:
    """json_each reads such an integer as a REAL near the limit, which would equal the stored limit."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE records (n INTEGER)")
        conn.executemany("INSERT INTO records VALUES (?)", [(stored,), (1,), (None,)])

        def selected(operator: str, members: list[int]) -> list[int | None]:
            sql, parameters = compile_condition("n", Condition("n", operator, members))
            return [row[0] for row in conn.execute(f"SELECT n FROM records WHERE {sql} ORDER BY rowid", parameters)]  # noqa: S608 -- compiled predicate

        assert selected("in", [beyond]) == []
        assert selected("in", [beyond, 1]) == [1]
        assert selected("not_in", [beyond]) == [stored, 1]
        assert selected("not_in", [beyond, 1]) == [stored]


@pytest.mark.parametrize("operator", ["prefix", "contains", "not_prefix", "not_contains"])
def test_one_string_and_a_one_item_array_bind_a_cursor_as_the_string(operator: str) -> None:
    """The binding of a single string is what it was before arrays, so a cursor issued then still continues."""
    assert binding_of([Condition("channel", operator, ("Sec",), text=True)]) == [["channel", operator, "sec"]]


@pytest.mark.parametrize(("operator", "hint"), [("regex", True), ("between", False)])
def test_only_a_regex_operator_is_told_what_to_use_instead(cases: Path, operator: str, hint: bool) -> None:
    body = error(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "event_timeline", "where": {"channel": {operator: "a"}}})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert "eq" in body["details"]["supported_operators"]
    assert ("rewrite the condition with contains, prefix, in or eq" in body["message"]) is hint


@pytest.mark.parametrize("operator", ["not_prefix", "not_contains"])
def test_a_negated_text_operator_is_refused_on_a_column_that_is_not_text(cases: Path, operator: str) -> None:
    body = error(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "event_timeline", "where": {"event_id": {operator: "1"}}})
    assert body["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"
    assert operator not in body["details"]["supported_operators"]


@pytest.mark.parametrize(
    ("operator", "expected"),
    [
        *((operator, ("drop the condition", "is_not_null")) for operator in ("not_in", "not_prefix", "not_contains")),
        *((operator, ("matches no row",)) for operator in ("in", "prefix", "contains")),
    ],
)
def test_an_empty_membership_array_is_refused_with_the_next_step(cases: Path, operator: str, expected: tuple[str, ...]) -> None:
    where: dict[str, Any] = {"channel": {operator: []}}
    body = error(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "event_timeline", "where": where})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["field"] == "channel"
    assert body["details"]["operator"] == operator
    assert all(text in body["message"] for text in expected), body["message"]


def test_where_on_instants_takes_iso_text_or_epoch_milliseconds(cases: Path) -> None:
    context = _where_case(cases)
    second = _stamp(2)
    assert _matching(context, {"timestamp": {"gte": second["timestamp"]}}) == [2, 3]
    assert _matching(context, {"timestamp": {"eq": "2024-01-15T18:00:02+09:00"}}) == [2]  # an offset is converted to UTC
    assert _matching(context, {"timestamp_unix_ms": {"gt": second["timestamp_unix_ms"]}}) == [3]


def test_from_and_to_bound_the_time_axis(cases: Path) -> None:
    context = _where_case(cases)
    run = lambda **extra: sorted(item["record_id"] for item in _query(context, fields=["record_id"], **extra)["items"])  # noqa: E731
    assert run(**{"from": "2024-01-15T09:00:02Z"}) == [2, 3]
    assert run(to="2024-01-15T09:00:02Z") == [1, 2, 4] or run(to="2024-01-15T09:00:02Z") == [1, 2]
    assert run(**{"from": "2024-01-15T09:00:02Z", "to": "2024-01-15T09:00:02Z"}) == [2]
    assert run(**{"from": "2024-01-15T18:00:02+09:00", "to": "2024-01-15T09:00:02Z"}) == [2]


def test_a_time_bound_without_an_offset_is_refused_rather_than_guessed(cases: Path) -> None:
    context = _where_case(cases)
    for argument in ({"from": "2024-01-15T09:00:00"}, {"to": "yesterday"}):
        body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", **argument})
        assert body["error_code"] == "E_QUERY_DATETIME_INVALID"
        assert body["details"]["field"] in {"from", "to"}
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "where": {"timestamp": "not a time"}})
    assert body["error_code"] == "E_QUERY_DATETIME_INVALID"


def test_a_capability_without_a_time_axis_refuses_time_parameters_and_names_an_alternative(cases: Path) -> None:
    _case(cases, ("DC01", (("ntfs-001", "ntfs_metadata_dir"),)))
    context = make_context(cases)
    for argument in ({"from": "2024-01-15T09:00:00Z"}, {"order": "time"}, {"order": "time_desc"}):
        body = error(context, "query_records", {"case_id": "IR-1", "capability": "mft_entries", **argument})
        assert body["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"
        assert body["details"]["time_field"] is None
        assert body["details"]["suggested_capability"] == "file_timeline"


@pytest.mark.parametrize(
    ("where", "code", "check"),
    [
        ({"evnt_id": 1}, "E_QUERY_FIELD_UNKNOWN", lambda d: "event_id" in d["available_fields"]),
        ({"event_id": {"between": [1, 2]}}, "E_QUERY_INVALID_PARAM", lambda d: d["field"] == "event_id" and "eq" in d["supported_operators"]),
        ({"channel": {"gt": "a"}}, "E_QUERY_FILTER_UNSUPPORTED", lambda d: d["field"] == "channel" and "prefix" in d["supported_operators"]),
        (
            {"details": "x"},
            "E_QUERY_FILTER_UNSUPPORTED",
            lambda d: d["supported_operators"] == ["contains", "not_contains", "is_null", "is_not_null"],
        ),
        ({"event_id": "4624"}, "E_QUERY_INVALID_PARAM", lambda d: d["field"] == "event_id" and d["operator"] == "eq"),
        ({"event_id": True}, "E_QUERY_INVALID_PARAM", lambda d: d["field"] == "event_id"),
        ({"channel": 5}, "E_QUERY_INVALID_PARAM", lambda d: d["field"] == "channel"),
        ({"channel": []}, "E_QUERY_INVALID_PARAM", lambda d: d["field"] == "channel"),
        ({"channel": {"in": "Security"}}, "E_QUERY_INVALID_PARAM", lambda d: d["operator"] == "in"),
        ({"channel": {"is_null": False}}, "E_QUERY_INVALID_PARAM", lambda d: d["operator"] == "is_null"),
        ({"channel": {"prefix": 3}}, "E_QUERY_INVALID_PARAM", lambda d: d["operator"] == "prefix"),
        ({"channel": None}, "E_QUERY_INVALID_PARAM", lambda d: d["field"] == "channel"),
    ],
)
def test_a_filter_that_cannot_be_honoured_is_refused_never_an_empty_result(cases: Path, where: dict[str, Any], code: str, check) -> None:
    context = _where_case(cases)
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "where": where})
    assert body["error_code"] == code
    assert check(body["details"]), body


# --- registry_entries categories -----------------------------------------------------------------------


def _registry_case(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    case_dir = _case(cases, ("DC01", (("reg-001", "registry_dir"),)))
    rows = [
        {
            "hive_path": "SYSTEM",
            "key_path": f"k{index}",
            "value_name": "v",
            "sub_category": "s",
            "category": category,
            **({} if index % 3 == 0 else _stamp(index)),
        }
        for index, category in enumerate(["execution", "network", "execution", "unknown", "persistence", "network"])
    ]
    write_registry_store(case_dir, "DC01", "reg-001", rows, source=RECMD)
    return make_context(cases)


def _registry(context, **arguments: Any) -> list[str]:  # noqa: ANN401 -- see _query
    return sorted(
        item["key_path"]
        for item in ok(context, "query_records", {"case_id": "IR-1", "capability": "registry_entries", "fields": ["key_path"], **arguments})["items"]
    )


def test_categories_select_union_or_exclusion(cases: Path) -> None:
    context = _registry_case(cases)
    assert _registry(context, category="Execution") == ["k0", "k2"]
    assert _registry(context, categories=["execution", "persistence"]) == ["k0", "k2", "k4"]
    assert _registry(context, categories=["execution", "network"], category_mode="exclude") == ["k3", "k4"]
    assert _registry(context, category="unknown") == ["k3"]
    assert len(_registry(context)) == 6


def test_a_bad_category_request_is_refused(cases: Path) -> None:
    context = _registry_case(cases)
    run = lambda **extra: error(context, "query_records", {"case_id": "IR-1", "capability": "registry_entries", **extra})  # noqa: E731
    assert run(category="a", categories=["b"])["error_code"] == "E_QUERY_INVALID_PARAM"
    assert run(categories=[])["error_code"] == "E_QUERY_INVALID_PARAM"
    assert run(categories=["execution", " "])["error_code"] == "E_QUERY_INVALID_PARAM"
    assert run(category_mode="exclude")["error_code"] == "E_QUERY_INVALID_PARAM"
    invalid = run(category="exec")
    assert invalid["error_code"] == "E_QUERY_CATEGORY_INVALID"
    assert "execution" in invalid["details"]["available_categories"]
    assert "unknown" in invalid["details"]["available_categories"]
    assert run(where={"category": "execution"})["error_code"] == "E_QUERY_INVALID_PARAM"  # a dedicated parameter exists
    assert (
        error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "category": "execution"})["error_code"]
        == "E_QUERY_FILTER_UNSUPPORTED"
    )


# --- order and paging determinism ----------------------------------------------------------------------


def _paging_case(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    """Several stores, rows that tie on every key but ``id``, a UNIQUE-key column that is NULL, and missing times."""
    case_dir = _evtx_case(cases)
    tied = [_event(5, record_id=7, rule_title=None) for _ in range(4)]  # identical in every column: only the row id separates them
    spread = [_event(index % 4, record_id=index, rule_title=None if index % 3 == 0 else "r") for index in range(12)]
    untimed = [_event(None, record_id=100 + index, rule_title=None if index % 2 else "r") for index in range(5)]
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [*tied, *spread[:6], *untimed[:3]], source=EVTX_DUMP)
    write_store(
        case_dir,
        "DC01",
        "evtx-002",
        "event_timeline",
        [*spread[6:], *untimed[3:], _event(5, record_id=7, rule_title="same", _source=HAYABUSA)],
        source=EVTX_DUMP,
    )
    write_store(
        case_dir,
        "WS01",
        "evtx-001",
        "event_timeline",
        [_event(2, record_id=50), _event(2, record_id=50, channel="System"), _event(None, record_id=51)],
        source=EVTX_DUMP,
    )
    return make_context(cases)


@pytest.mark.parametrize("order", ["provenance", "time", "time_desc"])
@pytest.mark.parametrize("limit", [1, 2, 3, 5, 7, 100])
def test_the_pages_together_are_exactly_the_whole_result_in_order(cases: Path, order: str, limit: int) -> None:
    """PAGE-001, 003, 004, 005, 006: ties, NULLs in the key and several stores must not repeat or drop a row."""
    context = _paging_case(cases)
    everything = _drain(context, order=order, limit=100, fields=["timestamp", "record_id", "rule_title", "channel"])
    paged = _drain(context, order=order, limit=limit, fields=["timestamp", "record_id", "rule_title", "channel"])
    assert paged == everything
    assert len(everything) == 4 + 12 + 5 + 1 + 3
    keys = [(item["_host_id"], item["_artifact_id"], item["_source"], item["record_id"], item["rule_title"]) for item in paged]
    assert len(set(keys)) < len(keys), "the fixture is meant to contain rows that tie on the whole sort key"


def test_time_order_puts_missing_times_last_and_time_desc_is_its_exact_reverse(cases: Path) -> None:
    context = _paging_case(cases)
    fields = ["timestamp", "record_id", "rule_title", "channel"]
    ascending = _drain(context, order="time", limit=4, fields=fields)
    descending = _drain(context, order="time_desc", limit=4, fields=fields)
    stamps = [item["timestamp"] for item in ascending]
    present = [stamp for stamp in stamps if stamp is not None]
    assert stamps == sorted(present) + [None] * (len(stamps) - len(present))
    assert [item["timestamp"] for item in descending][: len(stamps) - len(present)] == [None] * (len(stamps) - len(present))
    assert descending == list(reversed(ascending))


def _with_payload(cursor: str, **changes: Any) -> str:  # noqa: ANN401 -- any payload member
    """``cursor`` with some members of its decoded payload replaced: the cursor is unsigned, so this is what an edit looks like."""
    payload = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    payload.update(changes)
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


def test_a_cursor_carries_over_a_change_of_limit_and_fields_but_not_of_the_query(cases: Path) -> None:
    """PAGE-010, PAGE-011."""
    context = _paging_case(cases)
    first = _query(context, limit=2, order="time")
    cursor = first["page"]["next_cursor"]
    assert _query(context, limit=5, fields=["record_id"], order="time", cursor=cursor)["items"]
    for change, names in (
        ({"order": "provenance"}, ["order"]),
        ({"where": {"event_id": 4624}}, ["where"]),
        ({"source": HAYABUSA}, ["source"]),
        ({"host_id": "DC01"}, ["host_id"]),
        ({"from": "2024-01-15T09:00:01Z"}, ["from"]),
        ({"to": "2024-01-15T09:00:01Z"}, ["to"]),
        ({"from": "2024-01-15T09:00:01Z", "to": "2024-01-15T09:00:02Z", "where": {"event_id": 4624}}, ["from", "to", "where"]),
    ):
        body = error(
            context,
            "query_records",
            {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "order": "time", "cursor": cursor, **change},
        )
        assert body["error_code"] == "E_QUERY_CURSOR_INVALID", change
        assert body["details"] == {"reason": "arguments_differ", "mismatched_arguments": names}, change
        assert all(name in body["message"] for name in names)
    # A cursor the call does not name an argument for: dropping the argument is a difference too (and values are never echoed).
    bounded = _query(context, limit=2, order="time", **{"from": "2024-01-15T09:00:00Z", "to": "2024-01-15T09:00:03Z"})["page"]["next_cursor"]
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "order": "time", "cursor": bounded})
    assert body["details"]["mismatched_arguments"] == ["from", "to"]
    assert "2024" not in body["message"]
    # The same ``where`` in another order, and the same instant spelled another way, is the same query.
    both = {"event_id": {"gte": 4000, "lte": 9000}, "channel": "Security"}
    reordered = _query(context, limit=2, order="time", where=both)["page"]["next_cursor"]
    assert reordered is not None
    again = {"channel": "SECURITY", "event_id": {"lte": 9000, "gte": 4000}}
    assert _query(context, limit=2, order="time", where=again, cursor=reordered)["items"] is not None
    spelled = _query(context, limit=2, order="time", **{"from": "2024-01-15T09:00:00Z"})["page"]["next_cursor"]
    assert _query(context, limit=2, order="time", cursor=spelled, **{"from": "2024-01-15T10:00:00+01:00"})["items"] is not None
    # Not a query mismatch: another tool's cursor, a cursor that does not decode, one of another schema version.
    unchanged = {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "order": "time"}
    assert error(context, "query_records", {**unchanged, "cursor": "garbage"})["details"] == {"reason": "undecodable"}
    assert error(context, "list_cases", {"cursor": cursor})["details"] == {"reason": "other_tool"}
    assert error(context, "query_records", {**unchanged, "cursor": _with_payload(cursor, schema_version="0")})["details"] == {
        "reason": "schema_version"
    }
    assert error(context, "query_records", {**unchanged, "cursor": _with_payload(cursor, position=[1])})["details"] == {"reason": "undecodable"}
    first_page = ok(context, "query_records", {**unchanged, "count_only": True})["page"]["next_cursor"]
    assert error(context, "query_records", {**unchanged, "capability": "registry_entries", "cursor": first_page})["details"] == {
        "reason": "arguments_differ",
        "mismatched_arguments": ["capability"],
    }


def test_a_pattern_b_record_is_one_row_per_event_and_pages_without_breaking_a_parent(cases: Path) -> None:
    """PAGE-002: a parent file with several timestamp events may be cut between its events."""
    case_dir = _case(cases, ("DC01", (("pf-001", "prefetch_dir"), ("pf-002", "prefetch_dir"))))
    files = [
        {
            "executable_name": f"APP{index}.EXE",
            "pf_hash": f"h{index}",
            "source_file": f"APP{index}.pf",
            "run_count": index,
            "events": [("exec", _stamp(index * 10 + n)["timestamp"], _stamp(index * 10 + n)["timestamp_unix_ms"], "last_run") for n in range(3)],
        }
        for index in range(4)
    ]
    write_prefetch_store(case_dir, "DC01", "pf-001", files[:2])
    write_prefetch_store(case_dir, "DC01", "pf-002", files[2:])
    context = make_context(cases)
    for order in ("provenance", "time", "time_desc"):
        arguments = {"case_id": "IR-1", "capability": "prefetch_execution", "order": order, "fields": ["executable_name", "timestamp", "run_count"]}
        everything = ok(context, "query_records", {**arguments, "limit": 100})["items"]
        assert len(everything) == 12
        cursor, paged = None, []
        while True:
            body = ok(context, "query_records", {**arguments, "limit": 2, **({"cursor": cursor} if cursor else {})})
            paged += body["items"]
            cursor = body["page"]["next_cursor"]
            if cursor is None:
                break
        assert paged == everything, order


# --- count_only and the two kinds of cursor ------------------------------------------------------------


def test_count_only_returns_a_count_a_breakdown_and_a_start_cursor(cases: Path) -> None:
    context = _paging_case(cases)
    body = _query(context, count_only=True)
    assert body["items"] == []
    assert body["count"] == 25
    assert body["breakdown"] == {"by_source": {EVTX_DUMP: 24, HAYABUSA: 1}, "by_category": None}
    assert set(body) == {"content_trust", "items", "count", "breakdown", "page", "warnings"}
    assert body["page"]["next_cursor"] is not None
    assert _query(context, count_only=True, where={"channel": "nope"})["page"]["next_cursor"] is not None  # a start cursor even for 0


def test_a_registry_count_is_also_broken_down_by_category(cases: Path) -> None:
    context = _registry_case(cases)
    body = ok(context, "query_records", {"case_id": "IR-1", "capability": "registry_entries", "count_only": True})
    assert body["breakdown"]["by_category"] == {"execution": 2, "network": 2, "persistence": 1, "unknown": 1}
    assert body["count"] == 6


def test_a_start_cursor_reads_the_body_and_is_refused_with_count_only(cases: Path) -> None:
    """PAGE-027 to PAGE-029 (ADR-0245): the start cursor is for the body; it cannot be counted with again."""
    context = _paging_case(cases)
    counted = _query(context, count_only=True)
    start = counted["page"]["next_cursor"]
    arguments = {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "count_only": True, "cursor": start}
    body = error(context, "query_records", arguments)
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"] == {"field": "count_only", "cursor_kind": "start"}
    body = _query(context, cursor=start, limit=3)
    assert len(body["items"]) == 3
    assert _drain(context, cursor=start) == _drain(context)
    # decided before the store is opened: a changed store does not turn it into another error
    rewrite_store(context.cases_dir / "IR-1" / "DC01" / "evtx-001" / "event_timeline" / "normalized.sqlite")
    assert error(context, "query_records", arguments)["details"]["cursor_kind"] == "start"


def test_a_continuation_cursor_cannot_be_combined_with_count_only(cases: Path) -> None:
    """PAGE-030: decided before the store is opened, so a changed store does not turn it into another error."""
    context = _paging_case(cases)
    cursor = _query(context, limit=2)["page"]["next_cursor"]
    arguments = {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "count_only": True, "cursor": cursor}
    for _ in range(2):
        body = error(context, "query_records", arguments)
        assert body["error_code"] == "E_QUERY_INVALID_PARAM"
        assert body["details"] == {"field": "count_only", "cursor_kind": "continuation"}
        rewrite_store(context.cases_dir / "IR-1" / "DC01" / "evtx-001" / "event_timeline" / "normalized.sqlite")
    # a cursor that does not even belong to this query is the earlier failure
    other = {**arguments, "where": {"event_id": 1}}
    assert error(context, "query_records", other)["error_code"] == "E_QUERY_CURSOR_INVALID"


# --- the generation protocol ----------------------------------------------------------------------------


def _store_path(cases: Path, host: str = "DC01", artifact: str = "evtx-001") -> Path:
    return cases / "IR-1" / host / artifact / "event_timeline" / "normalized.sqlite"


def _assert_changed(body: dict[str, Any], *, detected_at: str, host: str = "DC01", artifact: str = "evtx-001") -> None:
    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert body["details"]["restart_from_first_page"] is True
    assert body["details"]["detected_at"] == detected_at
    assert {"host_id": host, "artifact_id": artifact, "capability": "event_timeline"} in body["details"]["changed_stores"]
    assert (body["details"]["host_id"], body["details"]["artifact_id"], body["details"]["capability"]) == (host, artifact, "event_timeline")


def test_a_store_reanalysed_between_pages_is_detected(cases: Path) -> None:
    """PAGE-008 (the counter moves with the rows), PAGE-017 (the completion marker moves too)."""
    context = _paging_case(cases)
    cursor = _query(context, limit=2)["page"]["next_cursor"]
    rewrite_store(
        _store_path(cases), extra_row={"_host_id": "DC01", "_artifact_id": "evtx-001", "_source": EVTX_DUMP, "channel": "x", "record_id": 999}
    )
    write_meta_for_store(cases / "IR-1", "DC01", "evtx-001", "event_timeline", {EVTX_DUMP: 99}, updated_at="2026-02-02T00:00:00Z")
    _assert_changed(
        error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "cursor": cursor}),
        detected_at="page_boundary",
    )


def test_rows_committed_with_the_completion_marker_untouched_are_still_detected(cases: Path) -> None:
    """PAGE-024, PAGE-025: ``_meta.json`` may fail to update after the rows commit; the store's own counter still moves."""
    context = _paging_case(cases)
    cursor = _query(context, limit=2)["page"]["next_cursor"]
    rewrite_store(
        _store_path(cases), extra_row={"_host_id": "DC01", "_artifact_id": "evtx-001", "_source": EVTX_DUMP, "channel": "x", "record_id": 999}
    )
    _assert_changed(
        error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "cursor": cursor}),
        detected_at="page_boundary",
    )


def test_a_store_that_appears_between_pages_is_detected(cases: Path) -> None:
    """PAGE-009, PAGE-021's page-boundary half: the set of participating stores is part of the fingerprint."""
    context = _paging_case(cases)
    cursor = _query(context, limit=2)["page"]["next_cursor"]
    write_store(cases / "IR-1", "WS01", "evtx-001", "event_timeline", [], source=EVTX_DUMP)  # replaced by one with another generation
    rewrite_store(_store_path(cases, "WS01"))
    _case(cases, ("DC01", (("evtx-001", "evtx_dir"), ("evtx-002", "evtx_dir"), ("evtx-003", "evtx_dir"))), ("WS01", (("evtx-001", "evtx_dir"),)))
    write_store(cases / "IR-1", "DC01", "evtx-003", "event_timeline", [_event(1)], source=EVTX_DUMP)
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "cursor": cursor})
    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert {"host_id": "DC01", "artifact_id": "evtx-003", "capability": "event_timeline"} in body["details"]["changed_stores"]


def test_a_start_cursor_from_count_only_detects_a_change_before_the_body_is_read(cases: Path) -> None:
    """PAGE-013."""
    context = _paging_case(cases)
    start = _query(context, count_only=True)["page"]["next_cursor"]
    rewrite_store(_store_path(cases))
    _assert_changed(
        error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "cursor": start}),
        detected_at="page_boundary",
    )


def test_a_write_that_starts_and_finishes_during_the_read_returns_no_page(cases: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PAGE-019: two stores are read one after the other; the barrier lands between them."""
    context = _paging_case(cases)
    real = query_module.read_store
    calls = []

    def reading_then_writing(path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards read_store's own signature
        calls.append(path)
        result = real(path, *args, **kwargs)
        if len(calls) == 1:
            rewrite_store(_store_path(cases, "WS01"))
        return result

    monkeypatch.setattr(query_module, "read_store", reading_then_writing)
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all"})
    _assert_changed(body, detected_at="read_interval", host="WS01")


def test_a_count_whose_stores_change_while_it_is_summed_is_refused(cases: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PAGE-023: a total of stores that never existed together is not returned."""
    context = _paging_case(cases)
    real = query_module.count_store
    calls = []

    def counting_then_writing(path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards count_store's own signature
        calls.append(path)
        result = real(path, *args, **kwargs)
        if len(calls) == 1:
            rewrite_store(_store_path(cases, "WS01"))
        return result

    monkeypatch.setattr(query_module, "count_store", counting_then_writing)
    _assert_changed(
        error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "count_only": True}),
        detected_at="read_interval",
        host="WS01",
    )


def test_a_writer_that_starts_during_the_read_and_is_still_running_is_refused_as_busy(cases: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PAGE-020: caught by the lock observation after the read."""
    context = _paging_case(cases)
    real = query_module.read_store

    def reading_then_locking(path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards read_store's own signature
        result = real(path, *args, **kwargs)
        write_lock(cases / "IR-1", write_hosts=["DC01"])
        return result

    monkeypatch.setattr(query_module, "read_store", reading_then_locking)
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all"})
    assert body["error_code"] == "E_QUERY_STORE_BUSY"


def test_an_unchanged_read_interval_returns_the_page_and_a_cursor(cases: Path) -> None:
    """PAGE-022."""
    context = _paging_case(cases)
    body = _query(context, limit=2)
    assert len(body["items"]) == 2
    assert body["page"]["next_cursor"] is not None
    assert fingerprint_of(context)


def fingerprint_of(context) -> dict[str, str]:
    return read_scope.fingerprint(context, "IR-1", "event_timeline", None, None)


# --- the lock's write scope -------------------------------------------------------------------------------


def test_a_lock_whose_scope_covers_the_stores_refuses_the_query_whatever_its_size(cases: Path) -> None:
    """PAGE-012."""
    context = _paging_case(cases)
    write_lock(cases / "IR-1", write_hosts=["DC01"], operation="reanalyze", operation_id="op-9")
    for extra in ({}, {"limit": 1}, {"host_id": "DC01"}, {"count_only": True}):
        body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", **extra})
        assert body["error_code"] == "E_QUERY_STORE_BUSY", extra
        assert body["details"] == {"operation_id": "op-9", "operation": "reanalyze", "write_hosts": ["DC01"], "retry_after_operation": True}


def test_a_host_the_lock_does_not_write_is_readable_and_pages_with_cursors(cases: Path) -> None:
    """PAGE-014, PAGE-032 (the part that does not need the scheduler)."""
    context = _paging_case(cases)
    write_lock(cases / "IR-1", write_hosts=["DC01"])
    body = _query(context, host_id="WS01", limit=1)
    assert len(body["items"]) == 1
    assert body["page"]["next_cursor"] is not None
    assert error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all"})["details"]["write_hosts"] == ["DC01"]


def test_an_empty_scope_leaves_the_whole_case_readable(cases: Path) -> None:
    """PAGE-015: ``extract`` holds the lock for tens of minutes and writes no store."""
    context = _paging_case(cases)
    write_lock(cases / "IR-1", write_hosts=[], operation="extract")
    assert _query(context, limit=2)["page"]["next_cursor"] is not None


def test_a_cursor_issued_during_an_extract_continues_after_it_finishes(cases: Path) -> None:
    """PAGE-033: an empty write scope is a stretch the cursor may span, because no store was written in it."""
    context = _paging_case(cases)
    lock = write_lock(cases / "IR-1", write_hosts=[], operation="extract")
    first = _query(context, limit=2)
    lock.unlink()
    assert _query(context, limit=2, cursor=first["page"]["next_cursor"])["items"]


def test_a_lock_that_publishes_no_scope_covers_everything(cases: Path) -> None:
    """PAGE-034 and the rule that a missing ``write_hosts`` means "unknown", which is the whole case."""
    context = _paging_case(cases)
    write_lock(cases / "IR-1")
    for extra in ({}, {"host_id": "WS01"}):
        body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", **extra})
        assert body["error_code"] == "E_QUERY_STORE_BUSY"
        assert body["details"]["write_hosts"] is None


def test_a_lock_that_cannot_be_read_is_not_busy_it_asks_for_an_operator(cases: Path) -> None:
    context = _paging_case(cases)
    (cases / "IR-1" / "run.lock").write_text("{not json", encoding="utf-8")
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline"})
    assert body["error_code"] == "E_QUERY_LOCK_UNREADABLE"
    assert body["details"] == {"case_id": "IR-1", "required_operation": "operator_intervention"}


def test_a_busy_refusal_does_not_spoil_the_cursor(cases: Path) -> None:
    """PAGE-016, PAGE-031: the same cursor resumes once the intersection is gone."""
    context = _paging_case(cases)
    start = _query(context, count_only=True)["page"]["next_cursor"]
    first = _query(context, limit=2)
    lock = write_lock(cases / "IR-1", write_hosts=["DC01"])
    for cursor in (start, first["page"]["next_cursor"]):
        busy = error(context, "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "cursor": cursor})
        assert busy["error_code"] == "E_QUERY_STORE_BUSY"
        # The model that is paging reads this as the end of the results unless the message says it is not (ir04-sol-main1 and main2).
        assert "not the end of the results" in busy["message"]
        assert "same cursor is tried again" in busy["message"]
        assert "E_QUERY_STORE_CHANGED" in busy["message"]
        assert busy["details"]["retry_after_operation"] is True
    lock.unlink()
    assert _query(context, cursor=first["page"]["next_cursor"], limit=2)["items"]
    assert _query(context, cursor=start, limit=2)["items"]


def test_another_cases_lock_does_not_affect_this_case(cases: Path) -> None:
    context = _paging_case(cases)
    write_case(cases, "IR-2")
    write_lock(cases / "IR-2", write_hosts=["DC01"])
    assert _query(context)["items"]


# --- prefetch files_loaded -----------------------------------------------------------------------------------


LOADED = [
    "\\VOLUME{01dc-abcd}\\WINDOWS\\SYSTEM32\\NTDLL.DLL",
    "\\VOLUME{01dc-abcd}\\WINDOWS\\TEMP\\DROPPER.EXE",
    "C:\\Windows\\Tasks\\job.job",
    "C:\\Program Files\\App\\app.dll",
    "\\VOLUME{01dc-abcd}\\USERS\\ALICE\\APPDATA\\LOCAL\\TEMP\\x.tmp",
    "d:\\tools\\custom.exe",
]


def _prefetch_context(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    case_dir = _case(cases, ("DC01", (("pf-001", "prefetch_dir"),)))
    write_prefetch_store(
        case_dir,
        "DC01",
        "pf-001",
        [
            {
                "executable_name": "A.EXE",
                "pf_hash": "h",
                "source_file": "A.pf",
                "files_loaded": json.dumps(LOADED),
                "events": [("exec", _stamp(1)["timestamp"], _stamp(1)["timestamp_unix_ms"], "last_run")],
            }
        ],
    )
    return make_context(cases)


def _prefetch(context, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- see _query
    return ok(context, "query_records", {"case_id": "IR-1", "capability": "prefetch_execution", **arguments})


def test_files_loaded_is_not_in_the_default_projection(cases: Path) -> None:
    context = _prefetch_context(cases)
    item = _prefetch(context)["items"][0]
    assert "files_loaded" not in item


def test_files_loaded_returns_every_stored_entry_without_a_warning(cases: Path) -> None:
    """PFL-002: a system path is returned too, since a planted DLL can sit there (ADR-0273)."""
    context = _prefetch_context(cases)
    body = _prefetch(context, fields=["executable_name", "files_loaded"])
    (item,) = body["items"]
    assert item["files_loaded"] == LOADED
    assert "files_loaded_total" not in item
    assert body["warnings"] == []


def test_files_loaded_has_no_filter_argument(cases: Path) -> None:
    context = _prefetch_context(cases)
    for tool, call in (("query_records", {"capability": "prefetch_execution"}), ("query_by_intent", {"intent": "program_execution"})):
        body = error(context, tool, {"case_id": "IR-1", **call, "files_loaded_filter": "all"})
        assert body["error_code"] == "E_QUERY_INVALID_PARAM"


def test_files_loaded_is_a_json_column_that_where_cannot_compare(cases: Path) -> None:
    context = _prefetch_context(cases)
    call = {"case_id": "IR-1", "capability": "prefetch_execution", "where": {"files_loaded": "x"}}
    assert error(context, "query_records", call)["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"


def test_the_retired_files_loaded_setting_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "mcp.yaml"
    path.write_text("mcp:\n  query:\n    files_loaded:\n      exclude_prefixes: []\n", encoding="utf-8")
    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID"):
        load_mcp_config(path)


# --- identifiers that are valid names but special in a URI or a path ---------------------------------------------


def test_stores_are_opened_by_their_real_path_whatever_characters_the_names_hold(tmp_path: Path) -> None:
    """``IR%2d1`` is a valid case id that a raw ``file:`` URI would read as ``IR-1``; ``#`` would swallow ``mode=ro``."""
    cases = tmp_path / "cases #1 %"
    names = [("IR-1", "DC01", "evtx-001"), ("IR%2d1", "DC01", "evtx-001"), ("IR#hash", "h%23", "a%25")]
    for number, (case_id, host, artifact) in enumerate(names, start=1):
        write_case(cases, case_id, hosts=[host_entry(host, artifacts=((artifact, "evtx_dir"),))])
        write_store(cases / case_id, host, artifact, "event_timeline", [_event(1, record_id=number * 10)], source=EVTX_DUMP)
    context = make_context(cases)
    for number, (case_id, _, _) in enumerate(names, start=1):
        body = ok(context, "query_records", {"case_id": case_id, "capability": "event_timeline", "source": "all", "fields": ["record_id"]})
        assert [item["record_id"] for item in body["items"]] == [number * 10], case_id
    assert not (cases / "IR").exists()
    assert not list(tmp_path.glob("cases*/IR")), "a read must not create a database at a path it merely truncated to"


# --- a tampered cursor ----------------------------------------------------------------------------------------------


def _edited(cursor: str, edit) -> str:
    payload = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    edit(payload)
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "edit",
    [
        lambda payload: payload.update(position=[]),
        lambda payload: payload.update(position=payload["position"][:-1]),
        lambda payload: payload.update(position=[*payload["position"], 1]),
        lambda payload: payload.update(position=[{"x": 1}] * len(payload["position"])),
        lambda payload: payload.update(position=[True] * len(payload["position"])),
        lambda payload: payload.update(position=[1.5] * len(payload["position"])),
        lambda payload: payload.update(position="text"),
        lambda payload: payload.update(stores={"bad-key": "x"}),
        lambda payload: payload.update(stores={"a/b/c/d": "x"}),
        lambda payload: payload.update(stores={"a/b": 1}),
        lambda payload: payload.update(stores=[]),
        lambda payload: payload.pop("position"),
        lambda payload: payload.update(position=[*payload["position"][:-1], 2**100]),
        lambda payload: payload.update(position=[*payload["position"][:-1], -(2**63) - 1]),
        lambda payload: payload.update(position=["\ud800", *payload["position"][1:]]),
    ],
)
def test_an_edited_cursor_is_refused_as_invalid_never_as_an_internal_failure(cases: Path, edit) -> None:
    context = _paging_case(cases)
    cursor = _query(context, limit=2, order="time")["page"]["next_cursor"]
    body = error(
        context,
        "query_records",
        {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "order": "time", "cursor": _edited(cursor, edit)},
    )
    assert body["error_code"] == "E_QUERY_CURSOR_INVALID"


def test_a_cursor_edited_into_another_real_position_is_just_another_request(cases: Path) -> None:
    context = _paging_case(cases)
    cursor = _query(context, limit=2, order="provenance")["page"]["next_cursor"]
    moved = _edited(cursor, lambda payload: payload.update(position=[*payload["position"][:-1], 10**6]))
    assert _query(context, limit=2, cursor=moved)["items"] is not None


JUNK = [None, True, 1, 1.5, "x", "", [], {}, [None], {"a": 1}, 2**100, -(2**100), "\ud800"]


def _call_directly(context, arguments: dict[str, Any]) -> str | None:
    """Run the handler without the server and return the error code it refused with, or ``None`` if it answered.

    Anything other than a ``ToolFailure`` -- a KeyError, an OverflowError, a UnicodeEncodeError -- escapes and fails
    the test: those are exactly the internal failures an edited cursor must never reach.
    """
    from atoami.mcp.errors import ToolFailure  # noqa: PLC0415

    try:
        query_module.query_records(context, arguments)
    except ToolFailure as failure:
        return failure.error_object.error_code
    return None


def test_no_edit_of_a_cursor_can_reach_an_internal_failure(cases: Path) -> None:
    """Every top-level key and every position element replaced by every kind of junk: a valid request or a named refusal, nothing else."""
    context = _paging_case(cases)
    arguments = {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "order": "time"}
    cursor = ok(context, "query_records", {**arguments, "limit": 2})["page"]["next_cursor"]
    base = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    allowed = {None, "E_QUERY_CURSOR_INVALID", "E_QUERY_STORE_CHANGED", "E_QUERY_STORE_BUSY"}
    seen: set[str | None] = set()

    def run(payload: dict[str, Any]) -> None:
        encoded = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=True).encode()).decode().rstrip("=")
        seen.add(code := _call_directly(context, {**arguments, "cursor": encoded}))
        assert code in allowed, (payload, code)

    for key in base:
        for junk in JUNK:
            run({**base, key: junk})
        run({name: value for name, value in base.items() if name != key})
    for index in range(len(base["position"])):
        for junk in JUNK:
            run({**base, "position": [*base["position"][:index], junk, *base["position"][index + 1 :]]})
    for extra_key in ("extra", "position2"):
        run({**base, extra_key: 1})
    assert "E_QUERY_CURSOR_INVALID" in seen


@pytest.mark.parametrize("cursor", ["", "!", "e30", "bnVsbA", "W10", "MQ", "InN0ciI", "eyJ2IjoxfQ", "あ", "a" * 10000, "====", "e3t9fQ"])
def test_a_cursor_that_is_not_even_a_cursor_is_refused_as_invalid(cases: Path, cursor: str) -> None:
    context = _paging_case(cases)
    assert _call_directly(context, {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "cursor": cursor}) == "E_QUERY_CURSOR_INVALID"
