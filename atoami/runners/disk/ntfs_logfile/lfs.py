# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Log File Service layer of ``$LogFile`` (docs/design/10-normalized-schema.md 10.6「$LogFileの読み取り」).

``$LogFile`` is a circular log. Pages 0 and 1 are restart pages (``RSTR``); the rest are
log pages (``RCRD``) that hold log records back to back. A record can continue on the
next page, and the last page of the ring continues at the first. The page at the end of
the log being written may exist only in a tail/fast page, with the ring page still holding
the previous lap; such a continuation is read from that copy.

This module stops at the log record: header fields plus the client data bytes. What the
bytes mean (NTFS redo/undo operations) is ``records.py``'s concern, because every NTFS
reader of the log needs this layer and only some need that one.

The layout rules are re-derived from the on-disk format; the references are LogFileParser
(jschicht, MIT) and ntfslog (Sootmark, MIT/Apache-2.0). The Linux kernel's ``fs/ntfs3`` is
GPL-2.0-only and was read for behaviour only (ADR-0052).
"""

from __future__ import annotations

import mmap
import struct
from array import array
from bisect import bisect_left
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple, Self

from atoami.core.operation_control import raise_if_canceled

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from types import TracebackType

E_LOGFILE_INVALID = "E_PARSE_LOGFILE_INVALID"

SECTOR_SIZE = 512
MAX_PAGE_SIZE = 0x10000
#: The update sequence array follows the 8-byte multi-sector header.
_MIN_USA_OFFSET = 8
RESTART_SIGNATURE = b"RSTR"
RECORD_PAGE_SIGNATURE = b"RCRD"
#: Pages 0 and 1.
RESTART_PAGE_COUNT = 2
#: LFS 1.1 puts two tail pages after the restart pages and starts the ring behind them;
#: LFS 2.0 puts 32 fast pages there (ntfs3 and ntfslog agree on both starts).
FIRST_LOG_PAGE = {(1, 1): 4, (2, 0): 0x22}
SUPPORTED_VERSIONS = frozenset(FIRST_LOG_PAGE)

LOG_RECORD_HEADER_SIZE = 0x30
#: A record header names its own position, so a bound on the data only has to keep a false
#: positive from asking for the whole file. The largest real records are table dumps (about 40 KB).
MAX_CLIENT_DATA_LENGTH = 0x100000
RECORD_TYPE_UPDATE = 1
RECORD_TYPE_CHECKPOINT = 2

#: Written by LFS when it formats the log; a page that still holds it was never used.
_UNUSED_SIGNATURES = (b"\xff\xff\xff\xff", b"\x00\x00\x00\x00")
_PAGE_CACHE_SIZE = 128
_ALIGNMENT = 8

_PAGE_HEADER = struct.Struct("<4sHHQIHHH")  # signature, usa_offset, usa_count, last_lsn, flags, page_count, page_position, next_record_offset
_RESTART_HEADER = struct.Struct("<4sHHQIIHhh")  # ... chkdsk_lsn, system_page_size, log_page_size, restart_offset, minor, major
_RESTART_AREA = struct.Struct("<QHHHHIHHQIHHI")
#: Where an RCRD header says which ring page a tail/fast page copies: a byte position, 8 bytes at 0x08 in LFS 1.1 (in the place of the
#: last LSN), 4 bytes at 0x3C in LFS 2.0 (ntfs3 ``hdr_file_off``). LFS 1.1 then takes the lap from the last end LSN at 0x20.
_FAST_PAGE_TARGET = struct.Struct("<I")
_FAST_PAGE_TARGET_OFFSET = 0x3C
_LAST_END_LSN = struct.Struct("<Q")
_LAST_END_LSN_OFFSET = 0x20
_RECORD_HEADER = struct.Struct("<QQQIHHIIH")  # lsn, previous, undo_next, client_data_length, client_seq, client_index, type, transaction_id, flags


class LogFileInvalidError(ValueError):
    """The ``$LogFile`` cannot be read as an LFS log at all (``E_PARSE_LOGFILE_INVALID``)."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"{E_LOGFILE_INVALID}: {detail}")


@dataclass(frozen=True, slots=True)
class LogLayout:
    """What the restart page says about the ring."""

    major: int
    minor: int
    page_size: int
    #: Index of the first ring page; the pages before it (after the restart pages) are
    #: LFS 1.1 tail pages or LFS 2.0 fast pages.
    first_log_page: int
    page_count: int
    seq_number_bits: int
    page_data_offset: int
    current_lsn: int

    @property
    def offset_mask(self) -> int:
        """Bits of an LSN that hold the position (the rest is the lap)."""
        return (1 << (64 - self.seq_number_bits)) - 1

    def lap(self, lsn: int) -> int:
        """How many times the log has wrapped when this LSN was written."""
        return lsn >> (64 - self.seq_number_bits)


class LogRecord(NamedTuple):
    """One log record, with its client data left undecoded."""

    lsn: int
    previous_lsn: int
    undo_next_lsn: int
    transaction_id: int
    record_type: int
    flags: int
    client_data: bytes
    #: Byte position of the record header inside ``$LogFile``.
    file_offset: int


class _Page(NamedTuple):
    data: bytes
    #: The last LSN of the page; for an LFS 1.1 tail page, whose field holds the copied position instead, the last end LSN.
    last_lsn: int
    page_count: int
    page_position: int
    next_record_offset: int
    #: Byte position in the file of the ring page a tail/fast page copies; None for a ring page.
    copy_offset: int | None
    #: The lap the page was written in: that of ``last_lsn``, plus one when the page (for a copy, the page it copies) lies before the
    #: one ``last_lsn`` names, which only a record running over the end of the ring does (ntfs3 ``base_lsn``).
    lap: int


def _apply_fixups(page: bytearray, page_size: int) -> bool:
    """Undo the update sequence array of one page in place; False when it does not match."""
    if len(page) < page_size or page_size % SECTOR_SIZE:
        return False
    usa_offset, usa_count = struct.unpack_from("<HH", page, 4)
    sectors = page_size // SECTOR_SIZE
    if usa_count != sectors + 1 or usa_offset < _MIN_USA_OFFSET or usa_offset + 2 * usa_count > page_size:
        return False
    check = bytes(page[usa_offset : usa_offset + 2])
    for index in range(1, usa_count):
        end = index * SECTOR_SIZE - 2
        if bytes(page[end : end + 2]) != check:
            return False
        page[end : end + 2] = page[usa_offset + 2 * index : usa_offset + 2 * index + 2]
    return True


def _valid_page_size(size: int) -> bool:
    return SECTOR_SIZE <= size <= MAX_PAGE_SIZE and size & (size - 1) == 0


class _Restart(NamedTuple):
    major: int
    minor: int
    page_size: int
    seq_number_bits: int
    page_data_offset: int
    current_lsn: int
    file_size: int


def _parse_restart_page(buffer: mmap.mmap | bytes, offset: int) -> _Restart | None:
    """Read one restart page, or None when it is not a usable ``RSTR`` page."""
    if offset + _RESTART_HEADER.size > len(buffer) or bytes(buffer[offset : offset + 4]) != RESTART_SIGNATURE:
        return None
    _sig, _usa_offset, _usa_count, _chkdsk_lsn, system_page_size, log_page_size, restart_offset, minor, major = _RESTART_HEADER.unpack_from(
        buffer, offset
    )
    if not _valid_page_size(system_page_size) or not _valid_page_size(log_page_size) or offset + system_page_size > len(buffer):
        return None
    page = bytearray(buffer[offset : offset + system_page_size])
    if not _apply_fixups(page, system_page_size) or restart_offset + _RESTART_AREA.size > system_page_size:
        return None
    (
        current_lsn,
        _clients,
        _free,
        _in_use,
        _flags,
        seq_bits,
        _length,
        _client_array,
        file_size,
        _last_data,
        _header_length,
        data_offset,
        _open_count,
    ) = _RESTART_AREA.unpack_from(page, restart_offset)
    if not 0 < seq_bits < 64 or not 0x28 <= data_offset < log_page_size:  # noqa: PLR2004 -- 0x28 is the RCRD header before the update sequence array
        return None
    return _Restart(major, minor, log_page_size, seq_bits, data_offset, current_lsn, file_size)


def _read_layout(buffer: mmap.mmap | bytes) -> LogLayout:
    """Pick the restart page to trust and derive the ring geometry from it."""
    candidates: list[_Restart] = []
    first = _parse_restart_page(buffer, 0)
    if first is not None:
        candidates.append(first)
    # The second restart page starts one system page in. Without the first, try the usual sizes.
    for size in (first.page_size,) if first is not None else (4096, 8192, 2048, 1024, 512, 16384, 32768, 65536):
        second = _parse_restart_page(buffer, size)
        if second is not None:
            candidates.append(second)
            break
    if not candidates:
        msg = "neither restart page (RSTR) could be read"
        raise LogFileInvalidError(msg)
    # The restart pages are written alternately, so the later one is the current one.
    restart = max(candidates, key=lambda candidate: candidate.current_lsn)
    version = (restart.major, restart.minor)
    if version not in SUPPORTED_VERSIONS:
        msg = f"unsupported LFS version {restart.major}.{restart.minor} (supported: 1.1 and 2.0)"
        raise LogFileInvalidError(msg)

    size = len(buffer) if restart.file_size <= 0 else min(len(buffer), restart.file_size)
    page_count = size // restart.page_size
    first_log_page = FIRST_LOG_PAGE[version]
    if page_count <= first_log_page:
        msg = f"the file holds {page_count} pages, fewer than the {first_log_page} that precede the log area"
        raise LogFileInvalidError(msg)
    return LogLayout(
        major=restart.major,
        minor=restart.minor,
        page_size=restart.page_size,
        first_log_page=first_log_page,
        page_count=page_count,
        seq_number_bits=restart.seq_number_bits,
        page_data_offset=restart.page_data_offset,
        current_lsn=restart.current_lsn,
    )


class LogFile:
    """A readable ``$LogFile``: an index of every record in it, and the records in LSN order.

    Opening scans the log pages once to index the records. The file stays memory-mapped
    and pages are decoded on demand, so memory is the index (16 bytes per record) plus a
    small page cache, whatever the size of the log.
    """

    def __init__(self, path: Path) -> None:
        self._file = path.open("rb")
        try:
            self._buffer = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError as exc:  # an empty file cannot be mapped
            self._file.close()
            msg = f"{path.name} is empty"
            raise LogFileInvalidError(msg) from exc
        self._pages: OrderedDict[int, _Page | None] = OrderedDict()
        self.unreadable_pages: set[int] = set()
        #: Ring page index -> the tail/fast pages that copy it; built when a continuation first needs one.
        self._copies: dict[int, list[int]] | None = None
        #: Records whose header was found but whose data could not be read in full.
        self.dropped_records = 0
        try:
            self.layout = _read_layout(self._buffer)
            self._lsns, self._positions = self._index_records()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._buffer.close()
        self._file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()

    def __len__(self) -> int:
        return len(self._lsns)

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------

    def _page(self, index: int) -> _Page | None:
        """The fixed-up log page ``index``, or None when it is unused or damaged.

        A damaged page is remembered in ``unreadable_pages``; an unused one (never written,
        so still in the formatted state) is not damage.
        """
        if index in self._pages:
            self._pages.move_to_end(index)
            return self._pages[index]
        layout = self.layout
        start = index * layout.page_size
        raw = self._buffer[start : start + layout.page_size]
        page: _Page | None = None
        if len(raw) == layout.page_size and raw[:4] != RECORD_PAGE_SIGNATURE and raw[:4] in _UNUSED_SIGNATURES:
            pass
        else:
            data = bytearray(raw)
            if len(raw) == layout.page_size and raw[:4] == RECORD_PAGE_SIGNATURE and _apply_fixups(data, layout.page_size):
                _sig, _usa_offset, _usa_count, last_lsn, _flags, page_count, page_position, next_record_offset = _PAGE_HEADER.unpack_from(data, 0)
                copy_offset = None
                if index < layout.first_log_page:
                    if layout.major == 1:
                        copy_offset = last_lsn
                        (last_lsn,) = _LAST_END_LSN.unpack_from(data, _LAST_END_LSN_OFFSET)
                    else:
                        (copy_offset,) = _FAST_PAGE_TARGET.unpack_from(data, _FAST_PAGE_TARGET_OFFSET)
                own = index if copy_offset is None else copy_offset // layout.page_size
                named = (last_lsn & layout.offset_mask) * _ALIGNMENT // layout.page_size
                lap = layout.lap(last_lsn) + (1 if own < named else 0)
                page = _Page(bytes(data), last_lsn, page_count, page_position, next_record_offset, copy_offset, lap)
            else:
                self.unreadable_pages.add(index)
        self._pages[index] = page
        if len(self._pages) > _PAGE_CACHE_SIZE:
            self._pages.popitem(last=False)
        return page

    def _is_auxiliary(self, position: int) -> bool:
        """Whether a file position lies in the pages between the restart pages and the ring."""
        return position < self.layout.first_log_page * self.layout.page_size

    def _copies_of(self, ring_index: int) -> list[_Page]:
        """The tail/fast pages that hold a copy of a ring page: those whose header names its position."""
        layout = self.layout
        if self._copies is None:
            self._copies = {}
            for index in range(RESTART_PAGE_COUNT, layout.first_log_page):
                page = self._page(index)
                if page is None or page.copy_offset is None:
                    continue
                target, within = divmod(page.copy_offset, layout.page_size)
                if not within and layout.first_log_page <= target < layout.page_count:
                    self._copies.setdefault(target, []).append(index)
        return [page for index in self._copies.get(ring_index, ()) if (page := self._page(index)) is not None]

    # ------------------------------------------------------------------
    # Indexing
    # ------------------------------------------------------------------

    def _index_records(self) -> tuple[array, array]:
        """Find every record header and return ``(lsns, positions)`` sorted by LSN.

        A header is accepted when its LSN names its own file position and the rest of the
        header is plausible. That also finds the records in the slack of a page and the ones
        from earlier laps that nothing has overwritten, which is what the design asks for.
        """
        layout = self.layout
        lsns: list[int] = []
        positions: list[int] = []
        words = (layout.page_size - layout.page_data_offset) // _ALIGNMENT
        mask = layout.offset_mask
        for index in range(layout.first_log_page, layout.page_count):
            raise_if_canceled("indexing the $LogFile")
            page = self._page(index)
            if page is None:
                continue
            base = index * layout.page_size + layout.page_data_offset
            expected = base // _ALIGNMENT
            values = struct.unpack_from(f"<{words}Q", page.data, layout.page_data_offset)
            for word_index, value in enumerate(values):
                if value & mask == expected + word_index and value:
                    position = base + word_index * _ALIGNMENT
                    if self._header_at(index, position - index * layout.page_size) is not None:
                        lsns.append(value)
                        positions.append(position)

        order = sorted(range(len(lsns)), key=lsns.__getitem__)
        sorted_lsns = array("Q", (lsns[i] for i in order))
        sorted_positions = array("Q", (positions[i] for i in order))
        self._add_auxiliary_records(sorted_lsns, sorted_positions)
        return sorted_lsns, sorted_positions

    def _header_at(self, page_index: int, page_offset: int) -> tuple[int, int, int, int, int, int, int] | None:
        """Decode and sanity-check the record header at a position, or None.

        Returns ``(lsn, previous_lsn, undo_next_lsn, client_data_length, record_type, transaction_id, flags)``.
        """
        cursor = _Cursor(self, page_index, page_offset)
        raw = cursor.read_header()
        if raw is None:
            return None
        lsn, previous, undo_next, length, _seq, _index, record_type, transaction_id, flags = _RECORD_HEADER.unpack_from(raw)
        if record_type not in (RECORD_TYPE_UPDATE, RECORD_TYPE_CHECKPOINT) or length > MAX_CLIENT_DATA_LENGTH or previous > lsn or undo_next > lsn:
            return None
        return lsn, previous, undo_next, length, record_type, transaction_id, flags

    def _add_auxiliary_records(self, lsns: array, positions: array) -> None:
        """Add records that only the tail/fast pages hold.

        Those pages are snapshots of ring pages written ahead of the ring (LFS 2.0 fast
        pages) or alongside it (LFS 1.1 tail pages), so their records normally exist in the
        ring too and only the missing ones are added: the same LSN is output once. A record
        in such a page does not sit at the position its LSN names -- only at the same offset
        inside the page, which is what identifies a header here.
        """
        layout = self.layout
        mask = layout.offset_mask
        words = (layout.page_size - layout.page_data_offset) // _ALIGNMENT
        ring_start = layout.first_log_page * layout.page_size
        ring_end = layout.page_count * layout.page_size
        extra: dict[int, int] = {}
        for index in range(RESTART_PAGE_COUNT, layout.first_log_page):
            page = self._page(index)
            if page is None:
                continue
            values = struct.unpack_from(f"<{words}Q", page.data, layout.page_data_offset)
            for word_index, value in enumerate(values):
                page_offset = layout.page_data_offset + word_index * _ALIGNMENT
                named = (value & mask) * _ALIGNMENT
                if not value or not ring_start <= named < ring_end or named % layout.page_size != page_offset:
                    continue
                if self._lsn_known(lsns, value) or value in extra:
                    continue
                if self._header_at(index, page_offset) is not None:
                    extra[value] = index * layout.page_size + page_offset
        for lsn, position in extra.items():
            at = bisect_left(lsns, lsn)
            lsns.insert(at, lsn)
            positions.insert(at, position)

    @staticmethod
    def _lsn_known(lsns: array, lsn: int) -> bool:
        at = bisect_left(lsns, lsn)
        return at < len(lsns) and lsns[at] == lsn

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def records(self) -> Iterator[LogRecord]:
        """Yield every record in LSN order.

        A record whose data cannot be read in full (its continuation lies in a damaged or
        foreign page) is skipped and counted in ``dropped_records``.
        """
        layout = self.layout
        self.dropped_records = 0
        for lsn, position in zip(self._lsns, self._positions, strict=True):
            page_index, page_offset = divmod(position, layout.page_size)
            cursor = _Cursor(self, page_index, page_offset)
            raw = cursor.read_header()
            if raw is None:
                self.dropped_records += 1
                continue
            _lsn, previous, undo_next, length, _seq, _index, record_type, transaction_id, flags = _RECORD_HEADER.unpack_from(raw)
            data = cursor.read(length, lsn)
            if data is None:
                self.dropped_records += 1
                continue
            yield LogRecord(lsn, previous, undo_next, transaction_id, record_type, flags, data, position)


class _Cursor:
    """A read position inside the log that follows a record across page boundaries."""

    def __init__(self, log: LogFile, page_index: int, page_offset: int) -> None:
        self._log = log
        self._page_index = page_index
        self._offset = page_offset
        self._wrapped = False
        #: The tail/fast page read instead of the stale ring page the cursor is on.
        self._copy: _Page | None = None

    def _next_page(self, current: _Page) -> int | None:
        layout = self._log.layout
        if self._log._is_auxiliary(self._page_index * layout.page_size):  # noqa: SLF001 -- same module
            # A multi-page write fills consecutive fast pages; any other neighbour is unrelated.
            following = self._page_index + 1
            page = self._log._page(following) if following < layout.first_log_page else None  # noqa: SLF001
            if page is None or page.page_count != current.page_count or page.page_position != current.page_position + 1:
                return None
            return following
        following = self._page_index + 1
        if following >= layout.page_count:
            following = layout.first_log_page
            self._wrapped = True
        return following

    def read_header(self) -> bytes | None:
        """Read a record header. Its LSN comes first, so a header that continues on the next page is checked against its own lap too."""
        first = self.read(_ALIGNMENT, None)
        if first is None:
            return None
        (lsn,) = struct.unpack("<Q", first)
        rest = self.read(LOG_RECORD_HEADER_SIZE - _ALIGNMENT, lsn)
        return None if rest is None else first + rest

    def read(self, count: int, record_lsn: int | None) -> bytes | None:
        """Read ``count`` bytes, continuing on following pages; None when that fails.

        ``record_lsn`` names the record being read. The pages the record continues on must
        belong to its lap (or the next, once the ring wrapped), otherwise they are another
        lap's data and splicing them in would invent bytes that were never logged.
        """
        layout = self._log.layout
        out = bytearray()
        remaining = count
        while remaining > 0:
            page = self._copy or self._log._page(self._page_index)  # noqa: SLF001
            if page is None:
                return None
            if self._offset >= layout.page_size:
                following = self._next_page(page)
                if following is None:
                    return None
                self._page_index, self._offset, self._copy = following, layout.page_data_offset, None
                continue
            if record_lsn is not None and self._offset == layout.page_data_offset and not self._belongs(page, record_lsn):
                self._copy = self._latest_copy(page, record_lsn)
                if self._copy is None:
                    return None
                page = self._copy
            take = min(remaining, layout.page_size - self._offset)
            out += page.data[self._offset : self._offset + take]
            self._offset += take
            remaining -= take
        return bytes(out)

    def _belongs(self, page: _Page, record_lsn: int) -> bool:
        if page.last_lsn < record_lsn:
            return False
        return page.lap == self._expected_lap(record_lsn)

    def _expected_lap(self, record_lsn: int) -> int:
        return self._log.layout.lap(record_lsn) + (1 if self._wrapped else 0)

    def _latest_copy(self, page: _Page, record_lsn: int) -> _Page | None:
        """The newest tail/fast page copy that continues the record, when the ring page is still the previous lap's.

        The end of a log being written is put in those pages before the ring. A ring page of the record's lap or a later
        one is not replaced: a copy would then be older than the page, and splicing it would invent bytes.
        """
        layout = self._log.layout
        if self._log._is_auxiliary(self._page_index * layout.page_size) or page.lap >= self._expected_lap(record_lsn):  # noqa: SLF001
            return None
        copies = (copy for copy in self._log._copies_of(self._page_index) if self._belongs(copy, record_lsn))  # noqa: SLF001
        return max(copies, key=lambda copy: (copy.lap, copy.last_lsn), default=None)
