# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``get_adhoc_result`` ends a page at a bound on the response's size (docs/design/14-quality-and-ops.md 14.72, RSZ-*; ADR-0203).

The tool is called through its handler, as the other ``get_adhoc_result`` tests do, and the length that is bounded is that of the
text the server returns for the result (``response_text``). The bound is set in the configuration so that a few rows reach it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import adhoc_jobs
from atoami.mcp import adhoc_memory
from atoami.mcp.errors import ToolFailure
from atoami.mcp.response_size import response_text
from tests.test_adhoc_result_filter import _call, _job
from tests.test_mcp_adhoc_memory import _fast_start_watch  # noqa: F401 -- an autouse fixture the module under test needs

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

LIMITED = "W_QUERY_PAGE_SIZE_LIMITED"
HUGE = 10_000_000
WIDTH = 300
COLUMNS = [{"name": "pid", "type": "integer"}, {"name": "name", "type": "text"}]


def _wide(count: int, width: int = WIDTH) -> list[dict[str, Any]]:
    return [{"pid": index, "name": f"{index:03d}".ljust(width, "x")} for index in range(count)]


def _wide_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]) -> tuple[McpContext, str]:
    context, case_dir, operation_id = _job(tmp_path, monkeypatch, rows)
    adhoc_jobs.update_job(case_dir, operation_id, columns=COLUMNS)
    return context, operation_id


#: The room ``fit_page`` keeps for ``W_ACCESS_LOG_WRITE_FAILED`` (ADR-0238), which these calls never get.
ROOM = len(', "W_ACCESS_LOG_WRITE_FAILED"')


def _read(context: McpContext, operation_id: str, bound: int, **arguments: Any) -> tuple[Any, int]:  # noqa: ANN401 -- the tool's result model
    """The result whose rows are fitted to ``bound`` characters: the configured bound adds the room for the access-log warning."""
    context.mcp_config.mcp.query.max_response_chars = bound + ROOM
    result = _call(context, operation_id, **arguments)
    return result, len(response_text(result))


def _rows(result: Any) -> list[int]:  # noqa: ANN401 -- the tool's result model
    return [row["_row"] for row in result.items]


def _drain(context: McpContext, operation_id: str, bound: int, **arguments: Any) -> tuple[list[int], list[Any]]:  # noqa: ANN401
    rows: list[int] = []
    pages: list[Any] = []
    cursor = None
    for _ in range(300):
        page, _ = _read(context, operation_id, bound, **arguments, **({"cursor": cursor} if cursor else {}))
        pages.append(page)
        rows += _rows(page)
        cursor = page.page.next_cursor
        if cursor is None:
            return rows, pages
    pytest.fail("paging did not terminate")


def _early_page(context: McpContext, operation_id: str, **arguments: Any) -> tuple[Any, int]:  # noqa: ANN401
    """A page of the call cut by a bound that leaves rows out: its result and its length."""
    whole, length = _read(context, operation_id, HUGE, **arguments)
    page, size = _read(context, operation_id, length * 2 // 3, **arguments)
    assert 0 < len(page.items) < len(whole.items)
    return page, size


def test_rsz_001_a_page_holds_the_most_matches_that_fit_and_the_bound_is_exact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(30))
    whole, _ = _read(context, operation_id, HUGE, limit=100)
    page, size = _early_page(context, operation_id, limit=100)
    kept = len(page.items)
    same, same_size = _read(context, operation_id, size, limit=100)
    fewer, fewer_size = _read(context, operation_id, size - 1, limit=100)
    assert (_rows(same), same_size) == (_rows(page), size)
    assert _rows(fewer) == _rows(whole)[: kept - 1]
    assert fewer_size <= size - 1
    for body in (page, fewer):
        assert body.warnings.count(LIMITED) == 1
        assert body.page.limit == 100
    assert _rows(page) == _rows(whole)[:kept]
    assert page.page.first_row == 0
    # The continuation reads the stored row after the last one returned: the next page begins with the first match left out.
    follow, _ = _read(context, operation_id, HUGE, limit=100, cursor=page.page.next_cursor)
    assert _rows(follow)[0] == kept


@pytest.mark.parametrize("where", [None, {"pid": {"gte": 5}}])
def test_rsz_002_the_pages_together_are_the_whole_result_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: Any) -> None:  # noqa: ANN401
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(30))
    arguments = {"limit": 100, **({"where": where} if where else {})}
    whole, _ = _drain(context, operation_id, HUGE, **arguments)
    _, size = _early_page(context, operation_id, **arguments)
    rows, pages = _drain(context, operation_id, size, **arguments)
    assert rows == whole
    assert len(pages) > 1
    assert [page.page.next_cursor is None for page in pages] == [False] * (len(pages) - 1) + [True]


def test_rsz_003_a_match_over_the_bound_is_returned_alone_and_paging_goes_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(3, 3000))
    arguments = {"limit": 100, "max_value_chars": 4000}
    first, size = _read(context, operation_id, 1500, **arguments)
    assert _rows(first) == [0]
    assert size > 1500
    assert first.warnings.count(LIMITED) == 1
    assert first.page.next_cursor is not None
    last, _ = _read(context, operation_id, 1500, where={"pid": 2}, **arguments)
    assert _rows(last) == [2]
    assert LIMITED not in last.warnings
    assert last.page.next_cursor is None
    alone, _ = _read(context, operation_id, 1500, **{**arguments, "limit": 1})
    unbounded, _ = _read(context, operation_id, HUGE, **{**arguments, "limit": 1})
    assert alone == unbounded
    assert LIMITED not in alone.warnings


def test_rsz_004_a_result_that_fits_is_what_it_is_without_the_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(30))
    for limit in (100, 3):
        whole, length = _read(context, operation_id, HUGE, limit=limit)
        exact, exact_length = _read(context, operation_id, length, limit=limit)
        assert (exact, exact_length) == (whole, length)
        assert LIMITED not in exact.warnings


def test_rsz_005_a_response_over_the_bound_whatever_the_rows_returns_one_match_and_an_empty_one_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(30))
    body, _ = _read(context, operation_id, 1, limit=100)
    assert len(body.items) == 1
    assert body.warnings.count(LIMITED) == 1
    assert body.page.next_cursor is not None
    empty, _ = _read(context, operation_id, 1, limit=100, where={"pid": -1})
    unbounded, _ = _read(context, operation_id, HUGE, limit=100, where={"pid": -1})
    assert empty == unbounded
    assert empty.items == []
    assert LIMITED not in empty.warnings


def test_rsz_006_the_bound_is_not_bound_by_the_cursor_and_a_refetch_ends_where_its_values_make_it_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(60))
    arguments = {"limit": 100, "max_value_chars": WIDTH}
    _, whole_length = _read(context, operation_id, HUGE, **arguments)
    first, _ = _read(context, operation_id, whole_length // 4, **arguments)
    cursor = first.page.next_cursor
    for change in ({"limit": 2}, {"max_value_chars": 50}, {"value_offset": 3}, {"fields": ["pid"]}):
        body, _ = _read(context, operation_id, HUGE, **{**arguments, **change, "cursor": cursor})
        assert _rows(body)[0] == len(first.items)
    with_cursor = {**arguments, "cursor": cursor}
    rest, rest_length = _read(context, operation_id, HUGE, **with_cursor)
    page, budget = _read(context, operation_id, rest_length // 3, **with_cursor)
    kept = len(page.items)

    def refetch(max_value_chars: int) -> Any:  # noqa: ANN401 -- the tool's result model
        body, size = _read(context, operation_id, budget, **{**with_cursor, "max_value_chars": max_value_chars})
        assert size <= budget
        assert _rows(body) == _rows(rest)[: len(body.items)]
        return body

    cut = refetch(WIDTH - 1)
    assert "W_QUERY_VALUE_TRUNCATED" in cut.warnings
    assert len(cut.items) < kept
    assert "W_QUERY_VALUE_TRUNCATED" not in refetch(WIDTH).warnings
    assert len(refetch(WIDTH // 3).items) > kept
    ids, _ = _drain(context, operation_id, HUGE, **{**arguments, "cursor": cut.page.next_cursor})
    assert _rows(cut) + ids == _rows(rest)


def test_rsz_007_the_read_range_a_sparse_match_and_a_match_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_memory, "MAX_ROWS_READ", 10)
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(40))

    # No match in the range read: no rows, no warning, and the cursor is where the read ended (row 10).
    none, _ = _read(context, operation_id, 1, limit=100, where={"pid": {"gte": 25}})
    assert none.items == []
    assert LIMITED not in none.warnings
    assert none.page.next_cursor is not None
    nothing_yet, _ = _read(context, operation_id, HUGE, limit=100, where={"pid": {"gte": 25}})
    assert nothing_yet == none

    # Every match of the range fits: the cursor is where the read ended, as without the bound.
    where = {"pid": {"in": [3, 9, 10, 11, 12]}}
    fitting, _ = _read(context, operation_id, HUGE, limit=100, where=where)
    assert _rows(fitting) == [3, 9]
    assert LIMITED not in fitting.warnings

    # The scan position, not the last match, is where the next page starts: with matches at 3 and 8 in the window 0-9 and at 12 and 19
    # in the next, the continuation of a page that fits begins at row 10 and returns both of its matches together.
    spread = {"pid": {"in": [3, 8, 12, 19]}}
    window, _ = _read(context, operation_id, HUGE, limit=100, where=spread)
    assert _rows(window) == [3, 8]
    assert LIMITED not in window.warnings
    after, _ = _read(context, operation_id, HUGE, limit=100, where=spread, cursor=window.page.next_cursor)
    assert _rows(after) == [12, 19]

    # A match left out is read again from the stored row after the last one returned, whatever is between them.
    all_rows, _ = _drain(context, operation_id, HUGE, limit=100, where=where)
    assert all_rows == [3, 9, 10, 11, 12]
    kept, size = _read(context, operation_id, 1, limit=100, where=where)
    assert _rows(kept) == [3]
    assert kept.warnings.count(LIMITED) == 1
    follow, _ = _read(context, operation_id, HUGE, limit=100, where=where, cursor=kept.page.next_cursor)
    assert _rows(follow)[0] == 9
    rows, _ = _drain(context, operation_id, size, limit=100, where=where)
    assert rows == all_rows


def test_rsz_008_the_whole_response_is_measured_with_its_warnings_and_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, operation_id = _job(tmp_path, monkeypatch, _wide(20, 3000))
    adhoc_jobs.update_job(case_dir, operation_id, columns=COLUMNS, coverage={"summary": {"with_problems": 1}, "files": ["f" * 2000]})
    body, size = _read(context, operation_id, 8000, limit=100, max_value_chars=500)
    assert 1 < len(body.items) < 20
    assert size <= 8000
    assert {"W_QUERY_VALUE_TRUNCATED", "W_ADHOC_INPUT_INCOMPLETE", LIMITED} <= set(body.warnings)


def test_rsz_009_a_refusal_is_not_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(3))
    context.mcp_config.mcp.query.max_response_chars = 1
    with pytest.raises(ToolFailure) as refused:
        _call(context, operation_id, where={"nope": 1})
    assert refused.value.error_object.error_code == "E_QUERY_FIELD_UNKNOWN"


def test_rsz_013_a_shorter_page_that_adds_a_cursor_and_a_warning_can_be_the_longer_response(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, operation_id = _wide_job(tmp_path, monkeypatch, _wide(2))
    arguments = {"limit": 2, "fields": ["pid"]}
    two, two_length = _read(context, operation_id, HUGE, **arguments)
    one, one_length = _read(context, operation_id, 1, **arguments)
    assert (len(two.items), len(one.items)) == (2, 1)
    assert one_length > two_length
    body, length = _read(context, operation_id, two_length, **arguments)
    assert (body, length) == (two, two_length)
    assert LIMITED not in body.warnings
    assert body.page.next_cursor is None


def test_rsz_a_long_coverage_that_no_count_escapes_is_not_serialized_for_every_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The count-independent part of the response is in the lower bound, so counts it already rules out are not built."""
    context, case_dir, operation_id = _job(tmp_path, monkeypatch, [{"pid": index} for index in range(50)])
    adhoc_jobs.update_job(case_dir, operation_id, columns=COLUMNS, coverage={"files": ["f" * 3000 for _ in range(30)]})
    built: list[int] = []
    original = adhoc_memory.fit_page

    def counting(candidates: int, build: Any, max_chars: int) -> Any:  # noqa: ANN401 -- fit_page's own arguments
        def recorded(count: int) -> Any:  # noqa: ANN401 -- the result model
            built.append(count)
            return build(count)

        return original(candidates, recorded, max_chars)

    monkeypatch.setattr(adhoc_memory, "fit_page", counting)
    body, size = _read(context, operation_id, 40000, limit=100)
    assert len(body.items) == 1
    assert size > 40000
    # The whole page, then the one row it falls back to: no count between was built.
    assert built == [50, 1]
