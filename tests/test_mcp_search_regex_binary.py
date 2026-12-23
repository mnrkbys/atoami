# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``search_strings`` with ``regex: true`` over the binary files of an artifact (docs/mcp/06-evidence-access.md「バイナリの正規表現」, ADR-0188, docs/design/14-quality-and-ops.md 14.60).

RXB-001 to RXB-013, RXB-016 to RXB-019 and RXB-021 to RXB-024. The files are real; ripgrep is the installed one (or ``ATOAMI_RG``) and these tests are skipped,
saying so, where there is none. A match is fenced by control bytes, which end the printable run the text of a hit is taken from, so an item's ``offset`` is
where the match starts and its ``text`` is the match.
"""

from __future__ import annotations

import base64
import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from atoami.mcp import search_strings as search_module
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case, installed_rg, with_rg
from tests.mcp_harness import error, ok

if TYPE_CHECKING:
    from pathlib import Path

ARTIFACT = "file_collection-001"
pytestmark = pytest.mark.skipif(installed_rg() is None, reason="ripgrep is not installed (setup-tools install --tool rg, or set ATOAMI_RG)")

#: A control byte before and after a match: the printable run of a hit stops there in UTF-8, and a UTF-16LE code unit ``01 00`` stops it in UTF-16LE.
F = b"\x01"

#: Control code units in UTF-16LE and bytes in UTF-8: a printable run of either charset ends at them.
FENCE = b"\x01\x00\x02\x00"


def _case(tmp_path: Path, files: dict[str, bytes | str]) -> Any:  # noqa: ANN401 -- the server's context
    context, _, _ = evidence_case(tmp_path, files)
    return with_rg(context, tmp_path)


def _search(server: Any, pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return ok(
        server, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": pattern, "regex": True, **arguments}
    )


def _drain(server: Any, pattern: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- see _search
    items: list[dict[str, Any]] = []
    cursor = None
    for _ in range(5000):
        body = _search(server, pattern, **arguments, **({"cursor": cursor} if cursor else {}))
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return items
    pytest.fail("paging did not terminate")


def _found(items: list[dict[str, Any]]) -> list[tuple[int, str]]:
    return [(item["offset"], item["text"]) for item in items]


def _rg_reference(file: Path, pattern: str, *, ignore_case: bool = True) -> list[tuple[int, bytes]]:
    """What ripgrep itself reports over the whole file in line mode: ``(offset, match)`` of each match of at least one byte."""
    rg = installed_rg()
    assert rg is not None
    command = [
        str(rg),
        "--no-config",
        "-a",
        "--encoding",
        "none",
        "-o",
        "-b",
        "--no-filename",
        *(["-i"] if ignore_case else []),
        "-e",
        pattern,
        str(file),
    ]
    out = subprocess.run(command, capture_output=True, check=False).stdout  # noqa: S603 -- argv list, a test
    found = []
    for raw in out.split(b"\n"):
        offset, _, matched = raw.partition(b":")
        if offset and matched:
            found.append((int(offset), matched))
    return found


# --- RXB-001, RXB-002, RXB-003: bytes, and how UTF-16LE is written --------------------------------------------------------------


def test_an_ascii_expression_finds_utf8_and_not_utf16le_and_the_zero_bytes_make_it_findable(tmp_path: Path) -> None:
    """RXB-002, RXB-003."""
    data = FENCE + b"see http://a.example/x now" + FENCE + "see http://b.example/y now".encode("utf-16-le") + FENCE + b"\x00" * 8
    context = _case(tmp_path, {"a.bin": data})

    plain = _search(context, r"https?://[a-z.]+/[a-z]")
    assert [item["text"] for item in plain["items"]] == ["see http://a.example/x now"]
    assert plain["items"][0]["encoding"] == "utf8"
    assert plain["warnings"] == []

    wide = _search(context, r"h\x00t\x00t\x00p\x00")
    assert [(item["encoding"], item["text"]) for item in wide["items"]] == [("utf16le", "see http://b.example/y now")]
    assert data[wide["items"][0]["offset"] :][: 2 * len("see http://b.example/y now")].decode("utf-16-le") == "see http://b.example/y now"

    listed = _search(context, r"(?:[ -~]\x00){6,}")
    assert [item["encoding"] for item in listed["items"]] == ["utf16le"]
    assert [item["text"] for item in _search(context, r"a.b")["items"] if item["encoding"] == "utf16le"] == []


def test_a_dot_matches_the_zero_bytes_of_utf16le(tmp_path: Path) -> None:
    """RXB-002: ``a.b`` matches ``61 00 62 00``; a run of ASCII literals does not."""
    data = F + b"a\x00b\x00" + F
    context = _case(tmp_path, {"a.bin": data})

    assert len(_search(context, "a.b")["items"]) == 1
    assert _search(context, "ab")["items"] == []


# --- RXB-004, RXB-005, RXB-006: writing bytes, the label, case ------------------------------------------------------------------


def test_bytes_are_written_with_a_byte_escape_and_the_dialect_is_the_text_one(tmp_path: Path) -> None:
    """RXB-004."""
    data = F + b"\x83\x41\x83\x42" + F + b"xx\xffyy" + F + "日本語 text".encode() + F
    context = _case(tmp_path, {"a.bin": data})

    cp932 = _search(context, r"(?-u:\x83\x41)")["items"]
    assert [(item["offset"], item["encoding"]) for item in cp932] == [(1, "utf8")]
    assert "\ufffd" in cp932[0]["text"]
    assert _found(_search(context, r"xx(?-u:\xff)yy")["items"])[0][0] == data.index(b"xx\xff")
    assert [item["text"] for item in _search(context, r"\p{L}+")["items"]][-1] == "日本語 text"
    assert _found(_search(context, "日本語")["items"])[0][1] == "日本語 text"
    # A class stops at an invalid byte: the match of ``x.*`` ends before ``ff``.
    stopped = _search(context, r"x.*y?")["items"]
    assert stopped[0]["offset"] == data.index(b"xx\xff")


@pytest.mark.parametrize(
    ("data", "label"),
    [
        pytest.param(b"\x80\x01" + "ab".encode("utf-16-le") + b"\x01\x80", "utf16le", id="four-bytes-odd-bytes-zero"),
        pytest.param(b"\x80\x01a\x00\x01\x80", "utf8", id="two-bytes"),
        pytest.param(b"\x80\x01a\x00b\x01c\x01\x80", "utf8", id="an-odd-byte-is-not-zero"),
        pytest.param(b"\x80\x01a\x00b\x00c\x01\x80", "utf8", id="odd-length"),
    ],
)
def test_the_label_is_read_from_the_matched_bytes_alone(tmp_path: Path, data: bytes, label: str) -> None:
    """RXB-005: the match is the bytes between the fences."""
    context = _case(tmp_path, {"a.bin": data})

    items = _search(context, r"(?s-u:[^\x01\x80]{2,})", ignore_case=False)["items"]

    assert items
    assert items[0]["encoding"] == label


def test_case_is_ignored_by_default_and_for_a_byte_escape_of_an_ascii_letter(tmp_path: Path) -> None:
    """RXB-006: ``-i`` also folds ``(?-u:\\x41)``; a byte beyond ASCII is not folded."""
    data = F + b"a" + F + b"A" + F + b"\xe9" + F + b"\xc9" + F
    context = _case(tmp_path, {"a.bin": data})

    assert [item["text"] for item in _search(context, r"(?-u:\x41)")["items"]] == ["a", "A"]
    assert [item["text"] for item in _search(context, r"(?-u:\x41)", ignore_case=False)["items"]] == ["A"]
    assert len(_search(context, r"(?-u:\xe9)")["items"]) == 1


# --- RXB-007, RXB-009: the unit is the line -----------------------------------------------------------------------------------


def test_a_match_does_not_cross_a_line_feed_and_the_line_anchors_hold(tmp_path: Path) -> None:
    """RXB-007."""
    data = b"xxA\nBxx" + b"\x00" + F + b"A\x00B" + F + b"\r\nAB" + F + b"\r\n" + F + b"xAB"
    context = _case(tmp_path, {"a.bin": data})

    across = _search(context, r"A(?s-u:.)B")["items"]
    assert [item["offset"] for item in across] == [data.index(b"A\x00B")]
    anchored = _search(context, r"^AB", ignore_case=False)["items"]
    assert [item["offset"] for item in anchored] == [data.index(b"\nAB") + 1]
    boundary = _search(context, r"\bAB", ignore_case=False)["items"]
    assert [item["offset"] for item in boundary] == [data.index(b"\nAB") + 1]
    # ``$`` is the end of a line (a ``\r`` before the line feed is a byte of the line): only the last ``xAB`` ends one.
    ending = _search(context, r"AB$", ignore_case=False)["items"]
    assert [item["offset"] for item in ending] == [data.rindex(b"xAB")]


def test_a_line_longer_than_a_part_is_cut_into_pieces_and_a_match_ends_at_the_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RXB-007: with parts of 16 bytes a line of 40 has pieces at 0, 16 and 32; ``^`` starts each piece and a match does not cross a cut."""
    monkeypatch.setattr(search_module, "PART_BYTES", 16)
    data = bytearray(F * 40)
    data[13:19] = b"needle"  # across the cut at 16
    data[24:30] = b"needle"  # inside the piece at 16..32
    data[0:1] = b"a"
    data[16:17] = b"d"  # the "d" of the needle across the cut
    data[32:33] = b"c"
    context = _case(tmp_path, {"a.bin": bytes(data)})

    assert [item["offset"] for item in _search(context, "needle", ignore_case=False)["items"]] == [24]
    assert len(_search(context, r"^[acd]", ignore_case=False)["items"]) == 3
    monkeypatch.setattr(search_module, "PART_BYTES", 1 << 20)
    whole = _search(context, "needle", ignore_case=False)["items"]
    assert sorted(item["offset"] for item in whole) == [13, 24]
    assert len(_search(context, r"^[acd]", ignore_case=False)["items"]) == 1


def test_a_match_of_no_bytes_is_not_a_hit(tmp_path: Path) -> None:
    """RXB-009."""
    context = _case(tmp_path, {"a.bin": b"ab\n\x00\x00cd" + F + b"ef"})

    items = _search(context, r"[a-z]*", ignore_case=False)["items"]

    assert [item["text"] for item in items] == ["ab", "cd", "ef"] or all(item["text"] for item in items)
    assert all(item["text"] for item in items)


# --- RXB-008, RXB-021: the result does not depend on parts, pages, limit or the cursor ----------------------------------------


def _random_lines(seed: int, size: int) -> bytes:
    import random  # noqa: PLC0415 -- a test's data

    rng = random.Random(seed)  # noqa: S311 -- not for security
    alphabet = [b"A", b"B", b"x", b"\n", b" ", b"\x01", b"\x00", b"a", b"b"]
    return b"".join(rng.choice(alphabet) for _ in range(size))


@pytest.mark.parametrize("pattern", [r"\bAB|A", r"^A", r"B$", r"A.{0,3}B", r"\b[ab]+\b"])
@pytest.mark.parametrize("part", [8, 64])
def test_the_pages_give_the_one_page_result_whatever_the_part_the_limit_and_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str, part: int
) -> None:
    """RXB-008, RXB-021: a resume reads the line again from its start and drops what the page before gave."""
    data = _random_lines(7, 150)
    context = _case(tmp_path, {"a.bin": data})
    monkeypatch.setattr(search_module, "PART_BYTES", part)
    reference = _search(context, pattern, limit=200)
    assert reference["page"]["next_cursor"] is None, "the sample must fit one page"

    for limit in (1, 3):
        assert _drain(context, pattern, limit=limit) == reference["items"], (pattern, part, limit)
    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 25
    assert _drain(context, pattern, limit=3) == reference["items"], (pattern, part, "budget")


def test_what_the_search_finds_is_what_ripgrep_finds_over_the_file_when_the_lines_are_short(tmp_path: Path) -> None:
    """RXB-008: ripgrep over the whole file in line mode and the search agree on where each match is (each match fenced, so its offset is its start)."""
    lines = [F + token + F for token in (b"alpha", b"beta", b"gamma", b"alpha\x02beta")]
    data = b"\n".join(lines) + b"\n" + b"\x00" * 20 + F + b"alpha" + F + F + b"beta" + F
    path = tmp_path / "ref.bin"
    path.write_bytes(data)
    context = _case(tmp_path / "case", {"a.bin": data})

    found = _drain(context, r"alpha|beta", limit=2)

    assert [(item["offset"], item["text"].encode()) for item in found] == _rg_reference(path, r"alpha|beta")


def test_a_page_that_ends_inside_a_line_resumes_at_the_start_of_that_line(tmp_path: Path) -> None:
    """RXB-021: the cursor holds the start of the line and the count of matches already given, and the matches are the same as with no cursor."""
    data = F + b"a" + F + b"a" + F + b"a" + F + b"a" + F + b"\n" + F + b"a" + F
    context = _case(tmp_path, {"a.bin": data})
    first = _search(context, "a", limit=2, ignore_case=False)

    assert [item["offset"] for item in first["items"]] == [1, 3]
    second = _search(context, "a", limit=2, ignore_case=False, cursor=first["page"]["next_cursor"])
    assert [item["offset"] for item in second["items"]] == [5, 7]
    third = _search(context, "a", limit=2, ignore_case=False, cursor=second["page"]["next_cursor"])
    assert [item["offset"] for item in third["items"]] == [11]
    assert third["page"]["next_cursor"] is None


# --- RXB-011, RXB-012: a range ----------------------------------------------------------------------------------------------


def test_a_range_starts_a_line_and_gives_the_matches_that_begin_in_it(tmp_path: Path) -> None:
    """RXB-011: the bytes before ``offset_from`` are not seen, so ``\\b`` and ``^`` work at its start; a match may end past ``offset_to``."""
    data = F + b"xAB" + F + b"AB" + F + b"\n" + F + b"AB" + F
    context = _case(tmp_path, {"a.bin": data})

    whole = [item["offset"] for item in _drain(context, r"\bAB", path="a.bin", ignore_case=False)]
    assert whole == [data.index(b"AB" + F + b"\n"), data.rindex(b"AB")]
    from_b = [item["offset"] for item in _drain(context, r"\bAB", path="a.bin", offset_from=2, offset_to=len(data), ignore_case=False)]
    assert len(from_b) == len(whole) + 1, "the range's start is a line's start: \\b holds at its first byte"
    inside = [item["offset"] for item in _drain(context, "AB", path="a.bin", offset_from=2, offset_to=2, ignore_case=False)]
    assert inside == [1], "the context of the match reaches back to the byte before the range"
    assert _drain(context, "AB", path="a.bin", offset_from=3, offset_to=3, ignore_case=False) == []
    assert _drain(context, "AB", path="a.bin", offset_from=0, offset_to=10_000, ignore_case=False)


def test_the_strings_of_a_range_are_read_with_an_expression(tmp_path: Path) -> None:
    """RXB-012."""
    data = b"\x00" * 10 + b"hello world" + FENCE + "wide text".encode("utf-16-le") + FENCE + b"\xff" * 4
    context = _case(tmp_path, {"d.bin": data})

    ascii_runs = _drain(context, r"[ -~]{6,}", path="d.bin", offset_from=0, offset_to=len(data))
    assert ascii_runs[0]["text"] == "hello world"
    wide_runs = _drain(context, r"(?:[ -~]\x00){6,}", path="d.bin", offset_from=0, offset_to=len(data))
    assert [(item["encoding"], item["text"]) for item in wide_runs] == [("utf16le", "wide text")]
    assert _drain(context, r"[ -~]{6,}", path="d.bin", offset_from=11, offset_to=len(data))[0]["text"]
    body = error(
        context,
        "search_strings",
        {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "path": "d.bin", "offset_from": 0, "offset_to": 5},
    )
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"


# --- RXB-018 (the budget) ---------------------------------------------------------------------------------------------------


def test_the_first_line_of_a_page_is_read_whole_beyond_the_budget_and_a_later_line_that_does_not_fit_ends_the_page(tmp_path: Path) -> None:
    """RXB-022: a budget of 1 still advances; a line is never cut."""
    data = b"aaa\nbbb\nccc\n"
    context = _case(tmp_path, {"a.bin": data})
    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 1

    first = _search(context, "[abc]+", ignore_case=False)

    assert [item["text"] for item in first["items"]] == ["aaa"]
    assert first["scanned_bytes"] == 4
    assert first["page"]["next_cursor"] is not None
    assert [item["text"] for item in _drain(context, "[abc]+", ignore_case=False)] == ["aaa", "bbb", "ccc"]


def test_a_regex_over_a_file_that_starts_like_a_bom_reads_the_bytes_of_the_file(tmp_path: Path) -> None:
    """RXB-010."""
    data = b"\xff\xfe" + b"\x00\xd8A\x00" + F  # a lone high surrogate: not UTF-16 text, so a binary file
    data += F + b"A\x00B\x00" + F + b"\x80\x81"
    context = _case(tmp_path, {"a.bin": data})

    assert _search(context, "AB", ignore_case=False)["items"] == []
    assert [item["encoding"] for item in _search(context, r"A\x00B\x00", ignore_case=False)["items"]] == ["utf16le"]


# --- RXB-018 and RXB-024 (what ADR-0188 removed) --------------------------------------------------------------------------


def test_the_result_has_no_skipped_binary_and_no_skip_warning_exists() -> None:
    """RXB-018: the unreleased contract keeps neither the key nor the code (the vocabulary check is ``tests/test_mcp_server.py``)."""
    assert "skipped_binary" not in search_module.SearchStringsResult.model_fields
    assert not hasattr(search_module, "W_BINARY_SKIPPED")


def test_a_cursor_with_a_position_of_another_shape_is_refused_like_any_malformed_cursor(tmp_path: Path) -> None:
    """RXB-024: no generation and no special reason; a four-element position (the shape before ADR-0188) is an undecodable cursor."""
    context = _case(tmp_path, {"a.bin": F + b"AB" + F + b"\n" + F + b"AB" + F})
    first = _search(context, "AB", ignore_case=False, limit=1)
    cursor = first["page"]["next_cursor"]
    assert cursor is not None
    payload = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    assert len(payload["position"]) == 5
    payload["position"] = payload["position"][:4]
    old = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).decode().rstrip("=")

    failure = error(
        context,
        "search_strings",
        {
            "case_id": CASE_ID,
            "host_id": HOST_ID,
            "artifact_id": ARTIFACT,
            "pattern": "AB",
            "regex": True,
            "ignore_case": False,
            "limit": 1,
            "cursor": old,
        },
    )

    assert failure["error_code"] == "E_QUERY_CURSOR_INVALID"
    assert failure["details"]["reason"] == "undecodable"
    assert len(_drain(context, "AB", ignore_case=False, limit=1)) == 2


# --- the findings of the first review ---------------------------------------------------------------------------------------


def test_offset_to_ends_the_last_part_at_the_line_that_holds_the_range_end(tmp_path: Path) -> None:
    """RXB-011/RXB-022: lines after the one holding ``offset_to`` are neither matched nor counted."""
    data = b"\x00a\n" + b"a\n" * 100
    context = _case(tmp_path, {"a.bin": data})

    body = _search(context, "a", ignore_case=False, path="a.bin", offset_to=1)

    assert [item["offset"] for item in body["items"]] == [1]
    assert body["scanned_bytes"] == 3
    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 20
    assert _search(context, "a", ignore_case=False, path="a.bin", offset_to=1)["scanned_bytes"] == 3


def test_a_page_that_ends_on_the_limit_counts_the_line_of_the_match_it_looked_ahead_to(tmp_path: Path) -> None:
    """RXB-022: the same long line is read again by each page and counted each time, whole."""
    line = b"\x00a\x00a\x00a\x00" + b"z" * 100 + b"\n"
    context = _case(tmp_path, {"a.bin": line})
    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 25
    scanned, cursor = [], None
    for _ in range(10):
        body = _search(context, "a", ignore_case=False, limit=1, **({"cursor": cursor} if cursor else {}))
        scanned.append(body["scanned_bytes"])
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break

    assert scanned == [len(line)] * 3


def test_a_long_match_is_held_cut_to_the_text_limit_and_says_so(tmp_path: Path) -> None:
    """RXB-009: a match of thousands of characters gives a text of 2000 and ``W_EVIDENCE_TRUNCATED``."""
    context = _case(tmp_path, {"a.bin": F + b"a" * 5000 + F})

    body = _search(context, "a+", ignore_case=False)

    assert len(body["items"][0]["text"]) == 2000
    assert "W_EVIDENCE_TRUNCATED" in body["warnings"]


# --- RXB-013, RXB-016, RXB-017: one dialect, the integrity check, the record, no ripgrep -----------------------------------


@pytest.mark.parametrize("pattern", ["(?x)a b", "(a", "a)", "(?=a)", r"(a)\1", "a\nb", "a\x00b", "a" * 257, r"a\r", r"a\n"])
def test_a_pattern_is_accepted_or_refused_alike_for_a_text_file_and_a_binary_file(tmp_path: Path, pattern: str) -> None:
    """RXB-013: the pattern is checked before any file is read, so the binary reading adds no dialect of its own."""
    text = _case(tmp_path / "text", {"a.txt": "AB\n"})
    binary = _case(tmp_path / "binary", {"a.bin": b"\x80\xff" + F + b"AB" + F})

    wrong = [error(context, "search_strings", _arguments(pattern)) for context in (text, binary)]

    assert wrong[0] == wrong[1]
    assert wrong[0]["error_code"] == "E_QUERY_INVALID_PARAM"


def _arguments(pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": pattern, "regex": True, **arguments}


def test_a_binary_file_changed_after_registration_is_refused_and_the_record_leaves_out_the_pattern(tmp_path: Path) -> None:
    """RXB-016: ``E_INPUT_HASH_MISMATCH`` and no earlier match; the access log has ``regex`` and not ``pattern``."""
    from tests.mcp_evidence_harness import access_entries  # noqa: PLC0415

    context, case_dir, root = evidence_case(tmp_path, {"a.bin": b"\x80\xff" + F + b"AB" + F})
    context = with_rg(context, tmp_path)
    ok(context, "search_strings", _arguments("AB"))
    (root / "a.bin").write_bytes(b"\x80\xff" + F + b"ABAB tampered" + F)

    body = error(context, "search_strings", _arguments("AB"))

    assert body["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert "items" not in body
    recorded = access_entries(case_dir)[0]
    assert recorded["event_type"] == "evidence_search"
    assert "regex" in recorded["args"]
    assert "AB" not in recorded["args"]


def test_without_ripgrep_a_regular_expression_over_a_binary_is_unavailable(tmp_path: Path) -> None:
    """RXB-017."""
    context, _, _ = evidence_case(tmp_path, {"a.bin": b"\x80\xff" + F + b"AB" + F})
    context = with_rg(context, tmp_path, tmp_path / "does-not-exist")

    body = error(context, "search_strings", _arguments("AB"))

    assert body["error_code"] == "E_QUERY_TOOL_UNAVAILABLE"
    assert body["details"]["tool"] == "rg"


# --- RXB-019, RXB-023: a dense long line ---------------------------------------------------------------------------------------


class _Outputs:
    """The lines ripgrep printed that the search read: a search that stops ripgrep at ``limit`` and the next match reads a few, not all of them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.count = 0
        real = search_module._Ripgrep.raw  # noqa: SLF001

        def raw(process: Any) -> Any:  # noqa: ANN401 -- the module's own type
            for line in real(process):
                self.count += 1
                yield line

        monkeypatch.setattr(search_module._Ripgrep, "raw", raw)  # noqa: SLF001


@pytest.mark.parametrize("size", [65_536, 8 << 20])
@pytest.mark.parametrize("limit", [1, 20])
def test_the_first_page_of_a_dense_line_stops_ripgrep_after_the_limit_and_the_next_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int, size: int
) -> None:
    """RXB-019: the page is ``limit`` hits and a cursor, from ``limit`` + 1 outputs of ripgrep, however many matches the line holds (8 MiB of ``a``: 8.4 million)."""
    context = _case(tmp_path, {"a.bin": b"\x00" + b"a" * size + b"\n"})
    outputs = _Outputs(monkeypatch)

    body = _search(context, "a", ignore_case=False, limit=limit)

    assert len(body["items"]) == limit
    assert body["page"]["next_cursor"] is not None
    assert outputs.count <= limit + 2


def test_zero_length_outputs_before_the_first_match_are_read_and_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RXB-019: ``A|x*`` prints an empty match at every position before the ``A``; none is a hit and ripgrep is stopped at the ``A``."""
    context = _case(tmp_path, {"a.bin": b"\x00" + b"B" * 65_536 + b"A" + F + b"A" + F})
    outputs = _Outputs(monkeypatch)

    body = _search(context, "A|x*", ignore_case=False, limit=1)

    assert len(body["items"]) == 1
    assert body["items"][0]["text"].endswith("A")
    assert body["page"]["next_cursor"] is not None
    assert outputs.count <= 65_536 + 5


def _cursor_after(context: Any, skipped: int) -> str:  # noqa: ANN401 -- the server's context
    """A cursor of the dense line as it is after a page that gave ``skipped`` of its matches (the first page's cursor with its count changed)."""
    cursor = _search(context, "a", ignore_case=False, limit=1)["page"]["next_cursor"]
    payload = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    payload["position"][4] = skipped
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).decode().rstrip("=")


def test_resuming_in_a_dense_line_costs_the_matches_already_given_and_the_deadline_bounds_it(tmp_path: Path) -> None:
    """RXB-023: within the deadline the next match comes back; past it the page is ``E_EVIDENCE_SEARCH_TIMEOUT`` with the line and the number skipped."""
    context = _case(tmp_path, {"a.bin": b"\x00" + b"a" * (8 << 20) + b"\n" + b"\x00b\n"})
    search_config = context.mcp_config.mcp.evidence_access.search

    cheap = _cursor_after(context, 60_000)
    resumed = _search(context, "a", ignore_case=False, limit=1, cursor=cheap)
    assert [item["kind"] for item in resumed["items"]] == ["string"]

    costly = _cursor_after(context, 8_000_000)
    search_config.timeout_seconds = 1
    failure = error(
        context,
        "search_strings",
        _arguments("a", ignore_case=False, limit=1, cursor=costly),
    )

    assert failure["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"
    assert failure["details"]["artifact_id"] == ARTIFACT
    assert failure["details"]["path"] == "a.bin"
    assert failure["details"]["offset"] == 0
    assert failure["details"]["skipped"] == 8_000_000
    assert "offset_from" in failure["message"]
    again = error(context, "search_strings", _arguments("a", ignore_case=False, limit=1, cursor=costly))
    assert again["details"] == failure["details"]

    search_config.timeout_seconds = 30
    past = _search(context, "a", ignore_case=False, limit=1, path="a.bin", offset_from=(8 << 20) + 3)
    assert past["items"] == []
