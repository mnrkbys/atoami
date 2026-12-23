# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Searching a binary file for the bytes a literal is written as (docs/mcp/06-evidence-access.md「バイナリの直接走査」).

A file with no strings extracted from it that is not text (a hive, an EVTX, a SQLite database, an executable, a memory dump) is not
decoded: the literal is turned into its bytes in each charset a Windows artifact is likely to hold it in, ripgrep finds those bytes,
and the text around a find is read back from the file in the charset that matched. Nothing here parses a file format.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

#: The labels a hit carries, in the order they are tried when more than one matches at the same place.
UTF8, UTF16LE, CP932 = "utf8", "utf16le", "cp932"
_CODECS = {UTF8: "utf-8", UTF16LE: "utf-16-le", CP932: "cp932"}

#: How many characters of text are given on each side of a find.
CONTEXT_CHARS = 100


def _bytes_pattern(groups: list[list[bytes]]) -> str:
    """The expression for a sequence of characters, each written as one of several byte strings: ``\\xNN`` for every byte."""
    parts = []
    for variants in groups:
        escaped = ["".join(f"\\x{byte:02x}" for byte in variant) for variant in variants]
        parts.append(escaped[0] if len(escaped) == 1 else f"(?:{'|'.join(escaped)})")
    return "".join(parts)


def _variants(character: str, *, ignore_case: bool) -> list[str]:
    """The forms of ``character`` to look for: itself and, when case is ignored, its upper and lower case where each is one character."""
    forms = [character]
    if ignore_case:
        forms += [form for form in (character.lower(), character.upper()) if len(form) == 1 and form not in forms]
    return forms


@dataclass(frozen=True, slots=True)
class Needle:
    """A literal as the bytes it is written as, per charset."""

    #: Charset label -> the expression of its byte strings (``\\xNN`` escapes, no flags).
    expressions: dict[str, str]
    #: The longest byte string any charset can match: how far a find can reach past where it starts.
    longest: int

    @property
    def rg_expression(self) -> str:
        """One byte-wise expression for ripgrep: every charset as an alternative."""
        return "(?-u)" + "|".join(f"(?:{expression})" for expression in self.expressions.values())

    def match_at(self, data: bytes) -> tuple[str, int] | None:
        """Which charset's bytes begin ``data`` and how long they are (the first charset that matches, in the order of :data:`_CODECS`)."""
        for label, expression in self.expressions.items():
            found = re.compile(expression.encode("ascii")).match(data)
            if found is not None:
                return label, found.end()
        return None


def build_needle(literal: str, *, ignore_case: bool) -> Needle:
    """The bytes of ``literal`` in UTF-8, UTF-16LE and CP932, leaving out a charset that cannot write it.

    Charsets whose byte strings come out the same (a literal of ASCII only is the same in UTF-8 and CP932) are searched once, as UTF-8.
    """
    per_charset: dict[str, list[list[bytes]]] = {}
    for label, codec in _CODECS.items():
        groups: list[list[bytes]] = []
        for character in literal:
            encoded = []
            for form in _variants(character, ignore_case=ignore_case):
                try:
                    encoded.append(form.encode(codec))
                except UnicodeEncodeError:
                    continue
            if not encoded:
                break
            groups.append(encoded)
        else:
            if all(groups != other for other in per_charset.values()):
                per_charset[label] = groups
    expressions = {label: _bytes_pattern(groups) for label, groups in per_charset.items()}
    longest = max(sum(max(len(variant) for variant in variants) for variants in groups) for groups in per_charset.values())
    return Needle(expressions, longest)


def _printable(character: str) -> bool:
    """A character that is part of text around a find: not in a "C" category of Unicode (control, format, surrogate, private use,
    unassigned or a non-character) and not a replacement character; a tab is let through."""
    return character == "\t" or (character != "\ufffd" and not unicodedata.category(character).startswith("C"))


def _decode_one(data: bytes, codec: str) -> str | None:
    try:
        text = data.decode(codec)
    except UnicodeDecodeError:
        return None
    return text if len(text) == 1 and _printable(text) else None


def _after(read: Callable[[int, int], bytes], label: str, position: int, count: int) -> int:
    """The position after up to ``count`` printable characters of ``label`` that follow ``position``."""
    codec = _CODECS[label]
    for _ in range(count):
        head = read(position, 4)
        if label == UTF8:
            size = 1 if not head or head[0] < 0x80 else 2 if head[0] >= 0xC2 and head[0] < 0xE0 else 3 if head[0] < 0xF0 else 4  # noqa: PLR2004 -- UTF-8 lead bytes
        elif label == UTF16LE:
            size = 4 if len(head) >= 4 and 0xD8 <= head[1] <= 0xDB else 2  # noqa: PLR2004 -- the high-surrogate range, in the high byte
        else:
            size = 2 if head and (0x81 <= head[0] <= 0x9F or 0xE0 <= head[0] <= 0xFC) else 1  # noqa: PLR2004 -- CP932 lead bytes
        if len(head) < size or _decode_one(head[:size], codec) is None:
            break
        position += size
    return position


def _before_utf8(read: Callable[[int, int], bytes], position: int, count: int) -> int:
    for _ in range(count):
        size = 1
        while size <= 4:  # noqa: PLR2004 -- the longest UTF-8 sequence
            if position - size < 0:
                return position
            if not 0x80 <= read(position - size, 1)[0] < 0xC0:  # noqa: PLR2004 -- a continuation byte
                break
            size += 1
        else:
            return position
        if _decode_one(read(position - size, size), "utf-8") is None:
            return position
        position -= size
    return position


def _before_utf16(read: Callable[[int, int], bytes], position: int, count: int) -> int:
    for _ in range(count):
        if position < 2:  # noqa: PLR2004 -- one code unit
            return position
        unit = read(position - 2, 2)
        size = 4 if 0xDC <= unit[1] <= 0xDF and position >= 4 else 2  # noqa: PLR2004 -- the low-surrogate range, in the high byte
        piece = read(position - size, size)
        if _decode_one(piece, "utf-16-le") is None:
            return position
        position -= size
    return position


def _before_cp932(read: Callable[[int, int], bytes], position: int, count: int) -> int:
    """Walk back by trying where a run of whole printable characters that ends at ``position`` can begin.

    A trail byte can look like a lead byte, so the characters cannot be told apart from the end; the walk goes forward from each
    candidate start (the farthest first) and keeps the first that lands exactly on ``position``.
    """
    reach = min(position, count * 2)
    data = read(position - reach, reach)
    for skip in range(reach):
        boundaries = [skip]
        index = skip
        while index < reach:
            size = 2 if 0x81 <= data[index] <= 0x9F or 0xE0 <= data[index] <= 0xFC else 1  # noqa: PLR2004 -- CP932 lead bytes
            if index + size > reach or _decode_one(data[index : index + size], "cp932") is None:
                break
            index += size
            boundaries.append(index)
        if index == reach:
            return position - reach + boundaries[max(0, len(boundaries) - 1 - count)]
    return position


def context_range(read: Callable[[int, int], bytes], label: str, start: int, end: int) -> tuple[int, int]:
    """The bytes of text around a find at ``[start, end)``: printable characters of its charset, up to 100 on each side.

    ``read(position, length)`` gives the file's bytes there (fewer at the end). A character the charset cannot write there, a control
    character or a replacement character ends the run.
    """
    if label == UTF8:
        before = _before_utf8(read, start, CONTEXT_CHARS)
    elif label == UTF16LE:
        before = _before_utf16(read, start, CONTEXT_CHARS)
    else:
        before = _before_cp932(read, start, CONTEXT_CHARS)
    return before, _after(read, label, end, CONTEXT_CHARS)


def decode(label: str, data: bytes) -> str:
    return data.decode(_CODECS[label], errors="replace")


#: How many bytes one ripgrep run is given to search for a regular expression (the part of the direct scan; also the longest line it reads as one, ADR-0188).
PART_BYTES = 8 << 20


def regex_label(matched: bytes) -> str:
    """How the bytes a regular expression matched read: UTF-16LE when they are at least 4 bytes, of even length, with every odd byte zero; UTF-8 otherwise.

    The shape of the bytes found, not a judgement of the data around them (docs/mcp/06-evidence-access.md「バイナリの正規表現」).
    """
    return UTF16LE if len(matched) >= 4 and len(matched) % 2 == 0 and not any(matched[1::2]) else UTF8  # noqa: PLR2004 -- two code units


def part_length(window: bytes, *, more: bool) -> int:
    """How much of ``window`` is one part: whole lines, ending after the last ``0x0A`` in it, or all of it when it holds none (a piece of a long line).

    ``more`` says the file goes on after the window; when it does not, the window's end is the file's end and a part ends there.
    """
    if not more:
        return len(window)
    cut = window.rfind(b"\n") + 1
    return cut or len(window)


def first_line_length(window: bytes) -> int:
    """The length of the first line of ``window`` including its ``0x0A``, or of the whole window when it holds none (a piece)."""
    return window.find(b"\n") + 1 or len(window)


def line_end(window: bytes, at: int, length: int) -> int:
    """Where the line (or piece) that holds ``window[at]`` ends, after its ``0x0A``, but not past ``length``: the end of the part when it holds no more of them."""
    stop = window.find(b"\n", at, length)
    return stop + 1 if stop >= 0 else length


class LineTracker:
    """Where the line of each match of a part starts and how many matches came before it in that line, from the bytes between matches."""

    def __init__(self, part_start: int) -> None:
        self.line_start = part_start
        self.ordinal = 0
        self._end = part_start

    def take(self, gap_start: int, gap: bytes, matched_end: int) -> tuple[int, int]:
        """``(line start, matches before this one in the line)`` for a match that follows ``gap`` (the bytes since the last match's end)."""
        newline = gap.rfind(b"\n")
        if newline >= 0:
            self.line_start = gap_start + newline + 1
            self.ordinal = 0
        found = (self.line_start, self.ordinal)
        self.ordinal += 1
        self._end = matched_end
        return found

    @property
    def end(self) -> int:
        """Where the last match ended: the gap to the next one starts here."""
        return self._end
