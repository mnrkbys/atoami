# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Is this file text, and in which encoding; which bytes a requested range really covers.

docs/mcp/06-evidence-access.md「テキストとバイナリの扱い」 is the contract. The point of every rule here is that
the answer must not depend on how much of the file was looked at or on which tool asked: a verdict that changes
with the sample length would make the same file readable one time and not the next, and a range that is silently
bent would make a caller who advances the offset skip evidence. So the sample is normalised before it is judged,
a candidate that normalises to nothing is never "established", and an adjustment of a range is always reported.

Nothing here parses a file format and no character-set detection library is used (the chapter forbids both).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SAMPLE_BYTES = 8192

UTF8, UTF16LE, UTF16BE, CP932 = "utf-8", "utf-16le", "utf-16be", "cp932"

#: Marker -> encoding. UTF-8 first: ``EF BB BF`` shares no prefix with the UTF-16 marks.
BOMS: tuple[tuple[bytes, str], ...] = ((b"\xef\xbb\xbf", UTF8), (b"\xff\xfe", UTF16LE), (b"\xfe\xff", UTF16BE))

#: Single bytes CP932 assigns no character to; Python's codec passes them through as non-characters, which is
#: "let through", not "read" (06章「未定義バイトの読み替え」). U+0080 is also a C1 control.
_CP932_PASSED_THROUGH = frozenset({"\u0080", "", "", "", ""})

#: Controls (C0 other than tab, line feed and carriage return, and C1) may be at most this share of the characters.
_MAX_CONTROL_SHARE = 0.01
_TEXT_C0 = frozenset("\t\n\r")


@dataclass(frozen=True, slots=True)
class Classification:
    """The verdict on a file: ``kind`` always, ``charset`` for text, and the marker bytes the body starts after."""

    kind: Literal["text", "binary"]
    charset: str | None
    bom_length: int = 0

    @property
    def is_text(self) -> bool:
        return self.kind == "text"


BINARY = Classification("binary", None)


def _trim_utf16(body: bytes) -> bytes:
    """Drop an odd last byte, then a last unit that is a lone high surrogate; the cut is the sampler's, not the file's."""
    if len(body) % 2:
        body = body[:-1]
    return body


def _trim_utf16_tail(body: bytes, *, little: bool) -> bytes:
    body = _trim_utf16(body)
    if len(body) >= 2:  # noqa: PLR2004 -- one code unit
        unit = int.from_bytes(body[-2:], "little" if little else "big")
        if 0xD800 <= unit <= 0xDBFF:  # noqa: PLR2004 -- the high-surrogate range
            body = body[:-2]
    return body


def trim_utf8(body: bytes) -> bytes:
    """Cut an incomplete multi-byte sequence at the end, back to its lead byte (at most three bytes)."""
    for back in range(1, min(4, len(body) + 1)):
        byte = body[-back]
        if byte < 0x80:  # noqa: PLR2004 -- ASCII: nothing is pending
            return body
        if byte >= 0xC0:  # noqa: PLR2004 -- a lead byte
            needed = 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4  # noqa: PLR2004 -- sequence lengths
            return body[:-back] if back < needed else body
    return body


def trim_cp932(body: bytes) -> bytes:
    """Cut a last byte that opens a two-byte character; the walk starts at the front because a trail byte can look like a lead."""
    index = 0
    while index < len(body):
        byte = body[index]
        if 0x81 <= byte <= 0x9F or 0xE0 <= byte <= 0xFC:  # noqa: PLR2004 -- CP932 lead bytes
            if index + 1 >= len(body):
                return body[:index]
            index += 2
        else:
            index += 1
    return body


def _looks_like_text(decoded: str) -> bool:
    """The decoded sample is text only if controls are rare; a decode that merely succeeded proves nothing."""
    if not decoded:
        return False
    controls = sum(1 for char in decoded if (char < " " and char not in _TEXT_C0) or "\u007f" <= char <= "\u009f")
    return controls / len(decoded) <= _MAX_CONTROL_SHARE


def _decodes_as_text(body: bytes, charset: str) -> bool:
    try:
        decoded = body.decode(charset)
    except UnicodeDecodeError:
        return False
    if charset == CP932 and any(char in _CP932_PASSED_THROUGH for char in decoded):
        return False
    return _looks_like_text(decoded)


def _nul_majority(body: bytes, *, little: bool) -> bool:
    """Whether NUL occupies most of the positions that carry the high byte of an ASCII-range character."""
    high = body[1::2] if little else body[0::2]
    return bool(high) and high.count(0) * 2 > len(high)


def _utf16_without_bom(body: bytes) -> str | None:
    """The charset the BOM-less sample is valid UTF-16 in (little endian wins a tie), or ``None``."""
    for little, charset in ((True, UTF16LE), (False, UTF16BE)):
        trimmed = _trim_utf16_tail(body, little=little)
        if len(trimmed) >= 2 and _nul_majority(trimmed, little=little) and _decodes_as_text(trimmed, charset):  # noqa: PLR2004
            return charset
    return None


def classify(sample: bytes, size: int) -> Classification:  # noqa: PLR0911 -- one return per rule of the chapter's decision order
    """Judge a file from the first ``min(8192, size)`` bytes; ``size`` is the whole file's length."""
    if size == 0:
        return Classification("text", UTF8)
    bom_length, bom_charset = next(((len(bom), charset) for bom, charset in BOMS if sample.startswith(bom)), (0, None))
    body = sample[bom_length:]
    if bom_charset is not None:
        if not body:
            # The marker is the only evidence of how an empty file was written; it is kept, not rounded to UTF-8.
            return Classification("text", bom_charset, bom_length)
        trimmed = _TRIMMERS[bom_charset](body)
        if trimmed and _decodes_as_text(trimmed, bom_charset):
            return Classification("text", bom_charset, bom_length)
        return BINARY
    if (charset := _utf16_without_bom(body)) is not None:
        return Classification("text", charset)
    if b"\x00" in body:
        return BINARY
    for charset in (UTF8, CP932):
        trimmed = _TRIMMERS[charset](body)
        # A candidate with nothing left to judge is not "an empty text": a one-byte file would otherwise be text
        # whose only byte appears in no text view.
        if trimmed and _decodes_as_text(trimmed, charset):
            return Classification("text", charset)
    return BINARY


def _trim_utf16le(body: bytes) -> bytes:
    return _trim_utf16_tail(body, little=True)


def _trim_utf16be(body: bytes) -> bytes:
    return _trim_utf16_tail(body, little=False)


_TRIMMERS = {UTF8: trim_utf8, UTF16LE: _trim_utf16le, UTF16BE: _trim_utf16be, CP932: trim_cp932}


def has_odd_length_tail(classification: Classification, size: int) -> bool:
    """A UTF-16 text file of odd length carries a byte no text view can ever show (``W_EVIDENCE_ODD_LENGTH_TAIL``)."""
    return classification.is_text and classification.charset in {UTF16LE, UTF16BE} and size % 2 == 1


# --- ranges ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextRange:
    """The bytes a text read will return, and whether that is less than was asked for."""

    offset: int
    length: int
    adjusted: bool


def adjust_text_range(*, offset: int, length: int, size: int, classification: Classification, read_unit: bytes | None = None) -> TextRange:
    """Round a requested byte range down to whole code units.

    Only ever downwards: bytes that were not asked for are not returned. ``read_unit`` is not needed for UTF-8 or
    CP932, whose boundaries are found by decoding; for UTF-16 the surrogate rule needs the last unit of the range,
    which the caller passes (the two bytes ending the range), or ``None`` when it is not available yet.
    """
    end = min(offset + length, size)
    start = min(offset, size)
    charset = classification.charset
    if charset not in {UTF16LE, UTF16BE}:
        return TextRange(start, end - start, adjusted=False)
    aligned_start = start - (start - classification.bom_length) % 2 if start > classification.bom_length else start
    aligned_end = end - (end - classification.bom_length) % 2 if end > classification.bom_length else end
    if size % 2 == 1 and aligned_end > size - 1:  # the file's own odd byte is never part of a text range
        aligned_end = size - 1
    if read_unit is not None and len(read_unit) == 2 and aligned_end > aligned_start:  # noqa: PLR2004 -- one code unit
        unit = int.from_bytes(read_unit, "little" if charset == UTF16LE else "big")
        if 0xD800 <= unit <= 0xDBFF:  # noqa: PLR2004 -- a high surrogate ends the range: its pair is outside it
            aligned_end -= 2
    aligned_end = max(aligned_end, aligned_start)
    return TextRange(aligned_start, aligned_end - aligned_start, adjusted=(aligned_start, aligned_end) != (start, end))
