# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""V8 and Blink serialized values for tests/test_browser_indexeddb_values.py (docs/design/14-quality-and-ops.md 14.27).

They are written from V8's ``value-serializer.cc`` (commit ``0bae090e3fe117f1e4a5bc4a2ca2bc2a3ceaac4f``) and Blink's
``serialization_tag.h``, ``idb_value_wrapping.cc`` and ``serialized_script_value.cc`` (commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``),
and share no code with the reader under test.
"""

from __future__ import annotations

import struct

from tests.fixtures.browser.leveldb_files import snappy_literals, varint

# ----------------------------------------------------------------------
# V8
# ----------------------------------------------------------------------


def zigzag(number: int) -> bytes:
    return varint(((number << 1) ^ (number >> 31)) & 0xFFFFFFFF)


def double(number: float) -> bytes:
    return struct.pack("<d", number)


def utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    return b"S" + varint(len(raw)) + raw


def one_byte(text: str) -> bytes:
    raw = text.encode("latin-1")
    return b'"' + varint(len(raw)) + raw


def two_byte(text: str, *, padded: bool = False) -> bytes:
    """A two-byte string; V8 writes a padding byte first so that the characters are aligned, which readers skip."""
    raw = text.encode("utf-16-le", errors="surrogatepass")
    return (b"\0" if padded else b"") + b"c" + varint(len(raw)) + raw


def v8(*body: bytes, version: int = 15) -> bytes:
    """A value of V8's format: the header (``FF`` and the version), then the value."""
    return b"\xff" + varint(version) + b"".join(body)


def properties(**fields: bytes) -> bytes:
    return b"".join(one_byte(name) + value for name, value in fields.items())


def obj(*pairs: bytes) -> bytes:
    """An object of the key and value pairs already written, with the number of properties after it."""
    return b"o" + b"".join(pairs) + b"{" + varint(len(pairs) // 2)


def dense(*items: bytes, extra: tuple[bytes, ...] = ()) -> bytes:
    return b"A" + varint(len(items)) + b"".join(items) + b"".join(extra) + b"$" + varint(len(extra) // 2) + varint(len(items))


def sparse(length: int, *pairs: bytes) -> bytes:
    return b"a" + varint(length) + b"".join(pairs) + b"@" + varint(len(pairs) // 2) + varint(length)


def array_buffer(data: bytes) -> bytes:
    return b"B" + varint(len(data)) + data


def view(kind: str, offset: int, length: int, *, flags: int | None = 0) -> bytes:
    return b"V" + kind.encode("ascii") + varint(offset) + varint(length) + (varint(flags) if flags is not None else b"")


def error(*, prototype: bytes = b"", message: str | None = None, stack: str | None = None, cause: bytes = b"") -> bytes:
    body = prototype
    if message is not None:
        body += b"m" + utf8(message)
    if stack is not None:
        body += b"s" + utf8(stack)
    if cause:
        body += b"c" + cause
    return b"r" + body + b"."


def host(*body: bytes) -> bytes:
    """A host object: V8's tag, then what Blink wrote."""
    return b"\\" + b"".join(body)


# ----------------------------------------------------------------------
# Blink
# ----------------------------------------------------------------------


def blink_utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    return varint(len(raw)) + raw


def envelope(version: int, *, trailer: tuple[int, int] | None = None) -> bytes:
    """Blink's envelope: the version tag and the version, and from version 21 the offset and size of the trailer (network order)."""
    head = b"\xff" + varint(version)
    return head + (b"\xfe" + struct.pack(">QI", *trailer) if trailer is not None else b"")


def swapped(data: bytes) -> bytes:
    """The bytes swapped in pairs, as Blink wrote values before April 2017."""
    out = bytearray(data)
    out[0::2], out[1::2] = data[1::2], data[0::2]
    return bytes(out)


# ----------------------------------------------------------------------
# IndexedDB's wrapper
# ----------------------------------------------------------------------


def compressed(data: bytes) -> bytes:
    return b"\xff\x11\x02" + snappy_literals(data)


def moved_to_blob(size: int, index: int) -> bytes:
    return b"\xff\x11\x01" + varint(size) + varint(index)
