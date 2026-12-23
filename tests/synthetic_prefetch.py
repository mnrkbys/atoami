# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Build synthetic Prefetch (SCCA) files for tests.

The layouts follow libscca's format notes and PECmd's reader (EricZimmerman/Prefetch):
an 84-byte header, a version-sized file information block, the file metrics array
right after it, a filename string area and a volume information array. Only the parts
the runners read are filled in; the metrics array holds one empty entry, which libscca
requires, and there are no trace chains.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

#: version -> (file information size, run-time slots, run count offset, volume entry size,
#: file metrics entry size). Version 30 is variant 1 here; ``Prefetch.variant`` 2 selects
#: the 212-byte block with the run count at 116, which version 31 has too.
LAYOUT = {
    17: (68, 1, 60, 40, 20),
    23: (156, 1, 68, 104, 32),
    26: (220, 8, 124, 104, 32),
    30: (220, 8, 124, 96, 32),
    31: (212, 8, 116, 96, 32),
}
VERSION_30_VARIANT_2 = (212, 8, 116, 96, 32)
HEADER_SIZE = 84


@dataclass
class Volume:
    device_path: str
    serial: int
    created: int  # FILETIME
    directories: list[str] = field(default_factory=list)


@dataclass
class Prefetch:
    version: int = 30
    executable: str = "CMD.EXE"
    path_hash: int = 0x0ABCD123
    run_times: list[int] = field(default_factory=list)  # FILETIMEs, newest first
    run_count: int = 1
    #: Version 30 only: 1 or 2, the layouts libscca tells apart by where the metrics array starts.
    variant: int = 1
    filenames: list[str] = field(default_factory=list)
    volumes: list[Volume] = field(default_factory=list)


def _utf16z(text: str) -> bytes:
    return text.encode("utf-16-le") + b"\0\0"


def build(pf: Prefetch) -> bytes:
    variant_2 = pf.version == 30 and pf.variant == 2
    info_size, slots, run_count_offset, entry_size, metrics_entry_size = VERSION_30_VARIANT_2 if variant_2 else LAYOUT[pf.version]
    metrics_offset = HEADER_SIZE + info_size
    filename_blob = b"".join(_utf16z(name) for name in pf.filenames)
    filename_offset = metrics_offset + metrics_entry_size

    volumes_offset = filename_offset + len(filename_blob)
    entries = bytearray(entry_size * len(pf.volumes))
    tail = bytearray()  # device paths and directory strings, relative to volumes_offset
    tail_base = len(entries)
    for index, volume in enumerate(pf.volumes):
        dev_off = tail_base + len(tail)
        tail += _utf16z(volume.device_path)
        dir_off = tail_base + len(tail)
        for name in volume.directories:
            tail += struct.pack("<H", len(name)) + _utf16z(name)
        struct.pack_into(
            "<IIQIIIII",
            entries,
            index * entry_size,
            dev_off,
            len(volume.device_path),
            volume.created,
            volume.serial,
            0,  # file reference offset
            0,  # file reference size
            dir_off,
            len(volume.directories),
        )
    volumes_blob = bytes(entries) + bytes(tail)

    info = bytearray(info_size)
    struct.pack_into(
        "<IIIIIIIII",
        info,
        0,
        metrics_offset,
        1,
        0,
        0,
        filename_offset,
        len(filename_blob),
        volumes_offset,
        len(pf.volumes),
        len(volumes_blob),
    )
    times = (pf.run_times + [0] * slots)[:slots]
    struct.pack_into(f"<{slots}Q", info, 36 if pf.version == 17 else 44, *times)
    struct.pack_into("<I", info, run_count_offset, pf.run_count)
    if run_count_offset == 116:
        # The two words after the count hold 1 and 3 in the files libscca's notes describe.
        struct.pack_into("<II", info, 120, 1, 3)

    body = bytes(info) + bytes(metrics_entry_size) + filename_blob + volumes_blob
    size = HEADER_SIZE + len(body)
    name = pf.executable.encode("utf-16-le")[:58].ljust(60, b"\0")
    header = struct.pack("<I4sII", pf.version, b"SCCA", 0x11 if pf.version == 17 else 0x0F, size) + name
    header += struct.pack("<II", pf.path_hash, 0)
    assert len(header) == HEADER_SIZE
    return header + body


#: Code lengths for the 512 LZXPRESS Huffman symbols, a complete code (MS-XCA 2.2.4). The
#: zero byte, half of any UTF-16 text, gets one bit, as in the tables Windows builds from
#: symbol counts: then the last word of a stream holds several codes, which is where a
#: decoder that stops at the end of its input loses the last bytes.
_SYMBOL_LENGTHS = [1, 9] + [10] * 510
_BLOCK_SIZE = 65536
_END_OF_DATA = 256
_MIN_MATCH = 3
_MAX_OFFSET = 65535


def _canonical_codes(lengths: list[int]) -> list[tuple[int, int]]:
    """(code, length) per symbol, assigned in (length, symbol) order as MS-XCA's decoder expects."""
    codes = [(0, 0)] * len(lengths)
    code = previous = 0
    for length, symbol in sorted((length, symbol) for symbol, length in enumerate(lengths)):
        code <<= length - previous
        previous = length
        codes[symbol] = (code, length)
        code += 1
    return codes


_CODES = _canonical_codes(_SYMBOL_LENGTHS)
_CODE_LENGTH_TABLE = bytes(low | high << 4 for low, high in zip(_SYMBOL_LENGTHS[0::2], _SYMBOL_LENGTHS[1::2], strict=True))


class _HuffmanOutput:
    """MS-XCA's writer: codes fill 16-bit words reserved two ahead, extra length bytes go at the end."""

    def __init__(self) -> None:
        self.out = bytearray()
        self._slots: list[int] = []
        self._bits = 0
        self._free = 16

    def start_block(self) -> None:
        self.out += _CODE_LENGTH_TABLE
        self._slots = [len(self.out), len(self.out) + 2]
        self.out += bytes(4)
        self._bits, self._free = 0, 16

    def write_symbol(self, symbol: int) -> None:
        self.write_bits(*_CODES[symbol][::-1])

    def write_bits(self, count: int, value: int) -> None:
        for shift in range(count - 1, -1, -1):
            if self._free == 0:  # a full word is written out only when the next bit needs room
                struct.pack_into("<H", self.out, self._slots.pop(0), self._bits)
                self._slots.append(len(self.out))
                self.out += bytes(2)
                self._bits, self._free = 0, 16
            self._bits = self._bits << 1 | (value >> shift) & 1
            self._free -= 1

    def end_block(self) -> None:
        """MS-XCA's flush: the pending bits go to the first reserved word; the second stays zero."""
        struct.pack_into("<H", self.out, self._slots[0], (self._bits << self._free) & 0xFFFF)


def _write_match(stream: _HuffmanOutput, length: int, offset: int) -> None:
    offset_bits = offset.bit_length() - 1
    length_field = min(length - _MIN_MATCH, 15)
    stream.write_symbol(_END_OF_DATA + (offset_bits << 4) + length_field)
    if length_field == 15:
        if length - _MIN_MATCH - 15 < 255:
            stream.out.append(length - _MIN_MATCH - 15)
        elif length - _MIN_MATCH < 1 << 16:
            stream.out += b"\xff" + struct.pack("<H", length - _MIN_MATCH)
        else:
            stream.out += b"\xff" + struct.pack("<HI", 0, length - _MIN_MATCH)
    stream.write_bits(offset_bits, offset - (1 << offset_bits))


def compress_mam(data: bytes) -> bytes:
    """Wrap ``data`` as a Windows 10 ``MAM\\x04`` file, LZXPRESS Huffman coded (MS-XCA 2.2.3).

    Repeats become matches, greedily and across block boundaries, so long runs take the
    16- and 32-bit length forms. The stream ends as Windows ends it, with the end-of-data
    symbol and the flush, and nothing after that a decoder could lean on.
    """
    stream = _HuffmanOutput()
    recent: dict[bytes, int] = {}
    position = block_end = 0
    while position < len(data):
        if position >= block_end:
            if position:
                stream.end_block()
            stream.start_block()
            block_end = position + _BLOCK_SIZE
        candidate = recent.get(data[position : position + _MIN_MATCH])
        length = 0
        if candidate is not None and position - candidate <= _MAX_OFFSET:
            while position + length < len(data) and data[candidate + length] == data[position + length]:
                length += 1
        if length >= _MIN_MATCH:
            _write_match(stream, length, position - candidate)
        else:
            length = 1
            stream.write_symbol(data[position])
        for seen in range(position, position + length):
            recent[data[seen : seen + _MIN_MATCH]] = seen
        position += length
    stream.write_symbol(_END_OF_DATA)
    stream.end_block()
    return b"MAM\x04" + struct.pack("<I", len(data)) + bytes(stream.out)
