# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Chromium's File System storage: the sites that opened it and the folders and files they saved (ADR-0116).

``File System/Origins`` is a LevelDB of ``sandbox_origin_database.cc`` (commit ``c8e8eff86298c26d9fdff82cc766f91c484959e1``): an ``ORIGIN:``
record maps a site's origin identifier to the number of its folder under ``File System/``, and ``LAST_PATH`` is the last number given out. Each
put and delete is a row, as every LevelDB capability does (ADR-0096); a delete is what Chromium writes when the site's data is cleared.

``Paths`` (``sandbox_directory_database.cc``, same commit) is the tree of one site and one kind of storage: an ``entry`` record per
folder and file (a ``base::Pickle``), a ``CHILD_OF:`` record per name in a folder, and two counters. The data of a file is in a file under
the kind's directory, which is looked at for its presence and size and never read.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのFile System」.
"""

from __future__ import annotations

import dataclasses
import re
import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import indexeddb_keys as keys
from atoami.runners.browser.dom_storage import Scan, decimal_number, directory_files, split_storage_key
from atoami.runners.browser.indexeddb import is_bucket_number
from atoami.runners.browser.leveldb import PUT
from atoami.runners.browser.rows import Fields, Read, fill_time, shape
from atoami.runners.ese import Notes

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from atoami.runners.browser.leveldb import Record

_ORIGIN = b"ORIGIN:"
_LAST_PATH = b"LAST_PATH"
_SIGNED_LIMIT = 1 << 63
_INT64_DIGITS = 19


def present_in_artifact(path: Path, artifact: Path) -> bool:
    """Whether ``path`` is a directory of the artifact itself; a link that leads out of it, or a path that cannot be checked, is not."""
    try:
        return path.is_dir() and path.resolve().is_relative_to(artifact.resolve())
    except OSError:
        return False


def _signed_decimal(raw: bytes) -> int | None:
    """A decimal number written as ASCII digits with an optional ``-`` (``LAST_PATH`` is ``-1`` until a folder is given out)."""
    digits = raw[1:] if raw[:1] == b"-" else raw
    if not (digits.isascii() and digits.isdigit()) or len(digits) > _INT64_DIGITS:
        return None
    number = int(raw)
    return number if -_SIGNED_LIMIT <= number < _SIGNED_LIMIT else None


def _origin_of_key(key: bytes) -> str | None:
    """The origin of an ``ORIGIN:`` key; None when the identifier is not UTF-8 or not an origin: a site is never made up from bytes."""
    try:
        return keys.readable(keys.origin_of(key[len(_ORIGIN) :].decode("utf-8")))
    except UnicodeDecodeError:
        return None


def _origin_record(read: Read, fields: Fields, key: bytes, value: bytes | None) -> str:
    """The columns of one ``ORIGIN:`` record: the site from the key, and for a put its folder and whether the folder is there."""
    try:
        identifier = key[len(_ORIGIN) :].decode("utf-8")
    except UnicodeDecodeError:
        fields.values["raw_key"] = key.hex()
        return "other"
    fields.values["origin"] = keys.readable(keys.origin_of(identifier))
    if value is None:
        return "origin"
    try:
        folder = value.decode("utf-8")
    except UnicodeDecodeError:
        fields.note("undecodable_columns", "folder", value.hex())
        return "origin"
    fields.values["folder"] = folder
    # Only a folder number is looked for in the artifact: any other value could name a place outside it.
    if folder.isascii() and folder.isdigit():
        fields.values["folder_present"] = int(present_in_artifact(read.source.path.parent / folder, read.source.artifact))
    return "origin"


def _origin_fields(read: Read, key: bytes, value: bytes | None) -> Fields:
    fields = Fields()
    if key.startswith(_ORIGIN):
        kind = _origin_record(read, fields, key, value)
    elif key == _LAST_PATH:
        kind = "last_path"
        if value is not None:
            number = _signed_decimal(value)
            if number is None:
                fields.note("undecodable_columns", "last_path_number", value.hex())
            else:
                fields.values["last_path_number"] = number
    else:
        kind = "other"
        fields.values["raw_key"] = key.hex()
    fields.values["record_kind"] = kind
    return fields


def file_system_origin_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the ``File System/Origins`` directory ``read.source``."""
    scan = Scan(read, directory_files(read))
    scan.newest()
    reads: dict[Path, Read] = {}
    for path, record in scan.records():
        file_read = reads.get(path)
        if file_read is None:
            file_read = reads[path] = Read(read.capability, dataclasses.replace(read.source, relative=scan.relative[path]), read.notes)
        fields = _origin_fields(read, record.key, record.value)
        fields.values.update(
            record_offset=record.offset,
            sequence=record.sequence,
            operation=record.operation,
            is_latest=int(scan.latest.get(record.key) == record.sequence),
        )
        yield shape(file_read, record.row_id, None, fields)


# ----------------------------------------------------------------------
# Paths: the folders and files of one site
# ----------------------------------------------------------------------

_CHILD_OF = b"CHILD_OF:"
_LAST_FILE_ID = b"LAST_FILE_ID"
_LAST_INTEGER = b"LAST_INTEGER"
_STORAGE_TYPES = {"t": "temporary", "p": "persistent", "s": "syncable"}
_ROOT = 0
_ALIGNMENT = 4
_PICKLE_HEADER = 4
_INT32, _INT64 = struct.Struct("<i"), struct.Struct("<q")
_DRIVE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True, slots=True)
class FileInfo:
    """What the value of an ``entry`` record holds (``FileSystemDirectoryDatabase::FileInfo``)."""

    parent_id: int
    data_path: str
    name: str
    #: Microseconds since 1601-01-01 UTC, as Chromium stores it.
    modification_time: int


def _aligned(length: int) -> int:
    return (length + _ALIGNMENT - 1) // _ALIGNMENT * _ALIGNMENT


def _pickled_string(payload: bytes, position: int) -> tuple[str, int] | None:
    """A ``base::Pickle`` string at ``position`` (a 4-byte length, the UTF-8 bytes, padding to 4 bytes) and where the next field starts."""
    if position + _INT32.size > len(payload):
        return None
    length = _INT32.unpack_from(payload, position)[0]
    start = position + _INT32.size
    if length < 0 or start + length > len(payload):
        return None
    try:
        text = payload[start : start + length].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text, start + _aligned(length)


def parse_entry(value: bytes) -> FileInfo | None:
    """The ``FileInfo`` of an ``entry`` value, read as ``base::Pickle`` reads it; None when it is not one.

    The value is the payload size (4 bytes) and the payload: the parent number (8 bytes), the data path and the name (each a length and
    UTF-8 bytes padded to 4 bytes), and the time (8 bytes). The header is whatever the size leaves of the value, as Pickle takes it.
    """
    if len(value) < _PICKLE_HEADER:
        return None
    size = struct.unpack_from("<I", value)[0]
    header = len(value) - size
    if header < _PICKLE_HEADER or header % _ALIGNMENT:
        return None
    payload = value[header:]
    if len(payload) < _INT64.size:
        return None
    parent = _INT64.unpack_from(payload)[0]
    data_path = _pickled_string(payload, _INT64.size)
    name = _pickled_string(payload, data_path[1]) if data_path else None
    if data_path is None or name is None or name[1] + _INT64.size > len(payload):
        return None
    return FileInfo(parent, data_path[0], name[0], _INT64.unpack_from(payload, name[1])[0])


@dataclass(frozen=True, slots=True)
class PathKey:
    """What a key of ``Paths`` is: its kind, and the numbers and name it holds."""

    kind: str
    file_id: int | None = None
    parent_id: int | None = None
    name: str | None = None
    #: A ``CHILD_OF:`` key whose name is not UTF-8.
    raw_name: bytes | None = None


def classify_path_key(key: bytes) -> PathKey:
    """The kind of a ``Paths`` key (10.11「ChromiumのFile System」)."""
    if key == _LAST_FILE_ID:
        return PathKey("last_file_id")
    if key == _LAST_INTEGER:
        return PathKey("last_integer")
    if key.startswith(_CHILD_OF):
        parent, separator, name = key[len(_CHILD_OF) :].partition(b":")
        number = decimal_number(parent) if separator else None
        if number is None:
            return PathKey("other")
        try:
            return PathKey("child_of", parent_id=number, name=name.decode("utf-8"))
        except UnicodeDecodeError:
            return PathKey("child_of", parent_id=number, raw_name=name)
    number = decimal_number(key)
    return PathKey("entry", file_id=number) if number is not None else PathKey("other")


class _Tree:
    """The folders and files the newest ``entry`` puts of a ``Paths`` directory describe, and the paths they make."""

    def __init__(self) -> None:
        #: The record with the highest sequence of each number: ``(sequence, (parent, name) or None for a delete)``.
        self._newest: dict[int, tuple[int, tuple[int, str] | None]] = {}

    def observe(self, record: Record) -> None:
        key = classify_path_key(record.key)
        if key.kind != "entry" or key.file_id is None:
            return
        held = self._newest.get(key.file_id)
        if held is not None and held[0] >= record.sequence:
            return
        info = parse_entry(record.value) if record.operation == PUT and record.value is not None else None
        self._newest[key.file_id] = (record.sequence, (info.parent_id, info.name) if info is not None else None)

    def folder_path(self, number: int) -> str | None:
        """The path of folder ``number`` from the root, ``/`` for the root itself; None when a parent is missing or the chain loops."""
        names: list[str] = []
        seen: set[int] = set()
        while number != _ROOT:
            held = self._newest.get(number)
            if number in seen or held is None or held[1] is None:
                return None
            seen.add(number)
            number, name = held[1]
            names.append(name)
        return "/" + "/".join(reversed(names))

    def path_of(self, parent_id: int, name: str) -> str | None:
        """The path of ``name`` in folder ``parent_id``."""
        parent = self.folder_path(parent_id)
        if parent is None:
            return None
        return parent + name if parent == "/" else f"{parent}/{name}"


def data_file_path(type_directory: str, data_path: str) -> str | None:
    """The data file of a file entry as a path from the artifact's root: the kind's directory plus the data path.

    The data path is written with ``\\`` on Windows and ``/`` elsewhere, so both separate. An absolute path, or one with ``..``, names
    nothing of the artifact and gives None.
    """
    if data_path.startswith(("/", "\\")) or _DRIVE.match(data_path):
        return None
    segments = [segment for segment in re.split(r"[\\/]", data_path) if segment not in {"", "."}]
    if not segments or ".." in segments:
        return None
    return f"{type_directory}/{'/'.join(segments)}"


def file_size_in_artifact(path: Path, artifact: Path) -> int | None:
    """The size of ``path`` when it is a file of the artifact itself; a link that leads out of it, or a path that cannot be checked, is None."""
    try:
        if path.is_file() and path.resolve().is_relative_to(artifact.resolve()):
            return path.stat().st_size
    except OSError:
        return None
    return None


@dataclass(frozen=True, slots=True)
class _Site:
    """What a ``Paths`` directory's place says: the kind of storage, the folder or bucket, and the site."""

    storage_type: str | None
    folder: str | None
    bucket_id: int | None
    origin: str | None
    top_level_site: str | None


def _origin_of_folder(read: Read, folder: str) -> str | None:
    """The site whose newest ``Origins`` put names ``folder``; None when there is none or the newest puts name two different sites.

    The same record is often kept by a log and by a table, and is one site: the sites are collected as a set.
    """
    directory = read.source.path.parent.parent.parent / "Origins"
    if not present_in_artifact(directory, read.source.artifact):
        return None
    # A damaged ``Origins`` is reported by the capability that reads it; here it only means fewer records.
    quiet = Read(
        read.capability,
        dataclasses.replace(read.source, path=directory, relative=directory.relative_to(read.source.artifact).as_posix()),
        Notes(),
    )
    scan = Scan(quiet, directory_files(quiet))
    named: list[tuple[bytes, int]] = []

    def observe(record: Record) -> None:
        if record.operation == PUT and record.key.startswith(_ORIGIN) and record.value == folder.encode("utf-8"):
            named.append((record.key, record.sequence))

    scan.newest(observe)
    origins = {origin for key, sequence in named if scan.latest.get(key) == sequence and (origin := _origin_of_key(key)) is not None}
    return next(iter(origins)) if len(origins) == 1 else None


def _site_of(read: Read, bucket_keys: Callable[[], dict[int, str] | None]) -> _Site:
    """The site of the ``Paths`` directory ``read.source`` from where it is: ``File System/<folder>/<kind>`` or ``WebStorage/<bucket>/FileSystem/<kind>``."""
    kind_directory = read.source.path.parent
    holder = kind_directory.parent
    storage_type = _STORAGE_TYPES.get(kind_directory.name)
    if holder.parent.name == "File System":
        return _Site(storage_type, holder.name, None, _origin_of_folder(read, holder.name), None)
    bucket = holder.parent.name
    if holder.name == "FileSystem" and holder.parent.parent.name == "WebStorage" and is_bucket_number(bucket):
        number = int(bucket)
        storage_key = (bucket_keys() or {}).get(number)
        origin, top_level_site = split_storage_key(storage_key) if storage_key is not None else (None, None)
        return _Site(storage_type, None, number, origin, top_level_site)
    return _Site(storage_type, None, None, None, None)


def _entry_columns(read: Read, fields: Fields, info: FileInfo, type_directory: str, tree: _Tree) -> None:
    """The columns of an ``entry`` put: the file's own, its path in the tree, and where its data file is."""
    fields.values.update(parent_id=info.parent_id, name=info.name, is_directory=int(not info.data_path))
    fields.values["path"] = tree.path_of(info.parent_id, info.name)
    column = next(column for column in read.capability.columns if column.name == "modification_time")
    fill_time(fields, column, info.modification_time)
    if not info.data_path:
        return
    fields.values["data_path"] = info.data_path
    data_file = data_file_path(type_directory, info.data_path)
    if data_file is None:
        return
    size = file_size_in_artifact(read.source.artifact / data_file, read.source.artifact)
    fields.values.update(data_file=data_file, data_file_exists=int(size is not None), data_file_size=size)


def _counter(fields: Fields, value: bytes | None) -> None:
    if value is None:
        return
    number = _signed_decimal(value)
    if number is None:
        fields.details["unparsed_value"] = value.hex()
    else:
        fields.values["counter"] = number


def _path_fields(read: Read, record: Record, type_directory: str, tree: _Tree) -> Fields:
    fields = Fields()
    key = classify_path_key(record.key)
    kind = key.kind
    value = record.value
    if kind == "entry":
        fields.values["file_id"] = key.file_id
        if value is not None:
            info = parse_entry(value)
            if info is None:
                fields.details["unparsed_value"] = value.hex()
            else:
                _entry_columns(read, fields, info, type_directory, tree)
    elif kind == "child_of":
        fields.values["parent_id"] = key.parent_id
        if key.name is not None:
            fields.values["name"] = key.name
            fields.values["path"] = tree.path_of(key.parent_id, key.name)  # type: ignore[arg-type]
        elif key.raw_name is not None:
            fields.note("undecodable_columns", "name", key.raw_name.hex())
        if value is not None:
            number = decimal_number(value)
            if number is None:
                fields.details["unparsed_value"] = value.hex()
            else:
                fields.values["file_id"] = number
    elif kind in {"last_file_id", "last_integer"}:
        _counter(fields, value)
    else:
        fields.values["raw_key"] = record.key.hex()
    fields.values["record_kind"] = kind
    return fields


def file_system_entry_rows(read: Read, bucket_keys: Callable[[], dict[int, str] | None]) -> Iterator[dict[str, Any]]:
    """The rows of the records of the ``Paths`` directory ``read.source``.

    ``bucket_keys`` gives the storage key of each bucket of ``WebStorage/QuotaManager`` (None when it cannot be read); it is asked only for
    a ``Paths`` under ``WebStorage/``.
    """
    scan = Scan(read, directory_files(read))
    tree = _Tree()
    scan.newest(tree.observe)
    site = _site_of(read, bucket_keys)
    type_directory = read.source.relative.rsplit("/", 1)[0]
    reads: dict[Path, Read] = {}
    for path, record in scan.records():
        file_read = reads.get(path)
        if file_read is None:
            file_read = reads[path] = Read(read.capability, dataclasses.replace(read.source, relative=scan.relative[path]), read.notes)
        fields = _path_fields(file_read, record, type_directory, tree)
        fields.values.update(
            record_offset=record.offset,
            sequence=record.sequence,
            operation=record.operation,
            is_latest=int(scan.latest.get(record.key) == record.sequence),
            storage_type=site.storage_type,
            folder=site.folder,
            bucket_id=site.bucket_id,
            origin=site.origin,
            top_level_site=site.top_level_site,
        )
        yield shape(file_read, record.row_id, None, fields)
