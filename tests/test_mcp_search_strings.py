# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``search_strings`` against docs/mcp/02-query-contract.md「`search_strings`の契約」 (BST-010 to BST-014, BST-017, BST-018).

The stores and the TSVs are real files laid out the way ``PstringsRunner`` publishes them, and every call goes through the
in-process MCP client. The searches that need ripgrep use the one ``setup-tools`` installed under ``tools/rg`` (or the one
``ATOAMI_RG`` names) and are skipped, saying so, where there is none; the range reads, the refusals and the
failure paths do not need it. A stand-in executable stands for ripgrep where a test has to control what it does.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import threading
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Self

import pytest

from atoami.mcp import search_strings as search_module
from atoami.mcp.access_log import access_log_path
from atoami.mcp.search_strings import FEED_THREAD, regex_for
from tests.mcp_evidence_harness import installed_rg
from tests.mcp_harness import error, host_entry, make_context, ok, rewrite_store, write_case, write_lock, write_meta, write_store
from tests.subprocess_support import patch_subprocess

PSTRINGS = "atoami.runners.strings.pstrings.PstringsRunner"
CAPABILITY = "binary_strings"
REPO = Path(__file__).resolve().parents[1]


RG = installed_rg()
requires_rg = pytest.mark.skipif(RG is None, reason="ripgrep is not installed (setup-tools install --tool rg, or set ATOAMI_RG)")

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

Line = tuple[int, str, str]


@pytest.fixture
def cases(tmp_path: Path) -> Path:
    return tmp_path / "cases"


def _host(cases: Path, host_id: str, artifacts: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    """A host entry whose artifacts have a directory on disk: a search covers only artifacts whose files are there."""
    entry = host_entry(host_id, artifacts=artifacts)
    for artifact in entry["artifacts"]:
        root = cases.parent / "evidence" / host_id / artifact["artifact_id"]
        root.mkdir(parents=True, exist_ok=True)
        artifact["path"] = str(root)
    return entry


def _case(cases: Path) -> Path:
    return write_case(
        cases,
        "IR-1",
        hosts=[
            _host(cases, "WS01", (("mem-001", "memory_dir"), ("mem-002", "memory_dir"))),
            _host(cases, "WS02", (("mem-001", "memory_dir"),)),
        ],
    )


def _tsv(case_dir: Path, host: str, artifact: str, number: int, file: str, lines: list[Line], eol: str | list[str] = "\n") -> dict[str, Any]:
    """Write a TSV the way the runner publishes it (one ``eol``, or one per line) and return the row that points at it."""
    raw_dir = case_dir / host / artifact / CAPABILITY / "raw" / "pstrings"
    raw_dir.mkdir(parents=True, exist_ok=True)
    name = f"{number:02d}-{file}.20260101T000000Z-1-abcdef12.tsv"
    ends = [eol] * len(lines) if isinstance(eol, str) else list(eol)
    data = "".join(f"{offset:020d}\t{encoding}\t{string}{end}" for (offset, encoding, string), end in zip(lines, ends, strict=True)).encode("utf-8")
    (raw_dir / name).write_bytes(data)
    return {"file": file, "raw_file": f"raw/pstrings/{name}", "raw_size": len(data), "string_count": len(lines), "_source": PSTRINGS}


def _store(case_dir: Path, host: str, artifact: str, files: dict[str, list[Line]], eol: str | list[str] = "\n") -> Path:
    rows = [_tsv(case_dir, host, artifact, number, file, lines, eol) for number, (file, lines) in enumerate(files.items(), start=1)]
    for file in files:  # the image the strings came from, which a ``glob`` matches
        (case_dir.parent.parent / "evidence" / host / artifact / file).write_bytes(b"")
    return write_store(case_dir, host, artifact, CAPABILITY, rows, source=PSTRINGS)


def _context(cases: Path, tmp_path: Path, *, rg: Path | bool | None = True, timeout: float | None = None) -> McpContext:
    """The server's context, with ``tools.rg`` set to ``rg`` (True: the installed one; None or False: no ripgrep at all)."""
    context = make_context(cases)
    path = RG if rg is True else rg
    tools = tmp_path / "tools.yaml"
    tools.write_text(f"tools:\n  rg: {json.dumps(str(path))}\n" if path else "tools: {}\n", encoding="utf-8")
    if timeout is not None:
        context.mcp_config.mcp.evidence_access.search.timeout_seconds = timeout
    return replace(context, tools_config_path=tools)


def _search(context: McpContext, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", **arguments})


def _drain(context: McpContext, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- see _search
    items: list[dict[str, Any]] = []
    cursor = None
    for _ in range(500):
        body = _search(context, **arguments, **({"cursor": cursor} if cursor else {}))
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return items
    pytest.fail("paging did not terminate")


def _strings(items: list[dict[str, Any]]) -> list[str]:
    return [item["text"] for item in items]


# --- shape of the answer ------------------------------------------------------------------------------


@requires_rg
def test_a_match_carries_the_position_and_the_string_and_is_marked_untrusted(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(5, "ASCII", "unrelated"), (0x1E407D4DA, "UTF16LE", "id 193a1820-d9ac-4997-8c55-be817523f6aa")]})

    body = _search(_context(cases, tmp_path), pattern="193A1820-D9AC")

    assert body["content_trust"] == "untrusted_evidence"
    assert body["items"] == [
        {
            "kind": "string",
            "artifact_id": "mem-001",
            "path": "mem.raw",
            "offset": 0x1E407D4DA,
            "encoding": "utf16le",
            "text": "id 193a1820-d9ac-4997-8c55-be817523f6aa",
        },
    ]
    assert body["warnings"] == []
    assert body["page"]["next_cursor"] is None
    assert set(body) == {"content_trust", "items", "page", "scanned_bytes", "scanned_string_bytes", "warnings"}


# --- BST-010: what is refused -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "code", "field"),
    [
        ({"pattern": "ab"}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({"pattern": "x" * 257}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({"pattern": "ab\tcd"}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({"pattern": "ab\ncd"}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({"pattern": "ab\x00cd"}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({"pattern": "ab\rcd"}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({}, "E_QUERY_INVALID_PARAM", "path"),
        ({"artifact_id": "mem-001", "offset_from": 0, "offset_to": 9}, "E_QUERY_INVALID_PARAM", "offset_from"),
        ({"offset_from": 0, "offset_to": 9, "pattern": "abcd"}, "E_QUERY_INVALID_PARAM", "offset_from"),
        ({"artifact_id": "mem-001", "path": "mem.raw", "offset_from": 0}, "E_QUERY_INVALID_PARAM", "offset_to"),
        ({"artifact_id": "mem-001", "path": "mem.raw", "offset_to": 9}, "E_QUERY_INVALID_PARAM", "offset_from"),
        ({"pattern": "abcd", "path": "mem.raw"}, "E_QUERY_INVALID_PARAM", "path"),
        ({"pattern": "abcd", "glob": "*.raw"}, "E_QUERY_INVALID_PARAM", "glob"),
        ({"pattern": "abcd", "artifact_id": "mem-001", "path": "../x"}, "E_EVIDENCE_PATH_INVALID", "path"),
        ({"pattern": "abcd", "context": 11}, "E_QUERY_INVALID_PARAM", "context"),
        ({"pattern": "a\tb", "regex": False}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({"pattern": "x" * 257, "regex": True}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({"pattern": "", "regex": True}, "E_QUERY_INVALID_PARAM", "pattern"),
        ({"pattern": "abcd", "offset_from": 10, "offset_to": 9}, "E_QUERY_INVALID_PARAM", "offset_from"),
        ({"pattern": "abcd", "offset_from": -1}, "E_QUERY_INVALID_PARAM", "offset_from"),
        ({"pattern": "abcd", "limit": 201}, "E_QUERY_INVALID_PARAM", "limit"),
        pytest.param({"pattern": "abcd", "cursor": "not-a-cursor"}, "E_QUERY_CURSOR_INVALID", None, marks=requires_rg),
    ],
)
def test_an_input_outside_the_contract_is_refused_with_what_would_have_been_valid(
    cases: Path, tmp_path: Path, arguments: dict[str, Any], code: str, field: str | None
) -> None:
    _case(cases)

    body = error(_context(cases, tmp_path), "search_strings", {"case_id": "IR-1", "host_id": "WS01", **arguments})

    assert body["error_code"] == code
    if field is not None:
        assert body["details"]["field"] == field
    if field == "pattern" and "min_length" in body["details"]:
        assert (body["details"]["min_length"], body["details"]["max_length"]) == ((1 if arguments.get("regex") else 3), 256)


@requires_rg
def test_the_way_a_raw_ends_its_lines_changes_nothing_a_caller_sees(cases: Path, tmp_path: Path) -> None:
    """BST-022: a raw with ``\\r\\n`` lines, mixed line ends and a missing last newline return the same items as the same content written with ``\\n``, and no string carries a ``\\r`` (ADR-0090)."""
    lines: list[Line] = [
        (4096, "ASCII", "alpha 1234"),
        (8192, "UTF16LE", "bravo 1234567890"),
        (12288, "ASCII", "charlie"),
        (16384, "UTF16LE", "1234 delta"),
    ]
    stores = {"mem-lf": "\n", "mem-crlf": "\r\n", "mem-mixed": ["\n", "\r\n", "\n", "\r\n"], "mem-notrail": ["\n", "\n", "\n", ""]}
    case_dir = write_case(cases, "IR-1", hosts=[_host(cases, "WS01", tuple((artifact, "memory_dir") for artifact in stores))])
    for artifact, eol in stores.items():
        _store(case_dir, "WS01", artifact, {"mem.raw": lines}, eol)
    context = _context(cases, tmp_path)

    def items(artifact: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- see _search
        getter = _drain if arguments.get("limit") else _search
        body = getter(context, artifact_id=artifact, **arguments)
        found: list[dict[str, Any]] = body if isinstance(body, list) else body["items"]
        return [{key: value for key, value in item.items() if key != "artifact_id"} for item in found]

    for query in (
        {"pattern": "charlie"},
        {"pattern": "1234"},
        {"path": "mem.raw", "offset_from": 4096, "offset_to": 16384},
        {"pattern": "1234", "limit": 1},
        {"path": "mem.raw", "offset_from": 4096, "offset_to": 16384, "limit": 1},
    ):
        reference = items("mem-lf", **query)
        assert [item["text"] for item in reference]
        for artifact in ("mem-crlf", "mem-mixed", "mem-notrail"):
            found = items(artifact, **query)
            assert found == reference
            assert all("\r" not in item["text"] for item in found)


@requires_rg
def test_three_characters_are_accepted_and_the_maximum_follows_the_setting(cases: Path, tmp_path: Path) -> None:
    _case(cases)
    context = _context(cases, tmp_path)
    assert _search(context, pattern="abc")["items"] == []
    context.mcp_config.mcp.evidence_access.search.max_pattern_length = 5
    assert _search(context, pattern="abcde")["items"] == []
    assert error(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "abcdef"})["details"]["max_length"] == 5


@requires_rg
def test_a_cursor_from_another_search_is_refused(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n, "ASCII", f"needle {n}") for n in range(5)]})
    context = _context(cases, tmp_path)
    cursor = _search(context, pattern="needle", limit=2)["page"]["next_cursor"]
    assert cursor is not None

    for other, names in (
        ({"pattern": "needl"}, ["pattern"]),
        ({"pattern": "needle", "regex": True}, ["regex"]),
        ({"pattern": "needle", "ignore_case": False}, ["ignore_case"]),
        ({"pattern": "needle", "artifact_id": "mem-001", "path": "mem.raw"}, ["artifact_id", "path"]),
        ({"pattern": "needle", "artifact_id": "mem-001", "glob": "*.raw"}, ["artifact_id", "glob"]),
        ({"pattern": "needle", "artifact_id": "mem-001", "path": "mem.raw", "offset_to": 99}, ["artifact_id", "offset_to", "path"]),
    ):
        body = error(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", "cursor": cursor, **other})
        assert body["error_code"] == "E_QUERY_CURSOR_INVALID", other
        assert body["details"] == {"reason": "arguments_differ", "mismatched_arguments": names}, other
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "binary_strings", "cursor": cursor})
    assert (body["error_code"], body["details"]) == ("E_QUERY_CURSOR_INVALID", {"reason": "other_tool"})


# --- BST-011: what matches ----------------------------------------------------------------------------


def test_the_expression_fixes_the_shape_of_a_line_and_escapes_the_pattern() -> None:
    assert regex_for("a.b*c(d") == r"^[0-9]{20}\t[^\t]+\t.*a\.b\*c\(d"
    assert regex_for("100%") == r"^[0-9]{20}\t[^\t]+\t.*100%"
    assert regex_for(r"C:\dir [x]-y") == r"^[0-9]{20}\t[^\t]+\t.*C:\\dir \[x\]\-y"


@requires_rg
def test_the_pattern_is_a_literal_and_matches_only_in_the_string_field(cases: Path, tmp_path: Path) -> None:
    """BST-011."""
    case_dir = _case(cases)
    lines: list[Line] = [
        (100, "ASCII", "a.b and aXb"),
        (200, "ASCII", "f(x) = [y]*z"),
        (300, "ASCII", r"C:\dir\file"),
        (400, "ASCII", "Mixed CASE Text"),
        (500, "UTF16LE", "ログオン 失敗 イベント"),
        (600, "ASCII", "100% sure"),
        (700, "ASCII", "plain"),
        (800, "UTF16LE", "tail a.b"),
    ]
    _store(case_dir, "WS01", "mem-001", {"mem.raw": lines})
    context = _context(cases, tmp_path)

    def found(pattern: str, **extra: Any) -> list[int]:  # noqa: ANN401 -- the tool's own filters
        return [item["offset"] for item in _drain(context, pattern=pattern, **extra)]

    assert found("a.b") == [100, 800]
    assert found("f(x) = [y]*z") == [200]
    assert found(r"C:\dir") == [300]
    assert found("mixed case") == [400]
    assert found("失敗 イ") == [500]
    assert found("100%") == [600]
    # The offset and the encoding are fields of the line, not text of the string.
    assert found("00000") == []
    assert found("ASCII") == []
    assert found("UTF16LE") == []
    assert found("a.b", artifact_id="mem-001", path="mem.raw") == [100, 800]
    assert found("a.b", artifact_id="mem-001", path="other.raw") == []
    assert found("a.b", artifact_id="mem-001", glob="*.raw") == [100, 800]
    assert found("a.b", artifact_id="mem-001", glob="*.sys") == []
    assert found("a.b", artifact_id="mem-001", path="mem.raw", offset_from=101) == [800]
    assert found("a.b", artifact_id="mem-001", path="mem.raw", offset_to=799) == [100]
    assert found("a.b", artifact_id="mem-001", path="mem.raw", offset_from=100, offset_to=100) == [100]


@requires_rg
def test_the_result_is_what_a_scan_of_every_line_finds(cases: Path, tmp_path: Path) -> None:
    """BST-011: the same judgment made in Python over all the lines of the TSVs."""
    case_dir = _case(cases)
    words = ["Alpha", "beta", "GAMMA delta", "alphabet soup", "x", "ALPHA beta", "ログ alpha", "alp ha"]
    files = {"mem.raw": [(index * 10, "ASCII" if index % 2 else "UTF16LE", words[index % len(words)] + f" {index}") for index in range(60)]}
    _store(case_dir, "WS01", "mem-001", files)
    context = _context(cases, tmp_path)

    for pattern in ("alpha", "BETA", "soup 1", "ログ a", "zzz"):
        expected = [offset for offset, _encoding, string in files["mem.raw"] if pattern.lower() in string.lower()]
        assert [item["offset"] for item in _drain(context, pattern=pattern, limit=7)] == expected, pattern


# --- BST-012: paging ----------------------------------------------------------------------------------


@requires_rg
def test_pages_cover_the_whole_result_once_across_files_artifacts_and_hosts(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(
        case_dir,
        "WS01",
        "mem-001",
        {
            "mem.raw": [(n * 8, "ASCII", f"needle one {n}") for n in range(40)],
            "pagefile.sys": [(n * 8, "ASCII", f"needle page {n}") for n in range(15)],
        },
    )
    _store(case_dir, "WS01", "mem-002", {"mem.raw": [(n * 8, "ASCII", f"needle two {n}") for n in range(9)]})
    _store(case_dir, "WS02", "mem-001", {"mem.raw": [(0, "ASCII", "needle elsewhere")]})
    context = _context(cases, tmp_path)

    for limit in (1, 2, 7, 100):
        items = _drain(context, pattern="needle", limit=limit)
        keys = [(i["artifact_id"], i["path"], i["offset"]) for i in items]
        assert len(keys) == len(set(keys)) == 64, limit
        assert keys == sorted(keys), limit
    assert {i["artifact_id"] for i in _drain(context, pattern="needle", artifact_id="mem-002")} == {"mem-002"}
    assert {i["path"] for i in _drain(context, pattern="needle", artifact_id="mem-001", path="pagefile.sys")} == {"pagefile.sys"}


@requires_rg
def test_a_search_that_meets_a_running_write_is_refused_and_another_host_is_not(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})
    _store(case_dir, "WS02", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})
    write_lock(case_dir, write_hosts=["WS01"], operation="reanalyze", operation_id="op-9")
    context = _context(cases, tmp_path)

    body = error(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "needle"})

    assert body["error_code"] == "E_QUERY_STORE_BUSY"
    assert body["details"]["operation_id"] == "op-9"
    assert len(ok(context, "search_strings", {"case_id": "IR-1", "host_id": "WS02", "pattern": "needle"})["items"]) == 1


@requires_rg
def test_a_cursor_issued_before_a_rerun_is_refused_after_it(cases: Path, tmp_path: Path) -> None:
    """BST-012: the store's generation moved, so the page boundary does not stand."""
    case_dir = _case(cases)
    store = _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n, "ASCII", f"needle {n}") for n in range(6)]})
    context = _context(cases, tmp_path)
    cursor = _search(context, pattern="needle", limit=2)["page"]["next_cursor"]

    rewrite_store(store)

    body = error(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "needle", "limit": 2, "cursor": cursor})
    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert len(_search(context, pattern="needle", limit=2)["items"]) == 2


# --- BST-013: the target ------------------------------------------------------------------------------


@requires_rg
def test_a_host_without_a_store_answers_with_nothing_and_an_unfinished_extraction_is_named(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})
    context = _context(cases, tmp_path)

    empty = _search(context, host_id="WS02", pattern="needle")
    assert (empty["items"], empty["warnings"]) == ([], [])

    write_meta(case_dir, "WS01", "mem-002", CAPABILITY, [(PSTRINGS, "failed")])
    body = _search(context, pattern="needle")
    assert body["warnings"] == ["W_QUERY_SOURCE_NOT_COMPLETED"]
    assert body["incomplete_sources"] == [
        {"host_id": "WS01", "artifact_id": "mem-002", "capability": CAPABILITY, "source": PSTRINGS, "status": "failed"}
    ]
    assert len(body["items"]) == 1


@requires_rg
@pytest.mark.parametrize(("damage", "reason"), [("delete", "raw_missing"), ("grow", "raw_size_mismatch"), ("shrink", "raw_size_mismatch")])
def test_a_tsv_that_is_missing_or_not_the_size_its_row_says_is_not_read(cases: Path, tmp_path: Path, damage: str, reason: str) -> None:
    case_dir = _case(cases)
    store = _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n * 8, "ASCII", f"needle {n}") for n in range(5)]})
    with closing(sqlite3.connect(store)) as conn:
        raw_file = conn.execute("SELECT raw_file FROM records").fetchone()[0]
    tsv = store.parent / raw_file
    if damage == "delete":
        tsv.unlink()
    else:
        data = tsv.read_bytes()
        tsv.write_bytes(data + b"x" if damage == "grow" else data[:-3])

    for arguments in ({"pattern": "needle"}, {"artifact_id": "mem-001", "path": "mem.raw", "offset_from": 0, "offset_to": 99}):
        body = error(_context(cases, tmp_path), "search_strings", {"case_id": "IR-1", "host_id": "WS01", **arguments})
        assert body["error_code"] == "E_QUERY_STORE_CHANGED"
        assert body["details"]["reason"] == reason
        assert body["details"]["path"] == "mem.raw"


# --- BST-014: the result ------------------------------------------------------------------------------


@requires_rg
def test_a_long_string_is_cut_after_it_was_matched_whole(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "x" * 2500 + " TAILMARK")]})

    body = _search(_context(cases, tmp_path), pattern="tailmark")

    (item,) = body["items"]
    assert item["text"] == "x" * 2000
    assert body["warnings"] == ["W_EVIDENCE_TRUNCATED"]


@requires_rg
@pytest.mark.parametrize("level", ["evidence", "all"])
def test_a_call_is_recorded_as_an_evidence_search_without_the_pattern_or_the_glob(cases: Path, tmp_path: Path, level: str) -> None:
    """SRS-016: recorded at the default level too; ``args`` is an allowlist and ``path`` goes to ``relative_path``."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})
    context = _context(cases, tmp_path)
    context.mcp_config.mcp.access_log.level = level

    ok(
        context,
        "search_strings",
        {
            "case_id": "IR-1",
            "host_id": "WS01",
            "artifact_id": "mem-001",
            "pattern": "needle",
            "path": "mem.raw",
            "glob": "*.raw",
            "regex": True,
            "offset_from": 0,
        },
    )

    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        conn.row_factory = sqlite3.Row
        (entry,) = conn.execute("SELECT * FROM access_entries").fetchall()
    assert entry["event_type"] == "evidence_search"
    assert entry["requested_scope"] == "artifact"
    assert entry["relative_path"] == "mem.raw"
    assert entry["result_count"] == 1
    assert json.loads(entry["args"]) == {"regex": True, "offset_from": 0, "continued": False}
    assert "needle" not in entry["args"]
    assert "*.raw" not in entry["args"]


# --- BST-017: a range without a pattern ---------------------------------------------------------------


def _range_case(cases: Path) -> list[Line]:
    case_dir = _case(cases)
    lines: list[Line] = [(offset, "ASCII" if offset % 20 else "UTF16LE", f"str{offset}") for offset in range(0, 200, 10)]
    _store(case_dir, "WS01", "mem-001", {"mem.raw": lines, "pagefile.sys": [(5, "ASCII", "page")]})
    return lines


@pytest.mark.parametrize(
    ("low", "high"),
    [(50, 80), (55, 85), (0, 0), (0, 9), (190, 10_000), (191, 10_000), (10_000, 20_000), (95, 95), (100, 100), (0, 190)],
)
def test_a_range_returns_every_line_in_it_with_both_ends_included_and_needs_no_ripgrep(cases: Path, tmp_path: Path, low: int, high: int) -> None:
    lines = _range_case(cases)
    context = _context(cases, tmp_path, rg=False)

    items = _drain(context, artifact_id="mem-001", path="mem.raw", offset_from=low, offset_to=high, limit=3)

    assert [item["offset"] for item in items] == [offset for offset, _e, _s in lines if low <= offset <= high]
    assert all(item["path"] == "mem.raw" for item in items)


def test_a_range_pages_with_a_cursor(cases: Path, tmp_path: Path) -> None:
    lines = _range_case(cases)
    context = _context(cases, tmp_path, rg=False)
    range_ = {"artifact_id": "mem-001", "path": "mem.raw", "offset_from": 0, "offset_to": 190}

    first = _search(context, **range_, limit=4)

    expected = [offset for offset, _e, _s in lines]
    assert [item["offset"] for item in first["items"]] == expected[:4]
    assert first["page"]["next_cursor"] is not None
    rest = _search(context, **range_, limit=100, cursor=first["page"]["next_cursor"])
    assert [item["offset"] for item in rest["items"]] == expected[4:]
    assert rest["page"]["next_cursor"] is None


@requires_rg
def test_a_pattern_is_matched_only_inside_the_range_and_over_the_cursors_continuation(cases: Path, tmp_path: Path) -> None:
    lines = _range_case(cases)
    context = _context(cases, tmp_path)

    items = _drain(context, pattern="str1", artifact_id="mem-001", path="mem.raw", offset_from=100, offset_to=150, limit=2)

    assert [item["offset"] for item in items] == [offset for offset, _e, string in lines if "str1" in string and 100 <= offset <= 150]


# --- BST-018: stopping, the deadline, and no ripgrep --------------------------------------------------


def _stand_in(tmp_path: Path, body: str, *, question: str | None = None) -> Path:
    """An executable that stands for ripgrep: ``body`` is Python run with ``sys.argv`` and the lines of its standard input available.

    It answers the question whether the pattern is in the encoding names the way ripgrep does (``-F -i -q``), unless ``question``
    (Python run for that question) says otherwise.
    """
    script = tmp_path / "fake-rg"
    answer = question or ("    pattern = sys.argv[sys.argv.index('-e') + 1].lower()\n    sys.exit(0 if pattern in sys.stdin.read().lower() else 1)\n")
    asked = f"if '-q' in sys.argv:\n{answer if answer.endswith(chr(10)) else answer + chr(10)}"
    script.write_text(f"#!{sys.executable}\nimport sys, time, os\n{asked}{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for ripgrep is a script with a shebang line")


def _argv_of(cases: Path, tmp_path: Path, **arguments: Any) -> list[str]:  # noqa: ANN401 -- the tool's own arguments
    """The arguments ripgrep was started with for one search (not the question asked of it before)."""
    record = tmp_path / "argv.json"
    record.unlink(missing_ok=True)
    fake = _stand_in(tmp_path, f"open({str(record)!r}, 'w').write(__import__('json').dumps(sys.argv[1:]))")
    _search(_context(cases, tmp_path, rg=fake), **arguments)
    return json.loads(record.read_text(encoding="utf-8"))


_OPTIONS = ["--no-config", "-a", "-b", "--crlf", "--no-filename", "--no-heading", "--color", "never", "--line-buffered"]


@posix_only
def test_a_pattern_that_cannot_be_in_the_other_fields_is_searched_as_a_fixed_string_and_never_through_a_shell(cases: Path, tmp_path: Path) -> None:
    """BST-011, ADR-0088: the fast call."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})

    argv = _argv_of(cases, tmp_path, pattern="a.b $(x)")

    assert argv[: len(_OPTIONS)] == _OPTIONS
    assert argv[len(_OPTIONS) : len(_OPTIONS) + 4] == ["-i", "-F", "-e", "a.b $(x)"]
    assert argv[-1].endswith(".tsv"), "the whole TSV is given as a path"


@posix_only
@pytest.mark.parametrize("pattern", ["000123", "12345678901234567890", "ascii", "UTF16", "Utf16LE", "ASCII"])
def test_a_pattern_that_could_be_in_the_offset_or_the_encoding_fixes_the_shape_of_the_line(cases: Path, tmp_path: Path, pattern: str) -> None:
    """BST-011, ADR-0088: the slow call, with the expression, for digits only and for what ripgrep finds in ASCII and UTF16LE."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})

    argv = _argv_of(cases, tmp_path, pattern=pattern)

    assert argv[: len(_OPTIONS)] == _OPTIONS
    assert argv[len(_OPTIONS) : len(_OPTIONS) + 2] == ["-i", "-e"]
    assert "-F" not in argv
    assert argv[argv.index("-e") + 1] == rf"^[0-9]{{20}}\t[^\t]+\t.*{pattern}"


@posix_only
def test_the_search_stops_ripgrep_at_the_next_hit_after_the_limit(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n, "ASCII", "needle") for n in range(5)]})
    pidfile = tmp_path / "pid"
    # Three hits and then silence: the tool has limit + 1 of them and must not wait for ripgrep to end.
    fake = _stand_in(
        tmp_path,
        f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        "for n in range(3):\n"
        "    sys.stdout.write('%d:%020d\\tASCII\\tneedle\\n' % (n * 36, n)); sys.stdout.flush()\n"
        "time.sleep(60)",
    )

    body = _search(_context(cases, tmp_path, rg=fake, timeout=20), pattern="needle", limit=2)

    assert [item["offset"] for item in body["items"]] == [0, 1]
    assert body["page"]["next_cursor"] is not None
    pid = int(pidfile.read_text(encoding="utf-8"))
    assert not _alive(pid), "ripgrep was left running"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@posix_only
def test_a_search_over_its_deadline_is_stopped_and_reports_what_was_read(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})
    pidfile = tmp_path / "pid"
    fake = _stand_in(tmp_path, f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)")

    body = error(_context(cases, tmp_path, rg=fake, timeout=5), "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "needle"})

    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"
    assert {"timeout_seconds", "scanned_bytes", "matches_found"} <= set(body["details"])
    assert body["details"]["matches_found"] == 0
    assert not _alive(int(pidfile.read_text(encoding="utf-8")))


def test_a_pattern_without_ripgrep_is_refused_and_a_range_is_not(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})

    for context in (_context(cases, tmp_path, rg=False), _context(cases, tmp_path, rg=tmp_path / "missing-rg")):
        body = error(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "needle"})
        assert body["error_code"] == "E_QUERY_TOOL_UNAVAILABLE"
        assert body["details"]["tool"] == "rg"
        assert len(_search(context, artifact_id="mem-001", path="mem.raw", offset_from=0, offset_to=9)["items"]) == 1


@posix_only
def test_an_unavailable_ripgrep_is_recorded_as_such_at_level_all(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})
    context = _context(cases, tmp_path, rg=False)
    context.mcp_config.mcp.access_log.level = "all"

    error(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "needle"})

    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        assert conn.execute("SELECT error_code, failure_phase FROM access_entries").fetchall() == [("E_QUERY_TOOL_UNAVAILABLE", "tool_unavailable")]


def test_the_timeout_and_the_missing_tool_are_codes_of_the_error_model() -> None:
    text = (REPO / "docs" / "mcp" / "03-error-model.md").read_text(encoding="utf-8")
    assert re.search(r"`E_EVIDENCE_SEARCH_TIMEOUT`", text)
    assert re.search(r"`E_QUERY_TOOL_UNAVAILABLE`", text)


# --- failures of the read itself ----------------------------------------------------------------------


def _with_position(cursor: str, position: list[Any]) -> str:
    """The cursor with another keyset position: what a caller who edits a cursor sends."""
    raw = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("utf-8"))
    raw["position"] = position
    return base64.urlsafe_b64encode(json.dumps(raw, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")


@pytest.mark.parametrize("byte", [1, 7, 10**9])
@pytest.mark.parametrize("mode", ["range", "pattern"])
def test_a_cursor_whose_byte_position_is_not_a_line_start_of_its_tsv_is_refused(cases: Path, tmp_path: Path, mode: str, byte: int) -> None:
    """An edited cursor is another valid request or ``E_QUERY_CURSOR_INVALID``, never an internal failure."""
    if mode == "pattern" and RG is None:
        pytest.skip("ripgrep is not installed")
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n * 10, "ASCII", f"needle {n}") for n in range(10)]})
    context = _context(cases, tmp_path, rg=mode == "pattern")
    arguments: dict[str, Any] = (
        {"pattern": "needle"} if mode == "pattern" else {"artifact_id": "mem-001", "path": "mem.raw", "offset_from": 0, "offset_to": 99}
    )
    cursor = _search(context, **arguments, limit=2)["page"]["next_cursor"]
    assert cursor is not None
    key = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("utf-8"))["position"][:3]

    body = error(
        context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", **arguments, "limit": 2, "cursor": _with_position(cursor, [*key, byte])}
    )

    assert body["error_code"] == "E_QUERY_CURSOR_INVALID"


@requires_rg
@pytest.mark.parametrize("failure", ["open", "read"])
def test_a_tsv_that_cannot_be_read_for_ripgrep_is_a_failure_and_never_a_short_answer(
    cases: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """The slice of a TSV goes to ripgrep's standard input by a thread; ripgrep would report no match for the rest of a TSV that ended early."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n * 10, "ASCII", f"needle {n} " + "x" * 40) for n in range(50)]})
    context = _context(cases, tmp_path)
    real_open = Path.open

    class Flaky:
        def __init__(self, handle: Any) -> None:  # noqa: ANN401 -- a file object
            self._handle, self._reads = handle, 0

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            self._handle.close()

        def seek(self, position: int) -> int:
            return self._handle.seek(position)

        def read(self, size: int) -> bytes:
            self._reads += 1
            if self._reads > 1:
                msg = "simulated disk error"
                raise OSError(msg)
            return self._handle.read(size)

    def opener(self: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- Path.open's own signature
        if self.suffix == ".tsv" and threading.current_thread().name == FEED_THREAD:
            if failure == "open":
                msg = "simulated open failure"
                raise OSError(msg)
            return Flaky(real_open(self, *args, **kwargs))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opener)
    monkeypatch.setattr("atoami.mcp.search_strings._FEED_CHUNK", 64)

    # A range makes it a slice, which is fed through standard input.
    body = error(
        context,
        "search_strings",
        {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw", "pattern": "needle", "offset_from": 10, "offset_to": 400},
    )

    assert body["error_code"] == "E_INTERNAL"
    assert "could not be read" in body["message"]


def test_the_deadline_also_bounds_the_lookup_of_a_range(cases: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A range that turns out empty ends the search without a line read or ripgrep run; it still answers to the deadline."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n * 10, "ASCII", f"s{n}") for n in range(20)]})
    real = search_module.seek_offset

    def slow(*args: Any, **kwargs: Any) -> int:  # noqa: ANN401 -- seek_offset's own signature
        time.sleep(0.05)
        return real(*args, **kwargs)

    monkeypatch.setattr(search_module, "seek_offset", slow)

    body = error(
        _context(cases, tmp_path, rg=False, timeout=0.01),
        "search_strings",
        {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "path": "mem.raw", "offset_from": 10_000, "offset_to": 20_000},
    )

    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"


# --- BST-011: both calls of ripgrep give the answer a scan of the strings gives (ADR-0088) -----------------


def _budget(seconds: float = 30.0) -> search_module._Budget:  # noqa: SLF001
    return search_module._Budget(deadline=time.monotonic() + seconds, timeout_seconds=seconds)  # noqa: SLF001


def _spy_on_ripgrep(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every ripgrep process the tool starts for the search (the question about the encoding names is not one)."""
    started: list[list[str]] = []
    real = search_module.subprocess.Popen

    def popen(command: list[str], *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- Popen's own signature
        if "-q" not in command:
            started.append(list(command))
        return real(command, *args, **kwargs)

    patch_subprocess(monkeypatch, search_module, "Popen", popen)
    return started


@requires_rg
def test_a_pattern_in_the_offset_or_encoding_fields_is_found_only_in_the_string_by_either_call(
    cases: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The words ``ascii`` and ``utf16`` and digit runs are in every line's other fields; only the string may match."""
    case_dir = _case(cases)
    lines: list[Line] = [
        (10000, "ASCII", "plain text"),
        (20000, "UTF16LE", "an ascii armor and 000 digits"),
        (30000, "ASCII", "UTF16 is a name"),
        (40000, "UTF16LE", "10000 in the string"),
        (50000, "ASCII", "Ascii again"),
        (60000, "UTF16LE", "nothing here"),
        (70000, "ASCII", "needle fixed"),
    ]
    _store(case_dir, "WS01", "mem-001", {"mem.raw": lines})
    context = _context(cases, tmp_path)
    started = _spy_on_ripgrep(monkeypatch)

    cases_and_calls = {
        # pattern: slow call (the expression), or the fast fixed-string call
        "ascii": True,
        "utf16": True,
        "ASCII": True,
        "00000": True,
        "10000": True,
        "000 d": False,
        "needle": False,
        "plain": False,
        "armor": False,
    }
    for pattern, slow in cases_and_calls.items():
        started.clear()
        found = [(item["offset"], item["text"]) for item in _drain(context, pattern=pattern)]
        expected = [(offset, string) for offset, _encoding, string in lines if pattern.lower() in string.lower()]
        assert found == expected, pattern
        command = started[0]
        assert ("-F" not in command) is slow, pattern


@pytest.mark.skipif(RG is None, reason="ripgrep is not installed")
def test_whether_a_pattern_can_be_in_another_field_is_decided_by_ripgrep_itself() -> None:
    assert RG is not None
    may = search_module._may_be_in_other_fields  # noqa: SLF001 -- the decision itself
    for pattern in ("000", "1234567890", "ASC", "utf", "16le", "F16", "Cii", "ii"):
        assert may(RG, pattern, ignore_case=True, budget=_budget()) is True, pattern
    for pattern in ("needle", "193a1820-d9ac-4997", "wudfhost", "ログオン", "0a0", "a.b"):
        assert may(RG, pattern, ignore_case=True, budget=_budget()) is False, pattern


def test_a_decision_that_cannot_be_made_takes_the_slow_call_that_is_always_right(tmp_path: Path) -> None:
    """Ripgrep that cannot be started to answer the question is not a reason to search as a fixed string."""
    assert search_module._may_be_in_other_fields(tmp_path / "missing-rg", "needle", ignore_case=True, budget=_budget()) is True  # noqa: SLF001


@posix_only
def test_the_question_about_the_encoding_names_answers_to_the_search_deadline(cases: Path, tmp_path: Path) -> None:
    """A question that hangs is stopped at the deadline, and the search fails with the timeout instead of searching on."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "needle")]})
    pidfile, searched = tmp_path / "pid", tmp_path / "searched"
    fake = _stand_in(
        tmp_path,
        f"open({str(searched)!r}, 'w').write('the search itself was started')",
        question=f"    open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n    time.sleep(60)\n",
    )

    started = time.monotonic()
    body = error(_context(cases, tmp_path, rg=fake, timeout=0.5), "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "needle"})

    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"
    assert time.monotonic() - started < 5, "the question was waited for as long as its own limit"
    assert not searched.exists(), "the search went on after the deadline"
    assert not _alive(int(pidfile.read_text(encoding="utf-8")))


# --- SRS-008 to SRS-010, SRS-012: the contract shared by the readings of a file -----------------------


@requires_rg
def test_a_regular_expression_is_matched_in_the_string_field_only(cases: Path, tmp_path: Path) -> None:
    """SRS-008: ``$`` is the end of the string, ``^`` the start of the line, and the offset and encoding are not searched."""
    case_dir = _case(cases)
    lines: list[Line] = [(1000, "ASCII", "foo"), (2000, "UTF16LE", "a foo b"), (3000, "ASCII", "bar foo"), (4000, "ASCII", "ascii 123456 digits")]
    _store(case_dir, "WS01", "mem-001", {"mem.raw": lines}, eol=["\n", "\r\n", "\n", "\r\n"])
    context = _context(cases, tmp_path)

    def found(pattern: str, **extra: Any) -> list[int]:  # noqa: ANN401 -- the tool's own filters
        return [item["offset"] for item in _drain(context, pattern=pattern, regex=True, **extra)]

    assert found("foo$") == [1000, 3000]
    assert found("^foo") == []
    assert found("[0-9]{3}") == [4000]
    assert found("ASCII") == [4000]
    assert found("ASCII", ignore_case=False) == []
    assert found("A FOO|bar") == [2000, 3000]
    assert found("a foo b", ignore_case=False) == [2000]
    assert found("A FOO B", ignore_case=False) == []


@requires_rg
@pytest.mark.parametrize("pattern", ["(?=a)b", "(a)\\1", "(unclosed", "foo)|(?:ASCII"])
def test_a_regular_expression_ripgrep_cannot_compile_is_refused_without_repeating_it(cases: Path, tmp_path: Path, pattern: str) -> None:
    """SRS-010."""
    _case(cases)

    body = error(_context(cases, tmp_path), "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": pattern, "regex": True})

    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["field"] == "pattern"
    assert body["details"]["regex_error"]
    assert pattern not in json.dumps(body, ensure_ascii=False)


@requires_rg
def test_a_literal_that_is_not_ascii_warns_once_when_a_tsv_was_read_and_a_regex_does_not(cases: Path, tmp_path: Path) -> None:
    """SRS-009."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "ascii only")]})
    _store(case_dir, "WS01", "mem-002", {"mem.raw": [(1, "ASCII", "ascii only")]})
    context = _context(cases, tmp_path)

    literal = _search(context, pattern="ログオン")
    assert (literal["items"], literal["warnings"]) == ([], ["W_EVIDENCE_SEARCH_MEMORY_ASCII_ONLY"])
    assert _search(context, pattern="ログオン", regex=True)["warnings"] == []
    empty = _search(context, host_id="WS02", pattern="ログオン")
    assert empty["warnings"] == []  # WS02 has no TSV: nothing was read, so nothing was missed


@requires_rg
def test_a_cursor_is_refused_when_the_artifacts_it_covered_changed(cases: Path, tmp_path: Path) -> None:
    """SRS-012: adding or removing an artifact, or losing its files, moves the target set the cursor is bound to."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n, "ASCII", f"needle {n}") for n in range(6)]})
    context = _context(cases, tmp_path)
    cursor = _search(context, pattern="needle", limit=2)["page"]["next_cursor"]
    assert cursor is not None

    # Another artifact of the host is registered after the cursor was issued.
    manifest = (case_dir / "case.yaml").read_text(encoding="utf-8")
    root = tmp_path / "evidence" / "WS01" / "mem-003"
    root.mkdir(parents=True)
    (case_dir / "case.yaml").write_text(
        manifest.replace(
            "artifacts:\n",
            f"artifacts:\n  - artifact_id: mem-003\n    type: memory_dir\n    path: {root}\n    sha256: '{'0' * 64}'\n    registered_at: '2026-01-01T00:00:00Z'\n",
            1,
        ),
        encoding="utf-8",
    )

    body = error(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "needle", "limit": 2, "cursor": cursor})

    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert body["details"]["reason"] == "targets_changed"
    assert len(_search(context, pattern="needle", limit=2)["items"]) == 2


@requires_rg
def test_the_context_and_the_limit_are_not_bound_by_a_cursor(cases: Path, tmp_path: Path) -> None:
    """SRS-012."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(n, "ASCII", f"needle {n}") for n in range(6)]})
    context = _context(cases, tmp_path)
    base = {"case_id": "IR-1", "host_id": "WS01", "pattern": "needle"}
    first = ok(context, "search_strings", {**base, "limit": 2, "context": 1})

    rest = ok(context, "search_strings", {**base, "limit": 4, "context": 9, "cursor": first["page"]["next_cursor"]})

    assert [item["offset"] for item in rest["items"]] == [2, 3, 4, 5]


@requires_rg
def test_artifacts_without_files_to_search_are_not_covered_unless_named(cases: Path, tmp_path: Path) -> None:
    """A disk image and an artifact whose files are gone are left out of a host-wide search; a named one that is gone is an error."""
    case_dir = write_case(
        cases,
        "IR-1",
        hosts=[_host(cases, "WS01", (("mem-001", "memory_dir"), ("img-001", "disk_image"), ("mem-gone", "memory_dir")))],
    )
    for artifact in ("mem-001", "img-001", "mem-gone"):
        _store(case_dir, "WS01", artifact, {"mem.raw": [(1, "ASCII", "needle")]})
    shutil.rmtree(tmp_path / "evidence" / "WS01" / "mem-gone")
    context = _context(cases, tmp_path)

    assert {item["artifact_id"] for item in _drain(context, pattern="needle")} == {"mem-001"}
    named = error(context, "search_strings", {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-gone", "pattern": "needle"})
    assert named["error_code"] == "E_EVIDENCE_NOT_FOUND"


@requires_rg
@pytest.mark.parametrize("pattern", ["(?x)a", "(?ix:a)", "(?-x)a", "(?i-x:a)", "[(?x)]", r"\(?x)", "a(?x:b #)"])
def test_the_x_flag_is_refused_wherever_it_appears(cases: Path, tmp_path: Path, pattern: str) -> None:
    """SRS-010: its ``#`` comments can hide a parenthesis, so the server does not try to follow them."""
    _case(cases)

    body = error(_context(cases, tmp_path), "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": pattern, "regex": True})

    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["regex_error"] == "x flag"


@requires_rg
@pytest.mark.parametrize("pattern", ["foo)|(?:ASCII", "a)|(b", "(a", "a)", "[a)]b)", "(?i)a)|(?:ASCII"])
def test_an_unpaired_group_is_refused(cases: Path, tmp_path: Path, pattern: str) -> None:
    """SRS-010: an extra ``)`` would end the wrapper's group and match outside the string field."""
    _case(cases)

    body = error(_context(cases, tmp_path), "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": pattern, "regex": True})

    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["field"] == "pattern"


@requires_rg
@pytest.mark.parametrize(
    ("pattern", "text"),
    [(r"f\(x\)", "f(x)"), ("f[(]x[)]", "f(x)"), ("[]()]x", ")x"), ("[^]()]x", "ax"), ("[[:alpha:]()]x", "(x"), ("(?i)F", "f"), ("(?P<n>f)x", "fx")],
)
def test_parentheses_that_pair_up_on_their_own_are_accepted(cases: Path, tmp_path: Path, pattern: str, text: str) -> None:
    """SRS-010: an escaped parenthesis, one in a class (also after ``]`` or ``^]``), flags and named groups."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", text), (2, "ASCII", "zzz")]})

    assert [item["offset"] for item in _drain(_context(cases, tmp_path), pattern=pattern, regex=True)] == [1]


@requires_rg
@pytest.mark.parametrize("pattern", ["123", "ASCII", "UTF", "utf16", "000"])
def test_a_pattern_found_in_the_offset_or_encoding_fields_is_searched_in_every_kind_of_file(cases: Path, tmp_path: Path, pattern: str) -> None:
    """SRS-001: a literal that makes the TSV search take the slow call is still searched in a text file and in a binary one."""
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1230, "ASCII", "a string with 123 ASCII UTF16 and 000 in it")]})
    root = tmp_path / "evidence" / "WS01" / "mem-001"
    (root / "b.bin").write_bytes(b"\x01\x00\x02\x00 has 123 ASCII UTF16 and 000 here \x01\x00\x02\x00")
    (root / "t.txt").write_text("text with 123 ASCII UTF16 and 000\n", encoding="utf-8")
    # The files were added after the artifact was registered with a hash of the directory as it was.
    import yaml  # noqa: PLC0415

    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    artifact = next(
        item for host in manifest["hosts"] for item in host["artifacts"] if item["artifact_id"] == "mem-001" and host["host_id"] == "WS01"
    )
    from atoami.core.case import _sha256_for_path  # noqa: PLC0415

    artifact["sha256"] = _sha256_for_path(root)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    items = _drain(_context(cases, tmp_path), pattern=pattern, artifact_id="mem-001")

    assert [(item["path"], item["kind"]) for item in items] == [("b.bin", "string"), ("mem.raw", "string"), ("t.txt", "line")]


@requires_rg
@pytest.mark.parametrize("raw", ["\n", "\r", "\x00"])
def test_a_regular_expression_with_a_raw_line_break_or_nul_is_refused_up_front(cases: Path, tmp_path: Path, raw: str) -> None:
    """SRS-010: refused as a parameter, never an internal failure (a NUL cannot even be an argument), and the pattern is not repeated."""
    _case(cases)
    pattern = f"abc{raw}def"

    body = error(_context(cases, tmp_path), "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": pattern, "regex": True})

    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["field"] == "pattern"
    assert "abc" not in json.dumps(body, ensure_ascii=False)


@requires_rg
def test_a_tab_in_a_regular_expression_is_accepted(cases: Path, tmp_path: Path) -> None:
    case_dir = _case(cases)
    _store(case_dir, "WS01", "mem-001", {"mem.raw": [(1, "ASCII", "a\tb"), (2, "ASCII", "a b")]})

    assert [item["offset"] for item in _drain(_context(cases, tmp_path), pattern="a\tb", regex=True)] == [1]
    assert [item["offset"] for item in _drain(_context(cases, tmp_path), pattern=r"a\tb", regex=True)] == [1]


@requires_rg
@pytest.mark.parametrize("escape", [r"\n", r"\r", r"\x0a", r"\x0d"])
def test_an_escaped_line_break_in_a_regular_expression_is_refused_by_ripgrep_as_a_parameter(cases: Path, tmp_path: Path, escape: str) -> None:
    """ripgrep matches a line at a time with ``\\r\\n`` as its end, so no expression can hold a line break, escaped or not."""
    _case(cases)

    body = error(_context(cases, tmp_path), "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": f"abc{escape}def", "regex": True})

    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["regex_error"]


# --- SRS-021: scanned_string_bytes ---------------------------------------------------------------------


def _tsv_bytes_of(case_dir: Path, host: str, artifact: str) -> dict[str, int]:
    """The size of every strings TSV of a store, by the name of the file it came from."""
    store = case_dir / host / artifact / CAPABILITY
    sizes = {path.name: path.stat().st_size for path in sorted((store / "raw" / "pstrings").iterdir())}
    return {name.split("-", 1)[1].split(".")[0]: size for name, size in sizes.items()}


def _add_text(cases: Path, name: str, text: str) -> None:
    """A text file in WS01's mem-001, registered with the hash of the directory as it now is."""
    import yaml  # noqa: PLC0415

    from atoami.core.case import _sha256_for_path  # noqa: PLC0415

    root = cases.parent / "evidence" / "WS01" / "mem-001"
    (root / name).write_text(text, encoding="utf-8", newline="\n")  # the test counts these bytes
    manifest = yaml.safe_load((cases / "IR-1" / "case.yaml").read_text(encoding="utf-8"))
    host = next(item for item in manifest["hosts"] if item["host_id"] == "WS01")
    next(item for item in host["artifacts"] if item["artifact_id"] == "mem-001")["sha256"] = _sha256_for_path(root)
    (cases / "IR-1" / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def test_a_memory_search_reports_the_strings_it_was_responsible_for_apart_from_scanned_bytes(cases: Path, tmp_path: Path) -> None:
    """SRS-021: a pattern-less range over one TSV; text read directly is the other number's."""
    lines = _range_case(cases)
    case_dir = cases / "IR-1"
    _add_text(cases, "notes.txt", "a note\n")
    context = _context(cases, tmp_path, rg=False)

    body = _search(context, artifact_id="mem-001", path="mem.raw", offset_from=50, offset_to=80)

    expected = sum(len(f"{offset:020d}\t{'ASCII' if offset % 20 else 'UTF16LE'}\tstr{offset}\n") for offset, _e, _s in lines if 50 <= offset <= 80)
    assert (body["scanned_string_bytes"], body["scanned_bytes"]) == (expected, 0)
    assert _tsv_bytes_of(case_dir, "WS01", "mem-001")["mem"] > expected  # the range is smaller than the TSV


@requires_rg
def test_a_search_mixing_strings_and_text_files_counts_each_in_its_own_number(cases: Path, tmp_path: Path) -> None:
    """SRS-021."""
    _range_case(cases)
    case_dir = cases / "IR-1"
    note = "text that mentions str190\n"
    _add_text(cases, "notes.txt", note)
    context = _context(cases, tmp_path)

    body = _search(context, artifact_id="mem-001", pattern="str190", limit=50)

    assert {item["path"] for item in body["items"]} == {"mem.raw", "notes.txt"}
    assert body["scanned_bytes"] == len(note)
    sizes = _tsv_bytes_of(case_dir, "WS01", "mem-001")
    assert body["scanned_string_bytes"] == sizes["mem"] + sizes["pagefile"]


@requires_rg
@pytest.mark.parametrize("limit", [1, 2, 3, 7])
def test_the_pages_of_a_limited_search_add_up_to_the_one_page_value_of_the_strings(cases: Path, tmp_path: Path, limit: int) -> None:
    """SRS-021: the row read ahead to find the cursor belongs to the next page, so it is not counted twice."""
    _range_case(cases)
    context = _context(cases, tmp_path)
    query = {"artifact_id": "mem-001", "pattern": "str1"}
    whole = _search(context, **query, limit=100)

    totals: list[int] = []
    cursor = None
    for _ in range(100):
        body = _search(context, **query, limit=limit, **({"cursor": cursor} if cursor else {}))
        totals.append(body["scanned_string_bytes"])
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break

    assert len(totals) > 1
    assert sum(totals) == whole["scanned_string_bytes"] > 0


def test_the_pages_of_a_ranged_search_without_ripgrep_add_up_to_the_range(cases: Path, tmp_path: Path) -> None:
    """SRS-021: the same sum for a range read without a pattern, whatever the page size."""
    _range_case(cases)
    context = _context(cases, tmp_path, rg=False)
    query = {"artifact_id": "mem-001", "path": "mem.raw", "offset_from": 25, "offset_to": 175}
    whole = _search(context, **query, limit=100)["scanned_string_bytes"]

    for limit in (1, 4, 5):
        totals: list[int] = []
        cursor = None
        for _ in range(100):
            body = _search(context, **query, limit=limit, **({"cursor": cursor} if cursor else {}))
            totals.append(body["scanned_string_bytes"])
            cursor = body["page"]["next_cursor"]
            if cursor is None:
                break
        assert sum(totals) == whole, limit


@pytest.mark.parametrize("join_waits", [True, False], ids=["joined", "join_timed_out"])
def test_closing_early_raises_nothing_in_the_threads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, join_waits: bool) -> None:
    """A search stopped early may close before its threads have reached their read and write: neither may meet a closed file.

    Each thread is held until ``close`` joins it, which is the latest it can be scheduled, or, as when the bounded wait ran out,
    until after ``close`` has returned. A Python stand-in is enough for ripgrep: what is under test is how ``close`` ends things.
    """

    class HeldUntilJoined(threading.Thread):
        def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 -- Thread's own arguments
            super().__init__(*args, **kwargs)
            self._released = threading.Event()

        def run(self) -> None:
            self._released.wait(30)
            super().run()

        def join(self, timeout: float | None = None) -> None:
            if join_waits:
                self.release(timeout)

        def release(self, timeout: float | None = 30) -> None:
            self._released.set()
            super().join(timeout)

    raised: list[BaseException | None] = []
    monkeypatch.setattr(threading, "excepthook", lambda args: raised.append(args.exc_value))
    monkeypatch.setattr(search_module, "threading", SimpleNamespace(Thread=HeldUntilJoined, Timer=threading.Timer))
    tsv = tmp_path / "part.tsv"
    tsv.write_bytes(b"0123456789" * 2)
    budget = search_module._Budget(deadline=time.monotonic() + 30, timeout_seconds=30)  # noqa: SLF001
    target = search_module._Target("art-001", "part.bin", tsv, size=20)  # noqa: SLF001
    # A span that is not the whole file, so it is fed through standard input: both kinds of thread run.
    process = search_module._Ripgrep([sys.executable, "-c", "import time; time.sleep(30)"], target, (0, 10), budget)  # noqa: SLF001

    process.close()
    if not join_waits:
        for thread in process._threads:  # noqa: SLF001
            thread.release()

    assert not any(thread.is_alive() for thread in process._threads)  # noqa: SLF001
    assert raised == []
