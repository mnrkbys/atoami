# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""PNG sheets of RDP bitmap cache tiles (docs/design/10-normalized-schema.md 10.17).

Only the standard library: Juntei writes uncompressed BMP tiles, which are copied pixel for pixel into RGBA canvases.
"""

from __future__ import annotations

import struct
import zlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

TILE = 64
COLUMNS = 16
TILES_PER_SHEET = COLUMNS * COLUMNS
SIDE = TILE * COLUMNS
#: ``rtl`` puts the first tile of a line at the right edge.
ORDERS = ("rtl", "ltr")

_BMP_HEADER = struct.Struct("<2sIHHIIiiHHI")


def read_bmp(path: Path) -> tuple[int, list[bytes]]:
    """``(width, RGBA rows from the top)`` of an uncompressed 24 or 32 bit BMP no larger than a tile.

    ValueError when the file is anything else.
    """
    data = path.read_bytes()
    if len(data) < _BMP_HEADER.size:
        msg = "shorter than a BMP header"
        raise ValueError(msg)
    magic, _, _, _, offset, _, width, height, _, depth, compression = _BMP_HEADER.unpack_from(data)
    top_down, height = height < 0, abs(height)
    if magic != b"BM" or compression != 0 or depth not in (24, 32) or not (0 < width <= TILE and 0 < height <= TILE):
        msg = f"not an uncompressed 24 or 32 bit BMP of at most {TILE}x{TILE} ({width}x{height}, {depth} bit, compression {compression})"
        raise ValueError(msg)
    pixel = depth // 8
    stride = (width * pixel + 3) // 4 * 4
    if offset + stride * height > len(data):
        msg = "ends inside its pixels"
        raise ValueError(msg)
    rows = []
    for line in range(height):
        start = offset + (line if top_down else height - 1 - line) * stride
        source = data[start : start + width * pixel]
        row = bytearray(b"\xff") * (width * 4)
        row[0::4], row[1::4], row[2::4] = source[2::pixel], source[1::pixel], source[0::pixel]
        rows.append(bytes(row))
    return width, rows


def compose(tiles: Sequence[tuple[int, Path]]) -> dict[str, bytearray]:
    """The RGBA canvas of one sheet in each order. ``tiles`` are ``(cell, BMP)``; a cell without a tile stays transparent."""
    canvases = {order: bytearray(SIDE * SIDE * 4) for order in ORDERS}
    for cell, path in tiles:
        width, rows = read_bmp(path)
        line, column = divmod(cell, COLUMNS)
        for order, canvas in canvases.items():
            left = (COLUMNS - 1 - column if order == "rtl" else column) * TILE
            for number, row in enumerate(rows):
                start = ((line * TILE + number) * SIDE + left) * 4
                canvas[start : start + width * 4] = row
    return canvases


def write_sheets(tiles: Sequence[tuple[int, Path]], targets: dict[str, Path]) -> None:
    """Write one sheet in each order."""
    for order, canvas in compose(tiles).items():
        targets[order].write_bytes(png(canvas))


def png(canvas: bytearray) -> bytes:
    stride = SIDE * 4
    # Filter 0 (none) on every line.
    raw = b"".join(b"\x00" + bytes(canvas[start : start + stride]) for start in range(0, len(canvas), stride))

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    header = struct.pack(">IIBBBBB", SIDE, SIDE, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
