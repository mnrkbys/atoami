# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Firefox IndexedDB capability of the browser runners: one row per row of the six tables of a database file (ADR-0103).

The tables are those of ``dom/indexedDB/DBSchema.cpp`` (mozilla-firefox/firefox commit ``89415c1695a2dce8bac4ede24d1e095ec49a725d``);
``object_data`` is ``WITHOUT ROWID``, so ``row_id`` counts the rows in the order they are read. Keys are decoded by :mod:`firefox_keys` into
the JSON form of Chromium's IndexedDB; a value is a structured clone, decoded by :mod:`firefox_values`.

Docs: docs/design/10-normalized-schema.md 10.11「FirefoxのIndexedDB」.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import TYPE_CHECKING, Any, NamedTuple

from atoami.runners.browser.convert import sqlite_value
from atoami.runners.browser.firefox_keys import Undecodable, decode_key
from atoami.runners.browser.firefox_values import MAX_EXPANDED, decode_value, expand_framed, expand_raw
from atoami.runners.browser.indexeddb_keys import dumps
from atoami.runners.browser.rows import (
    W_DATABASE_UNREADABLE,
    W_INDEXEDDB_VALUE_UNPARSED,
    W_TABLE_ABSENT,
    Fields,
    Read,
    fill_time,
    shape,
)
from atoami.runners.browser.v8_values import Unparsed

if TYPE_CHECKING:
    from collections.abc import Iterator

_STORAGE_DEPTH = 1  # ``storage/<default|permanent|temporary>/...`` below the profile: the second part is the storage
_FILE_ID = re.compile(r"([-./\\]?)([0-9]+)")
_FILE_KINDS = {"": "blob", "-": "mutable_file", ".": "external_value", "/": "wasm_bytecode", "\\": "wasm_compiled"}
_INT64 = 1 << 63
_INT32_MAX = (1 << 31) - 1  # Firefox reads a file id as an int32
_UINT32 = (1 << 32) - 1


class _Table(NamedTuple):
    """A table of the database: the kind of row it gives, its name, the columns read and the order they are read in."""

    kind: str
    name: str
    columns: str
    order: str


#: The tables in the order their rows are numbered.
_TABLES = (
    _Table("database", "database", "name, origin, version, last_vacuum_time, last_analyze_time, last_vacuum_size", "name"),
    _Table("object_store", "object_store", "id, auto_increment, name, key_path", "id"),
    _Table("index_meta", "object_store_index", "id, object_store_id, name, key_path, unique_index, multientry, locale", "id"),
    _Table("data", "object_data", "object_store_id, key, file_ids, data", "object_store_id, key"),
    _Table("index", "index_data", "index_id, value, object_data_key, object_store_id", "index_id, value, object_data_key"),
    _Table("index", "unique_index_data", "index_id, value, object_data_key, object_store_id", "index_id, value"),
)
_NAMING_TABLES = _TABLES[:3]


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _text(fields: Fields, column: str, raw: object) -> None:
    converted, held = sqlite_value(raw, "TEXT")
    if held is not None:
        fields.note("undecodable_columns", column, held)
    elif converted is not None:
        fields.values[column] = converted


def _integer(fields: Fields, column: str, raw: object) -> None:
    if isinstance(raw, int) and not isinstance(raw, bool) and -_INT64 <= raw < _INT64:
        fields.values[column] = raw
    elif raw is not None:
        fields.note("mismatched_columns", column, raw if isinstance(raw, (int, float)) else str(raw))


def _key(fields: Fields, column: str, raw: object) -> None:
    """A key BLOB as the JSON of its value; one that does not read is null with its bytes in ``details.unparsed_key``."""
    if not isinstance(raw, bytes):
        return
    try:
        fields.values[column] = dumps(decode_key(bytes(raw)))
    except Undecodable:
        fields.note("unparsed_key", column, bytes(raw).hex())


class _Names:
    """The object stores and indexes of a database file by number, for the names on every row."""

    def __init__(self) -> None:
        self.stores: dict[int, str] = {}
        self.indexes: dict[int, str] = {}
        self.origin: str | None = None
        self.database: str | None = None


def _rows(connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], read: Read, table: _Table) -> Iterator[tuple[Any, ...]]:
    """The rows of one table; a table the file lacks is reported, one that cannot be read to its end gives what was read."""
    entry = tables.get(table.name)
    if entry is None:
        read.notes.add(W_TABLE_ABSENT, f"table={table.name}", read.source.relative)
        return
    try:
        present = {(_name(column[1]) or "").lower() for column in connection.execute(f"PRAGMA table_info({_quote(entry[0])})")}
        # A column the file lacks is NULL: a bare double-quoted name that matches no column would be read as a string literal.
        selected = ", ".join(f"t.{_quote(name)}" if name in present else "NULL" for name in table.columns.split(", "))
        ordered = ", ".join(f"t.{_quote(name)}" for name in table.order.split(", ") if name in present)
        order = f" ORDER BY {ordered}" if ordered else ""
        cursor = connection.execute(f"SELECT {selected} FROM {_quote(entry[0])} AS t{order}")  # noqa: S608 -- every identifier goes through _quote
        while (row := cursor.fetchone()) is not None:
            yield row
    except sqlite3.DatabaseError as error:
        read.notes.add(W_DATABASE_UNREADABLE, f"{table.kind}: {error}", read.source.relative)


def _storage(read: Read) -> str | None:
    parts = read.source.path.relative_to(read.source.profile.directory).parts
    return parts[_STORAGE_DEPTH] if len(parts) > _STORAGE_DEPTH else None


def _files(read: Read, file_ids: str) -> list[dict[str, object]]:
    """The items of ``file_ids`` with the file each names below ``<name>.files`` and whether it is a file of the artifact."""
    source = read.source
    directory = source.relative.removesuffix(".sqlite") + ".files"
    items: list[dict[str, object]] = []
    for raw in file_ids.split():
        found = _FILE_ID.fullmatch(raw)
        if found is None or len(found[2]) > len(str(_INT32_MAX)) or int(found[2]) > _INT32_MAX:
            items.append({"kind": "unknown", "id": None, "path": None, "exists": False})
            continue
        number = int(found[2])
        path = f"{directory}/{number}"
        items.append({"kind": _FILE_KINDS[found[1]], "id": number, "path": path, "exists": _exists(read, path)})
    return items


def _exists(read: Read, relative: str) -> bool:
    try:
        return _present(read, relative)
    except Unparsed:
        return False


def _present(read: Read, relative: str) -> bool:
    """Whether the file is one of the artifact (an absent file, or a link out of the artifact, is not); a check that fails is ``Unparsed``."""
    artifact = read.source.artifact
    try:
        path = artifact / relative
        return path.is_file() and path.resolve().is_relative_to(artifact.resolve())
    except OSError as error:
        msg = f"the file of the value cannot be checked ({error.strerror or type(error).__name__})"
        raise Unparsed(msg) from None


def _database_row(read: Read, fields: Fields, row: tuple[Any, ...]) -> None:
    name, origin, version, vacuum_time, analyze_time, vacuum_size = row
    _text(fields, "database_name", name)
    _text(fields, "origin", origin)
    _integer(fields, "database_version", version)
    _integer(fields, "last_vacuum_size", vacuum_size)
    columns = {column.name: column for column in read.capability.columns}
    for column, value in (("last_vacuum_time", vacuum_time), ("last_analyze_time", analyze_time)):
        if isinstance(value, int) and not isinstance(value, bool):
            fill_time(fields, columns[column], value)


def _object_store_row(fields: Fields, row: tuple[Any, ...]) -> None:
    identifier, auto_increment, name, key_path = row
    _integer(fields, "object_store_id", identifier)
    _integer(fields, "auto_increment", auto_increment)
    _text(fields, "object_store_name", name)
    _text(fields, "key_path", key_path)


def _index_meta_row(fields: Fields, row: tuple[Any, ...]) -> None:
    identifier, store, name, key_path, unique, multi_entry, locale = row
    _integer(fields, "index_id", identifier)
    _integer(fields, "object_store_id", store)
    _text(fields, "index_name", name)
    _text(fields, "key_path", key_path)
    _integer(fields, "unique_index", unique)
    _integer(fields, "multi_entry", multi_entry)
    _text(fields, "locale", locale)


def _data_row(read: Read, fields: Fields, row_id: int, row: tuple[Any, ...]) -> None:
    store, key, file_ids, data = row
    _integer(fields, "object_store_id", store)
    _key(fields, "primary_key", key)
    items: list[dict[str, object]] = []
    if file_ids is not None:
        _text(fields, "file_ids", file_ids)
        if "file_ids" in fields.values:
            items = _files(read, str(fields.values["file_ids"]))
            fields.values["files"] = json.dumps(items, separators=(",", ":"))
    if isinstance(data, bytes):
        fields.values["value_storage"] = "inline"
    elif isinstance(data, int):
        fields.values["value_storage"] = "file"
    else:
        return
    try:
        _value(read, fields, items, data, file_ids_readable=file_ids is None or "file_ids" in fields.values)
    except (Unparsed, RecursionError) as error:
        fields.values.pop("value", None)
        if isinstance(data, bytes):
            fields.details["unparsed_value"] = data.hex()
        else:
            fields.details["unparsed_file"] = _external(items, data).get("path")
        read.notes.add(W_INDEXEDDB_VALUE_UNPARSED, f"{read.source.path.name} row_id={row_id} {error}", read.source.relative)


def _external(items: list[dict[str, object]], data: object) -> dict[str, object]:
    """The file of an external value: the item of ``file_ids`` that the low 32 bits of the INTEGER name (empty when there is none)."""
    index = int(data) & _UINT32  # type: ignore[call-overload]
    return items[index] if index < len(items) and items[index]["kind"] == "external_value" else {}


def _value(read: Read, fields: Fields, items: list[dict[str, object]], data: object, *, file_ids_readable: bool) -> None:
    """The value of a row as JSON, in ``fields``; ``Unparsed`` when it cannot be read. A file that is not there is ``details.blob_absent``."""
    if not file_ids_readable or any(item["kind"] == "unknown" for item in items):
        msg = "file_ids cannot be read"
        raise Unparsed(msg)
    if isinstance(data, bytes):
        clone = expand_raw(data)
    else:
        item = _external(items, data)
        if not item:
            msg = "the value names a file that file_ids does not hold"
            raise Unparsed(msg)
        if not _present(read, str(item["path"])):
            fields.details["blob_absent"] = True
            return
        clone = expand_framed(_read_file(read, str(item["path"])))
    fields.values["value"] = dumps(decode_value(clone, len(items)))


def _read_file(read: Read, relative: str) -> bytes:
    path = read.source.artifact / relative
    try:
        if path.stat().st_size > MAX_EXPANDED:
            msg = "the file of the value is larger than the reader takes"
            raise Unparsed(msg)
        return path.read_bytes()
    except OSError as error:
        msg = f"the file of the value cannot be read ({error.strerror or type(error).__name__})"
        raise Unparsed(msg) from None


def _index_row(fields: Fields, row: tuple[Any, ...], *, unique: bool) -> None:
    index, value, data_key, store = row
    _integer(fields, "index_id", index)
    _integer(fields, "object_store_id", store)
    _key(fields, "index_key", value)
    _key(fields, "primary_key", data_key)
    fields.values["unique_index"] = int(unique)


def _name(raw: object) -> str | None:
    converted, _ = sqlite_value(raw, "TEXT")
    return converted if isinstance(converted, str) else None


def _resolve(connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], read: Read) -> tuple[_Names, dict[str, list[tuple[Any, ...]]]]:
    """The names of the file's database, object stores and indexes, with the rows of the three tables that hold them."""
    names = _Names()
    held = {table.name: list(_rows(connection, tables, read, table)) for table in _NAMING_TABLES}
    for number, _, name, *_rest in held["object_store"]:
        if isinstance(number, int) and (text := _name(name)) is not None:
            names.stores[number] = text
    for number, _, name, *_rest in held["object_store_index"]:
        if isinstance(number, int) and (text := _name(name)) is not None:
            names.indexes[number] = text
    if held["database"]:
        names.database, names.origin = _name(held["database"][0][0]), _name(held["database"][0][1])
    return names, held


def firefox_idb_rows(read: Read, connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], version: str | None) -> Iterator[dict[str, Any]]:
    """The rows of the database file ``read.source`` (``connection`` is a working copy of it)."""
    names, held = _resolve(connection, tables, read)
    storage = _storage(read)
    row_id = 0
    for table in _TABLES:
        for row in held[table.name] if table.name in held else _rows(connection, tables, read, table):
            fields = Fields()
            fields.values.update(record_kind=table.kind, storage=storage, origin=names.origin, database_name=names.database)
            _fill(read, fields, table, (row_id, row), names)
            yield shape(read, row_id, version, fields)
            row_id += 1


def _fill(read: Read, fields: Fields, table: _Table, numbered: tuple[int, tuple[Any, ...]], names: _Names) -> None:
    row_id, row = numbered
    if table.kind == "database":
        _database_row(read, fields, row)
    elif table.kind == "object_store":
        _object_store_row(fields, row)
    elif table.kind == "index_meta":
        _index_meta_row(fields, row)
        _name_store(fields, names)
    elif table.kind == "data":
        _data_row(read, fields, row_id, row)
        _name_store(fields, names)
    else:
        _index_row(fields, row, unique=table.name == "unique_index_data")
        _name_store(fields, names)
        index = fields.values.get("index_id")
        if isinstance(index, int) and index in names.indexes:
            fields.values["index_name"] = names.indexes[index]


def _name_store(fields: Fields, names: _Names) -> None:
    store = fields.values.get("object_store_id")
    if isinstance(store, int) and store in names.stores:
        fields.values["object_store_name"] = names.stores[store]
