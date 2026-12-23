# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The smallest read of a collected ``$MFT`` that the in-house ``$LogFile`` runners need.

Not a replacement for MFTECmd (``mft_entries``). Two jobs only
(docs/design/10-normalized-schema.md 10.6「パスの復元」「シーケンス番号の復元」):

* the sequence number an entry carries in the collected ``$MFT`` (``MftSequenceReader``)
* the directories of the volume with their name and parent, to build the live part of the
  path map (``read_directories``)

Both read the FILE record header and its ``$FILE_NAME`` attributes. The same attribute
parsing serves the FILE record images that ``$LogFile`` records carry.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple, Self

from atoami.core.operation_control import raise_if_canceled

if TYPE_CHECKING:
    from pathlib import Path
    from types import TracebackType

FILE_SIGNATURE = b"FILE"
#: The header up to and including the 4-byte entry number NTFS 3.1 stores at +0x2C.
FILE_HEADER_SIZE = 0x30
SEQUENCE_OFFSET = 0x10
#: Where the update sequence array starts. 0x30 or later means the header has the entry-number field.
_ENTRY_NUMBER_OFFSET = 0x2C
_USA_OFFSET_OF_NTFS_31 = 0x30

REFERENCE_ENTRY_MASK = 0xFFFFFFFFFFFF
FLAG_IN_USE = 0x01
FLAG_DIRECTORY = 0x02
_FLAGS_OFFSET = 0x16
_BASE_REFERENCE_OFFSET = 0x20
_ALLOCATED_SIZE_OFFSET = 0x1C
_SECTOR = 512
#: The update sequence array follows the FILE header (0x2A for NTFS 3.0, 0x30 for 3.1).
_MIN_USA_OFFSET = 0x28

FILE_NAME_ATTRIBUTE = 0x30
END_OF_ATTRIBUTES = 0xFFFFFFFF
#: Fields of a ``$FILE_NAME`` value: the name length is at +0x40, the namespace at +0x41, the name at +0x42.
FILE_NAME_LENGTH_OFFSET = 0x40
FILE_NAME_VALUE_MIN = 0x42
#: Win32 and Win32&DOS first, then POSIX, then DOS-only (a DOS name is only an alias).
NAMESPACE_RANK = {1: 0, 3: 0, 0: 1, 2: 2}
_MAX_NAMESPACE = 3
_RESIDENT_HEADER = 0x18

#: Records are read in blocks this many records long.
_READ_RECORDS = 4096
#: The ``$MFT`` record sizes NTFS uses.
_RECORD_SIZES = (1024, 4096, 512, 2048)


def decode_utf16(raw: bytes) -> str:
    return raw[: len(raw) - len(raw) % 2].decode("utf-16-le", errors="replace")


# ----------------------------------------------------------------------
# $FILE_NAME and attribute parsing
# ----------------------------------------------------------------------


class FileNameRef(NamedTuple):
    name: str
    parent_entry: int
    parent_sequence: int
    namespace: int


def file_name_value(value: bytes) -> FileNameRef | None:
    """Read a ``$FILE_NAME`` value (also the key of a directory index entry)."""
    if len(value) < FILE_NAME_VALUE_MIN:
        return None
    length, namespace = value[FILE_NAME_LENGTH_OFFSET], value[FILE_NAME_LENGTH_OFFSET + 1]
    end = FILE_NAME_VALUE_MIN + 2 * length
    if length == 0 or namespace > _MAX_NAMESPACE or end > len(value):
        return None
    (parent,) = struct.unpack_from("<Q", value)
    return FileNameRef(decode_utf16(value[FILE_NAME_VALUE_MIN:end]), parent & REFERENCE_ENTRY_MASK, parent >> 48, namespace)


def resident_attribute(raw: bytes, offset: int) -> tuple[int, bytes, int] | None:
    """Return ``(type, value, length)`` of the attribute header at ``offset`` when it is in bounds.

    The value is empty for a non-resident attribute. None ends the attribute list.
    """
    if offset + _RESIDENT_HEADER > len(raw):
        return None
    type_code, length = struct.unpack_from("<II", raw, offset)
    if type_code == END_OF_ATTRIBUTES or length < _RESIDENT_HEADER or offset + length > len(raw):
        return None
    if raw[offset + 8]:  # non-resident
        return type_code, b"", length
    value_length, value_offset = struct.unpack_from("<IH", raw, offset + 0x10)
    start = offset + value_offset
    if start + value_length > offset + length:
        return type_code, b"", length
    return type_code, raw[start : start + value_length], length


def file_name_in_attribute(raw: bytes) -> FileNameRef | None:
    """The ``$FILE_NAME`` a ``CreateAttribute``/``DeleteAttribute`` image carries, if it is one."""
    found = resident_attribute(raw, 0)
    if found is None or found[0] != FILE_NAME_ATTRIBUTE:
        return None
    return file_name_value(found[1])


def file_names_in_file_record(raw: bytes) -> list[FileNameRef]:
    """Every resident ``$FILE_NAME`` of a FILE record image whose update sequence array is already undone."""
    if len(raw) < _RESIDENT_HEADER or raw[:4] != FILE_SIGNATURE:
        return []
    (offset,) = struct.unpack_from("<H", raw, 0x14)
    names: list[FileNameRef] = []
    while offset + _RESIDENT_HEADER <= len(raw):
        found = resident_attribute(raw, offset)
        if found is None:
            break
        type_code, value, length = found
        if type_code == FILE_NAME_ATTRIBUTE:
            name = file_name_value(value)
            if name is not None:
                names.append(name)
        offset += length
    return names


def best_file_name(names: list[FileNameRef]) -> FileNameRef | None:
    """The name to show for a file: Win32 over POSIX over DOS, the first of its rank."""
    return min(names, key=lambda name: NAMESPACE_RANK[name.namespace], default=None)


def file_name_in_file_record(raw: bytes) -> FileNameRef | None:
    """The best ``$FILE_NAME`` in a FILE record image."""
    return best_file_name(file_names_in_file_record(raw))


# ----------------------------------------------------------------------
# Sequence number
# ----------------------------------------------------------------------


def file_header_sequence(header: bytes, entry: int | None) -> int | None:
    """Return the sequence number of a FILE record image, or None when it is not one.

    ``entry`` is the entry number the caller expects. NTFS 3.1 headers repeat their own
    entry number, which catches a wrong cluster-to-entry conversion; older headers have
    no such field and are accepted on the signature alone.
    """
    if len(header) < SEQUENCE_OFFSET + 2 or header[:4] != FILE_SIGNATURE:
        return None
    if entry is not None and len(header) >= FILE_HEADER_SIZE and struct.unpack_from("<H", header, 4)[0] >= _USA_OFFSET_OF_NTFS_31:
        (stored,) = struct.unpack_from("<I", header, _ENTRY_NUMBER_OFFSET)
        if stored != entry & 0xFFFFFFFF:
            return None
    return struct.unpack_from("<H", header, SEQUENCE_OFFSET)[0]


class MftSequenceReader:
    """Looks up the sequence number of entries in a ``$MFT`` file, reading only their headers."""

    def __init__(self, path: Path, record_size: int) -> None:
        self._file = path.open("rb")
        self._record_size = record_size
        self._cache: dict[int, int | None] = {}

    def sequence(self, entry: int) -> int | None:
        """The sequence number of ``entry``, or None when the entry is absent or not a FILE record."""
        if entry not in self._cache:
            self._file.seek(entry * self._record_size)
            self._cache[entry] = file_header_sequence(self._file.read(FILE_HEADER_SIZE), entry)
        return self._cache[entry]

    def record(self, entry: int) -> tuple[int, bytes] | None:
        """``(sequence, FILE record image)`` of ``entry`` with its update sequence array undone, or None."""
        self._file.seek(entry * self._record_size)
        raw = self._file.read(self._record_size)
        if len(raw) < self._record_size or file_header_sequence(raw, entry) is None:
            return None
        record = _undo_update_sequence(raw)
        if record is None:
            return None
        return struct.unpack_from("<H", record, SEQUENCE_OFFSET)[0], bytes(record)

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()


# ----------------------------------------------------------------------
# Directories
# ----------------------------------------------------------------------


class LiveDirectory(NamedTuple):
    """A directory the collected ``$MFT`` holds: its reference, its parent's reference and its name."""

    entry: int
    sequence: int
    parent_entry: int
    parent_sequence: int
    name: str
    #: Whether the record is in use. A released record keeps its name and parent, but its sequence number is already the next one.
    in_use: bool


@dataclass(slots=True)
class MftDirectories:
    """The directories of a ``$MFT``, and how much of the file could be read."""

    directories: list[LiveDirectory] = field(default_factory=list)
    records: int = 0
    #: FILE records whose update sequence array did not match: skipped.
    unreadable: int = 0
    #: Directories with no ``$FILE_NAME`` in their record or in an extension record: skipped.
    unnamed: int = 0


def mft_record_size(path: Path) -> int | None:
    """The FILE record size, read from the first record (``$MFT`` describes itself); None if it is not a ``$MFT``."""
    with path.open("rb") as handle:
        header = handle.read(FILE_HEADER_SIZE)
    if len(header) < FILE_HEADER_SIZE or header[:4] != FILE_SIGNATURE:
        return None
    (size,) = struct.unpack_from("<I", header, _ALLOCATED_SIZE_OFFSET)
    return size if size in _RECORD_SIZES else None


def _undo_update_sequence(raw: bytes) -> bytearray | None:
    """Return the record with its update sequence array undone, or None when it does not match."""
    usa_offset, usa_count = struct.unpack_from("<HH", raw, 4)
    if usa_count != len(raw) // _SECTOR + 1 or usa_offset < _MIN_USA_OFFSET or usa_offset + 2 * usa_count > len(raw):
        return None
    record = bytearray(raw)
    check = bytes(record[usa_offset : usa_offset + 2])
    for index in range(1, usa_count):
        end = index * _SECTOR - 2
        if bytes(record[end : end + 2]) != check:
            return None
        record[end : end + 2] = record[usa_offset + 2 * index : usa_offset + 2 * index + 2]
    return record


def read_directories(path: Path, record_size: int) -> MftDirectories:
    """Read every directory out of a ``$MFT``, record by record.

    Memory holds the directories and the few names that live in extension records, never the
    whole file. A directory is a FILE record with the directory flag, in use or not: a deleted
    directory keeps its record until the entry is reused, and the journal and the log still
    point at it. Its name is the best ``$FILE_NAME`` of its own record; when its attributes
    overflowed into extension records, those records name their base record, so their
    ``$FILE_NAME``s are gathered under it (``$ATTRIBUTE_LIST`` itself is not needed for that).
    """
    result = MftDirectories()
    directories: dict[int, tuple[int, bool, list[FileNameRef]]] = {}  # entry -> (sequence, in use, names)
    extension_names: dict[int, list[tuple[int, FileNameRef]]] = {}  # base entry -> (base sequence, name)
    entry = 0
    with path.open("rb") as handle:
        while block := handle.read(record_size * _READ_RECORDS):
            raise_if_canceled(f"reading {path.name}")
            for offset in range(0, len(block) - record_size + 1, record_size):
                raw = block[offset : offset + record_size]
                current, entry = entry, entry + 1
                if raw[:4] != FILE_SIGNATURE:
                    continue
                result.records += 1
                (flags,) = struct.unpack_from("<H", raw, _FLAGS_OFFSET)
                (base_reference,) = struct.unpack_from("<Q", raw, _BASE_REFERENCE_OFFSET)
                is_extension = base_reference & REFERENCE_ENTRY_MASK != 0
                if not (flags & FLAG_DIRECTORY or (is_extension and flags & FLAG_IN_USE)):
                    continue
                record = _undo_update_sequence(raw)
                if record is None:
                    result.unreadable += 1
                    continue
                names = file_names_in_file_record(bytes(record))
                if is_extension:
                    if names:
                        extension_names.setdefault(base_reference & REFERENCE_ENTRY_MASK, []).extend((base_reference >> 48, name) for name in names)
                else:
                    (sequence,) = struct.unpack_from("<H", record, SEQUENCE_OFFSET)
                    directories[current] = (sequence, bool(flags & FLAG_IN_USE), names)

    for directory, (sequence, in_use, names) in directories.items():
        # An extension record belongs to the base only if it names the base's current sequence.
        names = names + [name for base_sequence, name in extension_names.get(directory, []) if base_sequence == sequence]  # noqa: PLW2901
        best = best_file_name(names)
        if best is None:
            result.unnamed += 1
        else:
            result.directories.append(LiveDirectory(directory, sequence, best.parent_entry, best.parent_sequence, best.name, in_use))
    return result
