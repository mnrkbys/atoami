# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Keys and values of Chromium's IndexedDB LevelDB store for tests/test_browser_indexeddb.py (docs/design/14-quality-and-ops.md 14.27).

They are written from ``content/browser/indexed_db/docs/leveldb_coding_scheme.md`` (commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``)
and share no code with the decoder under test. Every name and value is made up here.
"""

from __future__ import annotations

import struct

from tests.fixtures.browser.leveldb_files import varint

# ----------------------------------------------------------------------
# Primitive types
# ----------------------------------------------------------------------


def integer(value: int, length: int | None = None) -> bytes:
    """Chromium's Int as these stores write it: little-endian, with no zero byte above the last one (at least one byte)."""
    width = length if length is not None else max(1, (value.bit_length() + 7) // 8)
    return value.to_bytes(width, "little")


def string(text: str) -> bytes:
    """A String: UTF-16BE with no length."""
    return text.encode("utf-16-be", errors="surrogatepass")


def sized(text: str) -> bytes:
    """A StringWithLength: the number of UTF-16 units as a VarInt, then the String."""
    return varint(len(string(text)) // 2) + string(text)


def binary(data: bytes) -> bytes:
    return varint(len(data)) + data


# ----------------------------------------------------------------------
# IDBKey and IDBKeyPath
# ----------------------------------------------------------------------


def key_string(text: str) -> bytes:
    return b"\x01" + sized(text)


def key_date(milliseconds: float) -> bytes:
    return b"\x02" + struct.pack("<d", milliseconds)


def key_number(number: float) -> bytes:
    return b"\x03" + struct.pack("<d", number)


def key_array(*items: bytes) -> bytes:
    return b"\x04" + varint(len(items)) + b"".join(items)


def key_binary(data: bytes) -> bytes:
    return b"\x06" + binary(data)


def path_null() -> bytes:
    return b"\0\0\0"


def path_string(text: str) -> bytes:
    return b"\0\0\x01" + sized(text)


def path_array(*names: str) -> bytes:
    return b"\0\0\x02" + varint(len(names)) + b"".join(sized(name) for name in names)


# ----------------------------------------------------------------------
# Keys
# ----------------------------------------------------------------------


def prefix(database: int, store: int, index: int, *, lengths: tuple[int, int, int] | None = None) -> bytes:
    """The key prefix: a byte holding the lengths of the three numbers (less one: 3 bits, 3 bits, 2 bits), then the numbers."""
    widths = lengths or tuple(max(1, (number.bit_length() + 7) // 8) for number in (database, store, index))
    first = ((widths[0] - 1) << 5) | ((widths[1] - 1) << 2) | (widths[2] - 1)
    return bytes([first]) + b"".join(number.to_bytes(width, "little") for number, width in zip((database, store, index), widths, strict=True))


def global_key(kind: int, rest: bytes = b"") -> bytes:
    return prefix(0, 0, 0) + bytes([kind]) + rest


def database_name_key(origin: str, name: str) -> bytes:
    return global_key(201, sized(origin) + sized(name))


def database_meta_key(database: int, field: int) -> bytes:
    return prefix(database, 0, 0) + bytes([field])


def store_meta_key(database: int, store: int, field: int) -> bytes:
    return prefix(database, 0, 0) + b"\x32" + varint(store) + bytes([field])


def index_meta_key(database: int, store: int, index: int, field: int) -> bytes:
    return prefix(database, 0, 0) + b"\x64" + varint(store) + varint(index) + bytes([field])


def record_key(database: int, store: int, index: int, *parts: bytes) -> bytes:
    return prefix(database, store, index) + b"".join(parts)


# ----------------------------------------------------------------------
# External objects
# ----------------------------------------------------------------------


def external_blob(number: int, kind: str, size: int) -> bytes:
    return b"\x00" + varint(number) + sized(kind) + varint(size)


def external_file(number: int, kind: str, size: int, name: str, modified: int) -> bytes:
    return b"\x01" + varint(number) + sized(kind) + varint(size) + sized(name) + varint(modified)


def external_handle(token: bytes) -> bytes:
    return b"\x02" + binary(token)


def external_v3(number: int, kind: str, *, name: str | None = None, size: int = 0) -> bytes:
    """The form of schema version 3: whether it is a file, the number and type, then the file's name or the blob's size."""
    head = bytes([name is not None]) + varint(number) + sized(kind)
    return head + (sized(name) if name is not None else varint(size))
