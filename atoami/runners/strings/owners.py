# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""Who holds each page of the compression-store strings (docs/design/08-runner-contract.md「圧縮メモリのストア」, ADR-0232).

A line is ``<offset>\\t<pid>\\t<virtual address>\\t<process name>``: the offset is the page's position in the store's page sequence
(20 decimal digits), the address the page's own in that process (decimal). Lines run in the order of (offset, pid, address). The
Runner checks all of this against the pages it scanned before it publishes the table; ``search_strings`` and
``list_compressed_store_owners`` read it relying on it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from atoami.runners.strings.tsv import seek_offset

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: Kept in step with the driver's by a test.
PAGE_BYTES = 4096

_LINE = re.compile(rb"([0-9]{20})\t([0-9]{1,10})\t([0-9]{1,20})\t([^\t\r\n]*)\n?\Z")


class OwnersError(ValueError):
    """A table that is not what the Runner publishes."""


def _parse(line: bytes, line_number: int) -> tuple[int, int, int, bytes]:
    found = _LINE.match(line)
    if found is None:
        msg = f"line {line_number}: is not '<20-digit offset>\\t<pid>\\t<address>\\t<name>'"
        raise OwnersError(msg)
    return int(found.group(1)), int(found.group(2)), int(found.group(3)), found.group(4)


def check_owners(path: Path, pages: int) -> int:
    """Check the table of ``pages`` pages and return its size in bytes.

    Every page has at least one owner, no owner is listed twice for a page, and nothing is outside the pages that were scanned.
    """
    previous: tuple[int, int, int] = (-1, -1, -1)
    next_page = 0
    with path.open("rb") as handle:
        for number, line in enumerate(handle, start=1):
            offset, pid, address, name = _parse(line, number)
            key = (offset, pid, address)
            page, rest = divmod(offset, PAGE_BYTES)
            if rest or page >= pages:
                msg = f"line {number}: {offset} is not the offset of one of the {pages} pages"
                raise OwnersError(msg)
            if key <= previous:
                msg = f"line {number}: is out of order or listed twice"
                raise OwnersError(msg)
            if page > next_page:
                msg = f"line {number}: page {next_page} has no owner"
                raise OwnersError(msg)
            if pid >= 2**32 or address >= 2**64 or address % PAGE_BYTES:
                msg = f"line {number}: the pid or the page address is not one"
                raise OwnersError(msg)
            try:
                name.decode("utf-8")
            except UnicodeDecodeError as exc:
                msg = f"line {number}: the name is not UTF-8"
                raise OwnersError(msg) from exc
            previous = key
            next_page = page + 1
    if next_page != pages:
        msg = f"page {next_page} has no owner"
        raise OwnersError(msg)
    return path.stat().st_size


def owners_of(path: Path, size: int, page_offset: int) -> Iterator[tuple[int, int, str]]:
    """``(pid, page address, name)`` of every owner of the page at ``page_offset``, in the table's order."""
    start = seek_offset(path, size, page_offset, past=False, offset_of=lambda line: _parse(line + b"\n", 0)[0])
    with path.open("rb") as handle:
        handle.seek(start)
        for line in handle:
            offset, pid, address, name = _parse(line, 0)
            if offset != page_offset:
                return
            yield pid, address, name.decode("utf-8")
