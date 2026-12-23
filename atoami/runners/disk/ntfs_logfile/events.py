# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""File-operation events assembled from the transactions of ``$LogFile`` (docs/design/10-normalized-schema.md 10.6「logfile_transactions」).

A transaction is the run of records that share a transaction ID, ending at its ``ForgetTransaction``
(``0x1B``). The operations inside it, read in order, say what happened to a file: a FILE record is
initialised (create), released (delete), a ``$FILE_NAME`` is dropped and made again (rename, move),
the ``$STANDARD_INFORMATION`` is rewritten (time or attribute change), or the data attribute is updated.
The sequences come from Oh, "NTFS Log Tracker" (FITalk 2013) and were checked against a real log;
what no table here recognises is not made an event, since ``logfile_records`` still holds it.

The log carries no time. The USN records written to ``$J`` inside it do, so an event takes the time of
the USN record written in its own transaction for its own file, or else the two nearest USN records
around its LSN (a lower and an upper bound).
"""

from __future__ import annotations

import json
import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, NamedTuple

from atoami.runners.disk.mft_reader import (
    FLAG_DIRECTORY,
    FLAG_IN_USE,
    NAMESPACE_RANK,
    FileNameRef,
    best_file_name,
    file_name_in_attribute,
    file_names_in_file_record,
)
from atoami.runners.disk.ntfs_logfile.attributes import (
    STREAM_DSC,
    STREAM_TXF_DATA,
    TYPE_DATA,
    TYPE_EA,
    TYPE_EA_INFORMATION,
    TYPE_LOGGED_UTILITY_STREAM,
    TYPE_OBJECT_ID,
    TYPE_REPARSE_POINT,
    attribute_name_at,
    ea_information,
    extended_attribute_names,
    file_name_times,
    object_id,
    parse_attribute,
    reparse_point,
)
from atoami.runners.disk.ntfs_logfile.layout import AttributeHeader, attribute_at, first_attribute_offset, image_sequence
from atoami.runners.disk.ntfs_logfile.records import (
    OP_CREATE_ATTRIBUTE,
    OP_DEALLOCATE_FILE_RECORD,
    OP_DELETE_ATTRIBUTE,
    OP_DELETE_INDEX_ENTRY_ALLOCATION,
    OP_DELETE_INDEX_ENTRY_ROOT,
    OP_FORGET_TRANSACTION,
    OP_INITIALIZE_FILE_RECORD,
    SEQUENCE_FILE_REFERENCE,
    SEQUENCE_UNRESOLVED,
    SOURCE_UNRESOLVED,
    LogFacts,
    LoggedRecord,
    UpdateRecord,
    base_reference,
    index_entry,
    usn_records_in,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from atoami.runners.disk.mft_reader import MftSequenceReader
    from atoami.runners.disk.ntfs_logfile.attributes import Attribute
    from atoami.runners.disk.usn_rewind import DirectoryMap

EVENT_FILE_CREATE = "FILE_CREATE"
EVENT_FILE_DELETE = "FILE_DELETE"
EVENT_RENAME = "RENAME"
EVENT_MOVE = "MOVE"
EVENT_DATA_WRITE = "DATA_WRITE"
EVENT_SI_TIME_UPDATE = "SI_TIME_UPDATE"
EVENT_FILE_ATTRIBUTE_CHANGE = "FILE_ATTRIBUTE_CHANGE"
EVENT_SECURITY_CHANGE = "SECURITY_CHANGE"
EVENT_DATA_TRUNCATE = "DATA_TRUNCATE"
EVENT_STREAM_CREATE = "STREAM_CREATE"
EVENT_STREAM_DELETE = "STREAM_DELETE"
EVENT_STREAM_WRITE = "STREAM_WRITE"
EVENT_HARD_LINK_CREATE = "HARD_LINK_CREATE"
EVENT_HARD_LINK_DELETE = "HARD_LINK_DELETE"
EVENT_EA_CREATE = "EA_CREATE"
EVENT_EA_DELETE = "EA_DELETE"
EVENT_REPARSE_POINT_SET = "REPARSE_POINT_SET"
EVENT_REPARSE_POINT_DELETE = "REPARSE_POINT_DELETE"
EVENT_OBJECT_ID_CREATE = "OBJECT_ID_CREATE"
EVENT_TXF_DATA_CREATE = "TXF_DATA_CREATE"
EVENT_STORAGE_CLASS_SET = "STORAGE_CLASS_SET"
EVENT_EXTENSION_RECORD_CREATE = "EXTENSION_RECORD_CREATE"
EVENT_EXTENSION_RECORD_DELETE = "EXTENSION_RECORD_DELETE"

#: ``event`` -> ``action`` (the vocabulary every capability shares).
EVENT_ACTIONS = {
    EVENT_FILE_CREATE: "CREATE",
    EVENT_FILE_DELETE: "DELETE",
    EVENT_RENAME: "RENAME",
    EVENT_MOVE: "RENAME",
    EVENT_DATA_WRITE: "MODIFY",
    EVENT_SI_TIME_UPDATE: "CHANGE",
    EVENT_FILE_ATTRIBUTE_CHANGE: "CHANGE",
    EVENT_SECURITY_CHANGE: "CHANGE",
    EVENT_DATA_TRUNCATE: "MODIFY",
    EVENT_STREAM_CREATE: "CHANGE",
    EVENT_STREAM_DELETE: "CHANGE",
    EVENT_STREAM_WRITE: "MODIFY",
    EVENT_HARD_LINK_CREATE: "CHANGE",
    EVENT_HARD_LINK_DELETE: "CHANGE",
    EVENT_EA_CREATE: "CHANGE",
    EVENT_EA_DELETE: "CHANGE",
    EVENT_REPARSE_POINT_SET: "CHANGE",
    EVENT_REPARSE_POINT_DELETE: "CHANGE",
    EVENT_OBJECT_ID_CREATE: "CHANGE",
    EVENT_TXF_DATA_CREATE: "CHANGE",
    EVENT_STORAGE_CLASS_SET: "CHANGE",
    EVENT_EXTENSION_RECORD_CREATE: "CHANGE",
    EVENT_EXTENSION_RECORD_DELETE: "CHANGE",
}

ANOMALY_TIME_REVERSAL = "Time Reversal Event"
ANOMALY_CREATION_TIME_UPDATE = "CreationTime Update Event"
ANOMALY_TUNNELING = "File System Tunneling"
#: When several conditions hold the one listed first is kept.
ANOMALY_PRECEDENCE = (ANOMALY_CREATION_TIME_UPDATE, ANOMALY_TIME_REVERSAL, ANOMALY_TUNNELING)

TIMESTAMP_USN_RECORD = "usn_record"
TIMESTAMP_LSN_BRACKET = "lsn_bracket"
TIMESTAMP_NONE = "none"

#: ``mft_entry_source`` of an event whose entry is the base record named by the FILE record it was written to.
SOURCE_BASE_RECORD = "base_record"

PATH_UNRESOLVED = "unresolved"

_FILETIME_UNIX_EPOCH = 116444736000000000
_FILETIME_ORIGIN = datetime(1601, 1, 1, tzinfo=UTC)
_FILETIME_MAX = 0x7FFFFFFFFFFFFFFF
_NAMESPACE_DOS = 2
_INDEX_ADD_OPERATIONS = frozenset({0x0C, 0x0E})
_INDEX_DELETE_OPERATIONS = frozenset({OP_DELETE_INDEX_ENTRY_ROOT, OP_DELETE_INDEX_ENTRY_ALLOCATION})
_OP_UPDATE_RESIDENT_VALUE = 0x07
_OP_UPDATE_NONRESIDENT_VALUE = 0x08
_OP_UPDATE_MAPPING_PAIRS = 0x09
_OP_SET_NEW_ATTRIBUTE_SIZES = 0x0B
#: The allocated, data and initialized sizes (8 bytes each) a ``0x0B`` starts with.
_SIZES_WIDTH = 24
_DATA_SIZE = 8
#: Sizes are unsigned 64-bit in the log; a damaged one past the signed range cannot be stored.
_SQLITE_INTEGER_MAX = 0x7FFFFFFFFFFFFFFF
_BASE_REFERENCE = 0x20
_BASE_REFERENCE_END = 0x28
#: The streams NTFS writes itself, by the fixed entry of the file that owns them: ``$Secure:$SDS``, ``$BadClus:$Bad`` and ``$Bitmap:$SRAT``.
_NTFS_OWN_STREAMS = frozenset({(9, "$SDS"), (8, "$Bad"), (6, "$SRAT")})
#: ``$UsnJrnl`` sits under ``$Extend`` (entry 11) at no fixed entry, so it is told by name.
_EXTEND_ENTRY = 11
_USN_JOURNAL_NAME = "$usnjrnl"
_USN_JOURNAL_STREAMS = frozenset({"$J", "$Max"})
_FILE_NAME_TIME_KEYS = ("fn_created", "fn_modified", "fn_mft_modified", "fn_accessed")

_STANDARD_INFORMATION = 0x10
_DATA = 0x80
_ATTRIBUTE_HEADER = 0x18
#: ``$STANDARD_INFORMATION`` value: four FILETIMEs, then the file attribute flags.
_SI_TIME_FIELDS = (0, 8, 16, 24)
_SI_ATTRIBUTES = 32
_SI_TIME_WIDTH = 8
_SI_ATTRIBUTES_WIDTH = 4
#: The security ID sits after the maximum versions, version, class ID and owner ID.
_SI_SECURITY_ID = 52
_SI_SECURITY_ID_WIDTH = 4
_FILE_RECORD_FLAGS = 0x16
_INDEX_ROOT = 0x90


def filetime_to_iso(filetime: int) -> str | None:
    """A FILETIME as ``YYYY-MM-DDTHH:MM:SS.ffffffZ``; None for a value that is not a plausible time."""
    if not 0 < filetime <= _FILETIME_MAX:
        return None
    try:
        moment = _FILETIME_ORIGIN + timedelta(microseconds=filetime // 10)
    except OverflowError:
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def filetime_to_unix_ms(filetime: int) -> int | None:
    if not 0 < filetime <= _FILETIME_MAX:
        return None
    return (filetime - _FILETIME_UNIX_EPOCH) // 10_000


# ----------------------------------------------------------------------
# FILE record images
# ----------------------------------------------------------------------


#: The first attribute of a base record: ``$STANDARD_INFORMATION``, resident and unnamed, with its value at 0x18.
_SI_HEADER = AttributeHeader(type_code=_STANDARD_INFORMATION, resident=True, name_length=0, value_offset=0x18)


def _image_flags(image: bytes) -> int:
    return struct.unpack_from("<H", image, _FILE_RECORD_FLAGS)[0]


def image_is_directory(image: bytes) -> bool:
    """Whether a FILE record is a directory: the flag, or an ``$INDEX_ROOT`` the flag-less image still shows."""
    if _image_flags(image) & FLAG_DIRECTORY:
        return True
    offset = first_attribute_offset(image)
    while (header := attribute_at(image, offset)) is not None:
        if header.type_code == _INDEX_ROOT and header.name_length:
            return True
        offset += struct.unpack_from("<I", image, offset + 4)[0]
    return False


class StandardInformation(NamedTuple):
    created: int
    modified: int
    mft_modified: int
    accessed: int


def standard_information(image: bytes) -> StandardInformation | None:
    """The four times of the ``$STANDARD_INFORMATION`` a FILE record image holds."""
    offset = first_attribute_offset(image)
    header = attribute_at(image, offset)
    if header is None or header.type_code != _STANDARD_INFORMATION or not header.resident:
        return None
    start = offset + header.value_offset
    if start + _SI_ATTRIBUTES > len(image):
        return None
    return StandardInformation(*struct.unpack_from("<4Q", image, start))


# ----------------------------------------------------------------------
# State shared across transactions
# ----------------------------------------------------------------------


class _Names:
    """What the log (and, failing that, the collected ``$MFT``) tells about the name of a file at an LSN (design 10.6「ファイル名」)."""

    def __init__(self, mft: MftSequenceReader | None, facts: LogFacts) -> None:
        self._mft = mft
        self._layout_changes = facts.layout_changes
        self._releases = facts.releases
        self._facts = facts
        self._history: dict[tuple[int, int], tuple[list[int], list[FileNameRef], list[bool]]] = {}
        self._mft_cache: dict[int, tuple[int, FileNameRef | None] | None] = {}

    def note(self, entry: int, sequence: int, lsn: int, name: FileNameRef, *, present: bool = True) -> None:
        """Remember a name the log shows at ``lsn``; ``present`` is False for a name the record removes (the undo of a drop)."""
        if name.namespace == _NAMESPACE_DOS:
            return
        lsns, names, presents = self._history.setdefault((entry, sequence), ([], [], []))
        lsns.append(lsn)
        names.append(name)
        presents.append(present)

    def _removed_after(self, entry: int, sequence: int, lsn: int) -> FileNameRef | None:
        """The name the first operation after ``lsn`` that takes a name away from the file removed.

        A ``$FILE_NAME`` dropped (``0x06``) or a directory index entry removed (``0x0D``, ``0x0F``) holds the name that was there
        until then, unless a ``$FILE_NAME`` was made in between. The whole log is read first, so the order events are assembled in
        does not matter.
        """
        changes = [change for change in self._facts.name_changes.get((entry, sequence), ()) if change[0] > lsn]
        removals = [(when, name) for when, made, name in changes if not made and name.namespace != _NAMESPACE_DOS]
        removals.extend((when, name) for when, name in self._facts.index_removals.get((entry, sequence), ()) if when > lsn)
        if not removals:
            return None
        when, name = min(removals, key=lambda removal: removal[0])
        return None if any(made and made_at < when for made_at, made, _name in changes) else name

    def at(self, entry: int, sequence: int, lsn: int, *, confirmed: bool = False) -> FileNameRef | None:
        """The name of the file at ``lsn``: the first of these the log gives.

        1. the latest name the log shows at or before ``lsn``; 2. the name the first removal after ``lsn`` takes away;
        3. the first name the log shows after it; 4. the image the file's release carries; 5. the collected ``$MFT``.

        ``confirmed`` asks for evidence that holds at ``lsn``, so only 1 (when the latest record does not remove the name), 2 and 5 are used.
        """
        history = self._history.get((entry, sequence))
        index = 0
        if history is not None:
            lsns, names, presents = history
            index = bisect_right(lsns, lsn)
            if index and (presents[index - 1] or not confirmed):
                return names[index - 1]
        removed = self._removed_after(entry, sequence, lsn)
        if removed is not None:
            return removed
        if history is not None and not index and not confirmed:
            return history[1][0]
        # The record the file is released with (later in the log) carries its name, if it is the same generation.
        released = None if history is not None or confirmed else self._releases.get(entry)
        if released is not None:
            lsns, images = released
            index = bisect_right(lsns, lsn)
            if index < len(lsns) and image_sequence(images[index]) == sequence:
                name = best_file_name(file_names_in_file_record(images[index]))
                if name is not None:
                    return name
        # Nothing in the log names the file. The collected $MFT does, provided nothing changed its names afterwards.
        if self._mft is None or any(change > lsn for change in self._layout_changes.get(entry, ())):
            return None
        if entry not in self._mft_cache:
            record = self._mft.record(entry)
            self._mft_cache[entry] = None if record is None else (record[0], best_file_name(file_names_in_file_record(record[1])))
        cached = self._mft_cache[entry]
        return cached[1] if cached is not None and cached[0] == sequence else None


# ----------------------------------------------------------------------
# Transactions
# ----------------------------------------------------------------------


@dataclass(slots=True)
class _Transaction:
    records: list[LoggedRecord] = field(default_factory=list)


class _Time(NamedTuple):
    source: str
    value: int | None
    maximum: int | None
    #: The USN times around the LSN that were too far apart to estimate from, kept so the reader still sees them.
    bracket: tuple[int, int] | None = None


_NO_TIME = _Time(TIMESTAMP_NONE, None, None)

#: A bracket wider than this is not an estimate of when the event happened (the USN records around it are too far apart).
_MAX_BRACKET = 3600 * 10_000_000

#: How long Windows keeps a removed name's creation time for a file made under the same name (``MaximumTunnelEntryAgeInSeconds``).
_TUNNEL_AGE = 15 * 10_000_000


class _Key(NamedTuple):
    """A name in a directory, case-folded: what tunneling matches on."""

    parent_entry: int
    parent_sequence: int
    name: str


@dataclass(slots=True)
class _HeldCreate:
    """A creation whose ``$STANDARD_INFORMATION`` is older than its time, kept back until the removals before it are all known."""

    row: dict[str, object]
    key: _Key
    time: int


class EventBuilder:
    """Turns the records of ``iter_logged_records`` into ``logfile_transactions`` rows.

    Records are fed in LSN order. A transaction is assembled when its ``ForgetTransaction`` arrives,
    because only then is its last LSN known; those still open at the end are assembled by ``finish``.
    """

    def __init__(
        self,
        *,
        facts: LogFacts,
        mft: MftSequenceReader | None,
        directory_map: DirectoryMap | None,
        common: dict[str, object],
    ) -> None:
        self._marks_lsn = [lsn for lsn, _time in facts.usn_marks]
        self._marks_time = [filetime for _lsn, filetime in facts.usn_marks]
        self._directory_map = directory_map
        self._common = common
        self._names = _Names(mft, facts)
        self._images = facts.copies
        self._indexed_files = facts.indexed_files
        self._open: dict[tuple[int, int], _Transaction] = {}
        self._mark_lsns = frozenset(self._marks_lsn)
        # Tunneling needs the removals before an LSN, and transactions end out of LSN order.
        self._removals: dict[_Key, list[tuple[int, int | None]]] = {}
        self._held: list[_HeldCreate] = []
        self._held_ids: set[int] = set()

    def add(self, logged: LoggedRecord) -> Iterator[dict[str, object]]:
        """Take one record; yield the events of the transaction it closes, if it closes one."""
        self._observe(logged)
        transaction = self._open.setdefault(logged.transaction, _Transaction())
        transaction.records.append(logged)
        update = logged.update
        if update is not None and update.redo_operation == OP_FORGET_TRANSACTION:
            del self._open[logged.transaction]
            yield from self._assemble(transaction)

    def finish(self) -> Iterator[dict[str, object]]:
        """Assemble the transactions that never ended inside the log."""
        for transaction in list(self._open.values()):
            yield from self._assemble(transaction)
        self._open.clear()
        for removals in self._removals.values():
            removals.sort()
        for held in sorted(self._held, key=lambda item: int(item.row["lsn"])):  # type: ignore[call-overload]
            if self._is_tunneled(held):
                held.row["anomaly"] = ANOMALY_TUNNELING
            yield held.row
        self._held.clear()
        self._held_ids.clear()

    def _is_tunneled(self, held: _HeldCreate) -> bool:
        """Whether the name was removed from the same directory shortly before (the nearest removal counts)."""
        lsn = int(held.row["lsn"])  # type: ignore[call-overload]
        removals = self._removals.get(held.key, [])
        index = bisect_left(removals, (lsn,))
        if index == 0:
            return False
        _removed_lsn, removed_by = removals[index - 1]
        return removed_by is None or held.time - removed_by <= _TUNNEL_AGE

    # ------------------------------------------------------------------
    # Per-record bookkeeping, in LSN order
    # ------------------------------------------------------------------

    def _observe(self, logged: LoggedRecord) -> None:
        update = logged.update
        if update is None:
            return
        name = _name_carried(update)
        if name is None:
            return
        # A name made in an extension record is a name of its base file.
        entry, sequence = self._target(logged)[:2]
        if entry is not None and sequence is not None:
            self._names.note(entry, sequence, logged.record.lsn, name, present=_adds_name(update))

    # ------------------------------------------------------------------
    # Assembly
    # ------------------------------------------------------------------

    def _assemble(self, transaction: _Transaction) -> Iterator[dict[str, object]]:
        records = [item for item in transaction.records if item.update is not None]
        if not records:
            return
        usn_times = self._transaction_usn_times(records)
        context = _Context(
            transaction.records[0].record.lsn, transaction.records[-1].record.lsn, transaction.records[0].record.transaction_id, usn_times
        )
        created: set[tuple[int, int]] = set()
        deleted: set[tuple[int, int]] = set()
        for event, kind, ref in self._lifecycle(records, context):
            if kind == EVENT_FILE_CREATE:
                created.add(ref)
            elif kind == EVENT_FILE_DELETE:
                deleted.add(ref)
            if id(event) not in self._held_ids:
                yield event
        yield from self._renames(records, context, created | deleted)
        yield from self._hard_links(records, context)
        yield from self._attribute_events(records, context)
        yield from self._writes(records, context, created)

    def _writes(self, records: list[LoggedRecord], context: _Context, created: set[tuple[int, int]]) -> Iterator[dict[str, object]]:
        """Events for the writes to attributes, except those into a file the transaction created."""
        for logged in records:
            update = logged.update
            assert update is not None  # noqa: S101
            if update.redo_operation == _OP_UPDATE_RESIDENT_VALUE and self._target_ref(logged) not in created:
                yield from self._resident_write(logged, context)
            elif update.redo_operation == _OP_UPDATE_MAPPING_PAIRS and self._target_ref(logged) not in created:
                event = self._data_write(logged, context)
                if event is not None:
                    yield event
            elif update.redo_operation == _OP_SET_NEW_ATTRIBUTE_SIZES and self._target_ref(logged) not in created:
                event = self._data_truncate(logged, context)
                if event is not None:
                    yield event

    def _lifecycle(self, records: list[LoggedRecord], context: _Context) -> Iterator[tuple[dict[str, object], str, tuple[int, int]]]:
        """The creations and deletions of the transaction, each with its kind and the file it concerns."""
        for logged in records:
            update = logged.update
            assert update is not None  # noqa: S101 -- filtered by the caller
            if update.redo_operation == OP_INITIALIZE_FILE_RECORD:
                event = self._file_create(logged, context)
            elif update.redo_operation == OP_DEALLOCATE_FILE_RECORD:
                event = self._file_delete(logged, context, records)
            else:
                continue
            if event is not None:
                yield event, str(event["event"]), _ref(logged.row)

    def _transaction_usn_times(self, records: list[LoggedRecord]) -> dict[tuple[int, int], int]:
        """FILETIME of the first USN record written in the transaction for each file."""
        times: dict[tuple[int, int], int] = {}
        for logged in records:
            update = logged.update
            # Only the writes the fact pass took for $J: a USN record in any other target is not a journal entry.
            if update is not None and update.redo_operation == _OP_UPDATE_NONRESIDENT_VALUE and logged.record.lsn in self._mark_lsns:
                for usn in usn_records_in(update.redo):
                    times.setdefault((usn.entry, usn.sequence), usn.timestamp)
        return times

    def _time(self, context: _Context, entry: int | None, sequence: int | None, lsn: int) -> _Time:
        if entry is not None and sequence is not None and (entry, sequence) in context.usn_times:
            value = context.usn_times[entry, sequence]
            return _Time(TIMESTAMP_USN_RECORD, value, value)
        before = bisect_left(self._marks_lsn, lsn)
        after = bisect_right(self._marks_lsn, lsn)
        if before == 0 or after >= len(self._marks_lsn):
            return _NO_TIME
        lower, upper = self._marks_time[before - 1], self._marks_time[after]
        # Times that fall as the LSN rises mean the clock was set back: no estimate hides that.
        if lower > upper:
            return _NO_TIME
        if upper - lower > _MAX_BRACKET:
            return _Time(TIMESTAMP_NONE, None, None, (lower, upper))
        return _Time(TIMESTAMP_LSN_BRACKET, lower, upper)

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def _file_create(self, logged: LoggedRecord, context: _Context) -> dict[str, object] | None:
        update, row = logged.update, logged.row
        assert update is not None  # noqa: S101
        image = update.redo
        if len(image) < _FILE_RECORD_FLAGS + 2 or image[:4] != b"FILE" or not _image_flags(image) & FLAG_IN_USE:
            return None
        target = self._target(logged)
        if target.extension is not None:
            time = self._time(context, target.entry, target.sequence, logged.record.lsn)
            return self._event(logged, context, EVENT_EXTENSION_RECORD_CREATE, time, _Detail(target=target))
        names = [name for name in file_names_in_file_record(image) if name.namespace != _NAMESPACE_DOS] or file_names_in_file_record(image)
        name = best_file_name(names)
        si = standard_information(image)
        time = self._time(context, _int_or_none(row["mft_entry"]), _int_or_none(row["sequence"]), logged.record.lsn)
        event = self._event(logged, context, EVENT_FILE_CREATE, time, _Detail(name=name, is_dir=image_is_directory(image), attributes=si))
        # Tunneling hands a file the creation time of the name it replaces, so it shows as a creation time older than the event's.
        key = _key_of(event["file_name"], event["parent_mft_entry"], event["parent_sequence"])
        if si is not None and key is not None and time.value is not None and event["timestamp"] is not None and 0 < si.created < time.value:
            self._held.append(_HeldCreate(event, key, time.value))
            self._held_ids.add(id(event))
        return event

    def _file_delete(self, logged: LoggedRecord, context: _Context, records: list[LoggedRecord]) -> dict[str, object] | None:
        update, row = logged.update, logged.row
        assert update is not None  # noqa: S101
        image = update.undo
        has_image = len(image) >= _FILE_RECORD_FLAGS + 2 and image[:4] == b"FILE"
        target = self._target(logged)
        if target.extension is not None:
            time = self._time(context, target.entry, target.sequence, logged.record.lsn)
            return self._event(logged, context, EVENT_EXTENSION_RECORD_DELETE, time, _Detail(target=target))
        name = best_file_name(file_names_in_file_record(image)) if has_image else None
        if name is None:
            name = self._deleted_index_name(records, _int_or_none(row["mft_entry"]))
        time = self._time(context, _int_or_none(row["mft_entry"]), _int_or_none(row["sequence"]), logged.record.lsn)
        return self._event(logged, context, EVENT_FILE_DELETE, time, _Detail(name=name, is_dir=image_is_directory(image) if has_image else None))

    @staticmethod
    def _deleted_index_name(records: list[LoggedRecord], entry: int | None) -> FileNameRef | None:
        """The name of a file being deleted, from the index entry removed in the same transaction."""
        if entry is None:
            return None
        found: list[FileNameRef] = []
        for logged in records:
            update = logged.update
            if update is not None and update.redo_operation in (OP_DELETE_INDEX_ENTRY_ALLOCATION, OP_DELETE_INDEX_ENTRY_ROOT):
                parsed = index_entry(update.undo) or index_entry(update.redo)
                if parsed is not None and parsed.mft_entry == entry:
                    found.append(parsed.name)
        return best_file_name(found)

    def _name_changes(
        self, records: list[LoggedRecord], skip: set[tuple[int, int]]
    ) -> tuple[dict[tuple[int, int], list[tuple[LoggedRecord, FileNameRef]]], dict[tuple[int, int], list[tuple[LoggedRecord, FileNameRef]]]]:
        """The non-DOS ``$FILE_NAME`` attributes the transaction made (``0x05``) and dropped (``0x06``), by FILE record."""
        made: dict[tuple[int, int], list[tuple[LoggedRecord, FileNameRef]]] = {}
        dropped: dict[tuple[int, int], list[tuple[LoggedRecord, FileNameRef]]] = {}
        for logged in records:
            update = logged.update
            assert update is not None  # noqa: S101
            ref = self._target_ref(logged)
            if ref[0] < 0 or ref in skip:
                continue
            if update.redo_operation == OP_DELETE_ATTRIBUTE:
                name = file_name_in_attribute(update.undo)
                if name is not None and name.namespace != _NAMESPACE_DOS:
                    dropped.setdefault(ref, []).append((logged, name))
            elif update.redo_operation == OP_CREATE_ATTRIBUTE:
                name = file_name_in_attribute(update.redo)
                if name is not None and name.namespace != _NAMESPACE_DOS:
                    made.setdefault(ref, []).append((logged, name))
        return made, dropped

    def _renames(self, records: list[LoggedRecord], context: _Context, skip: set[tuple[int, int]]) -> Iterator[dict[str, object]]:
        """A ``$FILE_NAME`` dropped (``0x06``) and made again (``0x05``) on one FILE record."""
        news, olds = self._name_changes(records, skip)
        for ref, made in news.items():
            dropped = best_file_name([name for _logged, name in olds.get(ref, [])])
            if dropped is None:
                continue
            logged, name = made[0]
            if (name.name, name.parent_entry, name.parent_sequence) == (dropped.name, dropped.parent_entry, dropped.parent_sequence):
                continue
            moved = (name.parent_entry, name.parent_sequence) != (dropped.parent_entry, dropped.parent_sequence)
            time = self._time(context, ref[0], ref[1], logged.record.lsn)
            yield self._event(
                logged, context, EVENT_MOVE if moved else EVENT_RENAME, time, _Detail(name=name, old_name=dropped, target=self._target(logged))
            )

    def _hard_links(self, records: list[LoggedRecord], context: _Context) -> Iterator[dict[str, object]]:
        """A ``$FILE_NAME`` made (``0x05``) or dropped (``0x06``) on a FILE record without the other half of a rename."""
        made, dropped = self._name_changes(records, set())
        for event, found, other in ((EVENT_HARD_LINK_CREATE, made, dropped), (EVENT_HARD_LINK_DELETE, dropped, made)):
            for ref, names in found.items():
                if ref in other:
                    continue  # both halves: a rename or a move
                for logged, name in names:
                    update = logged.update
                    assert update is not None  # noqa: S101
                    times = file_name_times(update.redo if event == EVENT_HARD_LINK_CREATE else update.undo)
                    extra = {}
                    if times is not None:
                        for key, value in zip(_FILE_NAME_TIME_KEYS, times, strict=True):
                            iso = filetime_to_iso(value)
                            if iso is not None:
                                extra[key] = iso
                    time = self._time(context, ref[0], ref[1], logged.record.lsn)
                    yield self._event(logged, context, event, time, _Detail(name=name, extra=extra, target=self._target(logged)))

    def _is_ntfs_stream(self, entry: int, sequence: int, lsn: int, stream: str) -> bool:
        """Whether a named ``$DATA`` is one NTFS writes itself: ``$Secure:$SDS``, ``$BadClus:$Bad`` and ``$UsnJrnl:$J``/``$Max``.

        ``$UsnJrnl`` is told by its name and its parent (``$Extend``) at the LSN; a file that cannot be confirmed to be it is not.
        """
        if (entry, stream) in _NTFS_OWN_STREAMS:
            return True
        if stream not in _USN_JOURNAL_STREAMS or sequence < 0:
            return False
        name = self._names.at(entry, sequence, lsn, confirmed=True)
        return name is not None and name.name.casefold() == _USN_JOURNAL_NAME and name.parent_entry == _EXTEND_ENTRY

    def _attributes_of(self, records: list[LoggedRecord]) -> list[tuple[LoggedRecord, tuple[int, int], bool, Attribute]]:
        """The attributes the transaction makes (``0x05``) or drops (``0x06``), each with its file; NTFS's own streams are left out."""
        found: list[tuple[LoggedRecord, tuple[int, int], bool, Attribute]] = []
        for logged in records:
            update = logged.update
            assert update is not None  # noqa: S101
            if update.redo_operation not in (OP_CREATE_ATTRIBUTE, OP_DELETE_ATTRIBUTE):
                continue
            ref = self._target_ref(logged)
            is_create = update.redo_operation == OP_CREATE_ATTRIBUTE
            attribute = parse_attribute(update.redo if is_create else update.undo)
            if ref[0] < 0 or attribute is None:
                continue
            if attribute.type_code == TYPE_DATA and attribute.name and self._is_ntfs_stream(ref[0], ref[1], logged.record.lsn, attribute.name):
                continue
            found.append((logged, ref, is_create, attribute))
        return found

    def _attribute_events(self, records: list[LoggedRecord], context: _Context) -> Iterator[dict[str, object]]:
        """Events for the attributes a transaction makes (``0x05``) or deletes (``0x06``), read from the attribute the record carries."""
        found = self._attributes_of(records)
        summaries, paired = self._ea_summaries(found)
        for index, (logged, ref, is_create, attribute) in enumerate(found):
            event: str | None
            if attribute.type_code == TYPE_EA_INFORMATION:
                if index in paired:
                    continue
                event, detail = (EVENT_EA_CREATE if is_create else EVENT_EA_DELETE), _Detail(extra=ea_information(attribute.value))
            else:
                event, detail = self._attribute_detail(attribute, creating=is_create)
                if index in summaries:
                    detail = replace(detail, extra={**(detail.extra or {}), **ea_information(summaries[index].value)})
            if event is not None:
                target = self._target(logged)
                yield self._event(logged, context, event, self._time(context, ref[0], ref[1], logged.record.lsn), replace(detail, target=target))

    @staticmethod
    def _ea_summaries(found: list[tuple[LoggedRecord, tuple[int, int], bool, Attribute]]) -> tuple[dict[int, Attribute], set[int]]:
        """Pair each ``$EA_INFORMATION`` with the ``$EA`` made (or dropped) by the same file in the same direction, in the order they occur.

        Returns the summary for each ``$EA`` (by its position in ``found``) and the positions of the ``$EA_INFORMATION`` that were paired.
        """
        infos: dict[tuple[tuple[int, int], bool], list[int]] = {}
        eas: dict[tuple[tuple[int, int], bool], list[int]] = {}
        for index, (_logged, ref, is_create, attribute) in enumerate(found):
            if attribute.type_code == TYPE_EA_INFORMATION:
                infos.setdefault((ref, is_create), []).append(index)
            elif attribute.type_code == TYPE_EA:
                eas.setdefault((ref, is_create), []).append(index)
        summaries: dict[int, Attribute] = {}
        paired: set[int] = set()
        for key, positions in eas.items():
            for ea, info in zip(positions, infos.get(key, []), strict=False):
                summaries[ea] = found[info][3]
                paired.add(info)
        return summaries, paired

    @staticmethod
    def _attribute_detail(attribute: Attribute, *, creating: bool) -> tuple[str | None, _Detail]:
        """The event an attribute made or deleted is, and what it adds to the row; no event for the attributes the events leave out."""
        kind = attribute.type_code
        if kind == TYPE_DATA:
            if not attribute.name:
                return None, _Detail()
            event = EVENT_STREAM_CREATE if creating else EVENT_STREAM_DELETE
            return event, _Detail(stream_name=attribute.name)
        if kind == TYPE_EA:
            names = extended_attribute_names(attribute.value)
            return (EVENT_EA_CREATE if creating else EVENT_EA_DELETE), _Detail(extra={} if names is None else {"ea_names": names})
        if kind == TYPE_REPARSE_POINT:
            tag, extra = reparse_point(attribute.value)
            return (EVENT_REPARSE_POINT_SET if creating else EVENT_REPARSE_POINT_DELETE), _Detail(reparse_tag=tag, extra=extra)
        return _created_only(attribute) if creating else (None, _Detail())

    def _resident_write(self, logged: LoggedRecord, context: _Context) -> Iterator[dict[str, object]]:
        """A write to a resident attribute: the times and attributes of ``$STANDARD_INFORMATION``, or the data."""
        update, row = logged.update, logged.row
        assert update is not None  # noqa: S101
        entry, sequence = _int_or_none(row["mft_entry"]), _int_or_none(row["sequence"])
        if entry is None or sequence is None:
            return
        lsn = logged.record.lsn
        image = self._images.find(entry, sequence, lsn)
        if image is not None and update.record_offset == first_attribute_offset(image):
            header = attribute_at(image, update.record_offset)
            if header is not None and header.type_code == _STANDARD_INFORMATION and header.resident:
                yield from self._standard_information_write(logged, context, header, image)
                return
        if image is None and self._is_first_attribute_of_a_base_record(entry, sequence, update.record_offset):
            yield from self._standard_information_write(logged, context, _SI_HEADER, None)
            return
        event = self._data_event(logged, context, resident=True)
        if event is not None:
            yield event

    def _is_first_attribute_of_a_base_record(self, entry: int, sequence: int, offset: int) -> bool:
        """With no image of the generation, the header its release carries places the first attribute, which only a base record starts with ``$STANDARD_INFORMATION``.

        The header does not tell a base record from an extension record, so the file must also be named by a directory index entry,
        which points at base records only.
        """
        return self._images.first_attribute_offset(entry, sequence) == offset and (entry, sequence) in self._indexed_files

    def _data_write(self, logged: LoggedRecord, context: _Context) -> dict[str, object] | None:
        return self._data_event(logged, context, resident=False)

    def _data_event(self, logged: LoggedRecord, context: _Context, *, resident: bool) -> dict[str, object] | None:
        """``DATA_WRITE`` for a write to the unnamed ``$DATA`` and ``STREAM_WRITE`` for one to a named stream, once the layout confirms which."""
        update, row = logged.update, logged.row
        assert update is not None  # noqa: S101
        entry, sequence = _int_or_none(row["mft_entry"]), _int_or_none(row["sequence"])
        if entry is None or sequence is None:
            return None
        lsn = logged.record.lsn
        located = self._images.header_at(entry, sequence, lsn, update.record_offset)
        if located is None:
            return None
        header, image = located
        if header.type_code != _DATA or header.resident != resident:
            return None
        target = self._target(logged)
        time = self._time(context, target.entry, target.sequence, lsn)
        if header.name_length == 0:
            return self._event(logged, context, EVENT_DATA_WRITE, time, _Detail(image=image, target=target))
        stream = attribute_name_at(image, update.record_offset)
        target_entry, target_sequence = self._target_ref(logged, target)  # both are known: the guard above passed this record's own
        if stream is None or self._is_ntfs_stream(target_entry, target_sequence, lsn, stream):
            return None
        return self._event(logged, context, EVENT_STREAM_WRITE, time, _Detail(stream_name=stream, image=image, target=target))

    def _data_truncate(self, logged: LoggedRecord, context: _Context) -> dict[str, object] | None:
        """A ``0x0B`` that makes the data size of the unnamed non-resident ``$DATA`` smaller."""
        update, row = logged.update, logged.row
        assert update is not None  # noqa: S101
        if len(update.undo) < _SIZES_WIDTH or len(update.redo) < _DATA_SIZE + 8:
            return None
        (new_size,) = struct.unpack_from("<Q", update.redo, _DATA_SIZE)
        (old_size,) = struct.unpack_from("<Q", update.undo, _DATA_SIZE)
        entry, sequence = _int_or_none(row["mft_entry"]), _int_or_none(row["sequence"])
        if new_size >= old_size or old_size > _SQLITE_INTEGER_MAX or entry is None or sequence is None:
            return None
        lsn = logged.record.lsn
        located = self._images.header_at(entry, sequence, lsn, update.record_offset)
        if located is None or not self._is_unnamed_data(located[0], resident=False):
            return None
        target = self._target(logged)
        return self._event(
            logged,
            context,
            EVENT_DATA_TRUNCATE,
            self._time(context, target.entry, target.sequence, lsn),
            _Detail(size=new_size, old_size=old_size, image=located[1], target=target),
        )

    @staticmethod
    def _is_unnamed_data(header: AttributeHeader, *, resident: bool) -> bool:
        return header.type_code == _DATA and header.name_length == 0 and header.resident == resident

    def _standard_information_write(
        self, logged: LoggedRecord, context: _Context, header: AttributeHeader, image: bytes | None
    ) -> Iterator[dict[str, object]]:
        update, row = logged.update, logged.row
        assert update is not None  # noqa: S101
        start = update.attribute_offset - header.value_offset
        redo, undo = update.redo, update.undo
        if start < 0 or len(redo) < update.redo_length or not redo:
            return
        fields = [_covered(start, redo, undo, offset, _SI_TIME_WIDTH) for offset in _SI_TIME_FIELDS]
        time_changed = any(field is not None and field.changed for field in fields)
        attributes_field = _covered(start, redo, undo, _SI_ATTRIBUTES, _SI_ATTRIBUTES_WIDTH)
        attributes_changed = attributes_field is not None and attributes_field.changed
        security_field = _covered(start, redo, undo, _SI_SECURITY_ID, _SI_SECURITY_ID_WIDTH)
        security_changed = security_field is not None and security_field.changed
        entry, sequence = _int_or_none(row["mft_entry"]), _int_or_none(row["sequence"])
        time = self._time(context, entry, sequence, logged.record.lsn)
        values = StandardInformation(*(_value_of(field) or 0 for field in fields))
        if time_changed:
            # The part of a field the write does not cover is the same before and after, so the covered part orders the whole.
            reversed_time = any(field is not None and field.reversed for field in fields)
            created_later = fields[0] is not None and fields[0].newer
            anomaly = ANOMALY_CREATION_TIME_UPDATE if created_later else ANOMALY_TIME_REVERSAL if reversed_time else None
            yield self._event(logged, context, EVENT_SI_TIME_UPDATE, time, _Detail(anomaly=anomaly, attributes=values, image=image))
        if attributes_changed:
            yield self._event(logged, context, EVENT_FILE_ATTRIBUTE_CHANGE, time, _Detail(attributes=values, image=image))
        if security_changed:
            new_id, old_id = _security_ids(security_field)
            yield self._event(logged, context, EVENT_SECURITY_CHANGE, time, _Detail(security_id=new_id, old_security_id=old_id, image=image))

    # ------------------------------------------------------------------
    # Row
    # ------------------------------------------------------------------

    def _target(self, logged: LoggedRecord) -> _Target:
        """The file an operation on a FILE record belongs to: the record itself, or the base file when the record is an extension.

        An extension record's FILE header holds the reference of its base record at +0x20. It is read from the same-generation
        image of the written record (for ``0x02`` the redo, for ``0x03`` the undo); without one the record stays the target.
        """
        row, update = logged.row, logged.update
        entry, sequence = _int_or_none(row["mft_entry"]), _int_or_none(row["sequence"])
        own = _Target(entry, sequence, str(row["mft_entry_source"] or SOURCE_UNRESOLVED), str(row["sequence_source"] or SEQUENCE_UNRESOLVED), None)
        if update is None:
            return own
        # The operation's own image, when it reaches +0x20 (a release often carries only the 24-byte header); else a copy of the generation.
        image: bytes | None = None
        if update.redo_operation == OP_INITIALIZE_FILE_RECORD:
            image = update.redo
        elif update.redo_operation == OP_DEALLOCATE_FILE_RECORD:
            image = update.undo
        if (image is None or len(image) < _BASE_REFERENCE_END) and entry is not None and sequence is not None:
            image = self._images.find(entry, sequence, logged.record.lsn)
        base = None if image is None else base_reference(image)
        if base is None:
            return own
        return _Target(base[0], base[1], SOURCE_BASE_RECORD, SEQUENCE_FILE_REFERENCE, (entry, sequence))

    def _target_ref(self, logged: LoggedRecord, target: _Target | None = None) -> tuple[int, int]:
        """``(entry, sequence)`` of the file an operation belongs to; ``-1`` stands for what the log does not say."""
        target = target or self._target(logged)
        return (target.entry if target.entry is not None else -1, target.sequence if target.sequence is not None else -1)

    def _event(self, logged: LoggedRecord, context: _Context, event: str, time: _Time, detail: _Detail | None = None) -> dict[str, object]:
        detail = detail or _Detail()
        name, old_name, is_dir, anomaly, attributes, image = (
            detail.name,
            detail.old_name,
            detail.is_dir,
            detail.anomaly,
            detail.attributes,
            detail.image,
        )
        lsn = logged.record.lsn
        row = logged.row
        target = detail.target or _Target(
            _int_or_none(row["mft_entry"]),
            _int_or_none(row["sequence"]),
            str(row["mft_entry_source"] or SOURCE_UNRESOLVED),
            str(row["sequence_source"] or SEQUENCE_UNRESOLVED),
            None,
        )
        entry, sequence = target.entry, target.sequence
        if target.extension is not None:
            # The image is of the extension record; what the file is comes from its base record.
            image = None if entry is None or sequence is None else self._images.find(entry, sequence, lsn)
        if name is None and entry is not None and sequence is not None:
            name = self._names.at(entry, sequence, lsn)
        if is_dir is None and image is not None:
            is_dir = image_is_directory(image)
        path, path_source = self._path(name)
        old_path = self._path(old_name)[0] if old_name is not None else None
        out: dict[str, object] = {
            **self._common,
            "action": EVENT_ACTIONS[event],
            "timestamp": None if time.value is None else filetime_to_iso(time.value),
            "timestamp_unix_ms": None if time.value is None else filetime_to_unix_ms(time.value),
            "timestamp_max": None if time.maximum is None else filetime_to_iso(time.maximum),
            "timestamp_source": time.source,
            "lsn": lsn,
            "lsn_first": context.first_lsn,
            "lsn_last": context.last_lsn,
            "transaction_id": context.transaction_id,
            "event": event,
            "anomaly": anomaly,
            "file_name": None if name is None else name.name,
            "old_file_name": None if old_name is None else old_name.name,
            "path": path,
            "path_source": path_source,
            "old_path": old_path,
            "is_dir": None if is_dir is None else int(is_dir),
            "mft_entry": entry,
            "mft_entry_source": target.entry_source,
            "sequence": sequence,
            "sequence_source": target.sequence_source,
            "parent_mft_entry": None if name is None else name.parent_entry,
            "parent_sequence": None if name is None else name.parent_sequence,
            "attr_created": None,
            "attr_modified": None,
            "attr_mft_modified": None,
            "attr_accessed": None,
            "security_id": detail.security_id,
            "old_security_id": detail.old_security_id,
            "stream_name": detail.stream_name,
            "reparse_tag": detail.reparse_tag,
            "size": detail.size,
            "old_size": detail.old_size,
            "details": json.dumps({**_bracket_details(time), **(detail.extra or {}), **_extension_details(target)}, separators=(",", ":")),
        }
        self._note_removals(event, out, old_name, time)
        if attributes is not None:
            out.update(
                attr_created=filetime_to_iso(attributes.created),
                attr_modified=filetime_to_iso(attributes.modified),
                attr_mft_modified=filetime_to_iso(attributes.mft_modified),
                attr_accessed=filetime_to_iso(attributes.accessed),
            )
        return out

    def _note_removals(self, event: str, row: dict[str, object], old_name: FileNameRef | None, time: _Time) -> None:
        """Remember the removals of names, which tunneling is decided from."""
        lsn = int(row["lsn"])  # type: ignore[call-overload]
        if event in (EVENT_FILE_DELETE, EVENT_HARD_LINK_DELETE):
            key = _key_of(row["file_name"], row["parent_mft_entry"], row["parent_sequence"])
            if key is not None:
                self._removals.setdefault(key, []).append((lsn, time.maximum if row["timestamp_max"] is not None else None))
        elif event in (EVENT_RENAME, EVENT_MOVE) and old_name is not None:
            key = _key_of(old_name.name, old_name.parent_entry, old_name.parent_sequence)
            if key is not None:
                self._removals.setdefault(key, []).append((lsn, time.maximum if row["timestamp_max"] is not None else None))

    def _path(self, name: FileNameRef | None) -> tuple[str | None, str]:
        if name is None or self._directory_map is None:
            return None, PATH_UNRESOLVED
        resolved = self._directory_map.resolve_with_source(name.parent_entry, name.parent_sequence, name.name)
        return (None, PATH_UNRESOLVED) if resolved is None else resolved


class _Target(NamedTuple):
    """The file an event is about, and where the entry and sequence came from."""

    entry: int | None
    sequence: int | None
    entry_source: str
    sequence_source: str
    #: ``(entry, sequence)`` of the extension record the log wrote to, when the file is its base.
    extension: tuple[int | None, int | None] | None


def _extension_details(target: _Target) -> dict[str, int]:
    if target.extension is None:
        return {}
    entry, sequence = target.extension
    if entry is None or sequence is None:
        return {}
    return {"extension_entry": entry, "extension_sequence": sequence}


@dataclass(frozen=True, slots=True)
class _Detail:
    """What a detector found out about an event, beyond the record that decided it."""

    name: FileNameRef | None = None
    old_name: FileNameRef | None = None
    is_dir: bool | None = None
    anomaly: str | None = None
    attributes: StandardInformation | None = None
    security_id: int | None = None
    old_security_id: int | None = None
    stream_name: str | None = None
    reparse_tag: str | None = None
    size: int | None = None
    old_size: int | None = None
    #: Further keys for the row's ``details``.
    extra: Mapping[str, object] | None = None
    #: The file the event is about when it is not the record the log wrote to (an extension record's base).
    target: _Target | None = None
    image: bytes | None = None


@dataclass(frozen=True, slots=True)
class _Context:
    first_lsn: int
    last_lsn: int
    transaction_id: int
    usn_times: dict[tuple[int, int], int]


class _Covered(NamedTuple):
    """The part of one ``$STANDARD_INFORMATION`` field that a write covers."""

    #: Where the covered bytes start inside the field.
    first: int
    new: bytes
    old: bytes | None

    @property
    def changed(self) -> bool:
        """Without the old bytes (a short undo) the write counts as a change."""
        return self.old is None or self.new != self.old

    @property
    def newer(self) -> bool:
        return self.old is not None and int.from_bytes(self.new, "little") > int.from_bytes(self.old, "little")

    @property
    def reversed(self) -> bool:
        return self.old is not None and int.from_bytes(self.new, "little") < int.from_bytes(self.old, "little")


def _covered(start: int, redo: bytes, undo: bytes, field_offset: int, width: int) -> _Covered | None:
    """What a write of ``redo`` at ``start`` (and the ``undo`` it replaces) covers of the field at ``field_offset``, if anything."""
    low, high = max(start, field_offset), min(start + len(redo), field_offset + width)
    if high <= low:
        return None
    old = undo[low - start : high - start] if len(undo) >= high - start else None
    return _Covered(low - field_offset, redo[low - start : high - start], old)


def _value_of(field: _Covered | None) -> int | None:
    """The field's value after the write, when the write covers all of it.

    A part the write leaves out is the same before and after it, but nothing in the log says what it is at this LSN
    (an image of the record only shows the layout), so a partly covered field has no value.
    """
    return int.from_bytes(field.new, "little") if field is not None and len(field.new) == _SI_TIME_WIDTH else None


def _created_only(attribute: Attribute) -> tuple[str | None, _Detail]:
    """The attributes that only have an event when they are made: the object ID and the two logged utility streams."""
    if attribute.type_code == TYPE_OBJECT_ID:
        identifier = object_id(attribute.value)
        return EVENT_OBJECT_ID_CREATE, _Detail(extra={} if identifier is None else {"object_id": identifier})
    if attribute.type_code == TYPE_LOGGED_UTILITY_STREAM:
        if attribute.name == STREAM_TXF_DATA:
            return EVENT_TXF_DATA_CREATE, _Detail()
        if attribute.name == STREAM_DSC:
            return EVENT_STORAGE_CLASS_SET, _Detail()
    return None, _Detail()


def _security_ids(field: _Covered | None) -> tuple[int | None, int | None]:
    """The security ID a write sets and the one it replaces; a part of the field the write does not cover leaves both unknown.

    The old ID is also unknown when the undo is too short to hold it.
    """
    if field is None or len(field.new) != _SI_SECURITY_ID_WIDTH:
        return None, None
    return int.from_bytes(field.new, "little"), None if field.old is None else int.from_bytes(field.old, "little")


def _bracket_details(time: _Time) -> dict[str, str]:
    if time.bracket is None:
        return {}
    lower, upper = (filetime_to_iso(value) for value in time.bracket)
    return {} if lower is None or upper is None else {"bracket_min": lower, "bracket_max": upper}


def _key_of(name: object, parent_entry: object, parent_sequence: object) -> _Key | None:
    if isinstance(name, str) and isinstance(parent_entry, int) and isinstance(parent_sequence, int):
        return _Key(parent_entry, parent_sequence, name.casefold())
    return None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _ref(row: dict[str, object]) -> tuple[int, int]:
    """``(entry, sequence)`` of a record's file; ``-1`` stands for what the log does not say."""
    entry, sequence = row["mft_entry"], row["sequence"]
    return (entry if isinstance(entry, int) else -1, sequence if isinstance(sequence, int) else -1)


def _adds_name(update: UpdateRecord) -> bool:
    """Whether the record shows the name as being there afterwards (a made name, as against a dropped one)."""
    return update.redo_operation in (OP_INITIALIZE_FILE_RECORD, OP_CREATE_ATTRIBUTE, *_INDEX_ADD_OPERATIONS)


def _name_carried(update: UpdateRecord) -> FileNameRef | None:
    """A file name a record writes or removes: a FILE image, a ``$FILE_NAME`` attribute, or an index entry."""
    operation = update.redo_operation
    if operation == OP_INITIALIZE_FILE_RECORD:
        return best_file_name(file_names_in_file_record(update.redo))
    if operation == OP_DEALLOCATE_FILE_RECORD:
        return best_file_name(file_names_in_file_record(update.undo))
    if operation in (OP_CREATE_ATTRIBUTE, OP_DELETE_ATTRIBUTE):
        return file_name_in_attribute(update.redo if operation == OP_CREATE_ATTRIBUTE else update.undo)
    if operation in _INDEX_ADD_OPERATIONS | _INDEX_DELETE_OPERATIONS:
        parsed = index_entry(update.redo if operation in _INDEX_ADD_OPERATIONS else update.undo)
        return None if parsed is None else parsed.name
    return None


__all__ = [
    "ANOMALY_PRECEDENCE",
    "EVENT_ACTIONS",
    "NAMESPACE_RANK",
    "EventBuilder",
    "filetime_to_iso",
    "filetime_to_unix_ms",
]
