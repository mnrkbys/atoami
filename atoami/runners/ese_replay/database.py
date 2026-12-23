# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The fields of an ESE database file's header that log replay needs, and the page file it works on."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

from atoami.runners.ese_replay import checksum
from atoami.runners.ese_replay.page import Page, PageFormatError

if TYPE_CHECKING:
    from pathlib import Path

MAGIC = 0x89ABCDEF
STATE_CLEAN_SHUTDOWN = 3
_STATE_OFFSET = 52
#: The page sizes the engine uses (``cbPage``).
PAGE_SIZES = frozenset({2048, 4096, 8192, 16384, 32768})
_HEADER_CHECKSUM_SEED = 0x89ABCDEF
_SIGNATURE_SIZE = 28
_MIN_HEADER = 304  # through the generation fields at offset 296


@dataclass(frozen=True, slots=True)
class DatabaseHeader:
    """What a database's header says about itself and the logs it needs."""

    page_size: int
    state: int
    sign_db: bytes
    sign_log: bytes
    #: The oldest and newest log generation the database needs to become consistent (0 when it needs none).
    generation_min: int
    generation_max: int
    #: Where the database was last attached in the logs: (generation, segment, offset); records at or before it are not its.
    attach: tuple[int, int, int]


def _header_checksum(header: bytes) -> int:
    """The 32-bit checksum a database header page holds in its first word: the seed XORed with every other 32-bit word."""
    checksum_value = _HEADER_CHECKSUM_SEED
    for word in struct.unpack_from(f"<{len(header) // 4}I", header)[1:]:
        checksum_value ^= word
    return checksum_value


def has_valid_header_checksum(data: bytes, page_size: int) -> bool:
    """Whether the first page of ``data`` (the database header) holds the checksum of its own contents."""
    page = data[:page_size]
    return len(page) == page_size and struct.unpack_from("<I", page)[0] == _header_checksum(page)


def read_header(data: bytes) -> DatabaseHeader | None:
    """The header in the first bytes of a database file; None when they are not an ESE database header."""
    if len(data) < _MIN_HEADER or struct.unpack_from("<I", data, 4)[0] != MAGIC:
        return None
    offset, segment, generation = struct.unpack_from("<HHI", data, 80)
    page_size = struct.unpack_from("<I", data, 236)[0] or 4096
    generation_min, generation_max = struct.unpack_from("<ii", data, 296)
    return DatabaseHeader(
        page_size=page_size,
        state=struct.unpack_from("<I", data, 52)[0],
        sign_db=bytes(data[24 : 24 + _SIGNATURE_SIZE]),
        sign_log=bytes(data[108 : 108 + _SIGNATURE_SIZE]),
        generation_min=generation_min,
        generation_max=generation_max,
        attach=(generation, segment, offset),
    )


class PageFile:
    """The pages of a database file that replay reads and changes, cached until :meth:`flush`.

    A logical page number ``n`` sits ``n + 1`` pages into the file, after the header and its shadow. A page past the end of
    the file, or one that was never written, reads as a blank page.
    """

    def __init__(self, path: Path, page_size: int) -> None:
        self._handle = path.open("r+b")
        self.page_size = page_size
        self._cache: dict[int, Page] = {}
        self._dirty: set[int] = set()
        self._handle.seek(0, 2)
        self._size = self._handle.tell()

    def get(self, number: int) -> Page:
        """The page; raises :class:`PageFormatError` when its bytes are not a page."""
        page = self._cache.get(number)
        if page is None:
            self._handle.seek((number + 1) * self.page_size)
            data = self._handle.read(self.page_size)
            page = Page(size=self.page_size, number=number) if len(data) < self.page_size or not any(data) else Page.parse(data, number)
            self._cache[number] = page
        return page

    def put(self, number: int, page: Page) -> None:
        """Replace a page; it is written on :meth:`flush`."""
        page.number = number
        self._cache[number] = page
        self._dirty.add(number)

    def touch(self, number: int) -> None:
        """Mark a page the caller changed in place."""
        self._dirty.add(number)

    def flush(self) -> None:
        """Write every changed page, with the checksum(s) its format holds."""
        for number in sorted(self._dirty):
            page = bytearray(self._cache[number].serialize())
            checksum.set_page_checksum(page, number)
            self._handle.seek((number + 1) * self.page_size)
            self._handle.write(page)
        self._dirty.clear()

    def mark_clean_shutdown(self) -> None:
        """Make the database header clean and write it as the shadow header too.

        The state is set to clean and the header's checksum made again; the shadow header (the second page) is then a copy of it, as
        the engine keeps the two, so the file reads as the consistent database the replay made and the headers agree with one another
        and with themselves even when the shadow of the original was damaged.
        """
        self._handle.seek(0)
        header = bytearray(self._handle.read(self.page_size))
        struct.pack_into("<I", header, _STATE_OFFSET, STATE_CLEAN_SHUTDOWN)
        struct.pack_into("<I", header, 0, _header_checksum(bytes(header)))
        for start in (0, self.page_size):
            self._handle.seek(start)
            self._handle.write(header)

    def close(self) -> None:
        self._handle.close()


__all__ = ["DatabaseHeader", "PageFile", "PageFormatError", "read_header"]
