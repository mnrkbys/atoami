# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic LevelDB files for tests/test_browser_leveldb.py (docs/design/14-quality-and-ops.md 14.27).

The files are written as LevelDB's ``doc/log_format.md`` and ``doc/table_format.md`` describe them, without a LevelDB library
and without the checksum code of the code under test: a log is 32 KiB blocks of checksummed fragments that join into write
batches, a table is blocks of prefix-compressed internal keys, an index block and a 48-byte footer. Every value is made up here.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

BLOCK = 32768
HEADER = 7
FULL, FIRST, MIDDLE, LAST = 1, 2, 3, 4
PUT, DELETE = 1, 0
MAGIC = 0xDB4775248B80FB57


def crc32c(data: bytes) -> int:
    """CRC-32C bit by bit (the reflected polynomial 0x82F63B78)."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x82F63B78 if crc & 1 else crc >> 1
    return crc ^ 0xFFFFFFFF


def mask(crc: int) -> int:
    return ((((crc >> 15) | (crc << 17)) & 0xFFFFFFFF) + 0xA282EAD8) & 0xFFFFFFFF


def varint(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _prefixed(data: bytes) -> bytes:
    return varint(len(data)) + data


# ----------------------------------------------------------------------
# Logs
# ----------------------------------------------------------------------


def batch(sequence: int, *operations: tuple[str, bytes] | tuple[str, bytes, bytes], count: int | None = None) -> bytes:
    """A ``WriteBatch``: ``("put", key, value)`` and ``("delete", key)``; ``count`` overrides the number it states."""
    body = bytearray()
    for operation in operations:
        if operation[0] == "put":
            body += bytes([PUT]) + _prefixed(operation[1]) + _prefixed(operation[2])  # type: ignore[misc]
        else:
            body += bytes([DELETE]) + _prefixed(operation[1])
    return struct.pack("<QI", sequence, len(operations) if count is None else count) + bytes(body)


def physical(kind: int, payload: bytes, *, checksum: int | None = None) -> bytes:
    """One physical record; ``checksum`` replaces the right (masked) checksum."""
    stored = mask(crc32c(bytes([kind]) + payload)) if checksum is None else checksum
    return struct.pack("<IHB", stored, len(payload), kind) + payload


@dataclass
class Log:
    """A log being written; ``offsets`` holds where each batch started."""

    data: bytearray = field(default_factory=bytearray)
    offsets: list[int] = field(default_factory=list)

    def _room(self) -> int:
        return BLOCK - len(self.data) % BLOCK

    def _pad(self) -> None:
        if self._room() < HEADER:
            self.data += b"\0" * self._room()

    def batch(self, payload: bytes) -> Log:
        """Write the payload as FULL, or as FIRST, MIDDLE and LAST when it does not fit the rest of the block."""
        self._pad()
        self.offsets.append(len(self.data))
        remaining, first = payload, True
        while True:
            self._pad()
            room = self._room() - HEADER
            fragment, remaining = remaining[:room], remaining[room:]
            if first and not remaining:
                kind = FULL
            elif first:
                kind = FIRST
            else:
                kind = MIDDLE if remaining else LAST
            self.data += physical(kind, fragment)
            first = False
            if kind in (FULL, LAST):
                return self

    def raw(self, data: bytes) -> Log:
        """Bytes written as they are, for a record the format does not allow."""
        self.data += data
        return self

    def fill_block(self) -> Log:
        """Zeros to the end of the block."""
        self.data += b"\0" * (self._room() % BLOCK)
        return self

    def bytes(self) -> bytes:
        return bytes(self.data)


def log(*batches: bytes) -> bytes:
    writer = Log()
    for payload in batches:
        writer.batch(payload)
    return writer.bytes()


# ----------------------------------------------------------------------
# Tables
# ----------------------------------------------------------------------


def internal_key(key: bytes, sequence: int, kind: int = PUT) -> bytes:
    return key + struct.pack("<Q", sequence << 8 | kind)


def snappy_literals(data: bytes) -> bytes:
    """Snappy of literals only: the length, then runs of up to 60 bytes, each with its tag."""
    out = bytearray(varint(len(data)))
    for start in range(0, len(data), 60):
        chunk = data[start : start + 60]
        out += bytes([(len(chunk) - 1) << 2]) + chunk
    return bytes(out)


def block_contents(entries: list[tuple[bytes, bytes]], *, restart_interval: int = 16) -> bytes:
    """The entries of a block (keys given in full, stored with the part they share with the key before) and its restart array."""
    out, restarts, previous = bytearray(), [], b""
    for index, (key, value) in enumerate(entries):
        if index % restart_interval == 0:
            restarts.append(len(out))
            shared = 0
        else:
            shared = next((i for i, (a, b) in enumerate(zip(previous, key, strict=False)) if a != b), min(len(previous), len(key)))
        out += varint(shared) + varint(len(key) - shared) + varint(len(value)) + key[shared:] + value
        previous = key
    for restart in restarts or [0]:
        out += struct.pack("<I", restart)
    return bytes(out + struct.pack("<I", len(restarts) or 1))


def with_trailer(contents: bytes, compression: int = 0) -> bytes:
    """A block as stored: the contents, the compression type and a checksum (LevelDB does not check it on a read)."""
    return contents + bytes([compression]) + b"\0\0\0\0"


@dataclass
class Table:
    """A table being written: data blocks in order, then the index block and the footer."""

    data: bytearray = field(default_factory=bytearray)
    handles: list[tuple[bytes, int, int]] = field(default_factory=list)
    #: The offset of each data block.
    offsets: list[int] = field(default_factory=list)

    def block(
        self, records: list[tuple[bytes, int, int, bytes]], *, snappy: bool = False, restart_interval: int = 16, stored: bytes | None = None
    ) -> Table:
        """A data block of ``(key, sequence, kind, value)``; ``stored`` replaces the block as it is written (a corrupt block)."""
        entries = sorted((internal_key(key, sequence, kind), value) for key, sequence, kind, value in records)
        contents = block_contents(entries, restart_interval=restart_interval)
        raw = with_trailer(snappy_literals(contents), 1) if snappy else with_trailer(contents)
        raw = raw if stored is None else stored
        self.offsets.append(len(self.data))
        self.handles.append((entries[-1][0], len(self.data), len(raw) - 5))
        self.data += raw
        return self

    def bytes(self, *, magic: int = MAGIC) -> bytes:
        index = block_contents([(key, varint(offset) + varint(size)) for key, offset, size in self.handles], restart_interval=1)
        metaindex_offset = len(self.data)
        self.data += with_trailer(block_contents([]))
        index_offset = len(self.data)
        self.data += with_trailer(index)
        footer = varint(metaindex_offset) + varint(len(block_contents([]))) + varint(index_offset) + varint(len(index))
        return bytes(self.data) + footer.ljust(40, b"\0") + struct.pack("<Q", magic)


def put(key: bytes, sequence: int, value: bytes) -> tuple[bytes, int, int, bytes]:
    return key, sequence, PUT, value


def delete(key: bytes, sequence: int) -> tuple[bytes, int, int, bytes]:
    return key, sequence, DELETE, b""
