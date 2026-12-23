# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""A generator of Internet Explorer ``index.dat`` files for BRW-077 (docs/design/14-quality-and-ops.md 14.27; ADR-0160).

The layout is written from libmsiecf's format document (``MSIE Cache File (index.dat) format``), not from the reader under test: a
72-byte header, the cache directory table, one 4096-byte hash table (more by ``next``) and 128-byte blocks of records from 0x4000. Every
value is made up here.
"""

from __future__ import annotations

import struct
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

BLOCK = 128
FIRST_RECORD = 0x4000
ALLOCATION_BITMAP = 592  # the bitmap runs from here to FIRST_RECORD; bit n, least significant first, is the block n * 128 bytes after FIRST_RECORD
HASH_BYTES = 4096
UNUSED_HASH = 0x0BADF00D
#: 2013-03-10 00:00:00.123456 UTC as a FILETIME (the 100 ns ticks since 1601-01-01), with the 7th decimal place set to be dropped.
FILETIME_A = int((datetime(2013, 3, 10, tzinfo=UTC) - datetime(1601, 1, 1, tzinfo=UTC)).total_seconds()) * 10_000_000 + 1_234_567
FILETIME_B = FILETIME_A + 36_000_000_000  # an hour later
FILETIME_MAX = 0x7FFFFFFFFFFFFFFF


def fat(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    """A FAT date time as the 32 bits an ``index.dat`` holds: the date in the low 16, the time in the high 16."""
    date = ((year - 1980) << 9) | (month << 5) | day
    clock = (hour << 11) | (minute << 5) | (second // 2)
    return (clock << 16) | date


def _padded(text: bytes, boundary: int) -> bytes:
    raw = text + b"\0"
    return raw + b"\0" * (-len(raw) % boundary)


class IndexDat:
    """One file being built; the records are laid out after the first hash table in the order they are added."""

    def __init__(self, version: str = "5.2", directories: tuple[str, ...] = ("ABCD1234", "EFGH5678")) -> None:
        self.version = version
        self.directories = directories
        self.records: list[tuple[int, bytes]] = []
        self.next_block = FIRST_RECORD + HASH_BYTES
        self.tables: list[bytes] | None = None
        #: The offsets of records whose blocks the bitmap leaves free, as a deleted record's are.
        self.deallocated: set[int] = set()

    def _place(self, raw: bytes) -> int:
        padded = raw + b"\0" * (-len(raw) % BLOCK)
        offset = self.next_block
        self.records.append((offset, padded))
        self.next_block += len(padded)
        return offset

    def _head(self, signature: bytes, size: int) -> bytearray:
        blocks = -(-size // BLOCK)
        record = bytearray(blocks * BLOCK)
        record[0:4] = signature
        struct.pack_into("<I", record, 4, blocks)
        return record

    def url(  # noqa: PLR0913 -- the fields of one record
        self,
        location: str | bytes,
        *,
        filename: str | None = None,
        size: int = 0,
        size_high: int = 0,
        hits: int = 0,
        flags: int = 0,
        directory: int = 0,
        secondary: int = 0,
        primary: int = 0,
        expiration: int = 0,
        last_checked: int = 0,
        last_sync: int = 0,
        data: bytes = b"",
    ) -> int:
        """A ``URL `` record; ``expiration`` is a FILETIME in version 4.7 and a FAT date time in 5.2. Returns its offset."""
        old = self.version == "4.7"
        where = location if isinstance(location, bytes) else location.encode()
        body = _padded(where, 4 if old else 8)
        name_at = 104 + len(body)
        if filename is not None:
            body += _padded(filename.encode(), 4 if old else 8)
        data_at = 104 + len(body)
        body += data
        record = self._head(b"URL ", 104 + len(body))
        record[104 : 104 + len(body)] = body
        struct.pack_into("<QQ", record, 8, secondary, primary)
        names = {
            # field: offset in version 4.7, offset in version 5.2
            "size": (32, 32),
            "directory": (60, 56),
            "location": (56, 52),
            "filename": (64, 60),
            "flags": (68, 64),
            "data_offset": (72, 68),
            "data_size": (76, 72),
            "last_checked": (84, 80),
            "hits": (88, 84),
            "last_sync": (96, 92),
        }

        def at(field: str) -> int:
            return names[field][0 if old else 1]

        if old:
            struct.pack_into("<Q", record, 24, expiration)
        else:
            struct.pack_into("<I", record, 24, expiration)
            struct.pack_into("<I", record, 36, size_high)
        struct.pack_into("<I", record, at("size"), size)
        record[at("directory")] = directory
        struct.pack_into("<I", record, at("location"), 104)
        struct.pack_into("<I", record, at("filename"), name_at if filename is not None else 0)
        struct.pack_into("<I", record, at("flags"), flags)
        struct.pack_into("<II", record, at("data_offset"), data_at if data else 0, len(data))
        struct.pack_into("<I", record, at("last_checked"), last_checked)
        struct.pack_into("<I", record, at("hits"), hits)
        struct.pack_into("<I", record, at("last_sync"), last_sync)
        return self._place(bytes(record))

    def redr(self, location: str) -> int:
        record = self._head(b"REDR", 16 + len(location) + 1)
        record[16 : 16 + len(location)] = location.encode()
        return self._place(bytes(record))

    def leak(self, filename: str, *, size: int = 0, directory: int = 0, last_sync: int = 0) -> int:
        record = self._head(b"LEAK", 104 + len(filename) + 1)
        struct.pack_into("<I", record, 32, size)
        record[56] = directory
        struct.pack_into("<I", record, 60, 104)
        struct.pack_into("<I", record, 92, last_sync)
        record[104 : 104 + len(filename)] = filename.encode()
        return self._place(bytes(record))

    def stray(self, signature: bytes = b"JUNK") -> int:
        """A block with another signature, which a hash table may point to."""
        return self._place(self._head(signature, BLOCK))

    def build(self, tables: list[list[tuple[int, int]]] | None = None, *, next_offsets: list[int] | None = None) -> bytes:
        """The file. ``tables`` are the hash tables' items (the first is at 0x4000; the others are placed after the records, in order);
        the default is one table pointing at every record. ``next_offsets`` replaces each table's reference to the next one."""
        if tables is None:
            tables = [[(0x10 * (index + 1), offset) for index, (offset, _) in enumerate(self.records)]]
        end = self.next_block
        starts = [FIRST_RECORD] + [end + HASH_BYTES * index for index in range(len(tables) - 1)]
        total = end + HASH_BYTES * (len(tables) - 1)
        out = bytearray(total)
        signature = b"Client UrlCache MMF Ver " + self.version.encode() + b"\0"
        out[: len(signature)] = signature
        struct.pack_into("<II", out, 28, total, starts[0])
        struct.pack_into("<I", out, 72, len(self.directories))
        for index, name in enumerate(self.directories):
            struct.pack_into("<I8s", out, 76 + 12 * index, 1, name.encode())
        for offset, raw in self.records:
            out[offset : offset + len(raw)] = raw
            if offset not in self.deallocated:
                for block in range((offset - FIRST_RECORD) // BLOCK, (offset - FIRST_RECORD + len(raw)) // BLOCK):
                    out[ALLOCATION_BITMAP + block // 8] |= 1 << (block % 8)
        for index, items in enumerate(tables):
            start = starts[index]
            following = next_offsets[index] if next_offsets is not None else (starts[index + 1] if index + 1 < len(tables) else 0)
            out[start : start + 4] = b"HASH"
            struct.pack_into("<III", out, start + 4, 32, following, index)
            for slot in range((HASH_BYTES - 16) // 8):
                record_hash, offset = items[slot] if slot < len(items) else (UNUSED_HASH, UNUSED_HASH)
                struct.pack_into("<II", out, start + 16 + 8 * slot, record_hash, offset)
        return bytes(out)

    def write(self, path: Path, **build: object) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.build(**build))  # type: ignore[arg-type]
        return path
