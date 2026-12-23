# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Read Prefetch (SCCA) files, keeping whatever can be read.

The one module that knows the file format (docs/design/08-runner-contract.md
「外部プロセスを持たないRunnerのraw出力規約」): it turns a ``.pf`` into plain Python
values, raw FILETIMEs and integers included, and SccaPrefetchRunner normalizes those.
The fixed-layout structures are declared as ctypes little-endian structures (ADR-0038).
The rest is this module's own too: decoding compressed files by MS-XCA's LZXPRESS
Huffman algorithm to the size the MAM header states (ADR-0030), choosing the layout by
format version, and reading the filename strings, the volume information and the
directory strings.
``dissect.target``'s own Prefetch reader is not used: it reads neither the volume
information nor the directory strings, and has no layout for format version 26.

Layouts follow libscca's format notes and PECmd's reader (EricZimmerman/Prefetch), which
agree except on where versions 30 and 31 keep the run count; there libscca's layouts
are followed (docs/design/10-normalized-schema.md「SccaPrefetchRunner」). What
counts as readable -- the header and the file information block, with the filename
strings and the volume information read independently past that -- is
docs/design/10-normalized-schema.md「読めたところまで残す」.
"""

from __future__ import annotations

from ctypes import LittleEndianStructure, c_ubyte, c_uint32, c_uint64, sizeof
from dataclasses import dataclass, field


class _MamHeader(LittleEndianStructure):
    _pack_ = 1
    _fields_ = (
        ("signature", c_ubyte * 4),
        ("decompressed_size", c_uint32),
    )


class _SccaHeader(LittleEndianStructure):
    _pack_ = 1
    _fields_ = (
        ("version", c_uint32),
        ("signature", c_ubyte * 4),
        ("unknown0", c_uint32),
        ("file_size", c_uint32),
        # Bytes, not c_char: a c_char array reads as a string cut at its first NUL, and
        # UTF-16 has one in nearly every character.
        ("executable_name", c_ubyte * 60),
        ("path_hash", c_uint32),
        ("unknown1", c_uint32),
    )


#: The fields every file information block starts with.
_FILE_INFORMATION_HEAD = (
    ("metrics_offset", c_uint32),
    ("metrics_count", c_uint32),
    ("trace_chains_offset", c_uint32),
    ("trace_chains_count", c_uint32),
    ("filename_strings_offset", c_uint32),
    ("filename_strings_size", c_uint32),
    ("volumes_offset", c_uint32),
    ("volumes_count", c_uint32),
    ("volumes_size", c_uint32),
)


class _FileMetricsOffset(LittleEndianStructure):
    """The first field of every file information block, which tells version 30's layouts apart."""

    _pack_ = 1
    _fields_ = (("metrics_offset", c_uint32),)


class _FileInformation17(LittleEndianStructure):
    _pack_ = 1
    _fields_ = (
        *_FILE_INFORMATION_HEAD,
        ("last_run_times", c_uint64 * 1),
        ("unknown0", c_ubyte * 16),
        ("run_count", c_uint32),
    )


class _FileInformation23(LittleEndianStructure):
    _pack_ = 1
    _fields_ = (
        *_FILE_INFORMATION_HEAD,
        ("unknown0", c_ubyte * 8),
        ("last_run_times", c_uint64 * 1),
        ("unknown1", c_ubyte * 16),
        ("run_count", c_uint32),
    )


class _FileInformation26(LittleEndianStructure):
    _pack_ = 1
    _fields_ = (
        *_FILE_INFORMATION_HEAD,
        ("unknown0", c_ubyte * 8),
        ("last_run_times", c_uint64 * 8),
        ("unknown1", c_ubyte * 16),
        ("run_count", c_uint32),
    )


class _FileInformation30Variant2(LittleEndianStructure):
    _pack_ = 1
    _fields_ = (
        *_FILE_INFORMATION_HEAD,
        ("unknown0", c_ubyte * 8),
        ("last_run_times", c_uint64 * 8),
        ("unknown1", c_ubyte * 8),
        ("run_count", c_uint32),
    )


class _VolumeEntry(LittleEndianStructure):
    _pack_ = 1
    _fields_ = (
        ("device_path_offset", c_uint32),
        ("device_path_chars", c_uint32),
        ("creation_time", c_uint64),
        ("serial_number", c_uint32),
        ("file_references_offset", c_uint32),
        ("file_references_size", c_uint32),
        ("directory_strings_offset", c_uint32),
        ("directory_strings_count", c_uint32),
    )


_FileInformation = _FileInformation17 | _FileInformation23 | _FileInformation26 | _FileInformation30Variant2


#: LZXPRESS Huffman (MS-XCA 2.2.4): each block of up to 64 KiB of output starts with a
#: table of 512 four-bit code lengths; codes are at most 15 bits long. Symbols below 256
#: are literal bytes, the rest are matches whose length field 15 continues in the byte
#: stream, first as one byte, then (at 255) as 16 or 32 bits.
_HUFFMAN_TABLE_SIZE = 256
_HUFFMAN_BLOCK_SIZE = 65536
_HUFFMAN_MAX_BITS = 15
_FIRST_MATCH_SYMBOL = 256
_LENGTH_IN_BYTE = 15
_LENGTH_IN_WORD = 255
_MIN_MATCH_LENGTH = 3

#: The largest decompressed size a MAM header may state. The Windows 11 files checked
#: stayed under 1 MiB; the limit keeps one crafted file from making a worker allocate the
#: 4 GiB the field can state (docs/design/10-normalized-schema.md「SccaPrefetchRunner」).
_MAX_DECOMPRESSED_SIZE = 64 * 1024 * 1024

#: format version -> file information struct. Each struct stops at the run count, the
#: last field a row needs: the blocks run on (68, 156, 220 or 212 bytes, per libscca's
#: format notes), and requiring bytes that are never read would turn away a file cut just
#: past what the row uses. Version 31 has the layout of version 30 variant 2.
_FILE_INFORMATION: dict[int, type[_FileInformation]] = {
    17: _FileInformation17,
    23: _FileInformation23,
    26: _FileInformation26,
    31: _FileInformation30Variant2,
}

#: Version 30 comes in two layouts, told apart by where the file metrics array starts,
#: right after the block: at 0x130 after a 220-byte block with the run count at 124
#: (variant 1), at 0x128 after a 212-byte one with it at 116 (variant 2).
_VERSION_WITH_VARIANTS = 30
_VERSION_30_LAYOUTS: dict[int, type[_FileInformation]] = {0x130: _FileInformation26, 0x128: _FileInformation30Variant2}

_VOLUME_ENTRY_STRIDES = {17: 40, 23: 104, 26: 104, 30: 96, 31: 96}


class PrefetchReadError(Exception):
    """The file does not reach the row minimum: header and file information."""


def _unpack[S: LittleEndianStructure](struct: type[S], data: bytes, *, what: str) -> S:
    """Read ``struct`` from the start of ``data``, which may run on past it.

    A buffer that ends early is refused here rather than by ctypes, which would raise a
    ValueError. The message keeps the wording raw output carried when dissect.cstruct
    raised EOFError for it (ADR-0038).
    """
    if len(data) < sizeof(struct):
        msg = f"{what} unreadable: EOFError"
        raise PrefetchReadError(msg)
    return struct.from_buffer_copy(data)


@dataclass
class VolumeInfo:
    device_path: str
    serial_number: int
    creation_time: int  # raw FILETIME
    directories: list[str] = field(default_factory=list)


@dataclass
class ParsedPrefetch:
    compressed: bool
    version: int
    file_size: int
    executable_name: str
    path_hash: int
    run_count: int
    last_run_times: list[int]  # raw FILETIMEs in file order, zero slots included
    filenames: list[str] = field(default_factory=list)
    volumes: list[VolumeInfo] = field(default_factory=list)
    #: pf_files columns that could not be read to the end (docs/design/10「読めたところまで残す」).
    incomplete: set[str] = field(default_factory=set)
    #: Where and why reading stopped, for the raw output.
    errors: list[str] = field(default_factory=list)
    #: How many whole 4096-byte pages of the decompressed content hold nothing but zeros: what a dump leaves for pages that were not in memory.
    zero_pages: int = 0


def _huffman_decoding_table(lengths: bytes) -> list[tuple[int, int]]:
    """Map every 15-bit prefix to (symbol, code length), canonical codes in MS-XCA order.

    The codes must fill the table exactly: MS-XCA 2.2.4 holds a table with room left
    over, or with too little room, to be invalid compressed data. The entries are counted
    before any is built, so lengths that would make millions of them cost nothing.
    """
    code_lengths = [length for byte in lengths for length in (byte & 0x0F, byte >> 4)]
    entries = sum(1 << (_HUFFMAN_MAX_BITS - length) for length in code_lengths if length)
    if entries != 1 << _HUFFMAN_MAX_BITS:
        msg = f"compressed data unreadable: Huffman code lengths make {entries} table entries, not {1 << _HUFFMAN_MAX_BITS}"
        raise PrefetchReadError(msg)
    table: list[tuple[int, int]] = []
    for bits in range(1, _HUFFMAN_MAX_BITS + 1):
        for symbol, length in enumerate(code_lengths):
            if length == bits:
                table.extend([(symbol, bits)] * (1 << (_HUFFMAN_MAX_BITS - bits)))
    return table


class _InputEndedError(Exception):
    """The compressed stream ran out before the output reached its stated size."""


class _HuffmanInput:
    """MS-XCA's input side: a byte cursor and the 32 bits held ahead of the next symbol."""

    def __init__(self, src: bytes) -> None:
        self._src = src
        self._position = 0
        self._bits = 0
        self._extra_bits = 0

    def read(self, count: int) -> int:
        """The next ``count`` bytes of the stream as a little-endian integer."""
        if self._position + count > len(self._src):
            raise _InputEndedError
        value = int.from_bytes(self._src[self._position : self._position + count], "little")
        self._position += count
        return value

    def start_block(self) -> list[tuple[int, int]]:
        """Read a block's code-length table and fill the bit window after it."""
        if self._position + _HUFFMAN_TABLE_SIZE > len(self._src):
            raise _InputEndedError
        table = _huffman_decoding_table(self._src[self._position : self._position + _HUFFMAN_TABLE_SIZE])
        self._position += _HUFFMAN_TABLE_SIZE
        self._bits = self.read(2) << 16 | self.read(2)
        self._extra_bits = 16
        return table

    def peek(self, count: int) -> int:
        return self._bits >> (32 - count) if count else 0

    def skip(self, count: int) -> None:
        self._bits = (self._bits << count) & 0xFFFFFFFF
        self._extra_bits -= count
        if self._extra_bits < 0:
            self._bits |= self.read(2) << -self._extra_bits
            self._extra_bits += 16


def _append_match(out: bytearray, stream: _HuffmanInput, symbol: int, size: int) -> None:
    """Decode the match ``symbol`` stands for and append the bytes it copies."""
    length, offset_bits = (symbol - _FIRST_MATCH_SYMBOL) & 0x0F, (symbol - _FIRST_MATCH_SYMBOL) >> 4
    if length == _LENGTH_IN_BYTE:
        length = stream.read(1)
        if length == _LENGTH_IN_WORD:
            length = stream.read(2) or stream.read(4)
            if length < _LENGTH_IN_BYTE:
                msg = f"compressed data unreadable: match length {length} after {len(out)} bytes"
                raise PrefetchReadError(msg)
            length -= _LENGTH_IN_BYTE
        length += _LENGTH_IN_BYTE
    length += _MIN_MATCH_LENGTH
    offset = (1 << offset_bits) | stream.peek(offset_bits)
    stream.skip(offset_bits)
    if offset > len(out) or len(out) + length > size:
        msg = f"compressed data unreadable: match outside the output after {len(out)} bytes"
        raise PrefetchReadError(msg)
    start = len(out) - offset
    if length <= offset:
        out += out[start : start + length]
    else:  # the match overlaps what it writes, so it repeats the last `offset` bytes
        out += (out[start:] * (length // offset + 1))[:length]


def _lzxpress_huffman_decompress(src: bytes, size: int) -> bytes:
    """Decode ``src`` to exactly ``size`` bytes, as MS-XCA 2.2.4 and PECmd do.

    The output size, not the end of the input, ends decoding: the window holds 32 bits
    ahead of the symbol being decoded, so the last symbols of a stream lie in bits read
    before the input ran out. A stream that ends before ``size`` bytes are decoded is
    cut, which is a failed decompression (docs/design/10「読めたところまで残す」), not a
    shorter file to read part of.
    """
    out = bytearray()
    stream = _HuffmanInput(src)
    try:
        while len(out) < size:
            table = stream.start_block()
            block_end = min(len(out) + _HUFFMAN_BLOCK_SIZE, size)
            while len(out) < block_end:
                symbol, code_length = table[stream.peek(_HUFFMAN_MAX_BITS)]
                stream.skip(code_length)
                if symbol < _FIRST_MATCH_SYMBOL:
                    out.append(symbol)
                else:
                    _append_match(out, stream, symbol, size)
    except _InputEndedError as exc:
        msg = f"compressed data ends early: decoded {len(out)} of {size} bytes"
        raise PrefetchReadError(msg) from exc
    return bytes(out)


def _decompress(data: bytes) -> tuple[bytes, bool]:
    if data[:3] != b"MAM":
        return data, False
    header = _unpack(_MamHeader, data, what="compressed header")
    if bytes(header.signature) != b"MAM\x04":
        msg = f"unsupported compressed Prefetch signature {bytes(header.signature)!r}"
        raise PrefetchReadError(msg)
    if header.decompressed_size > _MAX_DECOMPRESSED_SIZE:
        msg = f"compressed Prefetch states {header.decompressed_size} bytes decompressed, over the limit of {_MAX_DECOMPRESSED_SIZE}"
        raise PrefetchReadError(msg)
    return _lzxpress_huffman_decompress(data[sizeof(_MamHeader) :], header.decompressed_size), True


def _utf16_until_nul(raw: bytes) -> str:
    text = raw.decode("utf-16-le", errors="replace")
    return text.split("\0", 1)[0]


def _read_strings(data: bytes, offset: int, size: int) -> tuple[list[str], bool]:
    """NUL-terminated UTF-16 strings; the flag is False when the area is not whole.

    The area is whole when it lies inside the file, holds whole UTF-16 units, and ends with a terminator. A last
    string the area ends in the middle of is cut, not an element (docs/design/10).
    """
    area = data[offset : offset + size]
    complete = len(area) == size
    if len(area) % 2:
        area = area[:-1]
        complete = False
    parts = area.decode("utf-16-le", errors="replace").split("\0")
    if parts[-1]:
        complete = False
    # What follows the last terminator is empty or the cut string; either way it is not an element.
    return [part for part in parts[:-1] if part], complete


def _read_directories(data: bytes, offset: int, count: int) -> tuple[list[str], bool]:
    names: list[str] = []
    position = offset
    for _ in range(count):
        if position + 2 > len(data):
            return names, False
        chars = int.from_bytes(data[position : position + 2], "little")
        start = position + 2
        end = start + (chars + 1) * 2
        if end > len(data):
            return names, False
        names.append(data[start:end].decode("utf-16-le", errors="replace").rstrip("\0"))
        position = end
    return names, True


def _read_fixed_part(data: bytes) -> tuple[_SccaHeader, _FileInformation]:
    """Return the header and file information block, the minimum a row needs."""
    header = _unpack(_SccaHeader, data, what="header")
    if bytes(header.signature) != b"SCCA":
        msg = f"not a Prefetch file (signature {bytes(header.signature)!r})"
        raise PrefetchReadError(msg)
    if header.version not in _VOLUME_ENTRY_STRIDES:
        msg = f"unsupported Prefetch version {header.version}"
        raise PrefetchReadError(msg)
    body = data[sizeof(_SccaHeader) :]
    if header.version == _VERSION_WITH_VARIANTS:
        metrics_offset = _unpack(_FileMetricsOffset, body, what="file information").metrics_offset
        if metrics_offset not in _VERSION_30_LAYOUTS:
            # Without the layout the run count has no known place, and the row needs it.
            msg = f"unknown version 30 layout: file metrics array at {metrics_offset:#x}, not 0x130 or 0x128"
            raise PrefetchReadError(msg)
        info = _unpack(_VERSION_30_LAYOUTS[metrics_offset], body, what="file information")
    else:
        info = _unpack(_FILE_INFORMATION[header.version], body, what="file information")
    return header, info


def _read_volumes(parsed: ParsedPrefetch, data: bytes, *, offset: int, count: int) -> None:
    """Append every readable volume entry, recording in ``parsed`` what could not be read."""
    stride = _VOLUME_ENTRY_STRIDES[parsed.version]
    for index in range(count):
        start = offset + index * stride
        if start + sizeof(_VolumeEntry) > len(data):
            # The entries form a fixed-stride array, so every later one lies further out.
            # Stopping here also keeps a corrupt count from spinning through billions of
            # entries that cannot exist.
            parsed.incomplete.update(("volumes", "directories"))
            parsed.errors.append(f"volume {index}: entry runs past the end of the file")
            return
        entry = _VolumeEntry.from_buffer_copy(data, start)
        dev_start = offset + entry.device_path_offset
        dev_end = dev_start + entry.device_path_chars * 2
        if dev_end > len(data):
            parsed.incomplete.update(("volumes", "directories"))
            parsed.errors.append(f"volume {index}: device path runs past the end of the file")
            continue
        volume = VolumeInfo(
            device_path=data[dev_start:dev_end].decode("utf-16-le", errors="replace"),
            serial_number=entry.serial_number,
            creation_time=entry.creation_time,
        )
        volume.directories, complete = _read_directories(data, offset + entry.directory_strings_offset, entry.directory_strings_count)
        if not complete:
            parsed.incomplete.add("directories")
            parsed.errors.append(f"volume {index}: directory strings run past the end of the file")
        parsed.volumes.append(volume)


_PAGE_BYTES = 4096


def _zero_pages(data: bytes) -> int:
    """The number of whole 4096-byte pages of ``data`` that are all zero; a last part shorter than a page is not a memory page and is not counted."""
    zero = bytes(_PAGE_BYTES)
    return sum(1 for start in range(0, len(data) - _PAGE_BYTES + 1, _PAGE_BYTES) if data[start : start + _PAGE_BYTES] == zero)


def parse_prefetch(data: bytes) -> ParsedPrefetch:
    """Parse one ``.pf``; raise PrefetchReadError when the row minimum is not met."""
    data, compressed = _decompress(data)
    header, info = _read_fixed_part(data)

    parsed = ParsedPrefetch(
        compressed=compressed,
        version=header.version,
        file_size=header.file_size,
        executable_name=_utf16_until_nul(bytes(header.executable_name)).strip(),
        path_hash=header.path_hash,
        run_count=info.run_count,
        last_run_times=list(info.last_run_times),
        zero_pages=_zero_pages(data),
    )

    # The filename strings and the volume information are located independently, so a
    # break in one does not stop the other from being read.
    parsed.filenames, complete = _read_strings(data, info.filename_strings_offset, info.filename_strings_size)
    if not complete:
        parsed.incomplete.add("files_loaded")
        # Whether the declared area lies inside the file decides what is wrong: the file ends early, or the area itself does not end on a whole string.
        in_file = info.filename_strings_offset + info.filename_strings_size <= len(data)
        parsed.errors.append("filename strings area ends inside a string" if in_file else "filename strings run past the end of the file")
    _read_volumes(parsed, data, offset=info.volumes_offset, count=info.volumes_count)
    return parsed
