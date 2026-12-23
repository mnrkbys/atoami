# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Internet Explorer ``index.dat`` capability of the browser runners: one row per record the hash tables lead to (ADR-0160).

``index.dat`` is the MSIE Cache File (MSIECF) of Internet Explorer 4 to 9. The layout is read from libmsiecf's format document
(``MSIE Cache File (index.dat) format``, libyal/libmsiecf), for the versions 4.7 and 5.2 only. A record is found only through the hash
tables: records in blocks no table points to (deleted ones) are not recovered. The file is read as the evidence itself, never copied.

Docs: docs/design/10-normalized-schema.md 10.11「Internet ExplorerのWebCacheとindex.dat」.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from atoami.runners.browser.rows import W_DATABASE_UNREADABLE, W_INDEX_DAT_INVALID, W_VALUE_TYPE_MISMATCH, Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator

SIGNATURE = b"Client UrlCache MMF Ver "
#: The browser the rows of this file are named after: it is the one that wrote ``index.dat``.
BROWSER = "internet_explorer"
#: The folders of the daily and weekly history, whose secondary time (record offset 8) is the host's local time.
LOCAL_HISTORY_PREFIX = "mshist01"

_VERSION_END = 28  # the signature and version string is 28 bytes with its end-of-string character
_HEADER_SIZE = 72
_FIRST_HASH_OFFSET = 32
_CACHE_DIRECTORY_COUNT = 72
_CACHE_DIRECTORY_ENTRY = 12
_CACHE_DIRECTORY_NAME = 4
_BLOCK = 128
_INT64_LIMIT = 1 << 63
#: Where a URL or LEAK record's strings can start: its fixed fields take the first 104 bytes (a REDR record's, 16).
_VARIABLE_AREA = 104
_FIRST_RECORD = 0x4000
#: The allocation bitmap runs from here to the first record: bit n (least significant bit first) is the block n * 128 bytes after 0x4000.
_ALLOCATION_BITMAP = 592
#: The lowest of the five flag bits in a hash item's hash value, set when the entry is unused.
_HASH_FLAG_UNUSED = 0x01
_HASH_SIGNATURE = b"HASH"
_HASH_RECORD = 4096
_HASH_HEADER = 16
_HASH_NEXT = 8
_HASH_ITEM = 8
_RECORD_SIGNATURES = {b"URL ": "URL", b"REDR": "REDR", b"LEAK": "LEAK"}
#: ``allocation_state`` by (the bitmap allocates the record's blocks, an entry that points to it is in use).
_ALLOCATION_STATES = {
    (True, True): "allocated",
    (False, False): "deallocated",
    (True, False): "allocated_entry_unused",
    (False, True): "deallocated_entry_in_use",
}
_SECONDARY_TIME = 8
_PRIMARY_TIME = 16
_EXPIRATION = 24
_FILE_SIZE = 32
_FILE_SIZE_HIGH = 36
_REDR_LOCATION = 16
_LEAK_CACHE_DIRECTORY = 56
_LEAK_FILENAME = 60
_LEAK_LAST_SYNC = 92
_LEAK_SIZE = _LEAK_LAST_SYNC + 4


@dataclass(frozen=True, slots=True)
class _Layout:
    """Where the fields of a ``URL `` record are, per version of the file (offsets from the start of the record)."""

    location: int
    cache_directory: int
    filename: int
    flags: int
    data_offset: int
    data_size: int
    last_checked: int
    hits: int
    last_sync: int
    #: ``4.7`` holds the expiration as a FILETIME, ``5.2`` as a FAT date time.
    expiration_is_filetime: bool
    #: ``5.2`` extends the cached file size with the 32 bits at offset 36.
    size_has_high_part: bool

    @property
    def size(self) -> int:
        """The shortest record that holds every field."""
        return self.last_sync + 4


LAYOUTS = {
    "4.7": _Layout(56, 60, 64, 68, 72, 76, 84, 88, 96, expiration_is_filetime=True, size_has_high_part=False),
    "5.2": _Layout(52, 56, 60, 64, 68, 72, 80, 84, 92, expiration_is_filetime=False, size_has_high_part=True),
}


def _u32(data: bytes, offset: int) -> int:
    return int(struct.unpack_from("<I", data, offset)[0])


def _u64(data: bytes, offset: int) -> int:
    return int(struct.unpack_from("<Q", data, offset)[0])


def fat_time(raw: int) -> str | None:
    """A FAT date time (the date in the low 16 bits, the time in the high 16) as ``YYYY-MM-DDTHH:MM:SS``; 0 and an impossible date are None.

    It carries no time zone, so it is kept as the calendar time it spells (10.11「index.datのエントリ」).
    """
    if raw == 0:
        return None
    date, clock = raw & 0xFFFF, raw >> 16
    try:
        return datetime(1980 + (date >> 9), (date >> 5) & 0xF, date & 0x1F, clock >> 11, (clock >> 5) & 0x3F, (clock & 0x1F) * 2).isoformat()  # noqa: DTZ001 -- no zone
    except ValueError:
        return None


def local_time(filetime: int) -> str | None:
    """A FILETIME spelled as the calendar time it counts, without a time zone; ``None`` for 0, a negative value or one past year 9999."""
    if filetime <= 0:
        return None
    try:
        return (datetime(1601, 1, 1) + timedelta(microseconds=filetime // 10)).isoformat(timespec="microseconds")  # noqa: DTZ001 -- local time, no zone
    except OverflowError:
        return None


class _Records:
    """One ``index.dat``: its bytes, the cache directory table and the strings a record points to."""

    def __init__(self, data: bytes, layout: _Layout, version: str, read: Read) -> None:
        self.data = data
        self.layout = layout
        self.version = version
        self.read = read
        self.directories = self._cache_directories()
        self.local_history = read.source.path.parent.name.lower().startswith(LOCAL_HISTORY_PREFIX)
        self.columns = {column.name: column for column in read.capability.columns}

    def _cache_directories(self) -> list[str]:
        count = _u32(self.data, _CACHE_DIRECTORY_COUNT)
        count = min(count, (len(self.data) - _HEADER_SIZE - 4) // _CACHE_DIRECTORY_ENTRY)
        start = _HEADER_SIZE + 4
        return [
            self.data[start + index * _CACHE_DIRECTORY_ENTRY + _CACHE_DIRECTORY_NAME : start + (index + 1) * _CACHE_DIRECTORY_ENTRY].decode(
                "ascii", "replace"
            )
            for index in range(count)
        ]

    def invalid(self, why: str) -> None:
        self.read.notes.add(W_INDEX_DAT_INVALID, f"{self.read.source.relative}: {why}", self.read.source.relative)

    def text(self, fields: Fields, name: str, start: int, end: int, relative: int, *, first: int) -> None:  # noqa: PLR0913 -- where the record is and the string in it
        """The NUL-ended string ``relative`` bytes into the record, kept as UTF-8 text (or as hexadecimal in ``details`` when it is not).

        ``first`` is where the record's variable area begins, after its fixed fields; ``relative`` 0 says there is no string. A string
        that starts inside the fixed fields or past the record's end, or that has no NUL before the record's end, is no string the
        record holds: the column is null, the offset and reason (and the bytes of an unterminated one) are kept in ``details.invalid_columns``,
        and ``W_BROWSER_INDEX_DAT_INVALID`` is recorded (10.11「index.datのエントリ」).
        """
        if relative == 0:
            return
        if relative < first or start + relative >= end:
            self._invalid_string(fields, name, start, {"offset": relative, "reason": "starts outside the variable area of the record"})
            return
        first_byte = start + relative
        stop = self.data.find(b"\0", first_byte, end)
        if stop < 0:
            kept = {
                "offset": relative,
                "reason": "has no end-of-string character before the end of the record",
                "raw": self.data[first_byte:end].hex(),
            }
            self._invalid_string(fields, name, start, kept)
            return
        raw = self.data[first_byte:stop]
        try:
            fields.values[name] = raw.decode("utf-8")
        except UnicodeDecodeError:
            fields.note("undecodable_columns", name, raw.hex())

    def _invalid_string(self, fields: Fields, name: str, start: int, kept: dict[str, Any]) -> None:
        fields.note("invalid_columns", name, kept)
        self.invalid(f"the record at offset {start}: the {name} string {kept['reason']}")

    def cache_directory(self, fields: Fields, index: int) -> None:
        if index < len(self.directories):
            fields.values["cache_directory"] = self.directories[index]
        else:
            fields.details["cache_directory_index"] = index

    def fat(self, fields: Fields, name: str, raw: int) -> None:
        text = fat_time(raw)
        if text is not None:
            fields.values[name] = text

    def is_allocated(self, offset: int, blocks: int) -> bool | None:
        """Whether the allocation bitmap marks every block of the record as allocated; None when the bitmap does not reach the record."""
        first = (offset - _FIRST_RECORD) // _BLOCK
        last = first + blocks - 1
        if _ALLOCATION_BITMAP + last // 8 >= min(_FIRST_RECORD, len(self.data)):
            return None
        held = int.from_bytes(self.data[_ALLOCATION_BITMAP + first // 8 : _ALLOCATION_BITMAP + last // 8 + 1], "little")
        wanted = ((1 << blocks) - 1) << (first % 8)
        return held & wanted == wanted

    def record(self, offset: int, kind: str, row_id: int, *, entry_in_use: bool) -> dict[str, Any] | None:
        data = self.data
        blocks = _u32(data, offset + 4)
        end = offset + blocks * _BLOCK
        minimum = {"URL": self.layout.size, "REDR": _REDR_LOCATION, "LEAK": _LEAK_SIZE}[kind]
        # The range the record declares must lie in the file and hold its fixed fields: a record cut short is not read, however much of it is left.
        if blocks == 0 or end > len(data) or end - offset < minimum:
            self.invalid(f"the {kind} record at offset {offset} declares {blocks} blocks, which the file does not hold or which are too few")
            return None
        fields = Fields(db_version=self.version)
        fields.values["record_type"] = kind
        allocated = self.is_allocated(offset, blocks)
        if allocated is not None:
            fields.values["allocation_state"] = _ALLOCATION_STATES[allocated, entry_in_use]
        if kind == "REDR":
            self.text(fields, "location", offset, end, _REDR_LOCATION, first=_REDR_LOCATION)
        elif kind == "LEAK":
            self._leak(fields, offset, end)
        else:
            self._url(fields, offset, end)
        shaped = shape(self.read, row_id, self.version, fields)
        shaped["browser"] = BROWSER
        return shaped

    def _leak(self, fields: Fields, offset: int, end: int) -> None:
        data = self.data
        fields.values["cached_file_size"] = _u32(data, offset + _FILE_SIZE)
        self.cache_directory(fields, data[offset + _LEAK_CACHE_DIRECTORY])
        self.text(fields, "filename", offset, end, _u32(data, offset + _LEAK_FILENAME), first=_VARIABLE_AREA)
        self.fat(fields, "last_sync_time_fat", _u32(data, offset + _LEAK_LAST_SYNC))

    def _url(self, fields: Fields, offset: int, end: int) -> None:
        data, layout, columns = self.data, self.layout, self.columns
        size = _u32(data, offset + _FILE_SIZE)
        if layout.size_has_high_part:
            size |= _u32(data, offset + _FILE_SIZE_HIGH) << 32
        if size < _INT64_LIMIT:
            fields.values["cached_file_size"] = size
        else:
            # The two 32-bit halves join as an unsigned number, which an INTEGER column cannot hold: keep it in details and go on (10.11).
            fields.note("mismatched_columns", "cached_file_size", size)
            self.read.notes.add(W_VALUE_TYPE_MISMATCH, "column=cached_file_size", self.read.source.relative)
        fields.values["hit_count"] = _u32(data, offset + layout.hits)
        fields.values["cache_entry_flags"] = _u32(data, offset + layout.flags)
        self.cache_directory(fields, data[offset + layout.cache_directory])
        self.text(fields, "location", offset, end, _u32(data, offset + layout.location), first=_VARIABLE_AREA)
        self.text(fields, "filename", offset, end, _u32(data, offset + layout.filename), first=_VARIABLE_AREA)
        self._data(fields, offset, end)
        primary, secondary = _u64(data, offset + _PRIMARY_TIME), _u64(data, offset + _SECONDARY_TIME)
        fill_time(fields, columns["primary_time"], primary)
        if self.local_history:
            # The secondary time of a daily or weekly history is the host's local time: not a point on the UTC time axis (10.11).
            text = local_time(secondary)
            if text is not None:
                fields.values["local_secondary_time"] = text
            elif secondary != 0:
                fields.note("unconvertible_times", "local_secondary_time", secondary)
        else:
            fill_time(fields, columns["secondary_time"], secondary)
        if layout.expiration_is_filetime:
            fill_time(fields, columns["expiration_time"], _u64(data, offset + _EXPIRATION))
        else:
            self.fat(fields, "expiration_time_fat", _u32(data, offset + _EXPIRATION))
        self.fat(fields, "last_checked_time_fat", _u32(data, offset + layout.last_checked))
        self.fat(fields, "last_sync_time_fat", _u32(data, offset + layout.last_sync))

    def _data(self, fields: Fields, offset: int, end: int) -> None:
        start, size = _u32(self.data, offset + self.layout.data_offset), _u32(self.data, offset + self.layout.data_size)
        if start and size and offset + start + size <= end:
            fields.values["data"] = self.data[offset + start : offset + start + size].hex()

    def hash_tables(self) -> Iterator[tuple[int, bool]]:
        """The (offset, entry in use) of each hash entry that leads to a record, in the order they are met; a table that cannot be followed ends the walk."""
        data = self.data
        table = _u32(data, _FIRST_HASH_OFFSET)
        seen_tables: set[int] = set()
        while table:
            if table in seen_tables:
                self.invalid(f"the hash tables loop back to offset {table}")
                return
            if table + _HASH_HEADER > len(data):
                self.invalid(f"a hash table at offset {table} lies outside the file")
                return
            if data[table : table + 4] != _HASH_SIGNATURE:
                self.invalid(f"the hash table at offset {table} has no HASH signature")
                return
            if table + _HASH_RECORD > len(data):
                self.invalid(f"the hash table at offset {table} lies outside the file")
                return
            seen_tables.add(table)
            for item in range(table + _HASH_HEADER, table + _HASH_RECORD, _HASH_ITEM):
                record_hash, record = _u32(data, item), _u32(data, item + 4)
                if record == record_hash or record % _BLOCK or record < _FIRST_RECORD or record + 8 > len(data):
                    continue
                if data[record : record + 4] in _RECORD_SIGNATURES:
                    yield record, not record_hash & _HASH_FLAG_UNUSED
            table = _u32(data, table + _HASH_NEXT)


def index_dat_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of one ``index.dat``; a file that is not an MSIE Cache File gives none and no warning (10.11「index.datの読み方」)."""
    try:
        data = read.source.path.read_bytes()
    except OSError as error:
        read.notes.add(W_DATABASE_UNREADABLE, str(error), read.source.relative)
        return
    if not data.startswith(SIGNATURE):
        return
    version = data[len(SIGNATURE) : _VERSION_END].split(b"\0", 1)[0].decode("ascii", "replace")
    layout = LAYOUTS.get(version)
    if layout is None or len(data) < _HEADER_SIZE + 4:
        why = f"version {version!r} is not read" if layout is None else "the file is shorter than its header"
        read.notes.add(W_INDEX_DAT_INVALID, f"{read.source.relative}: {why}", read.source.relative)
        return
    records = _Records(data, layout, version, read)
    row_id = 0
    # A record that several entries point to is one row, and its entry is in use when any of them is.
    entries: dict[int, bool] = {}
    for offset, in_use in records.hash_tables():
        entries[offset] = entries.get(offset, False) or in_use
    for offset, in_use in entries.items():
        row = records.record(offset, _RECORD_SIGNATURES[data[offset : offset + 4]], row_id, entry_in_use=in_use)
        if row is not None:
            yield row
            row_id += 1
