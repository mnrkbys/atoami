# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading the records of a LevelDB directory without a LevelDB library (ADR-0096).

The write-ahead logs (``*.log``) and the tables (``*.ldb``, ``*.sst``) are read as LevelDB's own ``doc/log_format.md``,
``doc/table_format.md``, ``db/log_reader.cc`` (``ReadPhysicalRecord``), ``db/write_batch.cc``, ``table/format.cc`` and
``table/block.cc`` describe them. Every put and every delete is a record, with the sequence number it was written with.
``MANIFEST`` is not read, so the records are those the files hold, not what LevelDB would return now.

Docs: docs/design/10-normalized-schema.md 10.11「LevelDBの読み方」.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

from dissect.util.compression import snappy

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    #: Called with the offset in the file and what was wrong.
    Report = Callable[[int, str], None]

LOG_SUFFIXES = (".log",)
TABLE_SUFFIXES = (".ldb", ".sst")

PUT = "put"
DELETE = "delete"

_BLOCK = 32768
_HEADER = 7  # checksum (4), length (2), type (1)
_FULL, _FIRST, _MIDDLE, _LAST = 1, 2, 3, 4
_BATCH_HEADER = 12  # sequence (8), count (4)
_TAG_DELETE, _TAG_PUT = 0, 1

_FOOTER = 48
_MAGIC = struct.pack("<Q", 0xDB4775248B80FB57)
_BLOCK_TRAILER = 5  # compression type (1), checksum (4)
_NO_COMPRESSION, _SNAPPY = 0, 1
_INTERNAL_KEY_TRAILER = 8  # sequence << 8 | type
_RESTART = 4
_MASK_DELTA = 0xA282EAD8
_UINT32 = 0xFFFFFFFF
_VARINT_MAX_BYTES = 10


def _crc_table() -> tuple[int, ...]:
    table = []
    for index in range(256):
        crc = index
        for _ in range(8):
            crc = (crc >> 1) ^ 0x82F63B78 if crc & 1 else crc >> 1
        table.append(crc)
    return tuple(table)


_CRC_TABLE = _crc_table()


def crc32c(data: bytes) -> int:
    """CRC-32C (Castagnoli), which LevelDB's log checksums use."""
    crc = _UINT32
    for byte in data:
        crc = _CRC_TABLE[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return crc ^ _UINT32


def _unmask(masked: int) -> int:
    rotated = (masked - _MASK_DELTA) & _UINT32
    return ((rotated >> 17) | (rotated << 15)) & _UINT32


@dataclass(frozen=True, slots=True)
class Record:
    """One put or delete as a file holds it."""

    #: The record's position among the file's records (its order in the file).
    row_id: int
    #: Where the record is: the first physical record of its batch in a log, the data block in a table.
    offset: int
    sequence: int
    operation: str
    key: bytes
    #: None for a delete.
    value: bytes | None


def leveldb_files(directory: Path) -> list[Path]:
    """The log and table files of a LevelDB directory in name order; ``MANIFEST``, ``CURRENT``, ``LOCK`` and ``LOG`` are not read."""
    suffixes = (*LOG_SUFFIXES, *TABLE_SUFFIXES)
    return sorted(path for path in directory.iterdir() if path.name.lower().endswith(suffixes) and path.is_file())


def varint(data: bytes, position: int, end: int | None = None) -> tuple[int, int] | None:
    """A little-endian base-128 integer at ``position`` as ``(value, next position)``; None when it is cut off or too long."""
    limit = len(data) if end is None else end
    value = shift = 0
    for index in range(position, min(limit, position + _VARINT_MAX_BYTES)):
        byte = data[index]
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, index + 1
        shift += 7
    return None


def _length_prefixed(data: bytes, position: int) -> tuple[bytes, int] | None:
    parsed = varint(data, position)
    if parsed is None:
        return None
    length, start = parsed
    if start + length > len(data):
        return None
    return data[start : start + length], start + length


# ----------------------------------------------------------------------
# Logs
# ----------------------------------------------------------------------


class _Joiner:
    """Joins the physical records of one batch (``FIRST``, ``MIDDLE``..., ``LAST``) and drops what does not join."""

    def __init__(self, report: Report) -> None:
        self.report = report
        self.pending: bytearray | None = None
        self.first = 0

    def drop(self, at: int, what: str) -> None:
        self.report(at, what)
        self.pending = None

    def add(self, position: int, kind: int, payload: bytes) -> tuple[int, bytes] | None:
        """The batch a record completes as ``(offset of its first physical record, bytes)``, else None."""
        if kind in (_FULL, _FIRST) and self.pending is not None:
            self.drop(self.first, "batch without its last record")
        if kind == _FULL:
            return position, payload
        if kind == _FIRST:
            self.pending, self.first = bytearray(payload), position
        elif kind in (_MIDDLE, _LAST):
            if self.pending is None:
                self.report(position, "record without the start of its batch")
                return None
            self.pending += payload
            if kind == _LAST:
                done, self.pending = self.pending, None
                return self.first, bytes(done)
        else:
            self.drop(position, f"unknown record type {kind}")
        return None


def _logical_records(data: bytes, report: Report) -> Iterator[tuple[int, bytes]]:
    """The write batches of a log as ``(offset of the first physical record, bytes)``.

    A physical record whose checksum is wrong may have a wrong length too, so the rest of its block is dropped with the batch
    being joined, and reading resumes at the next block (``ReadPhysicalRecord``). A batch cut by the end of the file ends the log.
    """
    size = len(data)
    position = 0
    joiner = _Joiner(report)
    while position < size:
        block_start = position - position % _BLOCK
        block_end = min(block_start + _BLOCK, size)
        if block_end - position < _HEADER:
            position = block_end  # padding, or a header the end of the file cut
            continue
        stored, length, kind = struct.unpack_from("<IHB", data, position)
        body = position + _HEADER
        if body + length > block_end:
            if block_end - block_start < _BLOCK:
                break  # the last record of the log was cut by the end of the file
            joiner.drop(position, "record length runs past the block")
            position = block_end
        elif kind == 0 and length == 0:
            if joiner.pending is not None:
                joiner.drop(position, "batch cut by an unallocated area")
            position = block_end  # an area the log was given in advance
        elif _unmask(stored) != crc32c(data[position + _HEADER - 1 : body + length]):
            joiner.drop(position, "checksum mismatch")
            position = block_end
        else:
            batch = joiner.add(position, kind, data[body : body + length])
            if batch is not None:
                yield batch
            position = body + length


def _batch(payload: bytes) -> tuple[int, list[tuple[str, bytes, bytes | None]]] | None:
    """``(sequence, operations)`` of a ``WriteBatch``; None when it does not hold as many operations as it counts."""
    if len(payload) < _BATCH_HEADER:
        return None
    sequence, count = struct.unpack_from("<QI", payload)
    position = _BATCH_HEADER
    operations: list[tuple[str, bytes, bytes | None]] = []
    while position < len(payload):
        tag = payload[position]
        key = _length_prefixed(payload, position + 1)
        if tag not in (_TAG_DELETE, _TAG_PUT) or key is None:
            return None
        position = key[1]
        if tag == _TAG_DELETE:
            operations.append((DELETE, key[0], None))
            continue
        value = _length_prefixed(payload, position)
        if value is None:
            return None
        position = value[1]
        operations.append((PUT, key[0], value[0]))
    return (sequence, operations) if len(operations) == count else None


def read_log(data: bytes, report: Report) -> Iterator[Record]:
    row_id = 0
    for offset, payload in _logical_records(data, report):
        batch = _batch(payload)
        if batch is None:
            report(offset, "write batch does not hold the operations it counts")
            continue
        sequence, operations = batch
        for index, (operation, key, value) in enumerate(operations):
            yield Record(row_id, offset, sequence + index, operation, key, value)
            row_id += 1


# ----------------------------------------------------------------------
# Tables
# ----------------------------------------------------------------------


def _contents(data: bytes, offset: int, size: int) -> bytes | None:
    """The block at ``offset`` expanded; None for a block outside the file, of another compression, or that cannot be expanded."""
    if offset < 0 or offset + size + _BLOCK_TRAILER > len(data):
        return None
    raw, compression = data[offset : offset + size], data[offset + size]
    if compression == _NO_COMPRESSION:
        return raw
    if compression != _SNAPPY:
        return None  # zstd (2) and the types LevelDB does not define
    return snappy_expand(raw)


def snappy_expand(raw: bytes) -> bytes | None:
    """Snappy data expanded; None when it cannot be, or when the output is not the length its preamble declares."""
    declared = varint(raw, 0)
    try:
        expanded = snappy.decompress(raw)
    except Exception:  # noqa: BLE001 -- the decompressor raises whatever the corrupt input trips over
        return None
    # The decompressor may give more or fewer bytes than the preamble declares; LevelDB rejects both.
    return expanded if declared is not None and declared[0] == len(expanded) else None


def _entry(raw: bytes, position: int, end: int) -> tuple[int, int, int, int] | None:
    """``(shared, non-shared, value length, start of the key part)`` of the entry at ``position``."""
    shared = varint(raw, position, end)
    non_shared = varint(raw, shared[1], end) if shared else None
    value_length = varint(raw, non_shared[1], end) if non_shared else None
    if shared is None or non_shared is None or value_length is None:
        return None
    return shared[0], non_shared[0], value_length[0], value_length[1]


def _block(data: bytes, offset: int, size: int) -> list[tuple[bytes, bytes]] | None:
    """The ``(key, value)`` entries of the block at ``offset``; None when it cannot be read."""
    raw = _contents(data, offset, size)
    if raw is None or len(raw) < _RESTART:
        return None
    restarts = struct.unpack_from("<I", raw, len(raw) - _RESTART)[0]
    end = len(raw) - _RESTART - _RESTART * restarts
    entries: list[tuple[bytes, bytes]] = []
    position, key = 0, b""
    while 0 <= position < end:
        entry = _entry(raw, position, end)
        if entry is None:
            return None
        shared, non_shared, value_length, start = entry
        if shared > len(key) or start + non_shared + value_length > end:
            return None
        key = key[:shared] + raw[start : start + non_shared]
        entries.append((key, raw[start + non_shared : start + non_shared + value_length]))
        position = start + non_shared + value_length
    return entries if end >= 0 else None


def _handle(raw: bytes) -> tuple[int, int] | None:
    first = varint(raw, 0)
    second = varint(raw, first[1]) if first else None
    return (first[0], second[0]) if first and second else None


def _data_block(entries: list[tuple[bytes, bytes]]) -> list[tuple[int, str, bytes, bytes | None]] | None:
    """``(sequence, operation, key, value)`` of the internal keys of a data block; None when one of them is malformed."""
    records: list[tuple[int, str, bytes, bytes | None]] = []
    for internal, value in entries:
        if len(internal) < _INTERNAL_KEY_TRAILER:
            return None
        trailer = struct.unpack_from("<Q", internal, len(internal) - _INTERNAL_KEY_TRAILER)[0]
        kind = trailer & 0xFF
        if kind not in (_TAG_DELETE, _TAG_PUT):
            return None
        key = internal[:-_INTERNAL_KEY_TRAILER]
        records.append((trailer >> 8, PUT, key, value) if kind == _TAG_PUT else (trailer >> 8, DELETE, key, None))
    return records


def read_table(data: bytes, report: Report) -> Iterator[Record]:
    footer = max(len(data) - _FOOTER, 0)
    if len(data) < _FOOTER or data[-len(_MAGIC) :] != _MAGIC:
        report(footer, "table footer is not valid")
        return
    handles = [varint(data, footer)]
    for _ in range(3):
        handles.append(varint(data, handles[-1][1], len(data) - len(_MAGIC)) if handles[-1] else None)
    if handles[-1] is None:
        report(footer, "table footer is not valid")
        return
    index_offset, index_size = handles[2][0], handles[3][0]  # type: ignore[index]
    index = _block(data, index_offset, index_size)
    if index is None:
        report(index_offset, "index block cannot be read")
        return
    row_id = 0
    for _, encoded in index:
        handle = _handle(encoded)
        entries = _block(data, *handle) if handle else None
        records = _data_block(entries) if entries is not None else None
        if records is None:
            report(handle[0] if handle else index_offset, "data block cannot be read")
            continue
        for sequence, operation, key, value in records:
            yield Record(row_id, handle[0], sequence, operation, key, value)  # type: ignore[index]
            row_id += 1


# ----------------------------------------------------------------------
# A directory
# ----------------------------------------------------------------------


def read_records(path: Path, report: Report) -> Iterator[Record]:
    """The records of one log or table file."""
    data = path.read_bytes()
    reader = read_log if path.name.lower().endswith(LOG_SUFFIXES) else read_table
    return reader(data, report)
