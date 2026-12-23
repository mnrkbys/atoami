# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The text/binary verdict and range rounding of docs/mcp/06-evidence-access.md「テキストとバイナリの扱い」.

Each case is a sentence of that chapter: what makes a file text, which encodings win, and that the verdict never
depends on where the sampler happened to stop (14.8 EVID text rules).
"""

from __future__ import annotations

import pytest

from atoami.mcp import evidence_text as et
from atoami.mcp.evidence_text import Classification, adjust_text_range, classify, has_odd_length_tail


def _verdict(data: bytes) -> tuple[str, str | None]:
    result = classify(data[: et.SAMPLE_BYTES], len(data))
    return result.kind, result.charset


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"", ("text", "utf-8")),
        (b"hello\nworld\n", ("text", "utf-8")),
        ("日本語のログ\r\n".encode(), ("text", "utf-8")),
        ("日本語のログ\r\n".encode("cp932"), ("text", "cp932")),
        (b"\xef\xbb\xbfhello", ("text", "utf-8")),
        (b"\xff\xfe" + "hello".encode("utf-16le"), ("text", "utf-16le")),
        (b"\xfe\xff" + "hello".encode("utf-16be"), ("text", "utf-16be")),
        # The BOM is the only record of how an empty file was written: kept, not rounded to UTF-8.
        (b"\xff\xfe", ("text", "utf-16le")),
        (b"\xfe\xff", ("text", "utf-16be")),
        (b"\xef\xbb\xbf", ("text", "utf-8")),
        ("Windows event log text".encode("utf-16le"), ("text", "utf-16le")),
        ("Windows event log text".encode("utf-16be"), ("text", "utf-16be")),
    ],
)
def test_the_encoding_a_text_file_was_written_in_is_recognised(data: bytes, expected: tuple[str, str]) -> None:
    assert _verdict(data) == expected


def test_utf16_text_is_not_turned_into_binary_by_the_nul_bytes_it_naturally_contains() -> None:
    """The NUL check does not come first: ordinary UTF-16LE is full of NULs."""
    assert _verdict(b"\xff\xfe" + "dir C:\\Temp\r\n".encode("utf-16le")) == ("text", "utf-16le")


@pytest.mark.parametrize(
    "data",
    [
        bytes(range(256)),
        b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00",
        b"\x00" * 64,
        b"abc\x00def",
    ],
)
def test_binary_is_binary(data: bytes) -> None:
    assert _verdict(data)[0] == "binary"


def test_cp932_does_not_pass_off_binary_fragments_as_text() -> None:
    """CP932 reads almost any single byte; the five unassigned ones are let through, not read, and rule it out."""
    for byte in (0x80, 0xA0, 0xFD, 0xFE, 0xFF):
        assert _verdict(b"text before " + bytes([byte]) + b" and after")[0] == "binary", hex(byte)


def test_user_defined_characters_are_ordinary_cp932_text() -> None:
    gaiji = "外字".encode("cp932") + b"\xf0\x40" + "です".encode("cp932")
    assert _verdict(gaiji) == ("text", "cp932")


def test_a_one_byte_file_is_never_empty_text() -> None:
    """The lone byte would otherwise be in no text view at all: a candidate with nothing to judge is not established."""
    assert _verdict(b"A") == ("text", "utf-8")  # a real UTF-8 judgement on the byte itself
    assert _verdict(b"\x80")[0] == "binary"
    assert _verdict(b"\xe3")[0] == "binary"


@pytest.mark.parametrize("cut", range(1, 8))
def test_the_verdict_does_not_depend_on_where_the_sample_is_cut(cut: int) -> None:
    """An 8 KiB sample ends mid-character; that is the sampler's doing and must not make the file binary."""
    # Emoji are not ASCII-range, so UTF-16 of them is only recognisable by its BOM.
    for text, charset, bom in (
        ("あ" * 4000, et.UTF8, b""),
        ("あ" * 4000, et.CP932, b""),
        ("ab" * 6000, et.UTF16LE, b""),
        ("😀" * 3000, et.UTF16BE, b"\xfe\xff"),
    ):
        data = bom + text.encode(charset)
        full = classify(data[: et.SAMPLE_BYTES + cut], len(data))
        assert full.kind == "text", (charset, cut)
        assert full.charset == charset, (charset, cut)


def test_an_odd_length_utf16_file_is_text_and_reports_its_tail() -> None:
    data = b"\xff\xfe" + "partial".encode("utf-16le") + b"\x41"
    result = classify(data, len(data))
    assert (result.kind, result.charset) == ("text", et.UTF16LE)
    assert has_odd_length_tail(result, len(data))
    assert not has_odd_length_tail(result, len(data) - 1)
    assert not has_odd_length_tail(classify(b"abc", 3), 3)


# --- ranges --------------------------------------------------------------------------------


def _utf16(text: str) -> tuple[bytes, Classification]:
    data = b"\xff\xfe" + text.encode("utf-16le")
    return data, classify(data, len(data))


def test_a_range_in_a_byte_oriented_encoding_is_returned_as_asked() -> None:
    result = adjust_text_range(offset=2, length=5, size=20, classification=classify(b"x" * 20, 20))
    assert (result.offset, result.length, result.adjusted) == (2, 5, False)


def test_a_utf16_range_is_rounded_down_to_code_units_and_says_so() -> None:
    data, kind = _utf16("abcdef")
    aligned = adjust_text_range(offset=2, length=6, size=len(data), classification=kind)
    assert (aligned.offset, aligned.length, aligned.adjusted) == (2, 6, False)
    start = adjust_text_range(offset=3, length=6, size=len(data), classification=kind)
    assert (start.offset, start.length, start.adjusted) == (2, 6, True)
    end = adjust_text_range(offset=2, length=5, size=len(data), classification=kind)
    assert (end.offset, end.length, end.adjusted) == (2, 4, True)


def test_the_odd_last_byte_of_the_file_is_never_in_a_text_range() -> None:
    data, kind = _utf16("abc")
    data += b"\x41"
    result = adjust_text_range(offset=0, length=len(data), size=len(data), classification=classify(data, len(data)))
    assert result.offset + result.length == len(data) - 1
    assert result.adjusted


def test_a_range_that_ends_inside_a_surrogate_pair_stops_before_the_pair() -> None:
    data, kind = _utf16("a😀")  # a, high surrogate, low surrogate
    high_last = data[-4:-2]
    result = adjust_text_range(offset=0, length=len(data) - 2, size=len(data), classification=kind, read_unit=high_last)
    assert result.offset + result.length == len(data) - 4
    assert result.adjusted
