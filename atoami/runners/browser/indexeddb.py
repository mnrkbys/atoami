# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The IndexedDB capability of the browser runners: one row per LevelDB record of an origin's directory (ADR-0097).

The directory is read the way :mod:`dom_storage` reads one (twice, so ``is_latest`` is known), and the first read also gathers
what names the numbers of the other rows: the database, object store and index names, the schema version and the origin.
The keys and the metadata values are decoded by :mod:`indexeddb_keys`.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのIndexedDB」.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import idb_values
from atoami.runners.browser import indexeddb_keys as keys
from atoami.runners.browser.convert import convert_time
from atoami.runners.browser.dom_storage import Scan, directory_files
from atoami.runners.browser.rows import W_INDEXEDDB_VALUE_UNPARSED, Fields, Read, shape

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.browser.leveldb import Record

_LEVELDB_SUFFIX = ".leveldb"
_DIRECTORY_SUFFIX = ".indexeddb.leveldb"
_V3_SCHEMA_BELOW = 4
_MAX_BUCKET_DIGITS = 19
_BLOB_SUBDIRECTORY_MASK = 0xFF00
_BLOB, _FILE = 0, 1
_DATA_INDEX, _EXTERNAL_INDEX = 1, 3
_BLOB_WRAPPER = b"\xff\x11\x01"


def is_bucket_number(name: str) -> bool:
    """Whether a ``WebStorage`` directory name is a bucket number: ASCII decimal digits that a column of INTEGER holds."""
    return name.isascii() and name.isdigit() and len(name) <= _MAX_BUCKET_DIGITS and int(name) < keys.SIGNED_LIMIT


class _Names:
    """What the first read learns from the metadata records: the newest put names each number, and the origin identifiers."""

    def __init__(self) -> None:
        self.databases: dict[int, tuple[int, str | None]] = {}
        self.stores: dict[tuple[int, int], tuple[int, str | None]] = {}
        self.indexes: dict[tuple[int, int, int], tuple[int, str | None]] = {}
        self.schema: tuple[int, int | None] | None = None
        self.identifiers: set[str] = set()
        #: The external-object puts of each record, and the data puts that moved their value to a blob file (the record's
        #: database number, object store number and encoded primary key name a record).
        self.externals: dict[tuple[int, int, bytes], list[tuple[int, bytes]]] = {}
        self.blob_records: set[tuple[int, int, bytes]] = set()
        #: The sequence numbers of every data put of the records that have a value in a blob file.
        self.data_puts: dict[tuple[int, int, bytes], list[int]] = {}

    @staticmethod
    def _newer(table: dict[Any, tuple[int, Any]], key: object, sequence: int, value: object) -> None:
        if key not in table or sequence > table[key][0]:
            table[key] = (sequence, value)

    def observe(self, record: Record) -> None:
        prefix = keys.parse_prefix(record.key)
        if prefix is None:
            return
        if prefix[1] or prefix[2]:
            self._observe_record(record, prefix)
        else:  # the metadata of a database or of the whole store
            self._observe_metadata(record)

    def _observe_metadata(self, record: Record) -> None:
        key = keys.decode_key(record.key)
        if key.kind == "database_name" and key.origin_identifier is not None:
            self.identifiers.add(key.origin_identifier)
        if record.value is None:
            return
        if key.kind == "database_name":
            number, _ = keys.read_value(keys.INT, record.value)
            if isinstance(number, int):
                self._newer(self.databases, number, record.sequence, keys.readable(key.database_name))
        elif key.kind == "schema_version":
            number, ok = keys.read_value(keys.INT, record.value)
            self._newer_schema(record.sequence, number if ok else None)  # type: ignore[arg-type]
        elif key.meta_field == "name" and key.database_id is not None and key.object_store_id is not None:
            name = keys.readable(keys.utf16be(record.value))
            if key.kind == "object_store_meta":
                self._newer(self.stores, (key.database_id, key.object_store_id), record.sequence, name)
            elif key.kind == "index_meta" and key.index_id is not None:
                self._newer(self.indexes, (key.database_id, key.object_store_id, key.index_id), record.sequence, name)

    def _observe_record(self, record: Record, prefix: tuple[int, int, int, int]) -> None:
        """A record of an object store: its external objects, and whether its value is in a blob file."""
        if record.value is None or prefix[2] not in (_DATA_INDEX, _EXTERNAL_INDEX):
            return
        record_key = (prefix[0], prefix[1], record.key[prefix[3] :])
        if prefix[2] == _EXTERNAL_INDEX:
            self.externals.setdefault(record_key, []).append((record.sequence, record.value))
            return
        found = keys.read_varint(record.value, 0)
        if found is not None and record.value[found[1] : found[1] + len(_BLOB_WRAPPER)] == _BLOB_WRAPPER:
            self.blob_records.add(record_key)

    def observe_data(self, record: Record) -> None:
        """The second look, over the data puts of the records that have a value in a blob file."""
        prefix = keys.parse_prefix(record.key)
        if prefix is None or prefix[2] != _DATA_INDEX or record.value is None:
            return
        record_key = (prefix[0], prefix[1], record.key[prefix[3] :])
        if record_key in self.blob_records:
            self.data_puts.setdefault(record_key, []).append(record.sequence)

    def external_objects(self, record_key: tuple[int, int, bytes], sequence: int) -> bytes | None:
        """The external-object value Chromium wrote with the data put at ``sequence``: the first one after it and before the next put."""
        following = min((later for later in self.data_puts.get(record_key, ()) if later > sequence), default=None)
        candidates = [
            (written, value)
            for written, value in self.externals.get(record_key, ())
            if written > sequence and (following is None or written < following)
        ]
        return min(candidates)[1] if candidates else None

    def _newer_schema(self, sequence: int, number: int | None) -> None:
        if self.schema is None or sequence > self.schema[0]:
            self.schema = (sequence, number)

    @property
    def v3(self) -> bool:
        """Whether the directory's schema version is the old one whose external objects have the form of version 3."""
        return self.schema is not None and self.schema[1] is not None and self.schema[1] < _V3_SCHEMA_BELOW


@dataclasses.dataclass(slots=True)
class _Directory:
    """What one LevelDB directory of an origin is: its bucket, its origin, and where its blob files are."""

    read: Read
    names: _Names
    bucket_id: int | None
    origin: str | None
    #: The directory of the blob files, relative to the artifact's root.
    blob_directory: str

    @classmethod
    def of(cls, read: Read, names: _Names) -> _Directory:
        path = read.source.path
        bucket = path.parent.parent.name
        in_bucket = path.parent.name == "IndexedDB" and path.parent.parent.parent.name == "WebStorage" and is_bucket_number(bucket)
        origin = None
        if len(names.identifiers) == 1:
            origin = keys.readable(keys.origin_of(next(iter(names.identifiers))))
        if origin is None and path.parent.name == "IndexedDB" and path.name.endswith(_DIRECTORY_SUFFIX):
            origin = keys.readable(keys.origin_of(path.name[: -len(_DIRECTORY_SUFFIX)]))
        relative = read.source.relative
        blob = relative[: -len(_LEVELDB_SUFFIX)] + ".blob" if relative.endswith(_LEVELDB_SUFFIX) else relative + ".blob"
        return cls(read, names, int(bucket) if in_bucket else None, origin, blob)

    def blob_file(self, database_id: int, blob_number: int) -> str:
        return f"{self.blob_directory}/{database_id:x}/{(blob_number & _BLOB_SUBDIRECTORY_MASK) >> 8:02x}/{blob_number:x}"

    def _is_file_of_artifact(self, relative: str) -> bool:
        artifact = self.read.source.artifact
        path = artifact / relative
        return path.is_file() and path.resolve().is_relative_to(artifact.resolve())

    def read_file(self, relative: str) -> bytes | None:
        """The bytes of a blob file of the artifact; None when it is absent or a link out of the artifact.

        A failure of the file system on the way (stat, link resolution, read) is not an absence: it is BlobUnreadable.
        """
        try:
            if not self._is_file_of_artifact(relative):
                return None
            return (self.read.source.artifact / relative).read_bytes()
        except OSError as error:
            raise idb_values.BlobUnreadable(relative, f"the blob file cannot be read: {error.strerror or 'read failed'}") from None

    def exists(self, relative: str) -> bool:
        """Whether the blob file is a file of the artifact (a link that leads out of it, or a file that cannot be checked, is not)."""
        try:
            return self._is_file_of_artifact(relative)
        except OSError:
            return False


def _unparsed(fields: Fields, value: bytes) -> None:
    fields.details["unparsed_value"] = value.hex()


def _dump_value(fields: Fields, value: object) -> None:
    if value is not None:
        fields.values["value"] = keys.dumps(value)


def _text_name(fields: Fields, column: str, name: str | None) -> None:
    """A name for a TEXT column; one that is not well-formed Unicode is null, kept as its UTF-16BE bytes in ``details``."""
    if name is None or keys.readable(name) is not None:
        fields.values[column] = name
    else:
        fields.note("undecodable_columns", column, name.encode("utf-16-be", errors="surrogatepass").hex())


def _names_of(directory: _Directory, key: keys.Key, fields: Fields) -> None:
    """The database, object store and index names of a row: the one the key carries, else the newest put's of the directory."""
    names = directory.names
    database, store, index = key.database_id, key.object_store_id, key.index_id
    name = key.database_name
    if name is None and database is not None and database in names.databases:
        name = names.databases[database][1]
    _text_name(fields, "database_name", name)
    name = key.object_store_name
    if name is None and database is not None and store is not None and (database, store) in names.stores:
        name = names.stores[(database, store)][1]
    _text_name(fields, "object_store_name", name)
    name = key.index_name
    if name is None and database is not None and store is not None and index is not None and (database, store, index) in names.indexes:
        name = names.indexes[(database, store, index)][1]
    _text_name(fields, "index_name", name)


def _metadata(key: keys.Key, fields: Fields, value: bytes) -> None:
    """The value of a metadata record; a value of another form than the key's kind says is kept as hexadecimal."""
    if key.reading == keys.NOT_READ:
        return
    decoded, ok = keys.read_value(key.reading, value)
    if not ok:
        _unparsed(fields, value)
        return
    _dump_value(fields, decoded)
    if key.names == "database":
        fields.values["database_id"] = decoded
    elif key.names == "object_store":
        fields.values["object_store_id"] = decoded
    elif key.names == "index":
        fields.values["index_id"] = decoded


_ITEM_FIELDS = ("object_type", "blob_number", "type", "size", "file_name", "last_modified", "token")


def _external_objects(directory: _Directory, key: keys.Key, fields: Fields, value: bytes) -> str | None:
    """The ``value`` of an ``external_object`` record; the reason it cannot be read, or None."""
    objects = keys.decode_external_objects(value, v3=directory.names.v3)
    if objects is None:
        return "the external objects cannot be read"
    items: list[dict[str, Any]] = []
    for found in objects:
        stamp = found.get("last_modified")
        instant = convert_time(stamp, "webkit_us")[0] if stamp else None
        item = {name: found.get(name) for name in _ITEM_FIELDS}
        item["last_modified"] = instant.text if instant is not None else None
        if found["object_type"] in (_BLOB, _FILE) and key.database_id is not None:
            blob_path = directory.blob_file(key.database_id, found["blob_number"])
            item["path"] = blob_path
            item["exists"] = directory.exists(blob_path)
        items.append(item)
    _dump_value(fields, items)
    return None


def _record_fields(directory: _Directory, record: Record) -> tuple[Fields, str | None]:
    """The fields of one record, and the reason its value could not be read when that deserves a warning."""
    key = keys.decode_key(record.key)
    fields = Fields()
    values = fields.values
    values.update(record_kind=key.kind, bucket_id=directory.bucket_id, origin=directory.origin)
    values.update(database_id=key.database_id, object_store_id=key.object_store_id, index_id=key.index_id, meta_field=key.meta_field)
    if key.primary_key is not None:
        values["primary_key"] = keys.dumps(key.primary_key[0])
    if key.index_key is not None:
        values["index_key"] = keys.dumps(key.index_key[0])
    if key.kind in ("other", "scopes"):
        values["raw_key"] = record.key.hex()
    _names_of(directory, key, fields)
    if record.value is None:
        return fields, None
    return fields, _value(directory, key, record, record.value, fields)


def _data_value(directory: _Directory, key: keys.Key, record: Record, fields: Fields, raw: bytes) -> str | None:
    """The ``value`` of a ``data`` record and the layers it came through; the reason it cannot be read, or None."""
    names = directory.names
    record_key = (key.database_id or 0, key.object_store_id or 0, key.body)

    def objects() -> list[dict[str, Any]] | None:
        value = names.external_objects(record_key, record.sequence)
        return None if value is None else keys.decode_external_objects(value, v3=names.v3)

    def read_blob(blob_number: int) -> tuple[str, bytes | None]:
        path = directory.blob_file(key.database_id or 0, blob_number)
        return path, directory.read_file(path)

    decoded = idb_values.decode(raw, objects, read_blob)
    fields.values.update(blink_version=decoded.blink_version, v8_version=decoded.v8_version, wrapping=decoded.wrapping, blob_path=decoded.blob_path)
    if decoded.reason is None and not decoded.blob_absent:  # a value that is null is the text null, apart from a value that was not read
        fields.values["value"] = keys.dumps(decoded.value)
    if decoded.blob_absent:
        fields.details["blob_absent"] = True
    if decoded.reason is not None:
        _unparsed(fields, raw)
    return decoded.reason


def _value(directory: _Directory, key: keys.Key, record: Record, value: bytes, fields: Fields) -> str | None:
    reading = key.reading
    if reading == keys.EXTERNAL:
        reason = _external_objects(directory, key, fields, value)
        if reason is not None:
            _unparsed(fields, value)
        return reason
    if reading in (keys.DATA, keys.INDEX):
        found = keys.read_varint(value, 0)
        if found is None:
            _unparsed(fields, value)
            return "the data version is cut off" if reading == keys.DATA else None
        fields.values["record_version"] = found[0]
        if reading == keys.DATA:
            return _data_value(directory, key, record, fields, value[found[1] :])
        return None
    if reading == keys.EXISTS:
        number, ok = keys.read_value(keys.INT, value)
        if ok:
            fields.values["record_version"] = number
        else:
            _unparsed(fields, value)
        return None
    _metadata(key, fields, value)
    return None


def indexeddb_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the IndexedDB LevelDB directory ``read.source``."""
    scan = Scan(read, directory_files(read))
    names = _Names()
    scan.newest(names.observe)
    if names.blob_records:  # the value of a record that moved to a blob file needs the data puts that came after it
        scan.sweep(names.observe_data)
    directory = _Directory.of(read, names)
    reads: dict[Path, Read] = {}
    for path, record in scan.records():
        file_read = reads.get(path)
        if file_read is None:
            file_read = reads[path] = Read(read.capability, dataclasses.replace(read.source, path=path, relative=scan.relative[path]), read.notes)
        fields, reason = _record_fields(directory, record)
        if reason is not None:
            read.notes.add(W_INDEXEDDB_VALUE_UNPARSED, f"{path.name} offset={record.offset} {reason}", scan.relative[path])
        fields.values.update(
            record_offset=record.offset,
            sequence=record.sequence,
            operation=record.operation,
            is_latest=int(scan.latest.get(record.key) == record.sequence),
        )
        yield shape(file_read, record.row_id, None, fields)
