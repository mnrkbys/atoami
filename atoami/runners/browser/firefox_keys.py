# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Firefox's IndexedDB keys, decoded as ``Key::DecodeJSValInternal`` decodes them (ADR-0103).

The keys are the order-preserving encoding of ``dom/indexedDB/Key.cpp`` (mozilla-firefox/firefox commit
``89415c1695a2dce8bac4ede24d1e095ec49a725d``): a type byte (a number 0x10, a date 0x20, a string 0x30, binary data 0x40, an array 0x50) and
a body. The result is the JSON form of :mod:`indexeddb_keys`, so a key reads the same as a Chromium key.

Docs: docs/design/10-normalized-schema.md 10.11「FirefoxのIndexedDB」.
"""

from __future__ import annotations

import base64
import struct

from atoami.runners.browser.indexeddb_keys import iso_milliseconds, json_number

_FLOAT, _DATE, _STRING, _BINARY, _ARRAY = 0x10, 0x20, 0x30, 0x40, 0x50
_MAX_TYPE = _ARRAY
_MAX_ARRAY_COLLAPSE = 3
_MAX_DEPTH = 64
_SIGN_BIT = 1 << 63
_UINT64 = (1 << 64) - 1
_ONE_BYTE_ADJUST, _TWO_BYTE_ADJUST, _THREE_BYTE_SHIFT = 1, -0x7F, 6


class Undecodable(Exception):  # noqa: N818 -- a key that cannot be read
    """The key is none of Firefox's: the message is the reason."""


def _number(data: bytes, position: int) -> tuple[float, int]:
    """``Key::DecodeNumber``: up to eight big-endian bytes after the type byte, short ones padded with zeros on the right."""
    start = position + 1
    chunk = data[start : start + 8]
    value = int.from_bytes(chunk.ljust(8, b"\0"), "big")
    bits = value & ~_SIGN_BIT if value & _SIGN_BIT else (0 - value) & _UINT64
    return struct.unpack(">d", bits.to_bytes(8, "big"))[0], start + 8


def _stringy(data: bytes, position: int, *, wide: bool) -> tuple[list[int], int]:
    """``Key::DecodeStringy``: the units of a string (``wide``, 16 bits) or of binary data (8 bits) up to the 0 byte that ends them."""
    start, end = position + 1, len(data)
    cursor = start
    while cursor < end and data[cursor] != 0:
        if data[cursor] & 0x80:
            cursor += 2 if wide and data[cursor] & 0x40 else 1
        cursor += 1
    section_end = min(end, cursor)
    units: list[int] = []
    index = start
    while index < section_end:
        byte = data[index]
        index += 1
        if not byte & 0x80:
            units.append((byte - _ONE_BYTE_ADJUST) & 0xFFFF)
        elif not wide or not byte & 0x40:
            code = byte << 8
            if index < section_end:
                code |= data[index]
                index += 1
            units.append((code - _TWO_BYTE_ADJUST - 0x8000) & (0xFFFF if wide else 0xFF))
        else:
            code = byte << (16 - _THREE_BYTE_SHIFT)
            if index < section_end:
                code |= data[index] << (8 - _THREE_BYTE_SHIFT)
                index += 1
            if index < section_end:
                code |= data[index] >> _THREE_BYTE_SHIFT
                index += 1
            units.append(code & 0xFFFF)
    return units, section_end + 1


def _decode(data: bytes, position: int, offset: int, depth: int) -> tuple[object, int]:
    """``Key::DecodeJSValInternal``: the value at ``position`` whose type byte carries ``offset`` (the array collapse)."""
    if depth == _MAX_DEPTH:
        msg = "keys are nested too deeply"
        raise Undecodable(msg)
    if position >= len(data):
        msg = "the key ends where a value should begin"
        raise Undecodable(msg)
    kind = data[position] - offset
    if kind >= _ARRAY:
        return _array(data, position, offset, depth)
    if kind == _STRING:
        units, end = _stringy(data, position, wide=True)
        return struct.pack(f"<{len(units)}H", *units).decode("utf-16-le", errors="surrogatepass"), end
    if kind in (_FLOAT, _DATE):
        number, end = _number(data, position)
        return ({"$type": "date", "value": iso_milliseconds(number)} if kind == _DATE else json_number(number)), end
    if kind == _BINARY:
        units, end = _stringy(data, position, wide=False)
        return {"$type": "binary", "base64": base64.b64encode(bytes(units)).decode("ascii")}, end
    msg = f"the type byte {data[position]:#04x} is none of a key's"
    raise Undecodable(msg)


def _array(data: bytes, position: int, offset: int, depth: int) -> tuple[object, int]:
    offset += _MAX_TYPE
    if offset == _MAX_TYPE * _MAX_ARRAY_COLLAPSE:
        position += 1
        offset = 0
    items: list[object] = []
    while position < len(data) and data[position] - offset != 0:
        item, position = _decode(data, position, offset, depth + 1)
        offset = 0
        items.append(item)
    return items, position + 1


def decode_key(data: bytes) -> object:
    """The JSON form of a key that is all of ``data``; raises :class:`Undecodable` for anything else.

    The end may lie past the data: a number leaves out its trailing zero bytes and a string or an array may leave out its terminator.
    """
    value, end = _decode(data, 0, 0, 0)
    if end < len(data):
        msg = "the key has bytes after its value"
        raise Undecodable(msg)
    return value
