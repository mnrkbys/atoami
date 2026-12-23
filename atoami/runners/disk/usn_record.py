# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""USN change journal records (``USN_RECORD_V2``, ``V3`` and ``V4``) and a reader for a collected ``$J``.

The decoder is shared: the UsnJrnl Rewind reads ``$J`` through it, and the USN records that
``$LogFile`` carries in its redo data have the same layout (docs/design/10-normalized-schema.md 10.6).
Layouts follow Microsoft's ``USN_RECORD_V2`` / ``V3`` / ``V4`` documentation. A V4 record carries the
ranges of a file that were written and no time or name; it is decoded as a :class:`UsnRangeRecord`,
which the readers that build the path map never receive (ADR-0065).
"""

from __future__ import annotations

import re
import struct
from typing import TYPE_CHECKING, NamedTuple

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.disk.mft_reader import REFERENCE_ENTRY_MASK, decode_utf16

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: ``FILE_ATTRIBUTE_DIRECTORY``.
ATTRIBUTE_DIRECTORY = 0x10
#: Records are 8-byte aligned; the smallest is a V2 header of 60 bytes padded to 64.
_ALIGNMENT = 8
_MIN_LENGTH = 0x40
_NAME_OFFSET = {2: 60, 3: 76}
#: Longest record per version: a 255-character name behind the version's header, rounded up to 8 bytes.
_MAX_LENGTH_BY_VERSION = {2: 576, 3: 592}
_READ_BLOCK = 1 << 20
_ZERO_WORD = bytes(_ALIGNMENT)
_NONZERO = re.compile(rb"[^\x00]")
_V2 = struct.Struct(
    "<IHHQQQQIIIIHH"
)  # length, major, minor, file ref, parent ref, usn, time, reason, source, security id, attributes, name length, name offset
_V3 = struct.Struct("<IHH16s16sQQIIIIHH")
#: length, major, minor, file ref, parent ref, usn, reason, source, remaining extents, number of extents, extent size
_V4 = struct.Struct("<IHH16s16sQIIIHH")
_EXTENT = struct.Struct("<qq")
#: A V4 record never crosses a 4 KiB journal block (ADR-0065), so no record is longer.
_V4_MAX_LENGTH = 4096


class UsnRecord(NamedTuple):
    usn: int
    entry: int
    sequence: int
    parent_entry: int
    parent_sequence: int
    #: FILETIME: 100-ns ticks since 1601-01-01 UTC.
    timestamp: int
    reason: int
    source_info: int
    security_id: int
    file_attributes: int
    name: str
    version: int
    #: Position of the record's first byte. ``parse_usn_record`` reports it relative to the buffer it was given;
    #: ``iter_journal_records`` gives the position within the ``$J`` (docs/design/10.6 ``details.offset``).
    offset: int

    @property
    def is_directory(self) -> bool:
        return bool(self.file_attributes & ATTRIBUTE_DIRECTORY)


class UsnRangeRecord(NamedTuple):
    """A ``USN_RECORD_V4``: the ranges of a file that were written, with no time, name, attributes or security ID."""

    usn: int
    entry: int
    sequence: int
    parent_entry: int
    parent_sequence: int
    reason: int
    source_info: int
    #: How many ranges the V4 records after this one still hold (0 on the last).
    remaining_extents: int
    #: ``(offset, length)`` of each range within the file, in record order.
    extents: tuple[tuple[int, int], ...]
    #: Position of the record's first byte, as for :attr:`UsnRecord.offset`.
    offset: int


def _reference(raw: bytes) -> tuple[int, int]:
    """Entry and sequence of a file reference; a 128-bit reference keeps them in its low 64 bits on NTFS."""
    (low,) = struct.unpack_from("<Q", raw)
    return low & REFERENCE_ENTRY_MASK, low >> 48


def _parse_range_record(buffer: bytes | memoryview, offset: int, length: int) -> UsnRangeRecord | None:
    """Decode a V4 record whose length is ``64 + 16 * NumberOfExtents`` with 16-byte extents, or None (10.6「V4のレコード」)."""
    if not _V4.size + _EXTENT.size <= length <= _V4_MAX_LENGTH:
        return None
    _length, _major, _minor, file_ref, parent_ref, usn, reason, source, remaining, count, extent_size = _V4.unpack_from(buffer, offset)
    if extent_size != _EXTENT.size or count == 0 or length != _V4.size + count * _EXTENT.size:
        return None
    entry, sequence = _reference(file_ref)
    parent_entry, parent_sequence = _reference(parent_ref)
    extents = tuple(_EXTENT.iter_unpack(buffer[offset + _V4.size : offset + length]))
    return UsnRangeRecord(usn, entry, sequence, parent_entry, parent_sequence, reason, source, remaining, extents, offset)


def parse_usn_record(buffer: bytes | memoryview, offset: int) -> tuple[UsnRecord | UsnRangeRecord, int] | None:
    """Decode the V2/V3/V4 record at ``offset`` and return ``(record, length)``, or None when the bytes are not one."""
    if offset + 8 > len(buffer):
        return None
    length, major, minor = struct.unpack_from("<IHH", buffer, offset)
    if length % _ALIGNMENT or length < _MIN_LENGTH or minor != 0 or major not in (2, 3, 4) or offset + length > len(buffer):
        return None
    if major == 4:  # noqa: PLR2004 -- USN_RECORD_V4
        range_record = _parse_range_record(buffer, offset, length)
        return None if range_record is None else (range_record, length)
    layout = _V2 if major == 2 else _V3  # noqa: PLR2004 -- USN_RECORD_V2
    if length < layout.size or length > _MAX_LENGTH_BY_VERSION[major]:
        return None
    fields = layout.unpack_from(buffer, offset)
    name_length, name_offset = fields[-2], fields[-1]
    if name_offset != _NAME_OFFSET[major] or name_length % 2 or name_offset + name_length > length:
        return None
    if major == 2:  # noqa: PLR2004
        _length, _major, _minor, file_ref, parent_ref, usn, timestamp, reason, source, security_id, attributes, _nl, _no = fields
        entry, sequence = file_ref & REFERENCE_ENTRY_MASK, file_ref >> 48
        parent_entry, parent_sequence = parent_ref & REFERENCE_ENTRY_MASK, parent_ref >> 48
    else:
        _length, _major, _minor, file_ref, parent_ref, usn, timestamp, reason, source, security_id, attributes, _nl, _no = fields
        entry, sequence = _reference(file_ref)
        parent_entry, parent_sequence = _reference(parent_ref)
    name = decode_utf16(bytes(buffer[offset + name_offset : offset + name_offset + name_length]))
    return (
        UsnRecord(usn, entry, sequence, parent_entry, parent_sequence, timestamp, reason, source, security_id, attributes, name, major, offset),
        length,
    )


def _decode_block(buffer: bytes, limit: int) -> tuple[list[UsnRecord | UsnRangeRecord], int]:
    """Decode the records that start below ``limit``; return them with the position reached."""
    records: list[UsnRecord | UsnRangeRecord] = []
    position = 0
    while position < limit:
        parsed = parse_usn_record(buffer, position)
        if parsed is not None:
            record, length = parsed
            position += length
            records.append(record)
        elif buffer.startswith(_ZERO_WORD, position):
            # Padding and sparse regions are long runs of zeros; stepping over them 8 bytes at a time is far too slow.
            following = _NONZERO.search(buffer, position)
            position = len(buffer) if following is None else following.start() & ~(_ALIGNMENT - 1)
        else:
            position += _ALIGNMENT
    return records, position


def iter_journal_records(path: Path) -> Iterator[UsnRecord]:
    """Yield every V2/V3 record of a collected ``$J``, in file order (oldest first); the input of the path map, which takes no V4."""
    return (record for record in iter_journal_records_and_ranges(path) if isinstance(record, UsnRecord))


def iter_journal_records_and_ranges(path: Path) -> Iterator[UsnRecord | UsnRangeRecord]:
    """Yield every V2/V3/V4 record of a collected ``$J``, in file order (oldest first).

    A collected ``$J`` is the journal's allocated part: zero padding ends each 4 KiB block, and a
    sparse head may be present. Where the bytes are not a record, the reader moves on by 8 bytes
    and tries again, which also steps over a damaged record without losing the ones after it.
    Each record's ``offset`` is its position within the file.
    """
    carry = b""
    base = 0  # file position of the first byte of ``carry``
    with path.open("rb") as handle:
        while block := handle.read(_READ_BLOCK):
            raise_if_canceled(f"reading {path.name}")
            buffer = carry + block
            # Stop short of the end so that a record cut by the block is read whole from the next one.
            records, position = _decode_block(buffer, len(buffer) - _V4_MAX_LENGTH)
            carry = buffer[position:]
            yield from (record._replace(offset=base + record.offset) for record in records)
            base += position
    for record in _decode_block(carry, len(carry))[0]:
        yield record._replace(offset=base + record.offset)
