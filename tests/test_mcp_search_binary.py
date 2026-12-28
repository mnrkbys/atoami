# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``search_strings`` over the binary files of an artifact (docs/mcp/06-evidence-access.md「バイナリの直接走査」, SRS-003 to SRS-006, SRS-011, SRS-018).

The files are real; ripgrep is the installed one (or ``ATOAMI_RG``) and these tests are skipped, saying so, where there is none.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import pytest

from atoami.mcp import search_strings as search_module
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case, installed_rg, with_rg
from tests.mcp_harness import error, ok, with_client

if TYPE_CHECKING:
    from pathlib import Path

    from mcp import Client

ARTIFACT = "file_collection-001"
pytestmark = pytest.mark.skipif(installed_rg() is None, reason="ripgrep is not installed (setup-tools install --tool rg, or set ATOAMI_RG)")

#: Control bytes around a find: they end the printable run the text is taken from in every charset (as UTF-16LE they are U+0001 and U+0002),
#: keep text on an even byte, and make the file binary.
FENCE = b"\x01\x00\x02\x00"


def _case(tmp_path: Path, files: dict[str, bytes | str]) -> Any:  # noqa: ANN401 -- the server's context
    context, _, _ = evidence_case(tmp_path, files)
    return with_rg(context, tmp_path)


def _search(server: Any, pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return ok(server, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": pattern, **arguments})


def _drain(server: Any, pattern: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- see _search
    """Every page of a search, asked over one client session.

    A session per page would start an event loop per page, and on Windows each loop opens a loopback socket pair: enough of them
    in a short time can fail with WinError 10055.
    """
    asked = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": pattern, **arguments}

    async def pages(client: Client) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor = None
        for _ in range(1000):
            result = await client.call_tool("search_strings", {**asked, **({"cursor": cursor} if cursor else {})})
            assert not result.is_error, result.structured_content
            body = result.structured_content
            assert body is not None
            items += body["items"]
            cursor = body["page"]["next_cursor"]
            if cursor is None:
                return items
        pytest.fail("paging did not terminate")

    return with_client(server, pages)


def test_ascii_is_found_as_utf8_and_as_utf16le_with_the_printable_text_around_it(tmp_path: Path) -> None:
    """SRS-003."""
    data = FENCE + b"say needle now" + FENCE + "see needle too".encode("utf-16le") + FENCE
    context = _case(tmp_path, {"a.bin": data})

    body = _search(context, "needle")

    assert body["warnings"] == []
    assert body["scanned_bytes"] == len(data)
    utf8, utf16 = body["items"]
    assert utf8 == {
        "kind": "string",
        "artifact_id": ARTIFACT,
        "path": "a.bin",
        "sha256": hashlib.sha256(data).hexdigest(),
        "offset": 4,
        "encoding": "utf8",
        "text": "say needle now",
    }
    assert (utf16["encoding"], utf16["text"], utf16["offset"]) == ("utf16le", "see needle too", data.index("see needle".encode("utf-16le")))
    assert utf16["offset"] % 2 == 0


def test_japanese_is_found_in_each_charset_and_what_a_charset_cannot_write_is_left_out(tmp_path: Path) -> None:
    """SRS-003."""
    word = "日本語"
    data = FENCE + word.encode("utf-8") + FENCE + word.encode("utf-16le") + FENCE + FENCE + word.encode("cp932") + FENCE
    context = _case(tmp_path, {"a.bin": data})

    items = _search(context, word)["items"]

    assert [(item["encoding"], item["text"]) for item in items] == [("utf8", word), ("utf16le", word), ("cp932", word)]
    assert [item["offset"] for item in items] == [4, 4 + 9 + 4, 4 + 9 + 4 + 6 + 8]
    emoji = FENCE + "😀 ok".encode() + FENCE + "😀 ok".encode("utf-16le") + FENCE
    other = _case(tmp_path / "other", {"e.bin": emoji})
    assert [item["encoding"] for item in _search(other, "😀 ok")["items"]] == ["utf8", "utf16le"]


def test_case_is_ignored_unless_asked_otherwise(tmp_path: Path) -> None:
    """SRS-004."""
    data = FENCE + b"NeEdLe" + FENCE + "nEEDLE".encode("utf-16le") + FENCE + FENCE + "Écran".encode() + FENCE + "écran".encode("utf-16le") + FENCE
    context = _case(tmp_path, {"a.bin": data})

    assert [item["encoding"] for item in _search(context, "needle")["items"]] == ["utf8", "utf16le"]
    assert _search(context, "needle", ignore_case=False)["items"] == []
    assert [item["text"] for item in _search(context, "NeEdLe", ignore_case=False)["items"]] == ["NeEdLe"]
    assert [item["encoding"] for item in _search(context, "écran")["items"]] == ["utf8", "utf16le"]
    assert [item["encoding"] for item in _search(context, "écran", ignore_case=False)["items"]] == ["utf16le"]


@pytest.mark.parametrize("chunk", [64, 70, 97])
def test_a_find_across_the_edge_of_a_part_is_reported_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int) -> None:
    """SRS-005: a find belongs to the part that holds its first byte, whatever the size of the parts."""
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", chunk)
    # Six bytes each with a byte between: before an edge, across it, right after it, ending on one, beginning on one.
    positions = [3, chunk - 10, chunk - 3, chunk + 4, 2 * chunk - 6, 3 * chunk, 4 * chunk - 12]
    data = bytearray(b"\x00" * (5 * chunk))
    for position in positions:
        data[position : position + 6] = b"needle"
    context = _case(tmp_path, {"a.bin": bytes(data)})

    items = _drain(context, "needle")

    assert sorted(item["offset"] for item in items) == sorted(positions)
    assert len(items) == len(positions)


def test_the_text_around_a_find_is_the_printable_run_up_to_a_hundred_characters_each_side(tmp_path: Path) -> None:
    """SRS-006."""
    long = b"a" * 150 + b"needle" + b"b" * 150
    short = b"\x01\x01ab\tcd needle ef\x7fgh\x00\x00"
    data = FENCE + long + FENCE + short
    context = _case(tmp_path, {"a.bin": data})

    first, second = _search(context, "needle")["items"]

    assert first["text"] == "a" * 100 + "needle" + "b" * 100
    assert first["offset"] == 4 + 50
    assert second["text"] == "ab\tcd needle ef"
    assert second["offset"] == data.index(b"ab\tcd")


def test_a_find_in_utf16_and_cp932_takes_its_text_in_that_charset(tmp_path: Path) -> None:
    """SRS-006: the offset is the start of the text in the file, so reading from it in the charset gives the text."""
    text16 = "前置き needle 後ろ"
    text932 = "前置き needle 後ろ"
    data = FENCE + text16.encode("utf-16le") + FENCE + FENCE + text932.encode("cp932") + FENCE
    context = _case(tmp_path, {"a.bin": data})

    items = _search(context, "前置き")["items"]

    by_encoding = {item["encoding"]: item for item in items}
    assert by_encoding["utf16le"]["text"] == text16
    assert by_encoding["cp932"]["text"] == text932
    assert by_encoding["utf16le"]["offset"] == 4
    assert data[by_encoding["utf16le"]["offset"] :][: len(text16) * 2].decode("utf-16le") == text16
    assert data[by_encoding["cp932"]["offset"] :][: len(text932.encode("cp932"))].decode("cp932") == text932


def test_a_range_gives_the_finds_that_begin_in_it(tmp_path: Path) -> None:
    """SRS-018: the end of a find may be outside the range; one byte before the start is not in it."""
    data = bytearray(b"\x00" * 60)
    for position in (10, 20, 30):
        data[position : position + 6] = b"needle"
    context = _case(tmp_path, {"a.bin": bytes(data)})

    def found(**range_: int) -> list[int]:
        return [item["offset"] for item in _drain(context, "needle", path="a.bin", **range_)]

    assert found(offset_from=0, offset_to=1000) == [10, 20, 30]
    assert found(offset_from=10, offset_to=20) == [10, 20]
    assert found(offset_from=11, offset_to=20) == [20]
    assert found(offset_from=10, offset_to=19) == [10]
    assert found(offset_from=21, offset_to=29) == []
    assert found(offset_from=30, offset_to=30) == [30]
    assert found(offset_from=11, offset_to=11) == []


def test_the_pages_of_a_small_budget_add_up_to_the_unbounded_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-011: the budget ends a page on a part of a binary file, and the cursor goes on from there; no find is lost or repeated."""
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", 50)
    blobs = {f"f{n}.bin": (b"\x00" * 30 + b"needle" + b"\x01" * 20) * 12 for n in range(3)}
    context = _case(tmp_path, blobs | {"t.txt": "needle in text\n"})
    reference = _search(context, "needle", limit=200)["items"]
    assert len(reference) == 3 * 12 + 1

    for budget in (40, 100, 333, 2000):
        context.mcp_config.mcp.evidence_access.search.max_scan_bytes = budget
        assert _drain(context, "needle") == reference, budget
        first = _search(context, "needle")
        assert first["scanned_bytes"] <= max(budget, 1) + 50


def test_a_changed_binary_file_is_not_searched(tmp_path: Path) -> None:
    """SRS-013."""
    context, _, root = evidence_case(tmp_path, {"a.bin": FENCE + b"needle" + FENCE})
    context = with_rg(context, tmp_path)
    (root / "a.bin").write_bytes(FENCE + b"tampered needle" + FENCE)

    body = error(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": "needle"})

    assert body["error_code"] == "E_INPUT_HASH_MISMATCH"


def test_a_regex_searches_the_binary_file_a_literal_searches(tmp_path: Path) -> None:
    """RXB-001: ADR-0188 -- no skip warning, no ``skipped_binary``."""
    context = _case(tmp_path, {"a.bin": FENCE + b"needle" + FENCE, "t.txt": "needle\n"})

    assert [item["path"] for item in _search(context, "needle")["items"]] == ["a.bin", "t.txt"]
    body = _search(context, "needle", regex=True)
    assert [item["path"] for item in body["items"]] == ["a.bin", "t.txt"]
    assert body["warnings"] == []
    assert "skipped_binary" not in body


@pytest.mark.parametrize("chunk", [4, 5, 7, 64])
def test_a_pattern_that_overlaps_itself_gives_the_same_finds_however_the_file_is_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int
) -> None:
    """SRS-005, SRS-011: ripgrep finds ``aaa`` in ``aaaaaaaaaaaa`` four times without overlap, from where it starts; parts and pages must not move that start."""
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", chunk)
    data = FENCE + b"a" * 12 + FENCE + b"b" + b"a" * 7 + FENCE
    context = _case(tmp_path, {"a.bin": data})
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", 1 << 20)
    reference = _search(context, "aaa", limit=200)["items"]
    assert len(reference) == 4 + 2
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", chunk)

    assert _drain(context, "aaa", limit=200) == reference
    for budget in (5, 9, 16, 1000):
        context.mcp_config.mcp.evidence_access.search.max_scan_bytes = budget
        assert _drain(context, "aaa") == reference, budget
        assert _drain(context, "aaa", limit=1) == reference, budget


@pytest.mark.parametrize(
    "code", [0xFFFF, 0xE743, 0xF197, 0x200B, 0xE0001, 0x0378], ids=["noncharacter", "private", "private2", "format", "tag", "unassigned"]
)
def test_a_character_of_a_c_category_ends_the_text_around_a_find(tmp_path: Path, code: int) -> None:
    """SRS-006: control, format, surrogate, private-use, unassigned and non-characters are not text, whatever the charset."""
    stop = chr(code)
    inner = f"ab{stop}cd needle ef{stop}gh"
    data = FENCE + inner.encode("utf-8") + FENCE + inner.encode("utf-16le") + FENCE
    context = _case(tmp_path, {"a.bin": data})

    items = _search(context, "needle")["items"]

    assert [(item["encoding"], item["text"]) for item in items] == [("utf8", "cd needle ef"), ("utf16le", "cd needle ef")]
    utf8, utf16 = items
    assert data[utf8["offset"] :].startswith(b"cd needle ef")
    assert data[utf16["offset"] :].startswith("cd needle ef".encode("utf-16le"))


def test_text_around_a_find_may_hold_a_tab_and_letters_of_any_script(tmp_path: Path) -> None:
    inner = "名前\tneedle\t値 ñ"
    data = FENCE + inner.encode("utf-16le") + FENCE
    context = _case(tmp_path, {"a.bin": data})

    assert [item["text"] for item in _search(context, "needle")["items"]] == [inner]


# --- ADR-0188: ripgrep does not convert a part that starts like a BOM (``--encoding none``) -----------------------------------


@pytest.mark.parametrize(
    "bom",
    [pytest.param(b"\xff\xfe", id="utf16le-bom"), pytest.param(b"\xfe\xff", id="utf16be-bom"), pytest.param(b"\xef\xbb\xbf", id="utf8-bom")],
)
def test_a_literal_is_found_at_the_bytes_of_the_file_when_it_starts_like_a_bom(tmp_path: Path, bom: bytes) -> None:
    """RXB-010: without ``--encoding none`` ripgrep reads ``ff fe 41 00 42 00`` as the text ``AB`` and the UTF-16LE form at 2 is missed."""
    data = bom + "needle here".encode("utf-16le") + b"\x01\x00\x02\x00" + b"\x00" * 16
    context = _case(tmp_path, {"a.bin": data})

    items = _search(context, "needle")["items"]

    # The text around a find reaches back over what is printable in the charset of the find, so the BOM's bytes may be part of it; the find itself
    # is at the bytes of the file and is the one hit.
    expected = data.index("needle".encode("utf-16le"))
    assert [item["encoding"] for item in items] == ["utf16le"]
    assert "needle here" in items[0]["text"]
    assert expected - 3 <= items[0]["offset"] <= expected


def test_the_batch_of_small_binaries_does_not_convert_a_file_that_starts_like_a_bom(tmp_path: Path) -> None:
    """RXB-010: the files read together by one ripgrep are read as bytes too."""
    data = b"\xff\xfe" + "needle".encode("utf-16le") + b"\x01\x00\x02\x00" + b"\x00" * 8
    plain = b"\x01\x00\x02\x00" + "needle".encode("utf-16le") + b"\x01\x00\x02\x00"
    context = _case(tmp_path, {"a.bin": data, "b.bin": plain})

    items = _search(context, "needle")["items"]

    assert [(item["path"], item["offset"], item["encoding"]) for item in items] == [("a.bin", 2, "utf16le"), ("b.bin", 4, "utf16le")]
