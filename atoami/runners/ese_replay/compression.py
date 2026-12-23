# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Decoding the compression of a page copy in a log record (docs/design/08-runner-contract.md, ADR-0074).

The engine compresses the copy of a page it logs before a split or a merge: a byte holding the compression type in its
upper five bits, the size of the page copy as a 16-bit integer, then the stream. Two types are decoded: ``3`` = Xpress, the
plain LZ77 of MS-XCA 2.4 (32-bit flag words, literals, 16-bit match tokens with a 13-bit distance and a 3-bit length), and
``7`` = an LZ4 block. Any other type (Xpress10, whose hardware format is not public) is not.
"""

from __future__ import annotations

import struct

_TYPE_XPRESS = 3
_TYPE_LZ4 = 7
_HEADER = 3
_SHORT_LENGTH = 7
_NIBBLE_LENGTH = 15
_BYTE_LENGTH = 255
_MIN_MATCH = 3
_LZ4_EXTENDED = 15
_LZ4_MIN_MATCH = 4


class CompressionError(ValueError):
    """The compressed copy of a page cannot be decoded."""


def decompress(data: bytes) -> bytes:
    """The page copy ``data`` holds."""
    scheme = data[0] >> 3 if len(data) > _HEADER else None
    decoders = {_TYPE_XPRESS: _decode, _TYPE_LZ4: _decode_lz4}
    if scheme not in decoders:
        msg = f"the compression type {scheme} of the log's copy of a page is not one that is decoded"
        raise CompressionError(msg)
    (size,) = struct.unpack_from("<H", data, 1)
    out = bytearray()
    try:
        decoders[scheme](memoryview(data)[_HEADER:], out, size)
    except (IndexError, struct.error) as error:
        msg = "the compressed copy of a page in the log ends early"
        raise CompressionError(msg) from error
    if len(out) != size:
        msg = f"the compressed copy of a page in the log holds {len(out)} bytes, not {size}"
        raise CompressionError(msg)
    return bytes(out)


def _decode_lz4(source: memoryview, out: bytearray, size: int) -> None:
    position = 0
    while len(out) < size:
        token = source[position]
        position += 1
        length = token >> 4
        if length == _LZ4_EXTENDED:
            position, length = _lz4_extend(source, position, length)
        out += source[position : position + length]
        position += length
        if len(out) >= size:
            return
        distance = source[position] | source[position + 1] << 8
        position += 2
        length = token & _LZ4_EXTENDED
        if length == _LZ4_EXTENDED:
            position, length = _lz4_extend(source, position, length)
        length += _LZ4_MIN_MATCH
        if not 0 < distance <= len(out):
            msg = "a match of the compressed copy of a page in the log reaches before its start"
            raise CompressionError(msg)
        for _ in range(length):
            out.append(out[-distance])


def _lz4_extend(source: memoryview, position: int, length: int) -> tuple[int, int]:
    while True:
        extra = source[position]
        position += 1
        length += extra
        if extra != _BYTE_LENGTH:
            return position, length


def _decode(source: memoryview, out: bytearray, size: int) -> None:  # noqa: C901 -- the MS-XCA decoder, flag bit by flag bit
    position = 0
    flags = 0
    remaining_flags = 0
    nibble_position = -1
    while len(out) < size:
        if remaining_flags == 0:
            (flags,) = struct.unpack_from("<I", source, position)
            position += 4
            remaining_flags = 32
        remaining_flags -= 1
        is_match = flags >> remaining_flags & 1
        if not is_match:
            out.append(source[position])
            position += 1
            continue
        (token,) = struct.unpack_from("<H", source, position)
        position += 2
        length = token & _SHORT_LENGTH
        if length == _SHORT_LENGTH:
            if nibble_position < 0:
                nibble_position = position
                length = source[position] & 0xF
                position += 1
            else:
                length = source[nibble_position] >> 4
                nibble_position = -1
            if length == _NIBBLE_LENGTH:
                length = source[position]
                position += 1
                if length == _BYTE_LENGTH:
                    (length,) = struct.unpack_from("<H", source, position)
                    position += 2
                    if length == 0:
                        (length,) = struct.unpack_from("<I", source, position)
                        position += 4
                    length -= _NIBBLE_LENGTH + _SHORT_LENGTH
                length += _NIBBLE_LENGTH
            length += _SHORT_LENGTH
        length += _MIN_MATCH
        distance = (token >> 3) + 1
        if distance > len(out):
            msg = "a match of the compressed copy of a page in the log reaches before its start"
            raise CompressionError(msg)
        for _ in range(length):
            out.append(out[-distance])
