# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""NTFS meaning of ``$LogFile`` log records: the ``logfile_records`` capability's rows.

``lfs.py`` yields records with undecoded client data. This module decodes the NTFS client
header (redo/undo operation, target attribute, ``TargetVCN``), tracks the Open Attribute
Table so a record can be tied to the attribute it writes, and settles which file each record
concerns and that file's sequence number (docs/design/10-normalized-schema.md 10.6
「このレコードが関わるファイル」「シーケンス番号の復元」).

The structures were re-derived from the on-disk format and checked against a real LFS 2.0
sample. References: LogFileParser (jschicht, MIT), ntfslog (Sootmark, MIT/Apache-2.0); the
Linux ``fs/ntfs3`` driver (GPL-2.0-only) was read for behaviour only (ADR-0052).
"""

from __future__ import annotations

import json
import struct
from bisect import bisect_right
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from atoami.runners.disk.boot_sector import SOURCE_BOOT_GEOMETRY, SOURCE_UNRESOLVED
from atoami.runners.disk.mft_reader import (
    FILE_NAME_VALUE_MIN,
    REFERENCE_ENTRY_MASK,
    FileNameRef,
    decode_utf16,
    file_header_sequence,
    file_name_in_attribute,
    file_name_in_file_record,
    file_name_value,
)
from atoami.runners.disk.ntfs_logfile.layout import (
    OP_CREATE_ATTRIBUTE,
    OP_DELETE_ATTRIBUTE,
    OP_UPDATE_MAPPING_PAIRS,
    OP_UPDATE_RESIDENT_VALUE,
    FileRecordCopies,
    LayoutOp,
)
from atoami.runners.disk.ntfs_logfile.lfs import RECORD_TYPE_CHECKPOINT, RECORD_TYPE_UPDATE, LogRecord
from atoami.runners.disk.usn_record import UsnRangeRecord, UsnRecord, parse_usn_record

if TYPE_CHECKING:
    from collections.abc import Iterator

    from atoami.runners.disk.boot_sector import VolumeGeometry
    from atoami.runners.disk.mft_reader import MftSequenceReader
    from atoami.runners.disk.ntfs_logfile.lfs import LogFile

#: ``mft_entry_source`` values beyond the two ``boot_sector`` already names.
SOURCE_INDEX_ENTRY = "index_entry"
SOURCE_ATTRIBUTE_TABLE = "attribute_table"

#: ``sequence_source`` values.
SEQUENCE_FILE_REFERENCE = "file_reference"
SEQUENCE_FILE_RECORD = "file_record"
SEQUENCE_MFT = "mft"
SEQUENCE_UNRESOLVED = "unresolved"

RECORD_TYPE_NAMES = {RECORD_TYPE_UPDATE: "update", RECORD_TYPE_CHECKPOINT: "checkpoint"}

OPERATION_NAMES = {
    0x00: "Noop",
    0x01: "CompensationLogRecord",
    0x02: "InitializeFileRecordSegment",
    0x03: "DeallocateFileRecordSegment",
    0x04: "WriteEndOfFileRecordSegment",
    0x05: "CreateAttribute",
    0x06: "DeleteAttribute",
    0x07: "UpdateResidentValue",
    0x08: "UpdateNonresidentValue",
    0x09: "UpdateMappingPairs",
    0x0A: "DeleteDirtyClusters",
    0x0B: "SetNewAttributeSizes",
    0x0C: "AddIndexEntryRoot",
    0x0D: "DeleteIndexEntryRoot",
    0x0E: "AddIndexEntryAllocation",
    0x0F: "DeleteIndexEntryAllocation",
    0x10: "WriteEndOfIndexBuffer",
    0x11: "SetIndexEntryVcnRoot",
    0x12: "SetIndexEntryVcnAllocation",
    0x13: "UpdateFileNameRoot",
    0x14: "UpdateFileNameAllocation",
    0x15: "SetBitsInNonresidentBitMap",
    0x16: "ClearBitsInNonresidentBitMap",
    0x17: "HotFix",
    0x18: "EndTopLevelAction",
    0x19: "PrepareTransaction",
    0x1A: "CommitTransaction",
    0x1B: "ForgetTransaction",
    0x1C: "OpenNonresidentAttribute",
    0x1D: "OpenAttributeTableDump",
    0x1E: "AttributeNamesDump",
    0x1F: "DirtyPageTableDump",
    0x20: "TransactionTableDump",
    0x21: "UpdateRecordDataRoot",
    0x22: "UpdateRecordDataAllocation",
    0x23: "UpdateRelativeDataInIndex",
    0x24: "UpdateRelativeDataInIndex2",
    0x25: "ZeroEndOfFileRecord",
}

ATTRIBUTE_TYPE_NAMES = {
    0x10: "$STANDARD_INFORMATION",
    0x20: "$ATTRIBUTE_LIST",
    0x30: "$FILE_NAME",
    0x40: "$OBJECT_ID",
    0x50: "$SECURITY_DESCRIPTOR",
    0x60: "$VOLUME_NAME",
    0x70: "$VOLUME_INFORMATION",
    0x80: "$DATA",
    0x90: "$INDEX_ROOT",
    0xA0: "$INDEX_ALLOCATION",
    0xB0: "$BITMAP",
    0xC0: "$REPARSE_POINT",
    0xD0: "$EA_INFORMATION",
    0xE0: "$EA",
    0x100: "$LOGGED_UTILITY_STREAM",
}

OP_INITIALIZE_FILE_RECORD = 0x02
OP_DEALLOCATE_FILE_RECORD = 0x03
OP_ADD_INDEX_ENTRY_ROOT = 0x0C
OP_DELETE_INDEX_ENTRY_ROOT = 0x0D
OP_ADD_INDEX_ENTRY_ALLOCATION = 0x0E
OP_DELETE_INDEX_ENTRY_ALLOCATION = 0x0F
OP_FORGET_TRANSACTION = 0x1B
OP_UPDATE_NONRESIDENT_VALUE = 0x08
#: Operations that add, remove or rewrite an attribute of a FILE record, so attribute offsets after them are not those before.
_LAYOUT_OPERATIONS = frozenset({OP_INITIALIZE_FILE_RECORD, OP_DEALLOCATE_FILE_RECORD, OP_CREATE_ATTRIBUTE, OP_DELETE_ATTRIBUTE})
OP_OPEN_NONRESIDENT_ATTRIBUTE = 0x1C
OP_OPEN_ATTRIBUTE_TABLE_DUMP = 0x1D
OP_ATTRIBUTE_NAMES_DUMP = 0x1E
#: Operations that change the length of the attribute they write when their redo and undo lengths differ, so the attributes after it move.
#: ``0x0C``/``0x0D`` resize a directory's ``$INDEX_ROOT`` too, but no event is judged by what follows it there (ADR-0059).
_RESIZE_OPERATIONS = frozenset({OP_UPDATE_RESIDENT_VALUE, OP_UPDATE_MAPPING_PAIRS})
#: The namespace of a DOS 8.3 alias, which never names a file by itself.
_NAMESPACE_DOS = 2
_BASE_REFERENCE = 0x20
_BASE_REFERENCE_END = 0x28
_ADD_INDEX_OPERATIONS = frozenset({OP_ADD_INDEX_ENTRY_ROOT, OP_ADD_INDEX_ENTRY_ALLOCATION})
_INDEX_OPERATIONS = _ADD_INDEX_OPERATIONS | {OP_DELETE_INDEX_ENTRY_ROOT, OP_DELETE_INDEX_ENTRY_ALLOCATION}
#: Operations that name no attribute: transaction control, dumps and no-ops carry a
#: meaningless ``TargetAttribute``, so looking it up would invent a target.
_NO_TARGET_OPERATIONS = frozenset({0x00, 0x18, 0x19, 0x1A, OP_FORGET_TRANSACTION, OP_OPEN_ATTRIBUTE_TABLE_DUMP, OP_ATTRIBUTE_NAMES_DUMP, 0x1F, 0x20})

_CLIENT_HEADER_SIZE = 0x20
_USN_MIN_LENGTH = 0x40
#: A release carries the whole FILE record on some volumes and only its 24-byte header on others (the sample's);
#: an image has to reach into the first attribute to say anything about the layout.
_FILE_IMAGE_MIN = 0x50
#: A FILE image has to reach past the flags (+0x16, two bytes) to be read.
_FILE_RECORD_FLAGS_END = 0x18
#: Up to and including the first attribute offset (+0x14) of a FILE header: all that a release's 24-byte undo image needs to give.
_FILE_HEADER_BYTES = 0x16
_DIRECTORY_INDEX = "$I30"
_CLIENT_HEADER = struct.Struct("<11H")
_TARGET_VCN_OFFSET = 0x18
_ALLOCATED = 0xFFFFFFFF
#: ``TargetVCN`` is unsigned 64-bit; SQLite integers are signed, so a value past this is not stored.
_SQLITE_MAX_INTEGER = (1 << 63) - 1

#: Open Attribute Table entry sizes: the 64-bit layout and the older 32-bit one.
_OAT_ENTRY_64 = 0x28
_OAT_ENTRY_32 = 0x2C
_OAT_TABLE_HEADER = 0x18
_OAT_MIN_ATTRIBUTE_TYPE = 0x10
_OAT_MAX_ATTRIBUTE_TYPE = 0x100

#: Fields of a ``$FILE_NAME`` value: the name length is at +0x40, the namespace at +0x41, the name at +0x42.


def operation_name(code: int) -> str:
    """The name of an operation code; codes the design does not name are written in hex."""
    return OPERATION_NAMES.get(code, f"0x{code:02x}")


def _names_a_target(update: UpdateRecord) -> bool:
    """Whether the record writes to an attribute, so its ``TargetAttribute`` means something.

    A no-op redo with a no-op undo points at slot 0 of the table (the ``$MFT`` data) and writes
    nothing; a no-op redo whose undo releases a FILE record (``00/03``) does name its target.
    """
    if update.redo_operation == 0x00:
        return update.undo_operation not in _NO_TARGET_OPERATIONS
    return update.redo_operation not in _NO_TARGET_OPERATIONS


def attribute_type_name(code: int) -> str:
    """The name of an NTFS attribute type code, in hex when it is not a known type."""
    return ATTRIBUTE_TYPE_NAMES.get(code, f"0x{code:02x}")


# ----------------------------------------------------------------------
# Client header
# ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UpdateRecord:
    """The NTFS part of an update log record: header fields and the redo/undo data."""

    redo_operation: int
    undo_operation: int
    #: Sizes the header declares. The bytes themselves can be absent: records with flags 0x2/0x4
    #: (seen on Windows 10 for large writes) declare data that the log does not hold, so
    #: ``redo`` and ``undo`` hold only what is there.
    redo_length: int
    undo_length: int
    redo: bytes
    undo: bytes
    target_attribute: int
    record_offset: int
    attribute_offset: int
    cluster_block_offset: int
    target_vcn: int
    lcns: tuple[int, ...]


def decode_update(record: LogRecord) -> UpdateRecord | None:
    """Decode the client header of an update record; None for other records or a malformed one."""
    data = record.client_data
    if record.record_type != RECORD_TYPE_UPDATE or len(data) < _CLIENT_HEADER_SIZE:
        return None
    (
        redo_op,
        undo_op,
        redo_offset,
        redo_length,
        undo_offset,
        undo_length,
        target_attribute,
        lcn_count,
        record_offset,
        attribute_offset,
        block_offset,
    ) = _CLIENT_HEADER.unpack_from(data)
    (target_vcn,) = struct.unpack_from("<Q", data, _TARGET_VCN_OFFSET)
    lcn_end = _CLIENT_HEADER_SIZE + 8 * lcn_count
    lcns = struct.unpack_from(f"<{lcn_count}Q", data, _CLIENT_HEADER_SIZE) if lcn_end <= len(data) else ()
    return UpdateRecord(
        redo_operation=redo_op,
        undo_operation=undo_op,
        redo_length=redo_length,
        undo_length=undo_length,
        redo=data[redo_offset : redo_offset + redo_length],
        undo=data[undo_offset : undo_offset + undo_length],
        target_attribute=target_attribute,
        record_offset=record_offset,
        attribute_offset=attribute_offset,
        cluster_block_offset=block_offset,
        target_vcn=target_vcn,
        lcns=lcns,
    )


# ----------------------------------------------------------------------
# Open Attribute Table
# ----------------------------------------------------------------------


class OpenAttribute(NamedTuple):
    """What an Open Attribute Table entry says a ``TargetAttribute`` offset points at."""

    type_code: int
    mft_entry: int
    sequence: int
    name: str | None


def _parse_oat_entry(raw: bytes, size: int) -> tuple[int, int, int] | None:
    """Return ``(attribute type, entry number, sequence)`` from one entry image.

    The 64-bit entry (0x28 bytes, Windows 8 and later) is next, bytes-per-index, type, flags, file
    reference, LSN, pointer. The 32-bit entry (0x2C bytes, as a Windows 7 log holds it) is next,
    pointer, file reference, LSN, flags, type, then padding and bytes-per-index. An implausible
    attribute type is rejected for both.
    """
    if size == _OAT_ENTRY_32 and len(raw) >= _OAT_ENTRY_32:
        (reference,) = struct.unpack_from("<Q", raw, 8)
        (type_code,) = struct.unpack_from("<I", raw, 0x1C)
    elif size >= _OAT_ENTRY_64 and len(raw) >= _OAT_ENTRY_64:
        type_code, reference = struct.unpack_from("<I4xQ", raw, 8)
    else:
        return None
    if type_code % _OAT_MIN_ATTRIBUTE_TYPE or not _OAT_MIN_ATTRIBUTE_TYPE <= type_code <= _OAT_MAX_ATTRIBUTE_TYPE:
        return None
    return type_code, reference & REFERENCE_ENTRY_MASK, reference >> 48


class AttributeTable:
    """The Open Attribute Table as the log has shown it so far.

    Fed in LSN order, it answers with the latest mapping at or before the record being
    decoded, because the table's slots are reused. Entries come from ``0x1C`` (one entry,
    name in the undo data) and ``0x1D`` (a dump of the whole table); names also come from
    ``0x1E``. A dump only adds or replaces entries: dropping the ones it lacks would lose an
    attribute opened between the checkpoint and the dump record.
    """

    def __init__(self, initial: dict[int, OpenAttribute] | None = None) -> None:
        self._entries: dict[int, tuple[int, int, int]] = {}
        self._names: dict[int, str | None] = {}
        #: Slot -> what a ``0x1D`` dump shows for it, when the dump is the first thing in the log to touch the slot.
        self._initial = initial or {}
        #: Filled while reading: the dump's mapping for each slot whose first mention was a dump, ``None`` for one whose first mention was a ``0x1C``.
        self.first_mention: dict[int, OpenAttribute | None] = {}
        #: Slots a 0x1C has reopened: names that follow belong to the new attribute, not to the one a first dump showed.
        self._reopened: set[int] = set()

    def apply(self, update: UpdateRecord) -> None:
        """Take the mapping a ``0x1C``/``0x1D``/``0x1E`` record establishes; other records change nothing."""
        match update.redo_operation:
            case 0x1C:
                parsed = _parse_oat_entry(update.redo, len(update.redo))
                if parsed is not None:
                    self.first_mention.setdefault(update.target_attribute, None)
                    self._reopened.add(update.target_attribute)
                    self._entries[update.target_attribute] = parsed
                    self._names[update.target_attribute] = decode_utf16(update.undo) or None
            case 0x1D:
                self._apply_dump(update.redo)
            case 0x1E:
                self._apply_names(update.redo)

    def lookup(self, offset: int) -> OpenAttribute | None:
        """The attribute ``offset`` named as of the records applied so far.

        Before the log has mentioned the slot at all, a later dump may still say what it held:
        slots change hands only through ``0x1C``, so a dump that is the slot's first mention shows
        an attribute that was already open when the log began.
        """
        parsed = self._entries.get(offset)
        if parsed is None:
            return self._initial.get(offset)
        return OpenAttribute(parsed[0], parsed[1], parsed[2], self._names.get(offset))

    def _apply_dump(self, table: bytes) -> None:
        if len(table) < _OAT_TABLE_HEADER:
            return
        (size,) = struct.unpack_from("<H", table)
        if size < min(_OAT_ENTRY_32, _OAT_ENTRY_64):
            return
        for offset in range(_OAT_TABLE_HEADER, len(table) - size + 1, size):
            (marker,) = struct.unpack_from("<I", table, offset)
            if marker != _ALLOCATED:
                continue
            parsed = _parse_oat_entry(table[offset : offset + size], size)
            if parsed is not None:
                self._entries[offset] = parsed
                if offset not in self.first_mention:
                    self.first_mention[offset] = OpenAttribute(parsed[0], parsed[1], parsed[2], self._names.get(offset))

    def _apply_names(self, names: bytes) -> None:
        """Read ``0x1E``: repeated ``(table offset, byte length, UTF-16 name, 2-byte terminator)``."""
        position = 0
        while position + 4 <= len(names):
            offset, length = struct.unpack_from("<HH", names, position)
            end = position + 4 + length
            if end > len(names):
                return
            name = decode_utf16(names[position + 4 : end]) or None
            self._names[offset] = name
            # The name belongs to the attribute a dump showed first for this slot, unless a 0x1C replaced it (then the entry is None).
            first = self.first_mention.get(offset)
            if first is not None and first.name is None and offset not in self._reopened:
                self.first_mention[offset] = first._replace(name=name)
            position = end + 2


# ----------------------------------------------------------------------
# $FILE_NAME carried by a record
# ----------------------------------------------------------------------


class IndexEntryRef(NamedTuple):
    """A directory index entry: the child file and the name that entry is keyed by."""

    mft_entry: int
    sequence: int
    name: FileNameRef


def index_entry(raw: bytes) -> IndexEntryRef | None:
    """Read a directory ``$I30`` index entry; None when the bytes are not one.

    The key of an ``$I30`` entry is a ``$FILE_NAME``. Entries of other indexes ($O, $SII, ...) have
    other keys and fail the checks on the name, so they are not mistaken for a file.
    """
    if len(raw) < 0x10 + FILE_NAME_VALUE_MIN:
        return None
    reference, entry_length, key_length, flags = struct.unpack_from("<QHHH", raw)
    if flags & 0x2 or key_length < FILE_NAME_VALUE_MIN or entry_length < 0x10 + key_length:
        return None
    name = file_name_value(raw[0x10 : 0x10 + key_length])
    if name is None:
        return None
    return IndexEntryRef(reference & REFERENCE_ENTRY_MASK, reference >> 48, name)


def _index_entry_of(update: UpdateRecord) -> IndexEntryRef | None:
    """The index entry an add/delete record names: redo for an add, undo for a delete, the other side as a fallback."""
    first, second = (update.redo, update.undo) if update.redo_operation in _ADD_INDEX_OPERATIONS else (update.undo, update.redo)
    return index_entry(first) or index_entry(second)


def _file_name_of(update: UpdateRecord, entry: IndexEntryRef | None) -> FileNameRef | None:
    match update.redo_operation:
        case 0x02:
            return file_name_in_file_record(update.redo)
        case 0x03:
            return file_name_in_file_record(update.undo)
        case 0x05:
            return file_name_in_attribute(update.redo)
        case 0x06:
            return file_name_in_attribute(update.undo)
        case _ if update.redo_operation in _INDEX_OPERATIONS:
            return None if entry is None else entry.name
    return None


# ----------------------------------------------------------------------
# File and sequence number
# ----------------------------------------------------------------------


class TransactionTracker:
    """Gives each record the identity of the transaction it belongs to.

    Transaction IDs are slots the log reuses once a transaction is forgotten (``0x1B``), so
    the ID alone does not say whether two records are one transaction.
    """

    def __init__(self) -> None:
        self._generation: dict[int, int] = {}

    def key(self, transaction_id: int) -> tuple[int, int]:
        return transaction_id, self._generation.get(transaction_id, 0)

    def finish(self, transaction_id: int) -> None:
        self._generation[transaction_id] = self._generation.get(transaction_id, 0) + 1


class Allocation(NamedTuple):
    """A ``0x02``/``0x03`` for one entry: the sequence number it shows (None when the record holds no readable FILE image), and where."""

    lsn: int
    sequence: int | None
    is_deallocation: bool
    transaction: tuple[int, int]


class Allocations:
    """Every FILE record allocation and deallocation in the log, per MFT entry, in LSN order."""

    def __init__(self) -> None:
        self._by_entry: dict[int, list[Allocation]] = {}
        self._lsns: dict[int, list[int]] = {}

    def add(self, entry: int, allocation: Allocation) -> None:
        self._by_entry.setdefault(entry, []).append(allocation)
        self._lsns.setdefault(entry, []).append(allocation.lsn)

    def __contains__(self, entry: int) -> bool:
        return entry in self._by_entry

    def resolve(self, entry: int, lsn: int, transaction: tuple[int, int]) -> int | None:
        """The sequence number the log shows for ``entry`` at ``lsn`` (rules 1 to 4 of the design); None if it shows none."""
        events = self._by_entry[entry]
        after = bisect_right(self._lsns[entry], lsn)
        if after and events[after - 1].lsn == lsn:
            return events[after - 1].sequence
        following = events[after] if after < len(events) else None
        if following is not None and following.transaction == transaction:
            return following.sequence
        if after:
            return events[after - 1].sequence
        if following is not None and following.is_deallocation:
            return following.sequence
        return None


def _allocation_sequence(update: UpdateRecord, entry: int) -> tuple[int, bool] | None:
    """Sequence number a ``0x02`` (redo) or ``0x03`` (undo) shows, and whether it is the release."""
    if update.redo_operation == OP_INITIALIZE_FILE_RECORD:
        sequence = file_header_sequence(update.redo, entry)
        return None if sequence is None else (sequence, False)
    if update.redo_operation == OP_DEALLOCATE_FILE_RECORD:
        sequence = file_header_sequence(update.undo, entry)
        return None if sequence is None else (sequence, True)
    return None


def _file_record_entry(update: UpdateRecord, geometry: VolumeGeometry | None) -> int | None:
    """Entry number of the FILE record an update targets in the ``$MFT`` data stream."""
    if geometry is None:
        return None
    return geometry.mft_entry_for(update.target_vcn, update.cluster_block_offset)


def usn_records_in(data: bytes) -> list[UsnRecord]:
    """The V2/V3 records inside the redo data of a write to ``$J``: the ones with a time and a name."""
    return [record for record in usn_records_and_ranges_in(data) if isinstance(record, UsnRecord)]


def usn_records_and_ranges_in(data: bytes) -> list[UsnRecord | UsnRangeRecord]:
    """The V2/V3/V4 records inside the redo data of a write to ``$J`` (one or several, 8-byte aligned)."""
    found: list[UsnRecord | UsnRangeRecord] = []
    position = 0
    while position + _USN_MIN_LENGTH <= len(data):
        parsed = parse_usn_record(data, position)
        if parsed is None:
            position += 8
            continue
        record, length = parsed
        position += length
        found.append(record)
    return found


class NameChange(NamedTuple):
    """A ``$FILE_NAME`` made (``0x05``, from the redo) or dropped (``0x06``, from the undo) on the FILE record of an entry."""

    lsn: int
    transaction: tuple[int, int]
    made: bool
    name: FileNameRef


class LogFacts(NamedTuple):
    """What the whole log says that a single record cannot know on its own."""

    allocations: Allocations
    #: Open Attribute Table slots a later dump shows for records written before the log mentioned them.
    initial_attributes: dict[int, OpenAttribute]
    #: ``(lsn, FILETIME)`` of every USN record the log shows being written to ``$J``, in LSN order.
    usn_marks: list[tuple[int, int]]
    #: Per entry, the LSNs of the operations that change the layout of its FILE record (0x02, 0x03, 0x05, 0x06).
    layout_changes: dict[int, list[int]]
    #: Per entry, the FILE record images that releases (0x03) carried in their undo data, with their LSNs.
    releases: dict[int, tuple[list[int], list[bytes]]]
    #: Per entry, the operations of ``layout_changes`` and those that resize an attribute, with what is needed to replay them, in LSN order.
    layout_ops: dict[int, list[LayoutOp]]
    #: Per entry, ``(lsn, sequence, first attribute offset)`` of the FILE header every release (0x03) carries in its undo data.
    release_headers: dict[int, list[tuple[int, int, int]]]
    #: ``(entry, sequence)`` of every file a directory's ``$I30`` index entry (0x0C-0x0F) points at: only base records are named there.
    indexed_files: set[tuple[int, int]]
    #: The copies of FILE records the log and the ``$MFT`` hold, with what is needed to rebuild a record's layout at an LSN.
    copies: FileRecordCopies
    #: Per file ``(entry, sequence)`` (an extension record's changes belong to its base file), the ``$FILE_NAME`` attributes made and
    #: dropped on its FILE records as ``(lsn, made, name)``, in LSN order.
    name_changes: dict[tuple[int, int], list[tuple[int, bool, FileNameRef]]]
    #: Per file ``(entry, sequence)``, the names the removals from its directory's ``$I30`` (0x0D, 0x0F) were keyed by, as ``(lsn, name)``.
    index_removals: dict[tuple[int, int], list[tuple[int, FileNameRef]]]


class _RootCandidate(NamedTuple):
    """An index record written into an ``$INDEX_ROOT``: the file it points at, its key's parent, and the FILE record and LSN it writes."""

    child: tuple[int, int]
    parent: tuple[int, int]
    entry: int
    lsn: int
    transaction: tuple[int, int]
    #: The name the record removes from the index (0x0D), if it removes one.
    removal: tuple[int, FileNameRef] | None = None


class _FactCollector:
    """Accumulates what ``collect_log_facts`` reports, one record at a time."""

    def __init__(self, geometry: VolumeGeometry | None) -> None:
        self._geometry = geometry
        self.allocations = Allocations()
        self.transactions = TransactionTracker()
        self.table = AttributeTable()
        #: ``(lsn, FILETIME, slot)``; ``slot`` is set while the log had not yet said what the slot is (settled at the end).
        self.usn_candidates: list[tuple[int, int, int | None]] = []
        self.layout_changes: dict[int, list[int]] = {}
        self.releases: dict[int, tuple[list[int], list[bytes]]] = {}
        self.layout_ops: dict[int, list[LayoutOp]] = {}
        self.release_headers: dict[int, list[tuple[int, int, int]]] = {}
        self.indexed_files: set[tuple[int, int]] = set()
        self.index_candidates: list[tuple[tuple[int, int], int, tuple[int, FileNameRef] | None]] = []
        #: The index records written into an ``$INDEX_ROOT`` (0x0C/0x0D), to be judged once every allocation is known.
        self.root_candidates: list[_RootCandidate] = []
        self.logged_images: dict[int, tuple[list[int], list[bytes]]] = {}
        self.name_changes: dict[int, list[NameChange]] = {}
        self.index_removals: dict[tuple[int, int], list[tuple[int, FileNameRef]]] = {}

    def observe(self, record: LogRecord, update: UpdateRecord) -> None:
        self.table.apply(update)
        key = self.transactions.key(record.transaction_id)
        operation = update.redo_operation
        if operation == OP_UPDATE_NONRESIDENT_VALUE:
            target = self.table.lookup(update.target_attribute)
            if target is None or target.name == "$J":
                slot = update.target_attribute if target is None else None
                self.usn_candidates.extend((record.lsn, usn.timestamp, slot) for usn in usn_records_in(update.redo))
        elif operation in _LAYOUT_OPERATIONS:
            self._observe_layout(record, update, key)
        elif operation in _INDEX_OPERATIONS:
            self._observe_index_entry(record, update, key)
        elif operation == OP_FORGET_TRANSACTION:
            self.transactions.finish(record.transaction_id)
        if operation in _RESIZE_OPERATIONS:
            self._observe_resize(record, update)

    def _observe_index_entry(self, record: LogRecord, update: UpdateRecord, key: tuple[int, int]) -> None:
        """Note a file a directory index entry points at; the entries of other indexes ($SII, $O, ...) do not name files."""
        child = _index_entry_of(update)
        if child is None:
            return
        removes = update.redo_operation in (OP_DELETE_INDEX_ENTRY_ROOT, OP_DELETE_INDEX_ENTRY_ALLOCATION) and child.name.namespace != _NAMESPACE_DOS
        removal = (record.lsn, child.name) if removes else None
        if update.redo_operation in (OP_ADD_INDEX_ENTRY_ROOT, OP_DELETE_INDEX_ENTRY_ROOT):
            # An index root lives inside a FILE record of the $MFT: it is the directory's $I30 when the key names that record as the parent.
            if (entry := _file_record_entry(update, self._geometry)) is not None:
                parent = (child.name.parent_entry, child.name.parent_sequence)
                self.root_candidates.append(_RootCandidate((child.mft_entry, child.sequence), parent, entry, record.lsn, key, removal))
            return
        # Resolved as ``logfile_records`` resolves the target (design 10.6「このレコードが関わるファイル」): the mapping at this
        # record, or, for a slot the log has not mentioned yet, the one the first dump shows (known only at the end).
        target = self.table.lookup(update.target_attribute)
        if target is None:
            self.index_candidates.append(((child.mft_entry, child.sequence), update.target_attribute, removal))
        elif target.name == _DIRECTORY_INDEX:
            self._index_confirmed((child.mft_entry, child.sequence), removal)

    def _index_confirmed(self, child: tuple[int, int], removal: tuple[int, FileNameRef] | None) -> None:
        """A directory index entry points at ``child``; a name it was removed under is evidence only once the index is known to be ``$I30``."""
        self.indexed_files.add(child)
        if removal is not None:
            self.index_removals.setdefault(child, []).append(removal)

    def _observe_layout(self, record: LogRecord, update: UpdateRecord, key: tuple[int, int]) -> None:
        entry = _file_record_entry(update, self._geometry)
        if entry is None:
            return
        self.layout_changes.setdefault(entry, []).append(record.lsn)
        operation = update.redo_operation
        if operation in (OP_CREATE_ATTRIBUTE, OP_DELETE_ATTRIBUTE):
            changed = file_name_in_attribute(update.redo if operation == OP_CREATE_ATTRIBUTE else update.undo)
            if changed is not None:
                self.name_changes.setdefault(entry, []).append(NameChange(record.lsn, key, operation == OP_CREATE_ATTRIBUTE, changed))
        if operation == OP_INITIALIZE_FILE_RECORD and update.redo[:4] == b"FILE" and len(update.redo) >= _FILE_RECORD_FLAGS_END:
            lsns, images = self.logged_images.setdefault(entry, ([], []))
            lsns.append(record.lsn)
            images.append(update.redo)
        # Replaying needs the attribute the operation creates (redo of 0x05) or deletes (undo of 0x06) in full.
        created, deleted = operation == OP_CREATE_ATTRIBUTE, operation == OP_DELETE_ATTRIBUTE
        complete = (not created or 0 < update.redo_length == len(update.redo)) and (not deleted or 0 < update.undo_length == len(update.undo))
        self.layout_ops.setdefault(entry, []).append(
            LayoutOp(record.lsn, operation, update.record_offset, update.redo if created else b"", update.undo if deleted else b"", complete)
        )
        if update.redo_operation not in (OP_INITIALIZE_FILE_RECORD, OP_DEALLOCATE_FILE_RECORD):
            return
        # An allocation whose FILE image is missing or does not match still ends one generation and starts
        # another: its sequence is unknown, and the neighbours must not borrow the $MFT's or another generation's.
        released = update.redo_operation == OP_DEALLOCATE_FILE_RECORD
        if released and update.undo[:4] == b"FILE" and len(update.undo) >= _FILE_HEADER_BYTES:
            sequence, first_attribute = struct.unpack_from("<H", update.undo, 0x10)[0], struct.unpack_from("<H", update.undo, 0x14)[0]
            self.release_headers.setdefault(entry, []).append((record.lsn, sequence, first_attribute))
        shown = _allocation_sequence(update, entry)
        self.allocations.add(entry, Allocation(record.lsn, shown[0] if shown is not None else None, released, key))
        if released and update.undo[:4] == b"FILE" and len(update.undo) > _FILE_IMAGE_MIN:
            lsns, images = self.releases.setdefault(entry, ([], []))
            lsns.append(record.lsn)
            images.append(update.undo)

    def _observe_resize(self, record: LogRecord, update: UpdateRecord) -> None:
        """Note an operation that resizes an attribute of a FILE record; replaying it needs only the lengths the header declares."""
        if update.redo_length == update.undo_length:
            return
        entry = _file_record_entry(update, self._geometry)
        if entry is None:
            return
        self.layout_ops.setdefault(entry, []).append(
            LayoutOp(
                record.lsn,
                update.redo_operation,
                update.record_offset,
                b"",
                b"",
                attribute_offset=update.attribute_offset,
                redo_length=update.redo_length,
                undo_length=update.undo_length,
            )
        )


def collect_log_facts(log: LogFile, geometry: VolumeGeometry | None, mft: MftSequenceReader | None = None) -> LogFacts:
    """First pass: what the whole log says that one record cannot.

    ``0x02`` and ``0x03`` write whole FILE records, so they target the ``$MFT`` whatever the
    Open Attribute Table says, and the entry follows from the geometry alone. ``mft`` gives the copies of
    FILE records that the log does not hold, and the sequence of entries the log never allocates.
    """
    collector = _FactCollector(geometry)
    for record in log.records():
        update = decode_update(record)
        if update is not None:
            collector.observe(record, update)
    initial = {offset: attribute for offset, attribute in collector.table.first_mention.items() if attribute is not None}
    # A write before the first dump of its slot is judged by what that dump shows, as the rows are.
    marks = [(lsn, time) for lsn, time, slot in collector.usn_candidates if slot is None or slot not in initial or initial[slot].name == "$J"]
    for child, slot, removal in collector.index_candidates:
        if slot in initial and initial[slot].name == _DIRECTORY_INDEX:
            collector._index_confirmed(child, removal)  # noqa: SLF001
    copies = FileRecordCopies(mft, collector.layout_ops, collector.releases, collector.release_headers, collector.logged_images)
    for candidate in collector.root_candidates:
        if _is_directory_index_root(candidate, collector.allocations, mft):
            collector._index_confirmed(candidate.child, candidate.removal)  # noqa: SLF001
    for removals in collector.index_removals.values():
        removals.sort()
    return LogFacts(
        collector.allocations,
        initial,
        marks,
        collector.layout_changes,
        collector.releases,
        collector.layout_ops,
        collector.release_headers,
        collector.indexed_files,
        copies,
        _name_changes_by_file(collector.name_changes, collector.allocations, mft, copies),
        collector.index_removals,
    )


def base_reference(image: bytes) -> tuple[int, int] | None:
    """The base record a FILE record image names at +0x20 as ``(entry, sequence)``, or None for a base record (the whole reference is zero)."""
    if len(image) < _BASE_REFERENCE_END or image[:4] != b"FILE":
        return None
    (reference,) = struct.unpack_from("<Q", image, _BASE_REFERENCE)
    return None if reference == 0 else (reference & REFERENCE_ENTRY_MASK, reference >> 48)


def _name_changes_by_file(
    changes: dict[int, list[NameChange]], allocations: Allocations, mft: MftSequenceReader | None, copies: FileRecordCopies
) -> dict[tuple[int, int], list[tuple[int, bool, FileNameRef]]]:
    """Group the ``$FILE_NAME`` changes by the file they concern: its sequence at the LSN, and its base record when written to an extension."""
    by_file: dict[tuple[int, int], list[tuple[int, bool, FileNameRef]]] = {}
    for entry, found in changes.items():
        for change in found:
            sequence = file_record_sequence(allocations, mft, entry, change.lsn, change.transaction)
            if sequence is None:
                continue
            image = copies.find(entry, sequence, change.lsn)
            base = None if image is None else base_reference(image)
            by_file.setdefault(base or (entry, sequence), []).append((change.lsn, change.made, change.name))
    for found_changes in by_file.values():
        found_changes.sort(key=lambda change: change[0])
    return by_file


def _is_directory_index_root(candidate: _RootCandidate, allocations: Allocations, mft: MftSequenceReader | None) -> bool:
    """Whether the record writes into a directory's ``$I30``: only that index is keyed by ``$FILE_NAME``, whose parent is the directory itself."""
    entry = candidate.entry
    if entry in allocations:
        sequence = allocations.resolve(entry, candidate.lsn, candidate.transaction)
    else:
        sequence = None if mft is None else mft.sequence(entry)
    return sequence is not None and candidate.parent == (entry, sequence)


# ----------------------------------------------------------------------
# Rows
# ----------------------------------------------------------------------


class _Subject(NamedTuple):
    """The file a record concerns."""

    mft_entry: int | None
    source: str
    sequence: int | None
    sequence_source: str


_UNRESOLVED = _Subject(None, SOURCE_UNRESOLVED, None, SEQUENCE_UNRESOLVED)


class _Where(NamedTuple):
    """Where a record sits in the log: its LSN and the transaction it belongs to."""

    lsn: int
    transaction: tuple[int, int]


@dataclass(slots=True)
class _RowContext:
    geometry: VolumeGeometry | None
    allocations: Allocations
    mft: MftSequenceReader | None
    table: AttributeTable
    transactions: TransactionTracker


def file_record_sequence(allocations: Allocations, mft: MftSequenceReader | None, entry: int, lsn: int, transaction: tuple[int, int]) -> int | None:
    """The sequence of an ``$MFT`` entry at an LSN: from the log's allocations, else from the collected ``$MFT``."""
    if entry in allocations:
        return allocations.resolve(entry, lsn, transaction)
    # The log never allocates or releases this entry, so its sequence did not change during the log and the collected $MFT shows it.
    return None if mft is None else mft.sequence(entry)


def _file_record_subject(context: _RowContext, update: UpdateRecord, where: _Where) -> _Subject:
    """Subject of a record that writes a FILE record in the ``$MFT``: entry from geometry, sequence from the log or the ``$MFT``."""
    entry = _file_record_entry(update, context.geometry)
    if entry is None:
        return _UNRESOLVED
    sequence = file_record_sequence(context.allocations, context.mft, entry, where.lsn, where.transaction)
    if sequence is None:
        return _Subject(entry, SOURCE_BOOT_GEOMETRY, None, SEQUENCE_UNRESOLVED)
    return _Subject(entry, SOURCE_BOOT_GEOMETRY, sequence, SEQUENCE_FILE_RECORD if entry in context.allocations else SEQUENCE_MFT)


def _is_mft_data(target: OpenAttribute) -> bool:
    return target.mft_entry == 0 and target.type_code == 0x80 and not target.name  # noqa: PLR2004 -- $DATA


def _subject_of(context: _RowContext, update: UpdateRecord, target: OpenAttribute | None, entry: IndexEntryRef | None, where: _Where) -> _Subject:
    if entry is not None and (
        update.redo_operation in (OP_ADD_INDEX_ENTRY_ROOT, OP_DELETE_INDEX_ENTRY_ROOT) or target is None or target.name == "$I30"
    ):
        return _Subject(entry.mft_entry, SOURCE_INDEX_ENTRY, entry.sequence, SEQUENCE_FILE_REFERENCE)
    if target is None:
        return _UNRESOLVED
    if _is_mft_data(target):
        return _file_record_subject(context, update, where)
    return _Subject(target.mft_entry, SOURCE_ATTRIBUTE_TABLE, target.sequence, SEQUENCE_FILE_REFERENCE)


@dataclass(frozen=True, slots=True)
class LoggedRecord:
    """A log record with its decoded update, its ``logfile_records`` row and the transaction it belongs to."""

    record: LogRecord
    update: UpdateRecord | None
    row: dict[str, object]
    transaction: tuple[int, int]


def iter_logged_records(
    log: LogFile,
    *,
    geometry: VolumeGeometry | None,
    mft: MftSequenceReader | None,
    common: dict[str, object],
    facts: LogFacts | None = None,
) -> Iterator[LoggedRecord]:
    """Second pass: every log record in LSN order with what the first pass and the Open Attribute Table add.

    ``common`` holds the scoping columns the runner stamps on every row. ``facts`` can be passed
    when the caller needs them too, so that the log is not read a third time.
    """
    facts = facts or collect_log_facts(log, geometry)
    context = _RowContext(geometry, facts.allocations, mft, AttributeTable(facts.initial_attributes), TransactionTracker())
    for record in log.records():
        transaction = context.transactions.key(record.transaction_id)
        update = decode_update(record)
        yield LoggedRecord(record, update, _row(context, record, update, transaction, common), transaction)
        if update is not None and update.redo_operation == OP_FORGET_TRANSACTION:
            context.transactions.finish(record.transaction_id)


def iter_record_rows(
    log: LogFile,
    *,
    geometry: VolumeGeometry | None,
    mft: MftSequenceReader | None,
    common: dict[str, object],
) -> Iterator[dict[str, object]]:
    """Yield one ``logfile_records`` row per log record, in LSN order."""
    for logged in iter_logged_records(log, geometry=geometry, mft=mft, common=common):
        yield logged.row


def _row(
    context: _RowContext, record: LogRecord, update: UpdateRecord | None, transaction: tuple[int, int], common: dict[str, object]
) -> dict[str, object]:
    details: dict[str, object] = {"client_data_length": len(record.client_data), "flags": record.flags}
    row: dict[str, object] = {
        **common,
        "lsn": record.lsn,
        "previous_lsn": record.previous_lsn or None,
        "undo_next_lsn": record.undo_next_lsn or None,
        "transaction_id": record.transaction_id,
        "record_type": RECORD_TYPE_NAMES[record.record_type],
        "redo_operation": None,
        "undo_operation": None,
        "redo_length": None,
        "undo_length": None,
        "target_attribute": None,
        "target_vcn": None,
        "cluster_block_offset": None,
        "record_offset": None,
        "attribute_offset": None,
        "attribute_type": None,
        "attribute_name": None,
        "mft_entry": None,
        "mft_entry_source": SOURCE_UNRESOLVED,
        "sequence": None,
        "sequence_source": SEQUENCE_UNRESOLVED,
        "file_name": None,
        "parent_mft_entry": None,
        "parent_sequence": None,
        "file_offset": record.file_offset,
    }
    if update is not None:
        context.table.apply(update)
        target = context.table.lookup(update.target_attribute) if _names_a_target(update) else None
        entry = _index_entry_of(update) if update.redo_operation in _INDEX_OPERATIONS else None
        subject = _subject_of(context, update, target, entry, _Where(record.lsn, transaction))
        name = _file_name_of(update, entry)
        row.update(
            redo_operation=operation_name(update.redo_operation),
            undo_operation=operation_name(update.undo_operation),
            redo_length=update.redo_length,
            undo_length=update.undo_length,
            target_attribute=update.target_attribute,
            target_vcn=update.target_vcn if update.target_vcn <= _SQLITE_MAX_INTEGER else None,
            cluster_block_offset=update.cluster_block_offset,
            record_offset=update.record_offset,
            attribute_offset=update.attribute_offset,
            attribute_type=None if target is None else attribute_type_name(target.type_code),
            attribute_name=None if target is None else target.name,
            mft_entry=subject.mft_entry,
            mft_entry_source=subject.source,
            sequence=subject.sequence,
            sequence_source=subject.sequence_source,
            file_name=None if name is None else name.name,
            parent_mft_entry=None if name is None else name.parent_entry,
            parent_sequence=None if name is None else name.parent_sequence,
        )
        if update.lcns:
            details["lcns"] = list(update.lcns)
    row["details"] = json.dumps(details, separators=(",", ":"))
    return row
