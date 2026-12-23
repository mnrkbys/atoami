# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The keys and metadata values of Chromium's IndexedDB LevelDB store, decoded without any database (ADR-0097).

The layouts are those of ``content/browser/indexed_db/docs/leveldb_coding_scheme.md``, ``indexed_db_leveldb_coding.cc`` and
``instance/leveldb/backing_store.cc`` (``EncodeExternalObjects``, ``DecodeV3ExternalObjects``), commit
``c395e00902199ca565d42f97edfb8fd7dfc41dd6``. Nothing here reads a file: a key and a value in, a decoded record out.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのIndexedDB」.
"""

from __future__ import annotations

import base64
import json
import math
import re
import struct
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from atoami.runners.browser import leveldb

#: The largest number a column of type INTEGER holds; Chromium's Int and VarInt are non-negative ``int64_t``.
SIGNED_LIMIT = 1 << 63
_MAX_NUMBER_LENGTH = 8
_JS_SAFE_INTEGER = 1 << 53
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MAX_PORT_DIGITS = 5
_MAX_PORT = 65535

# ----------------------------------------------------------------------
# JSON text
# ----------------------------------------------------------------------

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def dumps(value: object) -> str:
    """Compact JSON text; a lone surrogate (which UTF-8 cannot hold) stays as a ``\\uXXXX`` escape."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text if text.isascii() or not _LONE_SURROGATE.search(text) else _LONE_SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def json_number(number: float) -> object:
    """A number as JSON: an integer below 2**53 stays an integer, NaN and the infinities become ``$type`` objects."""
    if math.isnan(number):
        return {"$type": "number", "value": "NaN"}
    if math.isinf(number):
        return {"$type": "number", "value": "Infinity" if number > 0 else "-Infinity"}
    if number == int(number) and abs(number) < _JS_SAFE_INTEGER:
        return int(number)
    return number


def iso_milliseconds(milliseconds: float) -> str | None:
    """A JavaScript time value (milliseconds since the Unix epoch) as UTC ISO 8601; None when it cannot be written."""
    if not math.isfinite(milliseconds):
        return None
    try:
        moment = _EPOCH + timedelta(milliseconds=math.floor(milliseconds))
    except OverflowError:
        return None
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


# ----------------------------------------------------------------------
# Primitive types
# ----------------------------------------------------------------------


def utf16be(raw: bytes) -> str | None:
    """A UTF-16BE string, with an unpaired surrogate kept as itself (``dumps`` escapes it); None for an odd length."""
    if len(raw) % 2:
        return None
    return raw.decode("utf-16-be", errors="surrogatepass")


def readable(text: str | None) -> str | None:
    """The text when it is well-formed Unicode (no unpaired surrogate), otherwise None."""
    return None if text is None or _LONE_SURROGATE.search(text) else text


def read_int(raw: bytes) -> int | None:
    """Chromium's Int as these stores write it: one to eight little-endian bytes that run to the end of the value."""
    if not 1 <= len(raw) <= _MAX_NUMBER_LENGTH:
        return None
    number = int.from_bytes(raw, "little")
    return number if number < SIGNED_LIMIT else None


def read_varint(data: bytes, position: int) -> tuple[int, int] | None:
    """A VarInt and the position after it; None when it is cut off or does not fit a non-negative ``int64_t``."""
    found = leveldb.varint(data, position)
    return found if found is not None and found[0] < SIGNED_LIMIT else None


def _string_with_length(data: bytes, position: int) -> tuple[str, int] | None:
    length = read_varint(data, position)
    if length is None:
        return None
    end = length[1] + 2 * length[0]
    if end > len(data):
        return None
    text = utf16be(data[length[1] : end])
    return None if text is None else (text, end)


def _binary(data: bytes, position: int) -> tuple[bytes, int] | None:
    length = read_varint(data, position)
    if length is None or length[1] + length[0] > len(data):
        return None
    return data[length[1] : length[1] + length[0]], length[1] + length[0]


# ----------------------------------------------------------------------
# IDBKey and IDBKeyPath
# ----------------------------------------------------------------------

_KEY_STRING, _KEY_DATE, _KEY_NUMBER, _KEY_ARRAY, _KEY_BINARY = 1, 2, 3, 4, 6
#: How deep arrays of an IDBKey may nest; a key nested deeper is no key (it would otherwise exhaust the interpreter's stack).
MAX_KEY_DEPTH = 64
_DOUBLE = struct.Struct("<d")


def _key_number(data: bytes, position: int, *, date: bool) -> tuple[object, int] | None:
    if position + _DOUBLE.size > len(data):
        return None
    number = _DOUBLE.unpack_from(data, position)[0]
    return ({"$type": "date", "value": iso_milliseconds(number)} if date else json_number(number)), position + _DOUBLE.size


def _key_binary(data: bytes, position: int) -> tuple[object, int] | None:
    found = _binary(data, position)
    return None if found is None else ({"$type": "binary", "base64": base64.b64encode(found[0]).decode("ascii")}, found[1])


def idb_key(data: bytes, position: int = 0, depth: int = 0) -> tuple[object, int] | None:
    """An IDBKey as its JSON form and the position after it; None for a form that is not one."""
    if position >= len(data) or depth > MAX_KEY_DEPTH:
        return None
    kind, position = data[position], position + 1
    if kind in (_KEY_DATE, _KEY_NUMBER):
        return _key_number(data, position, date=kind == _KEY_DATE)
    if kind == _KEY_ARRAY:
        return _key_array(data, position, depth)
    readers = {_KEY_STRING: _string_with_length, _KEY_BINARY: _key_binary}
    return readers[kind](data, position) if kind in readers else None


def _key_array(data: bytes, position: int, depth: int) -> tuple[object, int] | None:
    count = read_varint(data, position)
    if count is None:
        return None
    items: list[object] = []
    position = count[1]
    for _ in range(count[0]):
        item = idb_key(data, position, depth + 1)
        if item is None:
            return None
        items.append(item[0])
        position = item[1]
    return items, position


def whole_idb_key(data: bytes, position: int) -> tuple[object] | None:
    """The IDBKey that runs to the end of ``data`` as ``(json,)``; None when it does not (a one-tuple keeps a null key apart)."""
    found = idb_key(data, position)
    return (found[0],) if found is not None and found[1] == len(data) else None


def key_path(value: bytes) -> object | None:
    """An IDBKeyPath: null, a string or a list of strings; ``()`` when the value is not one."""
    if len(value) >= 3 and value[:2] == b"\0\0":  # noqa: PLR2004 -- the type byte follows two zero bytes
        kind = value[2]
        if kind == 0:
            return None if len(value) == 3 else ()  # noqa: PLR2004
        if kind == 1:
            found = _string_with_length(value, 3)
            return found[0] if found is not None and found[1] == len(value) else ()
        if kind == 2:  # noqa: PLR2004
            return _path_array(value)
        return ()
    legacy = utf16be(value)  # a value of fewer than three bytes, or not led by two zero bytes, is the whole path as a string
    return () if legacy is None else legacy


def _path_array(value: bytes) -> object:
    count = read_varint(value, 3)
    if count is None:
        return ()
    names: list[str] = []
    position = count[1]
    for _ in range(count[0]):
        found = _string_with_length(value, position)
        if found is None:
            return ()
        names.append(found[0])
        position = found[1]
    return names if position == len(value) else ()


# ----------------------------------------------------------------------
# Keys
# ----------------------------------------------------------------------

#: How the value of a record kind is read: the names of ``read_value``'s cases.
INT, VARINT, BOOL, STRING, KEY_PATH, JOURNAL, EMPTY, NOT_READ, DATA, EXISTS, EXTERNAL, INDEX = (
    "int",
    "varint",
    "bool",
    "string",
    "key_path",
    "journal",
    "empty",
    "not_read",
    "data",
    "exists",
    "external",
    "index",
)

_GLOBAL = {
    0: ("schema_version", INT),
    1: ("max_database_id", INT),
    2: ("data_version", INT),
    3: ("recovery_blob_journal", JOURNAL),
    4: ("active_blob_journal", JOURNAL),
    5: ("earliest_sweep", INT),
    6: ("earliest_compaction", INT),
}
_DATABASE_META = {
    0: ("origin_name", STRING),
    1: ("database_name", STRING),
    2: ("string_version", STRING),
    3: ("max_object_store_id", INT),
    4: ("version", VARINT),
    5: ("blob_number_generator", VARINT),
}
_OBJECT_STORE_META = {
    0: ("name", STRING),
    1: ("key_path", KEY_PATH),
    2: ("auto_increment", BOOL),
    3: ("evictable", BOOL),
    4: ("last_version", INT),
    5: ("max_index_id", INT),
    6: ("has_key_path", BOOL),
    7: ("key_generator_current_number", INT),
}
_INDEX_META = {0: ("name", STRING), 1: ("unique", BOOL), 2: ("key_path", KEY_PATH), 3: ("multi_entry", BOOL)}

_SCOPES, _DATABASE_FREE_LIST, _DATABASE_NAME = 50, 100, 201
_OBJECT_STORE_META_TYPE, _INDEX_META_TYPE, _OBJECT_STORE_FREE_LIST, _INDEX_FREE_LIST = 50, 100, 150, 151
_OBJECT_STORE_NAME, _INDEX_NAME = 200, 201
_DATA, _EXISTS, _EXTERNAL, _FIRST_INDEX = 1, 2, 3, 30


@dataclass(slots=True)
class Key:
    """A decoded key: the kind of record, the numbers and names the key carries, and how its value is read."""

    kind: str
    reading: str = NOT_READ
    database_id: int | None = None
    object_store_id: int | None = None
    index_id: int | None = None
    meta_field: str | None = None
    #: A name the key itself holds (``database_name``, ``object_store_name`` and ``index_name`` records).
    database_name: str | None = None
    object_store_name: str | None = None
    index_name: str | None = None
    #: The origin identifier a ``database_name`` key holds.
    origin_identifier: str | None = None
    #: Whether the value names a database, an object store or an index (``database_name`` and the two name records).
    names: str | None = None
    #: ``(json,)`` for a key that carries one, so a null key stays apart from an absent one.
    primary_key: tuple[object] | None = None
    index_key: tuple[object] | None = None
    #: The key after its prefix, which with the database and object store numbers names a record (set for records of a store).
    body: bytes = b""


def parse_prefix(key: bytes) -> tuple[int, int, int, int] | None:
    """The database, object store and index numbers of a key, and where the rest of the key starts."""
    if not key:
        return None
    first = key[0]
    database_length, store_length, index_length = (first >> 5) + 1, ((first >> 2) & 7) + 1, (first & 3) + 1
    store_at = 1 + database_length
    index_at = store_at + store_length
    end = index_at + index_length
    if end > len(key):
        return None
    return (
        int.from_bytes(key[1:store_at], "little"),
        int.from_bytes(key[store_at:index_at], "little"),
        int.from_bytes(key[index_at:end], "little"),
        end,
    )


def _global(body: bytes) -> Key | None:
    kind_byte = body[0]
    if kind_byte in _GLOBAL:
        kind, reading = _GLOBAL[kind_byte]
        return Key(kind, reading) if len(body) == 1 else None
    if kind_byte == _SCOPES:
        return Key("scopes")
    if kind_byte == _DATABASE_FREE_LIST:
        found = read_varint(body, 1)
        return Key("database_free_list", EMPTY, database_id=found[0]) if found is not None and found[1] == len(body) else None
    if kind_byte == _DATABASE_NAME:
        origin = _string_with_length(body, 1)
        name = _string_with_length(body, origin[1]) if origin is not None else None
        if name is None or name[1] != len(body):
            return None
        return Key("database_name", INT, database_name=name[0], origin_identifier=origin[0] if origin else None, names="database")
    return None


def _database_meta(database_id: int, body: bytes) -> Key | None:
    kind_byte = body[0]
    if kind_byte in _DATABASE_META:
        field, reading = _DATABASE_META[kind_byte]
        return Key("database_meta", reading, database_id=database_id, meta_field=field) if len(body) == 1 else None
    if kind_byte == _OBJECT_STORE_META_TYPE:
        store = read_varint(body, 1)
        if store is None or store[1] + 1 != len(body):
            return None
        field, reading = _OBJECT_STORE_META.get(body[-1], ("other", NOT_READ))
        return Key("object_store_meta", reading, database_id=database_id, object_store_id=store[0], meta_field=field)
    if kind_byte == _INDEX_META_TYPE:
        store = read_varint(body, 1)
        index = read_varint(body, store[1]) if store is not None else None
        if store is None or index is None or index[1] + 1 != len(body):
            return None
        field, reading = _INDEX_META.get(body[-1], ("other", NOT_READ))
        return Key("index_meta", reading, database_id=database_id, object_store_id=store[0], index_id=index[0], meta_field=field)
    return _database_lists(database_id, body)


def _free_list(database_id: int, body: bytes) -> Key | None:
    store = read_varint(body, 1)
    if store is None:
        return None
    if body[0] == _OBJECT_STORE_FREE_LIST:
        return Key("object_store_free_list", EMPTY, database_id=database_id, object_store_id=store[0]) if store[1] == len(body) else None
    index = read_varint(body, store[1])
    if index is None or index[1] != len(body):
        return None
    return Key("index_free_list", EMPTY, database_id=database_id, object_store_id=store[0], index_id=index[0])


def _name_record(database_id: int, body: bytes) -> Key | None:
    """``200`` + object store name, or ``201`` + object store number + index name (names with their length)."""
    if body[0] == _OBJECT_STORE_NAME:
        name = _string_with_length(body, 1)
        if name is None or name[1] != len(body):
            return None
        return Key("object_store_name", INT, database_id=database_id, object_store_name=name[0], names="object_store")
    store = read_varint(body, 1)
    name = _string_with_length(body, store[1]) if store is not None else None
    if store is None or name is None or name[1] != len(body):
        return None
    return Key("index_name", INT, database_id=database_id, object_store_id=store[0], index_name=name[0], names="index")


def _database_lists(database_id: int, body: bytes) -> Key | None:
    """The obsolete free lists and name-to-number records of a database's metadata."""
    if body[0] in (_OBJECT_STORE_FREE_LIST, _INDEX_FREE_LIST):
        return _free_list(database_id, body)
    if body[0] in (_OBJECT_STORE_NAME, _INDEX_NAME):
        return _name_record(database_id, body)
    return None


_OBJECT_STORE_RECORDS = {_DATA: ("data", DATA), _EXISTS: ("exists", EXISTS), _EXTERNAL: ("external_object", EXTERNAL)}


def _index_entry(database_id: int, store_id: int, index_id: int, body: bytes) -> Key | None:
    """An index key, then the obsolete sequence number and the primary key, either of which may be absent."""
    found = idb_key(body, 0)
    if found is None:
        return None
    position, primary = found[1], None
    if position < len(body):
        sequence = read_varint(body, position)
        if sequence is None:
            return None
        position = sequence[1]
        if position < len(body):
            tail = idb_key(body, position)
            if tail is None or tail[1] != len(body):
                return None
            primary = (tail[0],)
    return Key("index", INDEX, database_id=database_id, object_store_id=store_id, index_id=index_id, index_key=(found[0],), primary_key=primary)


def _record(database_id: int, store_id: int, index_id: int, body: bytes) -> Key | None:
    """A record of an object store: data, exists, external object, or an index entry."""
    if index_id in _OBJECT_STORE_RECORDS:
        primary = whole_idb_key(body, 0)
        if primary is None:
            return None
        kind, reading = _OBJECT_STORE_RECORDS[index_id]
        return Key(kind, reading, database_id=database_id, object_store_id=store_id, primary_key=primary)
    return _index_entry(database_id, store_id, index_id, body) if index_id >= _FIRST_INDEX else None


def decode_key(key: bytes) -> Key:
    """The record kind and the numbers and names of a key; kind ``other`` for a key of no known shape."""
    prefix = parse_prefix(key)
    if prefix is not None and prefix[3] < len(key):
        database_id, store_id, index_id, start = prefix
        if max(database_id, store_id, index_id) >= SIGNED_LIMIT:  # no id Chromium writes; a column of INTEGER could not hold it
            return Key("other")
        body = key[start:]
        decoded: Key | None
        if store_id == 0 and index_id == 0:
            decoded = _global(body) if database_id == 0 else _database_meta(database_id, body)
        elif database_id == 0 and store_id == 0:
            decoded = None
        else:
            decoded = _record(database_id, store_id, index_id, body)
        if decoded is not None:
            decoded.body = body
            return decoded
    return Key("other")


# ----------------------------------------------------------------------
# Values
# ----------------------------------------------------------------------


def _read_varint_value(value: bytes) -> tuple[object, bool]:
    found = read_varint(value, 0)
    return (found[0] if found else None), found is not None and found[1] == len(value)


def _read_int_value(value: bytes) -> tuple[object, bool]:
    number = read_int(value)
    return number, number is not None


def _read_bool_value(value: bytes) -> tuple[object, bool]:
    return (value[0] != 0 if len(value) == 1 else None), len(value) == 1


def _read_string_value(value: bytes) -> tuple[object, bool]:
    text = utf16be(value)
    return text, text is not None


def _read_key_path_value(value: bytes) -> tuple[object, bool]:
    path = key_path(value)
    return (None, False) if path == () else (path, True)


def read_value(reading: str, value: bytes) -> tuple[object, bool]:
    """A metadata value as ``(JSON-ready value, readable)`` for the value kinds that need no context."""
    readers = {
        INT: _read_int_value,
        VARINT: _read_varint_value,
        BOOL: _read_bool_value,
        STRING: _read_string_value,
        KEY_PATH: _read_key_path_value,
        JOURNAL: _journal,
        EMPTY: lambda value: (None, not value),
    }
    return readers[reading](value) if reading in readers else (None, True)


def _journal(value: bytes) -> tuple[object, bool]:
    """A blob journal: pairs of database number and blob number to the end of the value."""
    pairs: list[list[int]] = []
    position = 0
    while position < len(value):
        database = read_varint(value, position)
        blob = read_varint(value, database[1]) if database is not None else None
        if database is None or blob is None:
            return None, False
        pairs.append([database[0], blob[0]])
        position = blob[1]
    return pairs, True


# ----------------------------------------------------------------------
# Origins
# ----------------------------------------------------------------------


def origin_of(identifier: str) -> str | None:
    """The origin of a directory's origin identifier (``https_example.com_0@1`` is ``https://example.com``); None when not one."""
    scheme, separator, rest = identifier.partition("@")[0].partition("_")
    host, found, port = rest.rpartition("_")
    if not (separator and found and scheme and port.isascii() and port.isdigit() and len(port) <= _MAX_PORT_DIGITS and int(port) <= _MAX_PORT):
        return None
    return f"{scheme}://{host}" + (f":{int(port)}" if int(port) else "")


# ----------------------------------------------------------------------
# External objects
# ----------------------------------------------------------------------

_BLOB, _FILE, _HANDLE = 0, 1, 2


def _blob_fields(data: bytes, position: int, object_type: int) -> tuple[dict[str, Any], int] | None:
    number = read_varint(data, position)
    kind = _string_with_length(data, number[1]) if number is not None else None
    size = read_varint(data, kind[1]) if kind is not None else None
    if number is None or kind is None or size is None:
        return None
    item = {"object_type": object_type, "blob_number": number[0], "type": kind[0], "size": size[0]}
    position = size[1]
    if object_type == _FILE:
        name = _string_with_length(data, position)
        stamp = read_varint(data, name[1]) if name is not None else None
        if name is None or stamp is None:
            return None
        item["file_name"], item["last_modified"] = name[0], stamp[0]
        position = stamp[1]
    return item, position


def decode_external_objects(value: bytes, *, v3: bool) -> list[dict[str, Any]] | None:
    """The external objects of an ``external_object`` value; ``last_modified`` is still the raw number (microseconds since 1601).

    ``v3`` is the form of schema version 3 (``DecodeV3ExternalObjects``). None when the value is not a sequence of them.
    """
    items: list[dict[str, Any]] = []
    position = 0
    while position < len(value):
        found = _v3_object(value, position) if v3 else _object(value, position)
        if found is None:
            return None
        item, position = found
        items.append(item)
    return items


def _object(data: bytes, position: int) -> tuple[dict[str, Any], int] | None:
    object_type = data[position]
    position += 1
    if object_type in (_BLOB, _FILE):
        return _blob_fields(data, position, object_type)
    if object_type == _HANDLE:
        token = _binary(data, position)
        return None if token is None else ({"object_type": _HANDLE, "token": token[0].hex()}, token[1])
    return None


def _v3_object(data: bytes, position: int) -> tuple[dict[str, Any], int] | None:
    """``is_file``, the blob number and type, then the file's name or the blob's size."""
    is_file = data[position] != 0
    number = read_varint(data, position + 1)
    kind = _string_with_length(data, number[1]) if number is not None else None
    if number is None or kind is None:
        return None
    item: dict[str, Any] = {"object_type": _FILE if is_file else _BLOB, "blob_number": number[0], "type": kind[0]}
    if is_file:
        name = _string_with_length(data, kind[1])
        if name is None:
            return None
        item["file_name"] = name[0]
        return item, name[1]
    size = read_varint(data, kind[1])
    if size is None:
        return None
    item["size"] = size[0]
    return item, size[1]
