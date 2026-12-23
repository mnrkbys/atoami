# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic Firefox IndexedDB files for tests/test_browser_firefox_idb.py (docs/design/14-quality-and-ops.md 14.27).

The databases have the tables of ``dom/indexedDB/DBSchema.cpp`` and the keys are written as ``Key.cpp`` encodes them (mozilla-firefox/firefox commit
``89415c1695a2dce8bac4ede24d1e095ec49a725d``). Nothing here shares code with the reader under test; every name and value is made up.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from tests.fixtures.browser.synthetic import connect

if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path

SCHEMA = (
    (
        "CREATE TABLE database (name TEXT PRIMARY KEY, origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 0, "
        "last_vacuum_time INTEGER NOT NULL DEFAULT 0, last_analyze_time INTEGER NOT NULL DEFAULT 0, last_vacuum_size INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID"
    ),
    "CREATE TABLE object_store (id INTEGER PRIMARY KEY, auto_increment INTEGER NOT NULL DEFAULT 0, name TEXT NOT NULL, key_path TEXT)",
    (
        "CREATE TABLE object_store_index (id INTEGER PRIMARY KEY, object_store_id INTEGER NOT NULL, name TEXT NOT NULL, key_path TEXT NOT NULL, "
        "unique_index INTEGER NOT NULL, multientry INTEGER NOT NULL, locale TEXT, is_auto_locale BOOLEAN NOT NULL)"
    ),
    (
        "CREATE TABLE object_data (object_store_id INTEGER NOT NULL, key BLOB NOT NULL, index_data_values BLOB DEFAULT NULL, file_ids TEXT, "
        "data BLOB NOT NULL, PRIMARY KEY (object_store_id, key)) WITHOUT ROWID"
    ),
    (
        "CREATE TABLE index_data (index_id INTEGER NOT NULL, value BLOB NOT NULL, object_data_key BLOB NOT NULL, object_store_id INTEGER NOT NULL, "
        "value_locale BLOB, PRIMARY KEY (index_id, value, object_data_key)) WITHOUT ROWID"
    ),
    (
        "CREATE TABLE unique_index_data (index_id INTEGER NOT NULL, value BLOB NOT NULL, object_store_id INTEGER NOT NULL, "
        "object_data_key BLOB NOT NULL, value_locale BLOB, PRIMARY KEY (index_id, value)) WITHOUT ROWID"
    ),
)


def database(path: Path) -> sqlite3.Connection:
    """A new database with the six tables."""
    connection = connect(path)
    for statement in SCHEMA:
        connection.execute(statement)
    return connection


# ----------------------------------------------------------------------
# Keys
# ----------------------------------------------------------------------

FLOAT, DATE, STRING, BINARY, ARRAY = 0x10, 0x20, 0x30, 0x40, 0x50


def number_body(value: float) -> bytes:
    """The eight bytes of a number: the bits with the sign bit set for a positive value, the bits negated for a negative one."""
    bits = struct.unpack(">Q", struct.pack(">d", value))[0]
    encoded = bits | (1 << 63) if not bits >> 63 else (0 - bits) & ((1 << 64) - 1)
    return encoded.to_bytes(8, "big")


def number(value: float, *, offset: int = 0, trim: bool = False) -> bytes:
    body = number_body(value)
    return bytes([FLOAT + offset]) + (body.rstrip(b"\0") if trim else body)


def date(milliseconds: float, *, offset: int = 0) -> bytes:
    return bytes([DATE + offset]) + number_body(milliseconds)


def string(text: str, *, offset: int = 0) -> bytes:
    out = bytearray([STRING + offset])
    for unit in struct.unpack(f"<{len(text.encode('utf-16-le', 'surrogatepass')) // 2}H", text.encode("utf-16-le", "surrogatepass")):
        if unit <= 0x7E:  # noqa: PLR2004 -- the one byte limit of Key.cpp
            out.append(unit + 1)
        elif unit <= 0x3FFF + 0x7F:
            code = unit - 0x7F + 0x8000
            out += bytes([code >> 8, code & 0xFF])
        else:
            out += bytes([0xC0 | (unit >> 10), (unit >> 2) & 0xFF, (unit & 3) << 6])
    return bytes(out) + b"\0"


def binary(data: bytes, *, offset: int = 0) -> bytes:
    out = bytearray([BINARY + offset])
    for byte in data:
        out += bytes([byte + 1]) if byte <= 0x7E else bytes([0x80, byte - 0x7F])  # noqa: PLR2004
    return bytes(out) + b"\0"


def array(*items: bytes) -> bytes:
    """An array: the type byte of the first item is raised by 0x50, and the array ends with a 0; an empty one is just 0x50."""
    if not items:
        return bytes([ARRAY])
    first = bytes([items[0][0] + ARRAY]) + items[0][1:]
    return first + b"".join(items[1:]) + b"\0"


# ----------------------------------------------------------------------
# Values: structured clones and Snappy, written independently of the reader
# ----------------------------------------------------------------------

NULL_TAG, UNDEFINED_TAG, BOOLEAN_TAG, INT32_TAG, STRING_TAG, DATE_TAG, REGEXP_TAG = (0xFFFF0000 + n for n in range(7))
ARRAY_TAG, OBJECT_TAG, ARRAY_BUFFER_V2_TAG, BOOLEAN_OBJECT_TAG, STRING_OBJECT_TAG, NUMBER_OBJECT_TAG, BACK_REFERENCE_TAG = (
    0xFFFF0000 + n for n in range(7, 14)
)
MAP_TAG, SET_TAG, END_OF_KEYS_TAG = 0xFFFF0011, 0xFFFF0012, 0xFFFF0013
BIGINT_TAG, BIGINT_OBJECT_TAG, ARRAY_BUFFER_TAG, TYPED_ARRAY_TAG, DATA_VIEW_TAG = (0xFFFF0000 + n for n in (29, 30, 31, 32, 33))
HEADER_TAG = 0xFFF10000


def pair(tag: int, data: int = 0) -> bytes:
    return struct.pack("<II", data, tag)


def clone_double(value: float) -> bytes:
    return struct.pack("<d", value)


def padded(raw: bytes) -> bytes:
    return raw + b"\0" * (-len(raw) % 8)


def clone_string(text: str) -> bytes:
    """A string of the clone: Latin-1 when every character fits, UTF-16 otherwise."""
    try:
        raw = text.encode("latin-1")
        return pair(STRING_TAG, (1 << 31) | len(raw)) + padded(raw)
    except UnicodeEncodeError:
        units = text.encode("utf-16-le", errors="surrogatepass")
        return pair(STRING_TAG, len(units) // 2) + padded(units)


def clone(*words: bytes, scope: int = 2) -> bytes:
    return pair(HEADER_TAG, scope) + b"".join(words)


def snappy_literal(data: bytes) -> bytes:
    """Snappy's raw format with the data as one literal (valid, and enough to test the reader)."""
    preamble = bytearray()
    length = len(data)
    while length >= 0x80:
        preamble.append((length & 0x7F) | 0x80)
        length >>= 7
    preamble.append(length)
    if not data:
        return bytes(preamble)
    size = len(data) - 1
    if size < 60:
        return bytes(preamble) + bytes([size << 2]) + data
    extra = size.to_bytes((size.bit_length() + 7) // 8, "little")
    return bytes(preamble) + bytes([(59 + len(extra)) << 2]) + extra + data


def _crc32c(data: bytes) -> int:
    """CRC-32C from an all-ones state without the final inversion, as ``ComputeCrc32c(~0, ...)`` gives it."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
    return crc


def snappy_framed(data: bytes, *, block: int = 1 << 16) -> bytes:
    """Firefox's framing (``SnappyFrameUtils``): the stream identifier, then a compressed chunk per block."""
    framed = bytes([0xFF, 6, 0, 0]) + b"sNaPpY"
    for start in range(0, max(len(data), 1), block):
        piece = data[start : start + block]
        crc = _crc32c(piece)
        masked = (((crc >> 15) | (crc << 17)) & 0xFFFFFFFF) + 0xA282EAD8 & 0xFFFFFFFF
        body = struct.pack("<I", masked) + snappy_literal(piece)
        framed += bytes([0x00]) + len(body).to_bytes(3, "little") + body
    return framed


def inline(*words: bytes) -> bytes:
    """A value as it is in ``object_data.data``: a clone, Snappy raw."""
    return snappy_literal(clone(*words))


# Builders for the words of a clone, named for what they write.
def i32(number: int) -> bytes:
    return pair(INT32_TAG, number & 0xFFFFFFFF)


def obj(*words: bytes) -> bytes:
    return pair(OBJECT_TAG) + b"".join(words) + pair(END_OF_KEYS_TAG)


def clone_array(length: int, *words: bytes) -> bytes:
    return pair(ARRAY_TAG, length) + b"".join(words) + pair(END_OF_KEYS_TAG)


def clone_date(milliseconds: float) -> bytes:
    return pair(DATE_TAG) + clone_double(milliseconds)


def ref(number: int) -> bytes:
    return pair(BACK_REFERENCE_TAG, number)


def end() -> bytes:
    return pair(END_OF_KEYS_TAG)


def array_buffer(raw: bytes) -> bytes:
    return pair(ARRAY_BUFFER_TAG) + struct.pack("<Q", len(raw)) + padded(raw)


def typed_array(kind: int, count: int, buffer: bytes, offset: int = 0) -> bytes:
    return pair(TYPED_ARRAY_TAG, kind) + struct.pack("<Q", count) + buffer + struct.pack("<Q", offset)


def dom_string(text: str) -> bytes:
    """``StructuredCloneHolder::WriteString``: the length in a word, then UTF-16."""
    units = text.encode("utf-16-le", errors="surrogatepass")
    return pair(len(units) // 2) + padded(units)


def byte_string(text: str) -> bytes:
    """``StructuredCloneReadString``'s counterpart: a 32-bit length in a word of its own, then the UTF-8 bytes."""
    raw = text.encode("utf-8")
    return padded(struct.pack("<I", len(raw))) + padded(raw)


def principal(kind: int, spec: str = "https://a.test/", origin: str = "https://a.test", suffix: str = "", base: str | None = "a.test") -> bytes:
    """A content or null principal (``WritePrincipalInfo``), tag included."""
    raw_suffix, raw_spec, raw_origin = suffix.encode(), spec.encode(), origin.encode()
    body = pair(len(raw_suffix), len(raw_spec)) + padded(raw_suffix) + padded(raw_spec) + pair(len(raw_origin)) + padded(raw_origin)
    body += pair(1, 0) if base is None else pair(0, len(base)) + padded(base.encode())
    return pair(kind) + body
