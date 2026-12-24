# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The size limit on ``where`` and the digests a cursor carries for long arguments (ADR-0223, PAGE-044 and PAGE-045)."""

from __future__ import annotations

import base64
import json
from functools import partial
from typing import TYPE_CHECKING, Any

import pytest

from atoami.mcp.errors import ToolFailure
from atoami.mcp.paging import canonical_json, decode_cursor, decode_store_cursor, encode_cursor
from atoami.mcp.record_sql import Condition, binding_of
from tests.mcp_harness import error, ok
from tests.test_mcp_query_records import _where_case

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from atoami.mcp.context import McpContext

QUERY = {"case_id": "IR-1", "capability": "event_timeline", "source": "all"}


@pytest.fixture
def context(tmp_path: Path) -> McpContext:
    return _where_case(tmp_path / "cases")


def _payload(cursor: str) -> dict[str, Any]:
    return json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))


def _encoded(payload: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("query_records", QUERY),
        ("summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["channel"]}),
        ("get_adhoc_result", {"case_id": "IR-1", "operation_id": "01JNOSUCHOPERATION"}),
    ],
)
def test_a_where_over_the_limit_is_refused_with_both_sizes(context: McpContext, tool: str, arguments: dict[str, Any]) -> None:
    where = {"channel": "é" * 20}  # two bytes each as UTF-8, whatever the client escaped them as
    size = len('{"channel":""}') + 40
    context.mcp_config.mcp.query.max_where_bytes = size - 1
    body = error(context, tool, {**arguments, "where": where})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"] == {"field": "where", "max_where_bytes": size - 1, "where_bytes": size}
    assert "several calls" in body["message"]

    context.mcp_config.mcp.query.max_where_bytes = size
    if tool != "get_adhoc_result":  # the job named does not exist, which is a refusal of its own
        ok(context, tool, {**arguments, "where": where})
    else:
        assert error(context, tool, {**arguments, "where": where})["error_code"] != "E_QUERY_INVALID_PARAM"


def test_the_default_limit_refuses_a_where_over_one_mebibyte(context: McpContext) -> None:
    where = {"channel": {"in": ["x" * 100] * 10_500}}
    body = error(context, "query_records", {**QUERY, "where": where})
    assert (body["details"]["max_where_bytes"], body["details"]["where_bytes"]) == (1_048_576, len(canonical_json(where)))


def test_the_cursor_of_forty_thousand_values_stays_small_and_continues_only_the_same_values(context: McpContext) -> None:
    values = [f"nothing{n}" for n in range(40_000)]
    where = {"channel": {"in": [*values, "security", "system"]}}
    first = ok(context, "query_records", {**QUERY, "where": where, "limit": 1})
    cursor = first["page"]["next_cursor"]
    assert len(cursor) < 2_000
    payload = _payload(cursor)
    assert "where" in payload["digests"]
    assert "where" not in payload["query"]

    reordered = {"channel": {"in": ["SYSTEM", "Security", *reversed(values)]}}
    assert ok(context, "query_records", {**QUERY, "where": reordered, "limit": 1, "cursor": cursor})["items"]
    for changed in ({"channel": {"in": [*values, "security"]}}, {"channel": "security"}):
        body = error(context, "query_records", {**QUERY, "where": changed, "cursor": cursor})
        assert (body["error_code"], body["details"]["mismatched_arguments"]) == ("E_QUERY_CURSOR_INVALID", ["where"])


def test_a_cursor_of_short_arguments_carries_the_values_and_no_digest(context: McpContext) -> None:
    where = {"event_id": {"gte": 1}}
    cursor = ok(context, "query_records", {**QUERY, "where": where, "limit": 1})["page"]["next_cursor"]
    payload = _payload(cursor)
    assert "digests" not in payload
    assert payload["query"]["where"] == [["event_id", "gte", 1]]


@pytest.mark.parametrize(("length", "digested"), [(254, False), (255, True)])
def test_an_argument_is_digested_only_past_256_bytes_of_json(length: int, digested: bool) -> None:
    query = {"case_id": "IR-1", "glob": "a" * length}  # the quotes make two bytes more
    cursor = encode_cursor(tool="list_evidence_files", query=query, generation="g", after="x")
    assert ("glob" in _payload(cursor).get("digests", {})) is digested
    assert decode_cursor(cursor, tool="list_evidence_files", query=query).after == "x"
    with pytest.raises(ToolFailure) as refused:
        decode_cursor(cursor, tool="list_evidence_files", query={**query, "glob": "b" * length})
    assert refused.value.error_object.details["mismatched_arguments"] == ["glob"]


def test_a_value_shaped_like_a_digest_is_compared_as_a_value() -> None:
    long_query = {"glob": "a" * 300}
    digest = _payload(encode_cursor(tool="t", query=long_query, generation="g", after="x"))["digests"]["glob"]
    short = encode_cursor(tool="t", query={"glob": digest}, generation="g", after="x")
    with pytest.raises(ToolFailure) as refused:
        decode_cursor(short, tool="t", query=long_query)
    assert refused.value.error_object.details["mismatched_arguments"] == ["glob"]


@pytest.mark.parametrize("extra", [[], list(range(1000, 1120))], ids=["inline", "digested"])
def test_a_float_equal_to_an_integer_continues_as_that_integer(extra: list[int]) -> None:
    """The spellings must not differ by the order of the members either: ``repr`` sorts ``1e+20`` apart from its integer."""

    def bound(members: list[float], ceiling: float) -> dict[str, Any]:
        return {"where": binding_of([Condition("entropy", "in", [*members, *extra]), Condition("score", "lt", ceiling)])}

    # 1e300 is six bytes as a float and 301 as the integer: which member holds it must not decide the answer.
    for issued, continued in (((1e20, 1e300), (10**20, int(1e300))), ((10**20, 5), (1e20, 5.0))):
        cursor = encode_cursor(tool="t", query=bound([6, 7, 1001, issued[0]], issued[1]), generation="g", after="x")
        assert decode_cursor(cursor, tool="t", query=bound([6.0, 7.0, 1001, continued[0]], continued[1])).after == "x"


def test_a_short_binding_is_carried_as_it_was_before_digests() -> None:
    query = {"where": binding_of([Condition("entropy", "in", [6, 7, 1001, 1e20]), Condition("entropy", "lt", 1e300)])}
    payload = _payload(encode_cursor(tool="t", query=query, generation="g", after="x"))
    assert payload["query"] == json.loads(json.dumps(query))
    assert "digests" not in payload


def _nested(depth: int) -> list[Any]:
    """A list nested ``depth`` deep: longer than a cursor carries inline, and shallow enough to encode on every platform."""
    value: list[Any] = []
    for _ in range(depth):
        value = [value]
    return value


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda payload: payload.update(query={**payload["query"], "where": "a" * 300}), "undecodable"),
        (lambda payload: payload.update(query={**payload["query"], "where": _nested(500)}), "undecodable"),
        (lambda payload: payload.update(digests=[]), "undecodable"),
        (lambda payload: payload.update(digests={"where": 1}), "undecodable"),
        (lambda payload: payload.update(digests={"where": "x"}), "arguments_differ"),
    ],
)
def test_an_edited_binding_is_refused(context: McpContext, change: Any, reason: str) -> None:  # noqa: ANN401 -- a payload edit
    payload = _payload(ok(context, "query_records", {**QUERY, "limit": 1})["page"]["next_cursor"])
    change(payload)
    body = error(context, "query_records", {**QUERY, "cursor": _encoded(payload)})
    assert (body["error_code"], body["details"]["reason"]) == ("E_QUERY_CURSOR_INVALID", reason)


@pytest.mark.parametrize("decode", [decode_cursor, partial(decode_store_cursor, position_length=1)], ids=["cursor", "store_cursor"])
def test_a_cursor_nested_deeper_than_the_decoder_goes_is_refused(decode: Callable[..., object]) -> None:
    text = base64.urlsafe_b64encode(b"[" * 100_000 + b"]" * 100_000).decode("ascii")

    with pytest.raises(ToolFailure) as refused:
        decode(text, tool="t", query={})

    assert refused.value.error_object.details["reason"] == "undecodable"
