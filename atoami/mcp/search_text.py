# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The line mechanics of searching a text file with ripgrep (docs/mcp/06-evidence-access.md「テキストのファイル」).

ripgrep's byte offsets are those of the text it transcoded to UTF-8, not of the file, so for UTF-16 and CP932 they cannot be
reported. This module finds line starts in the file itself instead: where a line begins at or after a byte, how many lines
precede a position, and the file offset of the n-th line of a slice. A line ends at ``\\n`` (``\\n\\x00`` in UTF-16LE,
``\\x00\\n`` in UTF-16BE, on a code-unit boundary); a ``\\r`` before it is part of the line end, a lone ``\\r`` is not one.
"""

from __future__ import annotations

import re
import sys
from array import array
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

_CHUNK = 1 << 20

#: The name ripgrep's ``-E`` knows each charset the classification can give by, and the bytes of a line end in it.
_RG_ENCODING = {"utf-8": "utf-8", "utf-16le": "utf-16le", "utf-16be": "utf-16be", "cp932": "shift_jis"}
_NEWLINE = {"utf-8": b"\n", "utf-16le": b"\n\x00", "utf-16be": b"\x00\n", "cp932": b"\n"}

_RECORD = re.compile(rb"^([0-9]+)([:-])(.*)$", re.DOTALL)


@dataclass(frozen=True, slots=True)
class Record:
    """One line ripgrep printed: its number in the input it was given, whether it matched (else it is context), and its text."""

    number: int
    matched: bool
    text: str


def parse_record(raw: bytes) -> Record | None:
    """A line of ripgrep's ``-n`` output as a :class:`Record`; ``None`` for the ``--`` between groups of context."""
    parsed = _RECORD.match(raw.rstrip(b"\n"))
    if parsed is None:
        return None
    text = parsed[3]
    text = text[:-1] if text.endswith(b"\r") else text
    return Record(int(parsed[1]), parsed[2] == b":", text.decode("utf-8", errors="replace"))


@dataclass(frozen=True, slots=True)
class TextFile:
    """A file judged to be text: where its lines begin and end, found by reading the file."""

    path: Path
    size: int
    charset: str
    bom_length: int

    @property
    def rg_encoding(self) -> str:
        return _RG_ENCODING[self.charset]

    @property
    def newline(self) -> bytes:
        return _NEWLINE[self.charset]

    @property
    def width(self) -> int:
        return len(self.newline)

    def _find(self, data: bytes, base: int, start: int = 0) -> int:
        """The index in ``data`` (which begins at file position ``base``) of the first line end at or after ``start`` that sits on a code unit."""
        index = data.find(self.newline, start)
        while index != -1 and (base + index) % self.width:
            index = data.find(self.newline, index + 1)
        return index

    def line_end_after(self, position: int) -> int:
        """The end of the line the byte at ``position`` is in: just after the first line end that finishes after it.

        A line end whose first byte is before ``position`` still counts when its last byte is at or after it, so a position inside
        a two-byte line end (UTF-16) belongs to the line that end closes. The file's size when the last line has no line end.
        """
        position = max(position - self.width + 1, self.bom_length)
        position += position % self.width
        with self.path.open("rb") as handle:
            while position < self.size:
                handle.seek(position)
                data = handle.read(_CHUNK + self.width - 1)
                index = self._find(data, position)
                if index != -1 and index < _CHUNK:
                    return position + index + self.width
                if len(data) <= _CHUNK:
                    break
                position += _CHUNK
        return self.size

    def is_line_start(self, position: int) -> bool:
        """Whether a line begins at ``position`` (the first one begins after the BOM; the end of the file begins none)."""
        if position == self.bom_length:
            return position < self.size or self.size == self.bom_length
        if not self.bom_length < position < self.size or position % self.width:
            return False
        with self.path.open("rb") as handle:
            handle.seek(position - self.width)
            return handle.read(self.width) == self.newline

    def first_line_start_at_or_after(self, position: int) -> int:
        """The start of the first line that begins at or after ``position`` (the file's size when there is none)."""
        if position <= self.bom_length:
            return self.bom_length
        if position >= self.size:
            return self.size
        return position if self.is_line_start(position) else self.line_end_after(position)

    def _last_line_end_before(self, limit: int) -> int:
        """The position just after the last line end that lies wholly before ``limit`` (the first line's start when there is none)."""
        end = limit - limit % self.width
        with self.path.open("rb") as handle:
            while end > self.bom_length:
                begin = max(self.bom_length, end - _CHUNK)
                begin -= begin % self.width
                handle.seek(begin)
                data = handle.read(end - begin)
                index = data.rfind(self.newline)
                while index != -1 and (begin + index) % self.width:
                    index = data.rfind(self.newline, 0, index + self.width - 1)
                if index != -1:
                    return begin + index + self.width
                end = begin
        return self.bom_length

    def previous_line_start(self, position: int) -> int:
        """The start of the line before the one that begins at ``position`` (the first line's start when ``position`` is on it)."""
        if position <= self.bom_length:
            return self.bom_length
        return self._last_line_end_before(position - self.width)

    def line_start_containing(self, position: int) -> int:
        """The start of the line the byte at ``position`` is in."""
        return position if self.is_line_start(position) else self._last_line_end_before(position)

    def lines_before(self, position: int, count: int) -> int:
        """The start of the line ``count`` lines before the one that begins at ``position`` (at most back to the first line)."""
        for _ in range(count):
            if position <= self.bom_length:
                break
            position = self.previous_line_start(position)
        return position

    def lines_after(self, position: int, count: int) -> int:
        """The position after ``count`` more lines from ``position`` (the file's size at most)."""
        for _ in range(count):
            if position >= self.size:
                break
            position = self.line_end_after(position)
        return position

    def count_lines_before(self, position: int) -> int:
        """How many line ends lie before ``position``: the number of lines that end before it."""
        total = 0
        with self.path.open("rb") as handle:
            offset = self.bom_length
            while offset < position:
                handle.seek(offset)
                data = handle.read(min(_CHUNK, position - offset))
                if self.width == 1:
                    total += data.count(b"\n")
                else:
                    data = data[: len(data) - len(data) % 2]
                    units = array("H")
                    units.frombytes(data)
                    little = self.charset == "utf-16le"
                    if (sys.byteorder == "little") != little:
                        units.byteswap()
                    total += units.count(0x000A)
                offset += len(data)
                if not data:
                    break
        return total

    def line_starts(self, position: int) -> Generator[int, None, None]:
        """The start of the line at ``position``, then of each line after it, until the end of the file."""
        yield position
        scan = position + position % self.width
        with self.path.open("rb") as handle:
            while scan < self.size:
                handle.seek(scan)
                data = handle.read(_CHUNK + self.width - 1)
                search = 0
                while (index := self._find(data, scan, search)) != -1 and index < _CHUNK:
                    after = scan + index + self.width
                    if after >= self.size:
                        return  # a line end at the very end of the file begins no line
                    yield after
                    search = index + self.width
                if len(data) <= _CHUNK:
                    return
                scan += _CHUNK
