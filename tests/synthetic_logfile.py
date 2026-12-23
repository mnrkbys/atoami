# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Builders for small synthetic NTFS ``$LogFile`` images and the NTFS structures they carry.

The real log is tens of megabytes; these build the few pages a test needs, with the same
layout rules the reader depends on: restart pages, update sequence arrays, records that
continue on the next page, a ring that wraps, and the fast/tail pages before the ring.
Nothing here is a copy of sample data.
"""

from __future__ import annotations

import struct

PAGE_SIZE = 4096
DATA_OFFSET = 0x40
SEQ_BITS = 40
FIRST_LOG_PAGE = {(2, 0): 0x22, (1, 1): 4}
SECTOR = 512

# NTFS redo/undo operation codes the tests use.
NOOP = 0x00
INIT_FILE = 0x02
DEALLOC_FILE = 0x03
CREATE_ATTR = 0x05
DELETE_ATTR = 0x06
UPDATE_RESIDENT = 0x07
UPDATE_NONRESIDENT = 0x08
SET_ATTR_SIZES = 0x0B
ADD_INDEX_ROOT = 0x0C
DELETE_INDEX_ROOT = 0x0D
ADD_INDEX_ALLOC = 0x0E
DELETE_INDEX_ALLOC = 0x0F
SET_BITS = 0x15
FORGET = 0x1B
OPEN_ATTR = 0x1C
OAT_DUMP = 0x1D
NAMES_DUMP = 0x1E


def _align8(value: int) -> int:
    return (value + 7) & ~7


def attributes_offset(record_size: int = 1024, usa_offset: int = 0x30) -> int:
    """Where a FILE record's first attribute starts: after its update sequence array, which has one entry per sector plus the number.

    0x38 for a 1 KiB record (3 entries), 0x48 for a 4 KiB one (9 entries, which would overlap 0x38).
    """
    return _align8(usa_offset + 2 * (record_size // SECTOR + 1))


def _apply_update_sequence(page: bytearray, usa_offset: int, number: int = 1) -> None:
    """Replace the last two bytes of every sector by the update sequence number, as NTFS stores a page."""
    count = len(page) // SECTOR + 1
    struct.pack_into("<H", page, usa_offset, number)
    for index in range(1, count):
        end = index * SECTOR - 2
        page[usa_offset + 2 * index : usa_offset + 2 * index + 2] = page[end : end + 2]
        struct.pack_into("<H", page, end, number)


class LogBuilder:
    """Writes records into a ring the way LFS does, then renders the whole file."""

    def __init__(
        self,
        *,
        version: tuple[int, int] = (2, 0),
        ring_pages: int = 8,
        lap: int = 100,
        page_size: int = PAGE_SIZE,
        record_size: int = 1024,
        cluster_size: int = 4096,
    ) -> None:
        self.version = version
        self.page_size = page_size
        self.first_log_page = FIRST_LOG_PAGE[version]
        self.page_count = self.first_log_page + ring_pages
        self.lap = lap
        self._bodies: dict[int, bytearray] = {}
        self._headers: dict[int, dict[str, int]] = {}
        self._page = self.first_log_page
        self._offset = DATA_OFFSET
        self._wrapped_to: set[int] = set()
        self.current_lsn = 0
        self.restart_valid = (True, True)
        self.damaged_pages: set[int] = set()
        self.records: dict[int, tuple[int, int]] = {}  # lsn -> (page, in-page offset)
        # The volume's FILE record and cluster sizes, which decide where ``mft_record`` puts a record's position.
        self.record_size = record_size
        self.cluster_size = cluster_size

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------

    def lsn_at(self, page: int, offset: int, lap: int | None = None) -> int:
        position = page * self.page_size + offset
        return ((self.lap if lap is None else lap) << (64 - SEQ_BITS)) | (position // 8)

    def _body(self, page: int) -> bytearray:
        if page not in self._bodies:
            self._bodies[page] = bytearray(self.page_size)
            self._headers[page] = {"last_lsn": 0, "next_record_offset": DATA_OFFSET}
        return self._bodies[page]

    def _write(self, data: bytes, lsn: int) -> None:
        remaining = memoryview(data)
        while remaining:
            if self._offset >= self.page_size:
                self._page += 1
                self._offset = DATA_OFFSET
                if self._page >= self.page_count:
                    self._page = self.first_log_page
                    self.lap += 1
                    self._wrapped_to.add(self._page)
            body = self._body(self._page)
            take = min(len(remaining), self.page_size - self._offset)
            body[self._offset : self._offset + take] = remaining[:take]
            header = self._headers[self._page]
            header["last_lsn"] = lsn if self._page not in self._wrapped_to else self.lsn_at(self._page, self._offset)
            header["next_record_offset"] = self._offset + take
            self._offset += take
            remaining = remaining[take:]

    def add(self, client_data: bytes, *, previous: int = 0, undo_next: int = 0, transaction_id: int = 0, record_type: int = 1, flags: int = 0) -> int:
        """Append one record and return its LSN."""
        if self._offset >= self.page_size:
            # Start the next record on the next page, as LFS does when nothing is left.
            self._write(b"", 0)
        lsn = self.lsn_at(self._page, self._offset)
        header = struct.pack("<QQQIHHIIH6x", lsn, previous, undo_next, len(client_data), 0, 0, record_type, transaction_id, flags)
        self.records[lsn] = (self._page, self._offset)
        self._write(header + client_data, lsn)
        self._offset = _align8(self._offset)
        self.current_lsn = lsn
        return lsn

    def update(self, redo_op: int, undo_op: int = NOOP, **fields: object) -> int:
        """Append an update record; ``fields`` are ``record()`` arguments plus ``transaction_id``."""
        transaction_id = int(fields.pop("transaction_id", 0))  # type: ignore[arg-type]
        return self.add(update_data(redo_op, undo_op, **fields), transaction_id=transaction_id)  # type: ignore[arg-type]

    def drop_from_ring(self, lsn: int) -> None:
        """Zero the bytes of one record in the ring (it may still live in a fast page)."""
        page, offset = self.records[lsn]
        body = self._bodies[page]
        (length,) = struct.unpack_from("<I", body, offset + 24)
        end = min(offset + 0x30 + length, self.page_size)
        body[offset:end] = bytes(end - offset)

    def copy_page_to_aux(self, source: int, target: int, *, upto: int | None = None) -> None:
        """Place a snapshot of ring page ``source`` into fast/tail page ``target`` (a prefix when ``upto`` is given)."""
        body = bytearray(self._bodies[source])
        header = dict(self._headers[source])
        if upto is not None:
            body[upto:] = bytes(self.page_size - upto)
            header["next_record_offset"] = upto
        header["copy_of"] = source * self.page_size
        self._bodies[target] = body
        self._headers[target] = header

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def _render_log_page(self, index: int) -> bytes:
        body = bytearray(self._body(index))
        info = self._headers[index]
        struct.pack_into("<4sHHQIHHH", body, 0, b"RCRD", 0x28, self.page_size // SECTOR + 1, info["last_lsn"], 1, 1, 1, info["next_record_offset"])
        struct.pack_into("<Q", body, 0x20, info["last_lsn"])
        # A tail/fast page names the ring page it copies: in the place of the last LSN (LFS 1.1) or at 0x3C (LFS 2.0).
        if "copy_of" in info:
            if self.version == (1, 1):
                struct.pack_into("<Q", body, 8, info["copy_of"])
            else:
                struct.pack_into("<I", body, 0x3C, info["copy_of"])
        _apply_update_sequence(body, 0x28)
        if index in self.damaged_pages:
            body[SECTOR - 2 : SECTOR] = b"\x99\x99"  # no longer matches the update sequence number
        return bytes(body)

    def _render_restart_page(self, which: int) -> bytes:
        page = bytearray(self.page_size)
        major, minor = self.version
        struct.pack_into(
            "<4sHHQIIHhh",
            page,
            0,
            b"RSTR" if self.restart_valid[which] else b"BAAD",
            0x1E,
            self.page_size // SECTOR + 1,
            0,
            self.page_size,
            self.page_size,
            0x30,
            minor,
            major,
        )
        # A second restart page that is older: a smaller current LSN.
        current = max(self.current_lsn - which, 0)
        struct.pack_into(
            "<QHHHHIHHQIHHI", page, 0x30, current, 1, 0xFFFF, 0, 0, SEQ_BITS, 0xE0, 0x40, self.page_count * self.page_size, 0x70, 0x30, DATA_OFFSET, 1
        )
        _apply_update_sequence(page, 0x1E)
        return bytes(page)

    def render(self) -> bytes:
        out = bytearray(b"\xff" * (self.page_count * self.page_size))
        out[0 : self.page_size] = self._render_restart_page(0)
        out[self.page_size : 2 * self.page_size] = self._render_restart_page(1)
        for index in self._bodies:
            out[index * self.page_size : (index + 1) * self.page_size] = self._render_log_page(index)
        return bytes(out)


# ----------------------------------------------------------------------
# NTFS client data
# ----------------------------------------------------------------------


def update_data(
    redo_op: int,
    undo_op: int = NOOP,
    *,
    redo: bytes = b"",
    undo: bytes = b"",
    target_attribute: int = 0,
    record_offset: int = 0,
    attribute_offset: int = 0,
    cluster_block_offset: int = 0,
    target_vcn: int = 0,
    lcns: tuple[int, ...] = (),
    declared_redo_length: int | None = None,
) -> bytes:
    """The client data of an update record: the 0x20-byte header, the LCN list, redo and undo.

    ``declared_redo_length`` states a redo length other than the data given (a header-only record declares what it does not hold).
    """
    redo_offset = 0x20 + 8 * len(lcns)
    undo_offset = redo_offset + _align8(len(redo))
    header = struct.pack(
        "<11H2xQ",
        redo_op,
        undo_op,
        redo_offset,
        len(redo) if declared_redo_length is None else declared_redo_length,
        undo_offset,
        len(undo),
        target_attribute,
        len(lcns),
        record_offset,
        attribute_offset,
        cluster_block_offset,
        target_vcn,
    )
    return header + b"".join(struct.pack("<Q", lcn) for lcn in lcns) + redo.ljust(_align8(len(redo)), b"\0") + undo


def file_name_value(name: str, *, parent: tuple[int, int] = (5, 5), namespace: int = 1, times: tuple[int, int, int, int] = (0, 0, 0, 0)) -> bytes:
    """A ``$FILE_NAME`` value (also the key of a directory index entry); ``times`` are created, modified, MFT-modified and accessed."""
    encoded = name.encode("utf-16-le")
    return struct.pack("<Q4QQQIIBB", parent[0] | (parent[1] << 48), *times, 0, 0, 0, 0, len(name), namespace) + encoded


def file_name_attribute(name: str, *, parent: tuple[int, int] = (5, 5), namespace: int = 1, times: tuple[int, int, int, int] = (0, 0, 0, 0)) -> bytes:
    """A resident ``$FILE_NAME`` attribute, header included."""
    value = file_name_value(name, parent=parent, namespace=namespace, times=times)
    length = _align8(0x18 + len(value))
    return struct.pack("<IIBBHHHIHBx", 0x30, length, 0, 0, 0x18, 0, 1, len(value), 0x18, 1).ljust(0x18, b"\0") + value.ljust(length - 0x18, b"\0")


FILETIME_2026 = 0x01DC000000000000  # a FILETIME in 2026


def standard_information_attribute(created: int, modified: int, mft_modified: int, accessed: int, file_attributes: int = 0x20) -> bytes:
    """A resident ``$STANDARD_INFORMATION`` attribute (NTFS 3.x: a 72-byte value at 0x18)."""
    value = struct.pack("<4QI", created, modified, mft_modified, accessed, file_attributes).ljust(0x48, b"\0")
    return struct.pack("<IIBBHHHIHBx", 0x10, 0x60, 0, 0, 0x18, 0, 0, len(value), 0x18, 0).ljust(0x18, b"\0") + value


def data_attribute(*, resident_value: bytes | None = None, name: str = "") -> bytes:
    """An unnamed (or named) ``$DATA``: resident with the given value, or non-resident with an empty run list."""
    encoded = name.encode("utf-16-le")
    if resident_value is not None:
        length = _align8(0x18 + len(encoded) + len(resident_value))
        header = struct.pack("<IIBBHHHIHBx", 0x80, length, 0, len(name), 0x18, 0, 1, len(resident_value), 0x18 + len(encoded), 0)
        return header.ljust(0x18, b"\0") + encoded + resident_value.ljust(length - 0x18 - len(encoded), b"\0")
    length = _align8(0x48 + len(encoded))
    header = bytearray(length)
    struct.pack_into("<IIBBHHH", header, 0, 0x80, length, 1, len(name), 0x40, 0, 1)
    header[0x40 : 0x40 + len(encoded)] = encoded
    return bytes(header)


def index_root_attribute(name: str = "$I30") -> bytes:
    """A resident named ``$INDEX_ROOT`` with an empty root node (enough for the layout; the log writes entries into it)."""
    encoded = name.encode("utf-16-le")
    value = bytes(0x20)
    length = _align8(0x18 + len(encoded) + len(value))
    header = struct.pack("<IIBBHHHIHBx", 0x90, length, 0, len(name), 0x18, 0, 1, len(value), 0x18 + len(encoded), 0)
    return header.ljust(0x18, b"\0") + encoded + value.ljust(length - 0x18 - len(encoded), b"\0")


def file_record(
    entry: int,
    sequence: int,
    *names: str | tuple[str, int],
    parent: tuple[int, int] = (5, 5),
    usa_offset: int = 0x30,
    si: tuple[int, int, int, int] | None = None,
    data: bytes | None = None,
    directory: bool = False,
    in_use: bool = True,
    tail: bytes = b"",
    record_size: int = 1024,
) -> bytes:
    """A FILE record image: optional ``$STANDARD_INFORMATION``, the given ``$FILE_NAME``s, optional ``$DATA``.

    ``si`` is ``(created, modified, mft_modified, accessed)`` as FILETIMEs; ``data`` is a resident ``$DATA`` value.
    """
    attributes = b""
    if si is not None:
        attributes += standard_information_attribute(*si)
    for item in names:
        name, namespace = (item, 1) if isinstance(item, str) else item
        attributes += file_name_attribute(name, parent=parent, namespace=namespace)
    if data is not None:
        attributes += data_attribute(resident_value=data)
    attributes += tail
    attributes += struct.pack("<I", 0xFFFFFFFF)
    first_attribute = attributes_offset(record_size, usa_offset)
    header = bytearray(first_attribute)
    header[0:4] = b"FILE"
    struct.pack_into("<HH", header, 4, usa_offset, record_size // SECTOR + 1)
    struct.pack_into("<H", header, 0x10, sequence)
    flags = (1 if in_use else 0) | (2 if directory else 0)
    struct.pack_into("<HHII", header, 0x14, first_attribute, flags, first_attribute + len(attributes), record_size)
    if usa_offset >= 0x30:
        struct.pack_into("<I", header, 0x2C, entry)
    return bytes(header) + attributes


def index_entry(child: tuple[int, int], name: str, *, parent: tuple[int, int] = (5, 5), namespace: int = 1) -> bytes:
    """A directory ``$I30`` index entry pointing at ``child`` ``(entry, sequence)``."""
    key = file_name_value(name, parent=parent, namespace=namespace)
    length = _align8(0x10 + len(key))
    return struct.pack("<QHHHH", child[0] | (child[1] << 48), length, len(key), 0, 0) + key.ljust(length - 0x10, b"\0")


# ----------------------------------------------------------------------
# Open Attribute Table
# ----------------------------------------------------------------------


def oat_entry(attribute_type: int, entry: int, sequence: int, *, wide: bool = True) -> bytes:
    """One Open Attribute Table entry: the 64-bit form (0x28 bytes) or the 32-bit form (0x2C, as a Windows 7 log holds it)."""
    reference = entry | (sequence << 48)
    if wide:
        return struct.pack("<IIIIQQQ", 0xFFFFFFFF, 0, attribute_type, 0, reference, 0, 0)
    return struct.pack("<IIQQIIIII", 0xFFFFFFFF, 0, reference, 0, 0, attribute_type, 0, 0, 0x1000)


def oat_dump(slots: list[bytes | None], *, wide: bool = True) -> bytes:
    """A ``0x1D`` table dump; ``None`` is a free slot. Slot ``i`` sits at ``oat_offset(i)``."""
    size = 0x28 if wide else 0x2C
    body = b"".join(slot if slot is not None else struct.pack("<I", 0).ljust(size, b"\0") for slot in slots)
    return struct.pack("<HHHHHHIII", size, len(slots), len(slots), 0, 0, 0, 0, 0, 0) + body


def oat_offset(slot: int, *, wide: bool = True) -> int:
    """The ``TargetAttribute`` value that names slot ``slot`` of a dumped table."""
    return 0x18 + slot * (0x28 if wide else 0x2C)


def attribute_names(names: dict[int, str]) -> bytes:
    """A ``0x1E`` names dump: ``(table offset, byte length, UTF-16 name, 2-byte terminator)`` entries."""
    out = b""
    for offset, name in names.items():
        encoded = name.encode("utf-16-le")
        out += struct.pack("<HH", offset, len(encoded)) + encoded + b"\0\0"
    return out + struct.pack("<H", 0xFFFF)


# ----------------------------------------------------------------------
# Volume files
# ----------------------------------------------------------------------


def boot_sector(*, bytes_per_sector: int = 512, sectors_per_cluster: int = 8, record_size: int = 1024, total_sectors: int = 1 << 24) -> bytes:
    """A ``$Boot`` with the given geometry (the default is 4 KiB clusters and 1 KiB FILE records).

    A record up to a cluster is stored as ``-log2(size)`` (``-12`` for 4 KiB); a larger one as its cluster count.
    """
    cluster_size = bytes_per_sector * sectors_per_cluster
    mft_entry_size_raw = -(record_size.bit_length() - 1) if record_size <= cluster_size else record_size // cluster_size
    data = bytearray(512)
    data[3:11] = b"NTFS    "
    struct.pack_into("<H", data, 0x0B, bytes_per_sector)
    data[0x0D] = sectors_per_cluster
    struct.pack_into("<Q", data, 0x28, total_sectors)
    struct.pack_into("<b", data, 0x40, mft_entry_size_raw)
    struct.pack_into("<b", data, 0x44, 1)
    struct.pack_into("<Q", data, 0x48, 0x1234567890ABCDEF)
    data[0x1FE:0x200] = bytes([0x55, 0xAA])
    return bytes(data)


def mft_file(sequences: dict[int, int], *, record_size: int = 1024, usa_offset: int = 0x30) -> bytes:
    """A ``$MFT`` whose entries carry the given sequence numbers (other entries are empty)."""
    size = (max(sequences) + 1) * record_size
    out = bytearray(size)
    for entry, sequence in sequences.items():
        base = entry * record_size
        out[base : base + 4] = b"FILE"
        struct.pack_into("<H", out, base + 4, usa_offset)
        struct.pack_into("<H", out, base + 0x10, sequence)
        if usa_offset >= 0x30:
            struct.pack_into("<I", out, base + 0x2C, entry)
    return bytes(out)


# ----------------------------------------------------------------------
# Building blocks the record and event tests share
# ----------------------------------------------------------------------

MFT_DATA = oat_offset(0)  # slot 0 of the table the tests dump: $MFT::$DATA
DIR_INDEX = oat_offset(1)  # slot 1: $INDEX_ALLOCATION ($I30) of directory 5
STREAM_J = oat_offset(2)  # slot 2: $DATA ($J) of entry 11


def position_of(entry: int, record_size: int = 1024, cluster_size: int = 4096) -> dict[str, int]:
    """TargetVCN and ClusterBlockOffset (in sectors) of a FILE record.

    Records smaller than a cluster share one (1 KiB in 4 KiB: four a cluster, two sectors apart; 4 KiB in 8 KiB: two a
    cluster, eight sectors apart); a record as large as or larger than a cluster starts at a cluster of its own.
    """
    if record_size >= cluster_size:
        return {"target_vcn": entry * record_size // cluster_size, "cluster_block_offset": 0}
    per_cluster = cluster_size // record_size
    return {"target_vcn": entry // per_cluster, "cluster_block_offset": entry % per_cluster * (record_size // SECTOR)}


def start_with_table(builder: LogBuilder, *, wide: bool = True) -> int:
    """Write the Open Attribute Table dump and the names dump that the other records rely on."""
    builder.update(NAMES_DUMP, NOOP, redo=attribute_names({DIR_INDEX: "$I30", STREAM_J: "$J"}))
    slots = [
        oat_entry(0x80, 0, 1, wide=wide),
        oat_entry(0xA0, 5, 5, wide=wide),
        oat_entry(0x80, 11, 1, wide=wide),
    ]
    return builder.update(OAT_DUMP, NOOP, redo=oat_dump(slots, wide=wide))


def mft_record(builder: LogBuilder, entry: int, redo_op: int, undo_op: int = NOOP, **fields: object) -> int:
    """A record that writes a FILE record of the ``$MFT``."""
    return builder.update(redo_op, undo_op, target_attribute=MFT_DATA, **position_of(entry, builder.record_size, builder.cluster_size), **fields)
