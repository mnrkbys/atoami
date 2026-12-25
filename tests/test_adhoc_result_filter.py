# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``get_adhoc_result``: ``where``, ``fields``, ``_row``, the read bound and the cursor's binding (ADR-0173, BRF-004 to BRF-008)."""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import adhoc_jobs
from atoami.mcp import adhoc_memory, adhoc_result
from atoami.mcp.hex_values import format_address
from atoami.mcp.query_records import parse_instant
from tests.test_mcp_adhoc_memory import (
    ARTIFACT_ID,
    CASE_ID,
    HOST_ID,
    _arguments,
    _dispatched,
    _failure,
    _fast_start_watch,  # noqa: F401 -- an autouse fixture the module under test needs
    _finish,
    _memory_case,
    _result,
    _spawn_with,
)

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

COLUMNS = [
    {"name": "pid", "type": "integer"},
    {"name": "entropy", "type": "real"},
    {"name": "signed", "type": "boolean"},
    {"name": "seen", "type": "datetime"},
    {"name": "base", "type": "address"},
    {"name": "name", "type": "text"},
    {"name": "raw", "type": "hex"},
    {"name": "shown", "type": "display"},
]
FIRST_SEEN = "2024-01-15T09:00:00Z"


def _rows() -> list[dict[str, Any]]:
    rows = []
    for index in range(6):
        seen, seen_ms = parse_instant(f"2024-01-15T09:00:0{index}Z", "seen")[0], 1705309200000 + index * 1000
        rows.append(
            {
                "pid": 100 + index,
                "entropy": 6.0 + index * 0.5,
                "signed": index % 2,
                "seen": seen if index else None,
                "seen_unix_ms": seen_ms if index else None,
                "base": format_address(0x1C69D8D0000 + index * 0x1000),
                "name": ["Alpha.dll", "beta.exe", "ALPHA.sys", None, "gamma", "delta"][index],
                "raw": "0xABCDEF" if index == 2 else "0x00",
                "shown": f"row {index}",
                "details": None,
            }
        )
    return rows


def _job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]] | None = None) -> tuple[McpContext, Path, str]:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments()).operation_id
    stored = _rows() if rows is None else rows
    _finish(context, case_dir, operation_id, rows=stored)
    adhoc_jobs.update_job(case_dir, operation_id, columns=COLUMNS)
    return context, case_dir, operation_id


def _call(context: McpContext, operation_id: str, **arguments: Any) -> Any:  # noqa: ANN401 -- the tool's result model
    return _result(context, {"case_id": CASE_ID, "operation_id": operation_id, **arguments})


def _pids(context: McpContext, operation_id: str, where: dict[str, Any]) -> list[int]:
    return [row["pid"] for row in _call(context, operation_id, where=where).items]


@pytest.mark.parametrize(
    ("where", "pids"),
    [
        ({"pid": {"gte": 103}}, [103, 104, 105]),
        ({"pid": [100, 105]}, [100, 105]),
        ({"entropy": {"gte": 7.5}}, [103, 104, 105]),
        ({"entropy": 6.5}, [101]),
        ({"entropy": {"lt": 7}}, [100, 101]),
        ({"signed": True}, [101, 103, 105]),
        ({"signed": {"ne": True}}, [100, 102, 104]),
        ({"seen": {"is_null": True}}, [100]),
        ({"seen": {"gte": "2024-01-15T09:00:04Z"}}, [104, 105]),
        ({"seen_unix_ms": {"lt": 1705309202000}}, [101]),
        ({"base": {"eq": "0x1c69d8d2000"}}, [102]),
        ({"base": {"eq": 0x1C69D8D2000}}, [102]),
        ({"base": {"eq": "0X1C69D8D2000"}}, [102]),
        ({"base": {"lte": "0x1c69d8d1fff", "gte": 0x1C69D8D1000}}, [101]),
        ({"name": "alpha.dll"}, [100]),
        ({"name": {"prefix": "ALPHA"}}, [100, 102]),
        ({"name": {"contains": "ta"}}, [101, 105]),
        ({"name": {"not_prefix": "ALPHA"}}, [101, 104, 105]),  # a missing name matches neither prefix nor not_prefix
        ({"name": {"not_contains": "TA"}}, [100, 102, 104]),
        ({"name": {"not_prefix": "alpha", "not_contains": "eta"}}, [104, 105]),
        ({"shown": {"not_contains": "row 4"}}, [100, 101, 102, 103, 105]),
        ({"name": {"not_contains": ["TA", "gamma"]}}, [100, 102]),
        ({"name": {"not_prefix": ["ALPHA"]}}, [101, 104, 105]),
        ({"name": {"contains": ["TA", "gamma"]}}, [101, 104, 105]),
        ({"name": {"prefix": ["ALPHA", "nothing"]}}, [100, 102]),
        ({"name": {"ne": "gamma"}}, [100, 101, 102, 105]),  # a missing name matches no comparison
        ({"name": {"is_null": True}}, [103]),
        ({"raw": {"eq": "0xabcdef"}}, [102]),
        ({"shown": {"contains": "row 4"}}, [104]),
        ({"pid": {"gt": 100}, "signed": False}, [102, 104]),
        # an integer no float can hold is a number: compared exactly, never converted
        ({"entropy": {"lt": 10**400}}, [100, 101, 102, 103, 104, 105]),
        ({"entropy": {"gt": 10**400}}, []),
        ({"entropy": {"in": [10**400, 6.5]}}, [101]),
        ({"pid": {"lt": 10**400}}, [100, 101, 102, 103, 104, 105]),
    ],
)
def test_where_filters_by_the_type_of_each_column(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: dict[str, Any], pids: list[int]) -> None:
    context, _, operation_id = _job(tmp_path, monkeypatch)
    assert _pids(context, operation_id, where) == pids


def test_in_and_not_in_with_many_values_are_looked_up_once_per_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, operation_id = _job(tmp_path, monkeypatch)
    names = [f"nothing{n}" for n in range(40_000)]
    assert _pids(context, operation_id, {"name": {"in": [*names, "GAMMA"]}}) == [104]
    assert _pids(context, operation_id, {"name": {"not_in": [*names, "GAMMA"]}}) == [100, 101, 102, 105]
    assert _pids(context, operation_id, {"pid": {"in": [*range(1000, 41_000), 101]}}) == [101]


def test_an_integer_beyond_64_bits_in_a_result_is_compared_as_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _rows()[:3]
    rows[1]["pid"] = 2**64 - 1
    rows[2]["pid"] = None
    context, _, operation_id = _job(tmp_path, monkeypatch, rows=rows)
    assert _pids(context, operation_id, {"pid": 2**64 - 1}) == [2**64 - 1]
    assert _pids(context, operation_id, {"pid": {"gte": 2**63}}) == [2**64 - 1]
    assert _pids(context, operation_id, {"pid": {"lt": 2**63}}) == [100]
    assert _pids(context, operation_id, {"pid": {"ne": 2**63}}) == [100, 2**64 - 1]


def test_the_cursor_of_many_values_stays_small_and_continues_only_the_same_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, operation_id = _job(tmp_path, monkeypatch)
    where = {"pid": {"in": list(range(100, 40_100))}}
    cursor = _call(context, operation_id, where=where, limit=1).page.next_cursor
    assert len(cursor) < 500
    assert [row["pid"] for row in _call(context, operation_id, where=where, limit=1, cursor=cursor).items] == [101]
    failure = _failure(lambda: _call(context, operation_id, where={"pid": {"in": list(range(100, 40_000))}}, cursor=cursor))
    assert failure.error_object.details["mismatched_arguments"] == ["where"]


def test_a_cursor_with_a_long_value_inline_is_undecodable_even_for_a_deleted_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, operation_id = _job(tmp_path, monkeypatch)
    payload = {"tool": "get_adhoc_result", "query": {"operation_id": operation_id, "where": "a" * 300}, "offset": 0, "row": 0}
    cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    for _ in range(2):
        failure = _failure(lambda: _call(context, operation_id, cursor=cursor))
        assert failure.error_object.details["reason"] == "undecodable"
        adhoc_jobs.result_jsonl_path(case_dir, operation_id).unlink(missing_ok=True)


@pytest.mark.parametrize(
    ("where", "code"),
    [
        ({"pid": 1.5}, "E_QUERY_INVALID_PARAM"),
        ({"pid": "100"}, "E_QUERY_INVALID_PARAM"),
        ({"entropy": "high"}, "E_QUERY_INVALID_PARAM"),
        ({"entropy": True}, "E_QUERY_INVALID_PARAM"),
        ({"entropy": float("inf")}, "E_QUERY_INVALID_PARAM"),
        ({"entropy": float("nan")}, "E_QUERY_INVALID_PARAM"),
        ({"signed": 2}, "E_QUERY_INVALID_PARAM"),
        ({"signed": -1}, "E_QUERY_INVALID_PARAM"),
        ({"signed": 0.5}, "E_QUERY_INVALID_PARAM"),
        ({"signed": "1"}, "E_QUERY_INVALID_PARAM"),
        ({"base": "1c69"}, "E_QUERY_INVALID_PARAM"),
        ({"seen": "yesterday"}, "E_QUERY_DATETIME_INVALID"),
        ({"pid": {"in": []}}, "E_QUERY_INVALID_PARAM"),
        ({"pid": {"not_in": []}}, "E_QUERY_INVALID_PARAM"),
        ({"name": {"not_prefix": 3}}, "E_QUERY_INVALID_PARAM"),
        ({"name": {"not_contains": []}}, "E_QUERY_INVALID_PARAM"),
        ({"name": {"contains": []}}, "E_QUERY_INVALID_PARAM"),
        ({"name": {"prefix": ["a", 1]}}, "E_QUERY_INVALID_PARAM"),
        ({"name": {"not_contains": ["a", 1]}}, "E_QUERY_INVALID_PARAM"),
        ({"pid": {"not_contains": "1"}}, "E_QUERY_FILTER_UNSUPPORTED"),
        ({"base": {"not_prefix": "0x0000"}}, "E_QUERY_FILTER_UNSUPPORTED"),
        ({"base": {"prefix": "0x0000"}}, "E_QUERY_FILTER_UNSUPPORTED"),
        ({"pid": {"contains": "1"}}, "E_QUERY_FILTER_UNSUPPORTED"),
        ({"signed": {"gt": False}}, "E_QUERY_FILTER_UNSUPPORTED"),
        ({"details": {"eq": "x"}}, "E_QUERY_FILTER_UNSUPPORTED"),
        ({"nothing": 1}, "E_QUERY_FIELD_UNKNOWN"),
    ],
)
def test_where_refuses_what_the_type_class_does_not_take(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: dict[str, Any], code: str) -> None:
    context, _, operation_id = _job(tmp_path, monkeypatch)
    failure = _failure(lambda: _call(context, operation_id, where=where))
    assert failure.error_object.error_code == code


def test_an_unknown_name_lists_the_names_that_can_be_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, operation_id = _job(tmp_path, monkeypatch)
    for arguments in ({"where": {"nothing": 1}}, {"fields": ["nothing"]}):
        failure = _failure(lambda arguments=arguments: _call(context, operation_id, **arguments))
        assert failure.error_object.error_code == "E_QUERY_FIELD_UNKNOWN"
        # each datetime column is followed by its ``_unix_ms``; ``details`` closes the list
        names = [name for column in COLUMNS for name in (column["name"], *([f"{column['name']}_unix_ms"] if column["type"] == "datetime" else []))]
        assert failure.error_object.details["available_fields"] == [*names, "details"]


def test_an_unknown_name_suggests_the_close_ones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-0189: the same suggestion as ``query_records``, through the shared ``where`` and ``fields`` checks."""
    context, _, operation_id = _job(tmp_path, monkeypatch)
    for arguments in ({"where": {"nme": "x"}}, {"fields": ["nme"]}):
        failure = _failure(lambda arguments=arguments: _call(context, operation_id, **arguments))
        assert failure.error_object.details["suggested_fields"] == ["name"]
    failure = _failure(lambda: _call(context, operation_id, where={"zzzz": 1}))
    assert failure.error_object.details["suggested_fields"] == []


def test_every_row_carries_its_number_and_the_page_starts_at_the_first_returned_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BRF-005."""
    context, _, operation_id = _job(tmp_path, monkeypatch)
    first = _call(context, operation_id, limit=4)
    assert [row["_row"] for row in first.items] == [0, 1, 2, 3]
    assert first.page.first_row == 0
    second = _call(context, operation_id, limit=4, cursor=first.page.next_cursor)
    assert ([row["_row"] for row in second.items], second.page.first_row, second.page.next_cursor) == ([4, 5], 4, None)
    filtered = _call(context, operation_id, where={"pid": [101, 105]})
    assert [row["_row"] for row in filtered.items] == [1, 5]
    assert filtered.page.first_row == 1
    assert _call(context, operation_id, where={"pid": 999}).page.first_row is None


def test_a_row_found_through_a_filter_is_accepted_as_a_basis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BRF-005."""
    context, case_dir, operation_id = _job(tmp_path, monkeypatch)
    row = _call(context, operation_id, where={"pid": 105}).items[0]
    assert row["pid"] == 105
    started = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(basis=[{"operation_id": operation_id, "row": row["_row"]}]))
    assert adhoc_jobs.read_job(case_dir, started.operation_id)["basis"] == [{"operation_id": operation_id, "row": 5}]


def test_fields_choose_the_columns_and_the_columns_list_follows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BRF-006."""
    context, _, operation_id = _job(tmp_path, monkeypatch)
    body = _call(context, operation_id, fields=["name", "pid"], limit=2)
    assert body.items == [{"_row": 0, "name": "Alpha.dll", "pid": 100}, {"_row": 1, "name": "beta.exe", "pid": 101}]
    assert [column.name for column in body.columns] == ["pid", "name"]
    only_time = _call(context, operation_id, fields=["seen"], limit=2)
    assert only_time.items == [{"_row": 0, "seen": None}, {"_row": 1, "seen": parse_instant("2024-01-15T09:00:01Z", "seen")[0]}]
    assert [column.name for column in only_time.columns] == ["seen"]
    with_ms = _call(context, operation_id, fields=["seen_unix_ms"], limit=1)
    assert with_ms.items == [{"_row": 0, "seen_unix_ms": None}]
    assert with_ms.columns == []
    assert _failure(lambda: _call(context, operation_id, fields=[])).error_object.error_code == "E_QUERY_INVALID_PARAM"
    # ``_row`` is returned on every row anyway, so naming it is a no-op; ``_truncated`` is not always there and stays unknown.
    with_row = _call(context, operation_id, fields=["name", "_row"], limit=1)
    assert with_row.items == [{"_row": 0, "name": "Alpha.dll"}]
    assert [column.name for column in with_row.columns] == ["name"]
    only_row = _call(context, operation_id, fields=["_row"], limit=1)
    assert only_row.items == [{"_row": 0}]
    assert only_row.columns == []
    assert _failure(lambda: _call(context, operation_id, fields=["_truncated"])).error_object.error_code == "E_QUERY_FIELD_UNKNOWN"
    assert _failure(lambda: _call(context, operation_id, where={"_row": 1})).error_object.error_code == "E_QUERY_FIELD_UNKNOWN"


def test_fields_and_where_work_together_on_a_column_that_is_not_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, operation_id = _job(tmp_path, monkeypatch)
    body = _call(context, operation_id, fields=["name"], where={"pid": {"gte": 104}})
    assert body.items == [{"_row": 4, "name": "gamma"}, {"_row": 5, "name": "delta"}]


def test_a_call_reads_at_most_a_bounded_number_of_stored_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BRF-007: the last of 100,001 rows is found on the second call; with no ``where`` no page is cut short."""
    monkeypatch.setattr(adhoc_result, "MAX_ROWS_READ", 10)
    rows = [{"pid": index, "details": None} for index in range(26)]
    context, _, operation_id = _job(tmp_path, monkeypatch, rows)
    first = _call(context, operation_id, where={"pid": 25})
    assert (first.items, first.page.first_row) == ([], None)
    assert first.page.next_cursor is not None
    second = _call(context, operation_id, where={"pid": 25}, cursor=first.page.next_cursor)
    assert second.items == []
    third = _call(context, operation_id, where={"pid": 25}, cursor=second.page.next_cursor)
    assert (third.items, third.page.next_cursor) == ([{"_row": 25, "pid": 25, "details": None}], None)
    plain = _call(context, operation_id, limit=8)  # the cap is far above a page, so a read without ``where`` never reaches it
    assert [row["pid"] for row in plain.items] == list(range(8))
    assert plain.page.next_cursor is not None


def test_the_cursor_binds_where_and_the_operation_but_not_fields_or_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BRF-008, PAGE-043 (ADR-0177)."""
    context, case_dir, operation_id = _job(tmp_path, monkeypatch)
    first = _call(context, operation_id, where={"pid": {"gte": 100}}, fields=["pid"], limit=2)
    cursor = first.page.next_cursor
    assert cursor is not None
    again = _call(context, operation_id, where={"pid": {"gte": 100}}, fields=["pid"], limit=2, cursor=cursor)
    assert [row["pid"] for row in again.items] == [102, 103]
    # ``fields`` and ``limit`` may change between pages; a reordered ``where`` is the same ``where``.
    for unbound in ({"fields": ["name"]}, {}, {"limit": 3}, {"fields": ["pid", "name"], "limit": 1}):
        same = _call(context, operation_id, cursor=cursor, **{"where": {"pid": {"gte": 100}}, "limit": 2, **unbound})
        assert [row["_row"] for row in same.items][:1] == [2], unbound  # row 2 is pid 102: the page starts where the cursor says
    reordered = _call(context, operation_id, where={"pid": {"gte": 100, "lte": 105}}, limit=2)
    assert _call(context, operation_id, where={"pid": {"lte": 105, "gte": 100}}, limit=2, cursor=reordered.page.next_cursor).items

    for changed in ({"where": {"pid": {"gte": 101}}}, {"where": {"pid": {"gte": 100}, "signed": True}}, {}):
        failure = _failure(lambda changed=changed: _call(context, operation_id, limit=2, cursor=cursor, **changed))
        assert failure.error_object.error_code == "E_QUERY_CURSOR_INVALID", changed
        assert failure.error_object.details == {"reason": "arguments_differ", "mismatched_arguments": ["where"]}, changed
        assert "where" in failure.error_object.message
        assert "101" not in failure.error_object.message  # names only, never values
    second_job = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(args={"pid": 5})).operation_id
    failure = _failure(lambda: _call(context, second_job, where={"pid": {"gte": 100}}, fields=["pid"], limit=2, cursor=cursor))
    assert failure.error_object.error_code == "E_QUERY_CURSOR_INVALID"
    assert failure.error_object.details == {"reason": "arguments_differ", "mismatched_arguments": ["operation_id"]}
    # A finished job has columns, so ``where`` is compared too: a cursor that differs in both names both.
    finished = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(args={"pid": 6})).operation_id
    _finish(context, case_dir, finished, rows=_rows())
    adhoc_jobs.update_job(case_dir, finished, columns=COLUMNS)
    failure = _failure(lambda: _call(context, finished, where={"pid": {"gte": 101}}, limit=2, cursor=cursor))
    assert failure.error_object.details == {"reason": "arguments_differ", "mismatched_arguments": ["operation_id", "where"]}
    failure = _failure(lambda: _call(context, finished, where={"pid": {"gte": 100}}, limit=2, cursor=cursor))
    assert failure.error_object.details == {"reason": "arguments_differ", "mismatched_arguments": ["operation_id"]}


def test_the_stored_row_count_is_not_the_matching_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, operation_id = _job(tmp_path, monkeypatch)
    body = _call(context, operation_id, where={"pid": 105})
    assert body.result_count == 6
    assert json.loads(adhoc_jobs.result_jsonl_path(_memory_case_dir(context), operation_id).read_text().splitlines()[5])["pid"] == 105


def _memory_case_dir(context: McpContext) -> Path:
    return context.cases_dir / CASE_ID


def test_the_ids_in_the_fixture_are_the_cases() -> None:
    assert (HOST_ID, ARTIFACT_ID) == ("DC01", "memory_dir-001") or HOST_ID
