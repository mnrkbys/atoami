# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Local Storage and Session Storage capabilities of the browser runners: one row per LevelDB record (ADR-0096).

``chromium_local_storage`` and ``chromium_session_storage`` read a directory the way :mod:`leveldb` does and decode the key
layout Chromium uses (``local_storage_leveldb.h``, ``session_storage_leveldb.h``, Blink's ``cached_storage_area.cc`` and
``storage_key.cc``, commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``). The directory is read twice: the first pass finds the
highest sequence number of every key, so ``is_latest`` is known when the rows of the second pass are made.

Docs: docs/design/10-normalized-schema.md 10.11「LevelDBの読み方」「ChromiumのLocal Storage」「ChromiumのSession Storage」.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import leveldb
from atoami.runners.browser.rows import W_LEVELDB_INVALID, Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

LOCAL_STORAGE = "chromium_local_storage"

_LATIN1, _UTF16 = 1, 0
_SIGNED_LIMIT = 1 << 63
_INT64_DIGITS = 19
_UINT64_MASK = (1 << 64) - 1
_LAST_MODIFIED, _SIZE_BYTES = 1, 2  # also the number of last_accessed in the access message
_WIRE_VARINT, _WIRE_64BIT, _WIRE_LENGTH_DELIMITED, _WIRE_32BIT = 0, 1, 2, 5
_GUID_LENGTH = 36
_NAMESPACE = b"namespace-"
_MAP = b"map-"


def _hold(fields: Fields, name: str, raw: bytes) -> None:
    fields.note("undecodable_columns", name, raw.hex())


def _text(fields: Fields, name: str, decoded: str | None, raw: bytes) -> None:
    if decoded is None:
        _hold(fields, name, raw)
    else:
        fields.values[name] = decoded


def _utf8(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _utf16(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-16-le")
    except UnicodeDecodeError:
        return None


def _script_string(raw: bytes) -> str | None:
    """A Local Storage key or value: the first byte says Latin-1 (1) or UTF-16LE (0) (``cached_storage_area.cc``)."""
    if raw[:1] == bytes([_LATIN1]):
        return raw[1:].decode("latin-1")
    if raw[:1] == bytes([_UTF16]):
        return _utf16(raw[1:])
    return None


def decimal_number(raw: bytes) -> int | None:
    """A decimal number written as ASCII digits; None for anything else or a number SQLite's INTEGER cannot hold."""
    if not (raw.isascii() and raw.isdigit()) or len(raw) > _INT64_DIGITS:
        return None
    number = int(raw)
    return number if number < _SIGNED_LIMIT else None


def split_storage_key(text: str) -> tuple[str, str | None]:
    """A serialized storage key (``StorageKey::Serialize``) as its origin and its top-level site (None when it has none)."""
    marker = text.find("/^")
    origin = text if marker < 0 else text[:marker]
    if marker >= 0 and text[marker + 2 : marker + 3] == "0":
        return origin, text[marker + 3 :].split("^", 1)[0]
    return origin, None


def storage_key_fields(fields: Fields, raw: bytes) -> None:
    """``storage_key``, ``origin`` and ``top_level_site`` from a serialized storage key (``StorageKey::Serialize``)."""
    text = _utf8(raw)
    if text is None:
        _hold(fields, "storage_key", raw)
        return
    fields.values["storage_key"] = text
    origin, top_level_site = split_storage_key(text)
    fields.values["origin"] = origin
    if top_level_site is not None:
        fields.values["top_level_site"] = top_level_site


def _other(fields: Fields, key: bytes) -> str:
    fields.values["raw_key"] = key.hex()
    return "other"


def _skip_field(value: bytes, position: int, wire: int) -> int | None:
    """Where the next field starts after a field of the wire type that is not a varint; None when it cannot be skipped."""
    if wire == _WIRE_LENGTH_DELIMITED:
        length = leveldb.varint(value, position)
        end = None if length is None else length[1] + length[0]
    elif wire in (_WIRE_64BIT, _WIRE_32BIT):
        end = position + (8 if wire == _WIRE_64BIT else 4)
    else:
        return None
    return end if end is not None and end <= len(value) else None


def _protobuf_integers(value: bytes) -> dict[int, int] | None:
    """The varint fields 1 and 2 of a protobuf message; fields of other numbers are skipped. None when it is not readable."""
    found: dict[int, int] = {}
    position = 0
    while position < len(value):
        tag = leveldb.varint(value, position)
        if tag is None:
            return None
        number, wire = tag[0] >> 3, tag[0] & 7
        if wire == _WIRE_VARINT:
            parsed = leveldb.varint(value, tag[1])
            if parsed is None:
                return None
            found[number], position = parsed
        elif number in (_LAST_MODIFIED, _SIZE_BYTES):
            return None  # a field the schema holds as a varint, written otherwise
        else:
            skipped = _skip_field(value, tag[1], wire)
            if skipped is None:
                return None
            position = skipped
    return found


# ----------------------------------------------------------------------
# Local Storage
# ----------------------------------------------------------------------


def _local_meta(read: Read, fields: Fields, value: bytes | None, time_name: str, *, size: bool) -> None:
    """The value of a ``META:`` / ``METAACCESS:`` record: the time of the storage key, and for ``META:`` its size."""
    if value is None:
        return
    found = _protobuf_integers(value)
    if found is None:
        fields.details["unparsed_value"] = value.hex()
        return
    column = next(column for column in read.capability.columns if column.name == time_name)
    # A protobuf integer is 64 bits wide: a longer varint keeps its low 64 bits.
    stamp, length = found.get(_LAST_MODIFIED), found.get(_SIZE_BYTES)
    if stamp is not None:
        stamp &= _UINT64_MASK
        fill_time(fields, column, stamp - (1 << 64) if stamp >= _SIGNED_LIMIT else stamp)
    if size and length is not None:
        length &= _UINT64_MASK
        if length >= _SIGNED_LIMIT:  # a size SQLite's INTEGER cannot hold
            fields.details["unparsed_value"] = value.hex()
        else:
            fields.values["size_bytes"] = length


def _local_data(fields: Fields, rest: bytes, value: bytes | None) -> str:
    """``_`` + storage key + ``\\x00`` + script key; the script's value."""
    separator = rest.find(b"\0")
    if separator < 0:
        return _other(fields, b"_" + rest)
    storage_key_fields(fields, rest[:separator])
    script_key = rest[separator + 1 :]
    _text(fields, "key", _script_string(script_key), script_key)
    if value is not None:
        _text(fields, "value", _script_string(value), value)
    return "data"


def _local_fields(read: Read, key: bytes, value: bytes | None) -> Fields:
    fields = Fields()
    if key == b"VERSION":
        kind = "version"
        if value is not None:
            _text(fields, "value", _utf8(value), value)
    elif key.startswith(b"METAACCESS:"):
        kind = "access_meta"
        storage_key_fields(fields, key[len(b"METAACCESS:") :])
        _local_meta(read, fields, value, "last_accessed", size=False)
    elif key.startswith(b"META:"):
        kind = "write_meta"
        storage_key_fields(fields, key[len(b"META:") :])
        _local_meta(read, fields, value, "last_modified", size=True)
    elif key.startswith(b"_"):
        kind = _local_data(fields, key[1:], value)
    else:
        kind = _other(fields, key)
    fields.values["record_kind"] = kind
    return fields


# ----------------------------------------------------------------------
# Session Storage
# ----------------------------------------------------------------------


def _map_id(fields: Fields, value: bytes | None) -> None:
    """The map number a record holds as its value (a decimal string)."""
    if value is None:
        return
    number = decimal_number(value)
    if number is None:
        fields.details["unparsed_value"] = value.hex()
    else:
        fields.values["map_id"] = number


def _session_namespace(fields: Fields, key: bytes, value: bytes | None) -> str:
    """``namespace-`` + 36 characters of the namespace + ``-`` + storage key; the map number."""
    identifier, tail = key[len(_NAMESPACE) : len(_NAMESPACE) + _GUID_LENGTH], key[len(_NAMESPACE) + _GUID_LENGTH :]
    if len(identifier) != _GUID_LENGTH or not identifier.isascii() or tail[:1] != b"-":
        return _other(fields, key)
    fields.values["namespace_id"] = identifier.decode("ascii")
    if len(tail) == 1 and not value:
        return "namespace"  # the marker an old Chromium wrote for a namespace: no storage key and no map
    storage_key_fields(fields, tail[1:])
    _map_id(fields, value)
    return "namespace"


def _session_map(fields: Fields, key: bytes, value: bytes | None) -> str:
    """``map-`` + map number + ``-`` + script key (UTF-8); the script's value (UTF-16LE)."""
    number, separator, script_key = key[len(_MAP) :].partition(b"-")
    map_id = decimal_number(number)
    if not separator or map_id is None:
        return _other(fields, key)
    fields.values["map_id"] = map_id
    _text(fields, "key", _utf8(script_key), script_key)
    if value is not None:
        _text(fields, "value", _utf16(value), value)
    return "map"


def _session_fields(key: bytes, value: bytes | None) -> Fields:
    fields = Fields()
    if key == b"version":
        kind = "version"
        if value is not None:
            _text(fields, "value", _utf8(value), value)
    elif key == b"next-map-id":
        kind = "next_map_id"
        _map_id(fields, value)
    elif key.startswith(_NAMESPACE):
        kind = _session_namespace(fields, key, value)
    elif key.startswith(_MAP):
        kind = _session_map(fields, key, value)
    else:
        kind = _other(fields, key)
    fields.values["record_kind"] = kind
    return fields


# ----------------------------------------------------------------------
# A directory
# ----------------------------------------------------------------------


def directory_files(read: Read) -> list[Path]:
    """The log and table files of the directory that are files of the artifact (a link out of it is not read)."""
    artifact = read.source.artifact.resolve()
    try:
        return [path for path in leveldb.leveldb_files(read.source.path) if path.resolve().is_relative_to(artifact)]
    except OSError as error:
        read.notes.add(W_LEVELDB_INVALID, f"directory cannot be listed: {error.strerror or 'read failed'}", read.source.relative)
        return []


def _records(path: Path, report: Callable[[int, str], None]) -> Iterator[leveldb.Record] | None:
    """The records of the file, or None (reported) when it cannot be read."""
    try:
        return leveldb.read_records(path, report)
    except OSError as error:
        report(0, error.strerror or "read failed")
        return None


class Scan:
    """The two reads of a directory: the first finds the newest sequence of every key, the second makes the rows."""

    def __init__(self, read: Read, paths: list[Path]) -> None:
        self.read = read
        self.paths = paths
        self.relative = {path: f"{read.source.relative}/{path.name}" for path in paths}
        self.seen: set[tuple[Path, int, str]] = set()
        self.latest: dict[bytes, int] = {}
        self.readable: list[Path] = []

    def reporter(self, path: Path, *, first: bool) -> Callable[[int, str], None]:
        def report(offset: int, what: str) -> None:
            # The second read meets the same damage again: only what the first did not report is new.
            if first:
                self.seen.add((path, offset, what))
            elif (path, offset, what) in self.seen:
                return
            self.read.notes.add(W_LEVELDB_INVALID, f"{path.name} offset={offset} {what}", self.relative[path])

        return report

    def newest(self, observe: Callable[[leveldb.Record], None] | None = None) -> None:
        """The first read; ``observe`` sees every record of it (a capability that resolves names from its own records)."""
        for path in self.paths:
            records = _records(path, self.reporter(path, first=True))
            if records is None:
                continue
            self.readable.append(path)
            for record in records:
                if record.sequence > self.latest.get(record.key, -1):
                    self.latest[record.key] = record.sequence
                if observe is not None:
                    observe(record)

    def sweep(self, observe: Callable[[leveldb.Record], None]) -> None:
        """Another read of every record, for what only the first read's result can say is needed."""
        for _, record in self.records():
            observe(record)

    def records(self) -> Iterator[tuple[Path, leveldb.Record]]:
        """The records of the files the first read could read."""
        for path in self.readable:
            records = _records(path, self.reporter(path, first=False))
            if records is not None:
                for record in records:
                    yield path, record


def dom_storage_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the LevelDB directory ``read.source`` for ``read.capability``."""
    scan = Scan(read, directory_files(read))
    scan.newest()
    local = read.capability.capability == LOCAL_STORAGE
    for path, record in scan.records():
        file_read = Read(read.capability, dataclasses.replace(read.source, path=path, relative=scan.relative[path]), read.notes)
        fields = _local_fields(file_read, record.key, record.value) if local else _session_fields(record.key, record.value)
        fields.values.update(
            record_offset=record.offset,
            sequence=record.sequence,
            operation=record.operation,
            is_latest=int(scan.latest.get(record.key) == record.sequence),
        )
        yield shape(file_read, record.row_id, None, fields)
