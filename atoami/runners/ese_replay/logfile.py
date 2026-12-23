# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading one ESE transaction log file: its header, its segments and the records in them.

A log file is a header sector followed by segments of one sector each. Every segment starts with a 40-byte header holding a
checksum of the segment and the position the segment has in the log; the records follow, padded with zero bytes to the end
of the segment. A record the engine could not fit in the rest of a segment is split into a ``FragmentBegin`` and
``Fragment`` records, which this reader puts back together. The layout is the one the Extensible Storage Engine source
documents (``_log/logread.cxx``, ``inc/log.hxx``, ``inc/_logstream.hxx``).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

from atoami.runners.ese_replay import checksum, records

if TYPE_CHECKING:
    from collections.abc import Iterator

SEGMENT_HEADER_SIZE = 40
SIGNATURE_SIZE = 28
_CHECKSUM_SEED = 0x89ABCDEF
_HEADER_SIZE = 4096
_MIN_SECTOR_SIZE = 512
_MAX_SECTOR_SIZE = 4096
_ATTACH_OFFSET = 671
_ATTACH_END = _ATTACH_OFFSET + 2048
_ATTACH_INFO_SIZE = 64
_FILETYPE_LOG = 3


@dataclass(frozen=True, slots=True)
class LogHeader:
    """The fields of a log file's header that replay uses."""

    generation: int
    sector_size: int
    header_sectors: int
    #: The size the log file is made, in sectors; the file on disk may be cut short.
    file_sectors: int
    sign_log: bytes
    #: The signature of each database the log names in its header, by the number the log uses for it.
    attached: dict[int, bytes]


@dataclass(frozen=True, slots=True)
class LogRecord:
    """One record, with the position it is read at: (generation, segment number, offset in the segment)."""

    generation: int
    segment: int
    offset: int
    data: bytes

    @property
    def record_type(self) -> int:
        return self.data[0]


def _old_format_checksum(data: bytes) -> int:
    """The 32-bit checksum of a header sector: the seed XORed with every 32-bit word but the first."""
    words = struct.unpack_from(f"<{len(data) // 4}I", data)
    checksum = _CHECKSUM_SEED
    for word in words[1:]:
        checksum ^= word
    return checksum


def _has_valid_geometry(sector_size: int, header_sectors: int, file_sectors: int) -> bool:
    """Whether the sector size and counts a header declares can be read as a log: a sector of the engine's sizes (a power of
    two from 512 to 4096 bytes), a header sector run that holds the 4096-byte header, and a file that holds at least one segment."""
    return (
        _MIN_SECTOR_SIZE <= sector_size <= _MAX_SECTOR_SIZE
        and sector_size & (sector_size - 1) == 0
        and header_sectors * sector_size >= _HEADER_SIZE
        and file_sectors > header_sectors
    )


def read_header(data: bytes) -> LogHeader | None:
    """The header of a log file's bytes; None when it is too short, fails its checksum, is not a log header or declares a geometry no log has."""
    if len(data) < _HEADER_SIZE or _old_format_checksum(data[:_HEADER_SIZE]) != struct.unpack_from("<I", data)[0]:
        return None
    if struct.unpack_from("<I", data, 667)[0] not in {0, _FILETYPE_LOG}:  # absent (0) in older headers
        return None
    generation, sector_size, header_sectors, file_sectors = struct.unpack_from("<IHHH", data, 4)
    if not _has_valid_geometry(sector_size, header_sectors, file_sectors):
        return None
    attached: dict[int, bytes] = {}
    offset = _ATTACH_OFFSET
    while offset + _ATTACH_INFO_SIZE <= _ATTACH_END and data[offset] != 0:
        dbid, names = data[offset], struct.unpack_from("<H", data, offset + 2)[0]
        attached[dbid] = bytes(data[offset + 36 : offset + 36 + SIGNATURE_SIZE])
        offset += _ATTACH_INFO_SIZE + names
    return LogHeader(
        generation=generation,
        sector_size=sector_size,
        header_sectors=header_sectors,
        file_sectors=file_sectors,
        sign_log=bytes(data[44 : 44 + SIGNATURE_SIZE]),
        attached=attached,
    )


def _valid_segments(data: bytes, header: LogHeader) -> list[bytes]:
    """The segments that carry the log, in order, up to the first that is unwritten, stale or damaged.

    A segment is the log's own when its checksum matches its number and its header names this generation and this position.
    The engine writes a partly filled segment twice, the second copy in the next sector with its checksum and position
    numbered as the first. When the segment at a sector fails, the next sector is checked as that segment's spare under the
    failed segment's number; a spare that passes takes its place, and the log ends there either way.
    """
    size = header.sector_size
    segments: list[bytes] = []
    number = header.header_sectors
    while (number + 1) * size <= len(data):
        segment = data[number * size : (number + 1) * size]
        if _is_segment(segment, header, number):
            segments.append(segment)
            number += 1
            continue
        spare = data[(number + 1) * size : (number + 2) * size]
        if len(spare) == size and _is_segment(spare, header, number):
            segments.append(spare)  # the primary is damaged: its spare, numbered as the primary, is the segment
        break
    return segments


def _is_segment(sector: bytes, header: LogHeader, number: int) -> bool:
    """Whether ``sector`` passes as segment ``number`` of this log: its checksum and its header position both match."""
    stored = struct.unpack_from("<Q", sector)[0]
    return checksum.segment_checksum(sector, number) == stored and _position(sector) == (header.generation, number)


def is_complete(data: bytes, header: LogHeader) -> bool:
    """Whether the segments that carry the log fill the file, as those of a log the engine closed because it was full do.

    The engine leaves the last sector of a log file unwritten, so a full log has one sector fewer than its file holds.
    """
    return header.header_sectors + len(_valid_segments(data, header)) >= header.file_sectors - 1


def _position(segment: bytes) -> tuple[int, int]:
    """(generation, segment number) from a segment's header."""
    _, number, generation = struct.unpack_from("<HHI", segment, 8)
    return generation, number


def read_records(data: bytes, header: LogHeader) -> Iterator[LogRecord]:
    """The records of a log file in order, fragments joined; reading stops at the end of the valid segments.

    Raises :class:`~atoami.runners.ese_replay.records.UnknownRecordTypeError` for a record this module cannot
    measure, since the records after it cannot be found.
    """
    fragment: bytearray | None = None
    fragment_total = 0
    fragment_at = (0, 0)
    for segment_bytes in _valid_segments(data, header):
        generation, number = _position(segment_bytes)
        offset = SEGMENT_HEADER_SIZE
        while offset < len(segment_bytes):
            record_type = segment_bytes[offset]
            if record_type == records.NOP:
                break
            if record_type == records.FRAGMENT_BEGIN:
                fragment_total, size = struct.unpack_from("<IH", segment_bytes, offset + 1)
                fragment = bytearray(segment_bytes[offset + 7 : offset + 7 + size])
                fragment_at = (number, offset)
                offset += 7 + size
            elif record_type == records.FRAGMENT:
                size = struct.unpack_from("<H", segment_bytes, offset + 1)[0]
                if fragment is None:
                    return
                fragment += segment_bytes[offset + 3 : offset + 3 + size]
                offset += 3 + size
                if len(fragment) >= fragment_total:
                    yield LogRecord(generation, fragment_at[0], fragment_at[1], bytes(fragment[:fragment_total]))
                    fragment = None
            else:
                size = records.record_size(segment_bytes, offset)
                if offset + size > len(segment_bytes):
                    return
                yield LogRecord(generation, number, offset, bytes(segment_bytes[offset : offset + size]))
                offset += size
