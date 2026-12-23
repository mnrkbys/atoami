# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic Chromium blockfile caches for tests/test_browser_cache.py (docs/design/14-quality-and-ops.md 14.27).

The files are written as ``net/disk_cache/blockfile/disk_format.h`` and ``addr.h`` (commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``)
lay them out: an ``index`` with a header and a hash table of entry addresses, block files ``data_0`` (rankings nodes of 36 bytes) to
``data_3`` (256-byte, 1 KiB and 4 KiB blocks) each with an 8 KiB header, and external files ``f_<hex>``. Nothing here shares code with the
reader under test, and every key and body is made up.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

INDEX_MAGIC, BLOCK_MAGIC = 0xC103CAC3, 0xC104CAC3
HEADER = 8192
BLOCK_SIZE = {1: 36, 2: 256, 3: 1024, 4: 4096}
FILE_OF_TYPE = {1: 0, 2: 1, 3: 2, 4: 3}


def address(file_type: int, file_number: int, start: int, blocks: int = 1) -> int:
    """A CacheAddr: initialized, the type, the blocks less one, the file and the first block."""
    return 0x80000000 | file_type << 28 | (blocks - 1) << 24 | file_number << 16 | start


def external_address(number: int) -> int:
    return 0x80000000 | number


@dataclass
class Cache:
    """A cache being built; ``write`` puts its files in a directory."""

    version: int = 0x30000
    table_length: int = 16
    table: list[int] = field(default_factory=list)
    blocks: dict[int, bytearray] = field(default_factory=dict)
    externals: dict[int, bytes] = field(default_factory=dict)
    next_external: int = 1
    entry_count: int = 0

    def __post_init__(self) -> None:
        self.table = [0] * self.table_length

    def _file(self, file_type: int) -> bytearray:
        number = FILE_OF_TYPE[file_type]
        if number not in self.blocks:
            header = bytearray(HEADER)
            struct.pack_into("<IIhhi", header, 0, BLOCK_MAGIC, 0x20000, number, 0, BLOCK_SIZE[file_type])
            self.blocks[number] = header
        return self.blocks[number]

    def put_block(self, file_type: int, data: bytes, blocks: int = 1) -> int:
        """Append ``data`` (padded to the blocks) to the block file of the type and return its address."""
        file = self._file(file_type)
        size = BLOCK_SIZE[file_type]
        start = (len(file) - HEADER) // size
        file += data.ljust(size * blocks, b"\0")
        return address(file_type, FILE_OF_TYPE[file_type], start, blocks)

    def put_external(self, data: bytes, *, write: bool = True) -> int:
        number = self.next_external
        self.next_external += 1
        if write:
            self.externals[number] = data
        return external_address(number)

    def add_entry(
        self,
        key: bytes,
        streams: dict[int, bytes | tuple[int, int]] | None = None,
        *,
        creation: int = 13363303391354559,
        last_used: int = 13363303400000000,
        modified: int = 13363303400000001,
        following: int = 0,
        blocks: int = 1,
        long_key: int | None = None,
        key_hash: int = 0xDEADBEEF,
        reuse: int = 3,
        refetch: int = 1,
        state: int = 0,
        flags: int = 0,
        rankings: int | None = None,
        key_length: int | None = None,
    ) -> int:
        """An entry; a stream is its bytes (placed by size) or ``(address, size)`` of data already placed. Returns the entry's address."""
        sizes, addresses = [0] * 4, [0] * 4
        for number, data in (streams or {}).items():
            if isinstance(data, tuple):
                addresses[number], sizes[number] = data
                continue
            sizes[number] = len(data)
            addresses[number] = self._place(data)
        node = rankings if rankings is not None else self.put_block(1, struct.pack("<QQIIII", last_used, modified, 0, 0, 0, 0) + b"\0" * 4)
        entry = struct.pack(
            "<IIIiiiQiI4i4II",
            key_hash,
            following,
            node,
            reuse,
            refetch,
            state,
            creation,
            len(key) if key_length is None else key_length,
            long_key or 0,
            *sizes,
            *addresses,
            flags,
        )
        raw = entry.ljust(96, b"\0") + (b"" if long_key else key)
        self.entry_count += 1
        return self.put_block(2, raw, blocks)

    def _place(self, data: bytes) -> int:
        if len(data) <= BLOCK_SIZE[2] * 4:
            return self.put_block(2, data, -(-len(data) // BLOCK_SIZE[2]))
        if len(data) <= BLOCK_SIZE[3] * 4:
            return self.put_block(3, data, -(-len(data) // BLOCK_SIZE[3]))
        if len(data) <= BLOCK_SIZE[4]:
            return self.put_block(4, data)
        return self.put_external(data)

    def link(self, bucket: int, entry_address: int) -> None:
        self.table[bucket] = entry_address

    def index(self, *, magic: int = INDEX_MAGIC, version: int | None = None) -> bytes:
        header = struct.pack("<IIiiiiIii", magic, version or self.version, self.entry_count, 0, len(self.externals), 0, 0, self.table_length, 0)
        header = header.ljust(368, b"\0")
        return header + struct.pack(f"<{self.table_length}I", *self.table)

    def write(self, directory: Path, *, index: bytes | None = None) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "index").write_bytes(index if index is not None else self.index())
        for number, data in self.blocks.items():
            (directory / f"data_{number}").write_bytes(bytes(data))
        for number, data in self.externals.items():
            (directory / f"f_{number:06x}").write_bytes(data)
