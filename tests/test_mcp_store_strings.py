# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""``search_strings`` over the compression-store strings and ``list_compressed_store_owners`` (14章 BST-037, ADR-0232)."""

# ruff: noqa: S101

from __future__ import annotations

import sqlite3
from contextlib import closing
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from atoami.mcp import search_strings as search_module
from tests.mcp_harness import error, ok, write_store
from tests.test_mcp_search_strings import PSTRINGS, RG, _case, _context, _search, _strings, _tsv, requires_rg

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

PAGE = 4096
_MARK = "20260101T000000Z-1-abcdef12"
#: Owners of each page: one, eight, nine.
_OWNERS = {
    0: [(4, 0x1000, "System")],
    1: [(pid, 0x7FF000000000, "svchost.exe") for pid in range(100, 108)],
    2: [(pid, 0xFFFFF80000000000, "p.exe") for pid in range(200, 209)],
}
_STORE_LINES = [(16, "ASCII", "needle one owner"), (PAGE + 32, "ASCII", "needle eight owners"), (2 * PAGE + 4000, "UTF16LE", "needle nine")]
_MAIN_LINES = [(5, "ASCII", "needle in the file"), (PAGE + 5, "ASCII", "other in the file")]


def _build(cases: Path, *, mark: str = _MARK) -> Path:
    case_dir = _case(cases)
    raw = case_dir / "WS01" / "mem-001" / "binary_strings" / "raw" / "pstrings"
    main = _tsv(case_dir, "WS01", "mem-001", 1, "mem.raw", _MAIN_LINES)
    store = _tsv(case_dir, "WS01", "mem-001", 2, "mem.raw", _STORE_LINES)
    if mark != _MARK:
        renamed = store["raw_file"].replace(_MARK, mark)
        (raw / store["raw_file"].rsplit("/", 1)[1]).rename(raw / renamed.rsplit("/", 1)[1])
        store["raw_file"] = renamed
    owners_name = store["raw_file"].removesuffix(".tsv") + ".owners.tsv"
    table = "".join(f"{page * PAGE:020d}\t{pid}\t{address}\t{name}\n" for page, rows in _OWNERS.items() for pid, address, name in rows)
    (raw / owners_name.rsplit("/", 1)[1]).write_bytes(table.encode())
    store.update(offset_space="compressed_store", owners_file=owners_name, owners_size=len(table))
    (case_dir.parent.parent / "evidence" / "WS01" / "mem-001" / "mem.raw").write_bytes(b"")
    write_store(case_dir, "WS01", "mem-001", "binary_strings", [main, store], source=PSTRINGS)
    return case_dir


@pytest.fixture
def cases(tmp_path: Path) -> Path:
    return tmp_path / "cases"


def _range(context: McpContext, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return _search(context, artifact_id="mem-001", path="mem.raw", **arguments)


def _owners(context: McpContext, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    base = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw", "store_id": _MARK}
    return ok(context, "list_compressed_store_owners", {**base, **arguments})


@requires_rg
def test_a_pattern_reads_both_tables_and_a_store_item_says_who_held_it(cases: Path, tmp_path: Path) -> None:
    _build(cases)

    body = _search(_context(cases, tmp_path), pattern="needle")

    first, one, eight, nine = body["items"]
    assert (first["text"], "offset_space" in first, "owners" in first) == ("needle in the file", False, False)
    assert (one["path"], one["offset_space"], one["store_id"], one["offset"]) == ("mem.raw", "compressed_store", _MARK, 16)
    assert one["owners"] == [{"pid": 4, "process_name": "System", "virtual_address": "0x0000000000001010"}]
    assert one["owners_total"] == 1
    assert (len(eight["owners"]), eight["owners_total"], "suggested_tool" in eight) == (8, 8, False)
    assert eight["owners"][0]["virtual_address"] == "0x00007ff000000020"
    assert (len(nine["owners"]), nine["owners_total"]) == (8, 9)
    assert nine["owners"][0]["virtual_address"] == "0xfffff80000000fa0", "the string's own address"
    assert nine["suggested_tool"] == {
        "tool": "list_compressed_store_owners",
        "input": {
            "case_id": "IR-1",
            "host_id": "WS01",
            "artifact_id": "mem-001",
            "path": "mem.raw",
            "store_id": _MARK,
            "offsets": [2 * PAGE + 4000],
        },
    }


@requires_rg
@pytest.mark.parametrize("limit", [1, 2, 3])
def test_pages_resume_in_the_right_table_and_give_each_hit_once(cases: Path, tmp_path: Path, limit: int) -> None:
    """The two TSVs share a name, so a cursor has to say which one it stopped in, also at the border between them."""
    _build(cases)
    context = _context(cases, tmp_path)
    found: list[str] = []
    cursor = None
    for _ in range(10):
        body = _search(context, pattern="in the|needle", regex=True, limit=limit, **({"cursor": cursor} if cursor else {}))
        found += _strings(body["items"])
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break

    assert found == [text for _, _, text in [*_MAIN_LINES, *_STORE_LINES]]


@requires_rg
def test_offset_space_reads_the_store_alone(cases: Path, tmp_path: Path) -> None:
    _build(cases)

    body = _search(_context(cases, tmp_path), pattern="needle", offset_space="compressed_store")

    assert _strings(body["items"]) == [text for _, _, text in _STORE_LINES]


def test_a_range_names_the_table_it_reads(cases: Path, tmp_path: Path) -> None:
    _build(cases)
    context = _context(cases, tmp_path, rg=None)

    assert _strings(_range(context, offset_from=0, offset_to=PAGE - 1)["items"]) == ["needle in the file"]
    assert _strings(_range(context, offset_space="compressed_store", store_id=_MARK, offset_from=PAGE, offset_to=2 * PAGE - 1)["items"]) == [
        "needle eight owners"
    ]


@pytest.mark.parametrize(
    ("arguments", "field"),
    [
        ({"offset_space": "compressed_store", "offset_from": 0, "offset_to": 9}, "store_id"),
        ({"store_id": _MARK, "offset_from": 0, "offset_to": 9}, "store_id"),
    ],
)
def test_a_store_argument_out_of_place_is_refused(cases: Path, tmp_path: Path, arguments: dict[str, Any], field: str) -> None:
    _build(cases)
    base = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw"}

    failure = error(_context(cases, tmp_path, rg=None), "search_strings", {**base, **arguments})

    assert (failure["error_code"], failure["details"]["field"]) == ("E_QUERY_INVALID_PARAM", field)


def test_the_owners_are_listed_in_pages_for_each_offset_asked_for(cases: Path, tmp_path: Path) -> None:
    _build(cases)
    context = _context(cases, tmp_path, rg=None)
    offsets = [2 * PAGE + 4000, "0x10", 16]

    first = _owners(context, offsets=offsets, limit=4)
    rest = _owners(context, offsets=offsets, limit=100, cursor=first["page"]["next_cursor"])

    assert first["content_trust"] == "untrusted_evidence"
    assert first["offsets"] == rest["offsets"] == [{"offset": 16, "owners_total": 1}, {"offset": 2 * PAGE + 4000, "owners_total": 9}]
    items = first["items"] + rest["items"]
    assert [(item["offset"], item["pid"]) for item in items] == [(16, 4), *[(2 * PAGE + 4000, pid) for pid in range(200, 209)]]
    assert items[0] == {"offset": 16, "pid": 4, "process_name": "System", "virtual_address": "0x0000000000001010"}
    assert rest["page"]["next_cursor"] is None


@pytest.mark.parametrize(
    ("changes", "code", "field"),
    [
        ({"offsets": [3 * PAGE]}, "E_QUERY_INVALID_PARAM", "offsets"),
        ({"offsets": []}, "E_QUERY_INVALID_PARAM", "offsets"),
        ({"offsets": ["16"]}, "E_QUERY_INVALID_PARAM", "offsets"),
        ({"offsets": [-1]}, "E_QUERY_INVALID_PARAM", "offsets"),
        ({"offsets": list(range(101))}, "E_QUERY_INVALID_PARAM", "offsets"),
        ({"path": "pagefile.sys"}, "E_QUERY_INVALID_PARAM", "path"),
        ({"limit": 1001}, "E_QUERY_INVALID_PARAM", "limit"),
        ({"store_id": "20250101T000000Z-1-00000000"}, "E_QUERY_STORE_CHANGED", None),
    ],
)
def test_the_owners_tool_refuses_what_it_cannot_answer(cases: Path, tmp_path: Path, changes: dict[str, Any], code: str, field: str | None) -> None:
    _build(cases)
    base = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw", "store_id": _MARK, "offsets": [0]}

    failure = error(_context(cases, tmp_path, rg=None), "list_compressed_store_owners", {**base, **changes})

    assert failure["error_code"] == code
    if field is not None:
        assert failure["details"]["field"] == field


def test_a_call_made_before_a_new_analysis_is_refused_after_it(cases: Path, tmp_path: Path) -> None:
    """The page numbers of a new analysis can name other pages, so the offsets of the earlier one are not answered."""
    _build(cases, mark="20260202T000000Z-2-00000002")
    context = _context(cases, tmp_path, rg=None)
    stale = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw", "store_id": _MARK}

    for tool, arguments in (
        ("list_compressed_store_owners", {**stale, "offsets": [0]}),
        ("search_strings", {**stale, "offset_space": "compressed_store", "offset_from": 0, "offset_to": 9}),
    ):
        failure = error(context, tool, arguments)
        assert (failure["error_code"], failure["details"]["reason"]) == ("E_QUERY_STORE_CHANGED", "store_replaced")


@pytest.mark.parametrize("damage", ["missing", "size"])
def test_an_owners_table_that_is_not_what_the_row_says_is_not_read(cases: Path, tmp_path: Path, damage: str) -> None:
    case_dir = _build(cases)
    [table] = (case_dir / "WS01" / "mem-001" / "binary_strings" / "raw" / "pstrings").glob("*.owners.tsv")
    if damage == "missing":
        table.unlink()
    else:
        table.write_bytes(table.read_bytes() + b"x")
    base = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw", "store_id": _MARK, "offsets": [0]}

    failure = error(_context(cases, tmp_path, rg=None), "list_compressed_store_owners", base)

    assert failure["error_code"] == "E_QUERY_STORE_CHANGED"


@pytest.mark.parametrize("pattern", [None, "needle"])
def test_a_bound_search_whose_store_row_is_gone_is_not_answered_with_nothing(cases: Path, tmp_path: Path, pattern: str | None) -> None:
    """Analyzed again without compressed-memory strings: the main TSV stays, and the offsets of the earlier store mean nothing."""
    if pattern is not None and RG is None:
        pytest.skip("ripgrep is not installed")
    case_dir = _build(cases)
    with closing(sqlite3.connect(case_dir / "WS01" / "mem-001" / "binary_strings" / "normalized.sqlite")) as conn:
        conn.execute("DELETE FROM records WHERE offset_space = 'compressed_store'")
        conn.commit()
    arguments = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw", "offset_space": "compressed_store"}
    arguments |= {"store_id": _MARK, "offset_from": 0, "offset_to": 9, **({"pattern": pattern} if pattern else {})}

    failure = error(_context(cases, tmp_path, rg=True if pattern else None), "search_strings", arguments)

    assert (failure["error_code"], failure["details"]["reason"]) == ("E_QUERY_STORE_CHANGED", "store_replaced")


@requires_rg
def test_a_store_only_search_walks_no_evidence_files(cases: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(cases)
    monkeypatch.setattr(search_module, "_artifact_files", lambda *_args: pytest.fail("no file is listed for the store alone"))

    body = _search(_context(cases, tmp_path), pattern="needle", offset_space="compressed_store")

    assert _strings(body["items"]) == [text for _, _, text in _STORE_LINES]


def _slow_owners(monkeypatch: pytest.MonkeyPatch, *, slow_pages: set[int], looked_up: list[int]) -> None:
    """Owner lookups of ``slow_pages`` take longer than the deadline of these tests.

    The search's clock stands still except during those lookups, so how fast the machine is decides nothing.
    """
    read = search_module.owners_of
    now = [0.0]
    monkeypatch.setattr(search_module, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def _read(path: Path, size: int, page_offset: int) -> Any:  # noqa: ANN401 -- owners_of
        looked_up.append(page_offset // PAGE)
        for owner in read(path, size, page_offset):
            if page_offset // PAGE in slow_pages:
                now[0] += 0.5
            yield owner

    monkeypatch.setattr(search_module, "owners_of", _read)


_STORE_RANGE = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw", "offset_space": "compressed_store"} | {
    "store_id": _MARK,
    "offset_from": 0,
    "offset_to": 3 * PAGE,
}


def test_the_first_hits_owners_not_read_in_time_time_the_call_out(cases: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(cases)
    _slow_owners(monkeypatch, slow_pages={0}, looked_up=[])

    failure = error(_context(cases, tmp_path, rg=None, timeout=0.3), "search_strings", _STORE_RANGE)

    assert failure["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"


def test_a_later_hits_owners_not_read_in_time_end_the_page_before_it(cases: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(cases)
    context = _context(cases, tmp_path, rg=None, timeout=0.3)
    slow_pages = {1}
    _slow_owners(monkeypatch, slow_pages=slow_pages, looked_up=[])

    body = ok(context, "search_strings", _STORE_RANGE)
    slow_pages.clear()
    rest = ok(context, "search_strings", {**_STORE_RANGE, "cursor": body["page"]["next_cursor"]})

    assert _strings(body["items"]) == ["needle one owner"]
    assert _strings(rest["items"]) == ["needle eight owners", "needle nine"]


def test_the_hit_that_only_starts_the_next_page_is_not_looked_up(cases: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(cases)
    looked_up: list[int] = []
    _slow_owners(monkeypatch, slow_pages={1}, looked_up=looked_up)

    body = ok(_context(cases, tmp_path, rg=None, timeout=0.3), "search_strings", {**_STORE_RANGE, "limit": 1})

    assert _strings(body["items"]) == ["needle one owner"]
    assert body["page"]["next_cursor"] is not None
    assert looked_up == [0]


def test_the_owners_tool_makes_only_the_rows_of_the_page(cases: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(cases)
    context = _context(cases, tmp_path, rg=None)
    made: list[int] = []
    shape = search_module._owner  # noqa: SLF001
    monkeypatch.setattr(search_module, "_owner", lambda owner, offset: made.append(owner[0]) or shape(owner, offset))
    looked_up: list[int] = []
    _slow_owners(monkeypatch, slow_pages=set(), looked_up=looked_up)
    offsets = [2 * PAGE, 2 * PAGE + 1, 2 * PAGE + 2]

    body = _owners(context, offsets=offsets, limit=2)

    assert [item["pid"] for item in body["items"]] == [200, 201]
    assert made == [200, 201], "the other 25 owners are only counted"
    assert [total["owners_total"] for total in body["offsets"]] == [9, 9, 9]
    assert looked_up == [2, 2], "the page is counted once for the three offsets, and read once for the rows"
    pages = [body]
    while (cursor := pages[-1]["page"]["next_cursor"]) is not None:
        pages.append(_owners(context, offsets=offsets, limit=2, cursor=cursor))
    assert [(item["offset"], item["pid"]) for page in pages for item in page["items"]] == [(o, pid) for o in offsets for pid in range(200, 209)]
