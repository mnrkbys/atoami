# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pstrings TSV that ``binary_strings`` keeps its strings in (docs/design/10-normalized-schema.md 10.10).

A line is ``<offset>\\t<encoding>\\t<string>``: the offset is 20 decimal digits, the encoding ``ASCII`` or ``UTF16LE``, and the
string is UTF-8 and may hold tabs. A line ends in ``\\n`` or ``\\r\\n`` (the Windows build of pstrings writes the latter, ADR-0090);
the two forms may be mixed line by line. The lines run in ascending offset order. The Runner checks all of this before it
publishes a TSV, and ``search_strings`` reads it relying on it (ADR-0087).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path
    from typing import BinaryIO

#: The encodings pstrings is asked for (``ascii`` and ``utf16le-ascii``) and the names it labels them with.
ENCODINGS = ("ASCII", "UTF16LE")

#: The part of a line before the string, in bytes: the offset, the encoding and the two tabs.
LINE_HEAD = re.compile(rb"([0-9]{20})\t(ASCII|UTF16LE)\t")


class TsvError(ValueError):
    """A line that is not what the TSV must hold, with its 1-based line number."""

    def __init__(self, line_number: int, reason: str) -> None:
        super().__init__(f"line {line_number}: {reason}")
        self.line_number = line_number
        self.reason = reason


@dataclass(frozen=True, slots=True)
class TsvStats:
    """What a checked TSV holds."""

    #: The number of lines, which is the number of strings.
    string_count: int
    #: The size in bytes.
    size: int
    #: The offset of the last line, the highest one; -1 for an empty TSV.
    highest: int = -1


def strip_line_end(line: bytes) -> bytes:
    """The line without its end: the trailing ``\\n`` and, just before it, one ``\\r`` if there is one (ADR-0090).

    A string of the two asked-for encodings holds printable ASCII and the tab only, so a ``\\r`` just before the
    newline is part of the line end, never of the string -- whichever way the build that wrote the TSV ends its lines.
    """
    if line.endswith(b"\n"):
        line = line[:-1]
        if line.endswith(b"\r"):
            line = line[:-1]
    return line


def parse_head(line: bytes, line_number: int) -> tuple[int, str, int]:
    """The offset, the encoding and the position of the string in ``line`` (a line without its line end), or a ``TsvError``."""
    head = LINE_HEAD.match(line)
    if head is None:
        raise TsvError(line_number, "is not '<20-digit offset>\\t<ASCII|UTF16LE>\\t<string>'")
    return int(head.group(1)), head.group(2).decode("ascii"), head.end()


def check_tsv(path: Path) -> TsvStats:
    """Read ``path`` one line at a time and check the shape of every line and their order; return what it holds.

    Only the line count and the previous offset are kept, so a TSV of a hundred million lines is checked in a constant amount of
    memory. An offset below the one before it is refused (the same offset with another encoding is fine): ``search_strings``
    finds the start of a range by binary search and would silently drop lines from a TSV that is out of order.
    """
    count = 0
    previous = -1
    with path.open("rb") as handle:
        for count, line in enumerate(handle, start=1):
            body = strip_line_end(line)
            offset, _encoding, start = parse_head(body, count)
            try:
                body[start:].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise TsvError(count, f"is not UTF-8: {exc}") from exc
            if offset < previous:
                raise TsvError(count, f"has the offset {offset}, which is below the {previous} before it")
            previous = offset
    return TsvStats(string_count=count, size=path.stat().st_size, highest=previous)


#: How many bytes a search of a line's start reads backwards or forwards at a time.
_BLOCK = 8192


def _line_bounds(handle: BinaryIO, size: int, position: int) -> tuple[int, int]:
    """``(start, end)`` of the line holding the byte at ``position``; ``end`` is just after its newline (or ``size``)."""
    start = position
    while start > 0:
        step = min(_BLOCK, start)
        handle.seek(start - step)
        index = handle.read(step).rfind(b"\n")
        if index >= 0:
            start = start - step + index + 1
            break
        start -= step
    end = position
    while end < size:
        handle.seek(end)
        chunk = handle.read(_BLOCK)
        index = chunk.find(b"\n")
        if index >= 0:
            end += index + 1
            break
        end += len(chunk)
        if not chunk:
            break
    return start, min(end, size)


def seek_offset(path: Path, size: int, offset: int, *, past: bool, offset_of: Callable[[bytes], int] | None = None) -> int:
    """The byte position of the first line whose offset is at least ``offset`` (``past``: greater than it), or ``size``.

    The lines run in ascending offset order and every offset is 20 digits at the start of its line, so a position is found by
    bisecting the bytes and reading the one line at the middle (docs/design/08-runner-contract.md「rawの検証」). ``offset_of``
    reads the offset of a line of another table of the same order; without it the lines are pstrings'.
    """
    read = offset_of or (lambda line: parse_head(line, 0)[0])
    low, high = 0, size
    with path.open("rb") as handle:
        while low < high:
            start, end = _line_bounds(handle, size, (low + high) // 2)
            handle.seek(start)
            line = handle.readline()
            line_offset = read(strip_line_end(line))
            if line_offset < offset or (past and line_offset == offset):
                low = end
            else:
                high = start
    return low


def read_lines(path: Path, start: int, end: int) -> Iterator[tuple[int, int, str, str]]:
    """``(position, offset, encoding, string)`` of each line from byte ``start`` up to byte ``end``, one line at a time."""
    position = start
    with path.open("rb") as handle:
        handle.seek(start)
        for line in handle:
            if position >= end:
                return
            body = strip_line_end(line)
            offset, encoding, head_end = parse_head(body, 0)
            yield position, offset, encoding, body[head_end:].decode("utf-8")
            position += len(line)
