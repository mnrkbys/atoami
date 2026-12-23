# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Compressed memory images, expanded as they are read (docs/design/08-runner-contract.md「圧縮されたメモリイメージの展開」, ADR-0227).

:func:`container_of` says which scanned file is one, and :func:`open_expansion` gives its physical page map and then its bytes,
range by range, without writing anything. Whatever cannot be expanded is an :class:`ExpandError`: there is no fall back to
reading the file as it is, and nothing unreadable is replaced by zeros here.
"""

from __future__ import annotations

import struct
import zlib
from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import IO, TYPE_CHECKING

from dissect.util.compression import lzo, snappy
from dissect.util.hash import crc32c

from atoami.runners.memory.inputs import HIBERFIL_NAME, HIBERNATION_SIGNATURES, scanned_files

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

KDUMP = "kdump"
AVML = "avml"
HIBERNATION = "hibernation"

_FLATTENED_SIGNATURE = b"makedumpfile"
_KDUMP_SIGNATURE = b"KDUMP   "
_AVML_SIGNATURE = b"AVML"
#: What the main image starts with, by format.
_SIGNATURES: tuple[tuple[tuple[bytes, ...], str], ...] = (
    ((_FLATTENED_SIGNATURE, _KDUMP_SIGNATURE), KDUMP),
    ((_AVML_SIGNATURE,), AVML),
    (HIBERNATION_SIGNATURES, HIBERNATION),
)


class ExpandError(ValueError):
    """A compressed image that cannot be expanded: damaged, cut short or of a variant that is not read."""


@dataclass(frozen=True, slots=True)
class Expansion:
    """The physical ranges of an image, ascending and apart from each other, and the bytes of those ranges in that order."""

    #: ``(physical address, length)``.
    ranges: list[tuple[int, int]]
    chunks: Callable[[], Iterator[bytes]]


def container_of(path: Path, *, image: Path, swap_files: Mapping[str, str] | None = None, read_from: Path | None = None) -> str | None:
    """The format ``path`` is expanded from, or ``None`` when it is read as it is.

    Only the main image and ``hiberfil.sys`` are looked at. A file ``metadata.swap_files`` names is a page file whatever it is.
    ``read_from`` is where the image's signature is read, for a caller that resolves the file inside the artifact first.
    """
    if path.name.lower() in {name.lower() for name in (swap_files or {}).values()}:
        return None
    if path.name.lower() == HIBERFIL_NAME:
        return HIBERNATION
    if path != image:
        return None
    with (read_from or path).open("rb") as handle:
        head = handle.read(16)
    return next((container for signatures, container in _SIGNATURES if head.startswith(signatures)), None)


def expanded_files(root: Path, *, resolve: Callable[[Path], Path], swap_files: Mapping[str, str] | None = None) -> tuple[str, frozenset[str]]:
    """The main image of a ``memory_dir`` and the scanned files that are expanded, as paths relative to it.

    A position in one of these is a physical address, not a place in the file, so no owner lookup takes it (ADR-0227).
    ``resolve`` gives where the main image, the one file opened here, really is, refusing one outside the artifact.
    """
    scanned = scanned_files(root, swap_files=swap_files)
    image = scanned[0]
    expanded = frozenset(
        path.relative_to(root).as_posix()
        for path in scanned
        if container_of(path, image=image, swap_files=swap_files, read_from=resolve(path) if path == image else None)
    )
    return image.relative_to(root).as_posix(), expanded


@contextmanager
def open_expansion(path: Path, container: str, *, check: Callable[[], None] = lambda: None) -> Iterator[Expansion]:
    """The expansion of a ``kdump`` or ``avml`` file (a hibernation file is read by LeechCore, in the ``memprocfs`` venv).

    ``check`` is called over and over while the map is worked out; what it raises (a cancellation, a deadline) comes out as it is.
    """
    with path.open("rb") as handle:
        yield _kdump(handle, check) if container == KDUMP else _avml(handle, check)


def merged_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Adjacent ranges joined; a map that is empty, overlaps or goes back is refused."""
    merged: list[tuple[int, int]] = []
    for start, length in ranges:
        if length <= 0:
            msg = f"an empty range at physical address {start:#x}"
            raise ExpandError(msg)
        if merged:
            previous, size = merged[-1]
            if start < previous + size:
                msg = f"the ranges overlap or are out of order at physical address {start:#x}"
                raise ExpandError(msg)
            if start == previous + size:
                merged[-1] = (previous, size + length)
                continue
        merged.append((start, length))
    if not merged:
        msg = "the image holds no memory"
        raise ExpandError(msg)
    return merged


def _exactly(handle: IO[bytes], offset: int, length: int) -> bytes:
    handle.seek(offset)
    data = handle.read(length)
    if len(data) != length:
        msg = f"the file is cut short: {length} bytes were expected at offset {offset}"
        raise ExpandError(msg)
    return data


# ---------------------------------------------------------------------------
# kdump (makedumpfile's diskdump format, flattened or not)
# ---------------------------------------------------------------------------

_FLAT_HEADER_SIZE = 4096
_FLAT_RECORD = struct.Struct(">qq")
#: ``block_size``, ``sub_hdr_size``, ``bitmap_blocks``, ``max_mapnr`` of the main header, and ``status`` just before them. The
#: offset of ``status`` depends on the size of the header's ``timeval``: 64-bit and 32-bit writers.
_MAIN_FIELDS = struct.Struct("<IiiII")
_STATUS_OFFSETS = (424, 412)
#: ``split`` in the sub header, and ``max_mapnr_64`` (header version 6 on), as a 64-bit writer lays them out.
_SPLIT_OFFSET = {424: 12, 412: 8}
_MAX_MAPNR_64_OFFSET = 96
_MAX_MAPNR_64_VERSION = 6
_STATUS_INCOMPLETE = 0x8
_PAGE_DESCRIPTOR = struct.Struct("<qIIQ")
_PAGE_ZLIB = 0x1
_PAGE_LZO = 0x2
_PAGE_SIZES = (4096, 8192, 16384, 65536)
#: How many page descriptors are read at a time.
_DESCRIPTOR_BATCH = 4096
#: How many bytes of a bitmap are scanned between two checks.
_CHECK_EVERY = 4096


class _Flattened:
    """The file a flattened (``makedumpfile``) stream describes: records of where their bytes belong."""

    def __init__(self, handle: IO[bytes], check: Callable[[], None]) -> None:
        self._handle = handle
        records: list[tuple[int, int, int]] = []
        position = _FLAT_HEADER_SIZE
        while True:
            check()
            offset, size = _FLAT_RECORD.unpack(_exactly(handle, position, _FLAT_RECORD.size))
            if offset == -1 and size == -1:
                break
            if offset < 0 or size <= 0:
                msg = f"a malformed record at offset {position} of the flattened dump"
                raise ExpandError(msg)
            records.append((offset, size, position + _FLAT_RECORD.size))
            position += _FLAT_RECORD.size + size
        # A later record of the same place replaces an earlier one, as writing them out in order would.
        latest = {offset: (offset, size, source) for offset, size, source in records}
        self._records = sorted(latest.values())
        self._starts = [record[0] for record in self._records]
        #: One past the last byte any record holds.
        self.end = max((offset + size for offset, size, _ in self._records), default=0)

    def read(self, offset: int, length: int) -> bytes:
        pieces: list[bytes] = []
        while length:
            index = bisect_right(self._starts, offset) - 1
            start, size, source = self._records[index] if index >= 0 else (0, 0, 0)
            if not start <= offset < start + size:
                msg = f"the flattened dump has no data for offset {offset}"
                raise ExpandError(msg)
            take = min(length, start + size - offset)
            pieces.append(_exactly(self._handle, source + offset - start, take))
            offset += take
            length -= take
        return b"".join(pieces)


@dataclass(frozen=True, slots=True)
class _KdumpHeader:
    block_size: int
    sub_blocks: int
    bitmap_blocks: int
    #: One past the last page frame.
    frames: int


def _kdump_header(read: Callable[[int, int], bytes]) -> _KdumpHeader:
    head = read(0, 464)
    if not head.startswith(_KDUMP_SIGNATURE):
        msg = "no KDUMP header"
        raise ExpandError(msg)
    version = struct.unpack_from("<i", head, 8)[0]
    for status_offset in _STATUS_OFFSETS:
        status, block_size, sub_blocks, bitmap_blocks, max_mapnr = _MAIN_FIELDS.unpack_from(head, status_offset)
        if block_size in _PAGE_SIZES:
            break
    else:
        msg = "the header names no page size that is read"
        raise ExpandError(msg)
    if status & _STATUS_INCOMPLETE:
        msg = "the dump is marked incomplete"
        raise ExpandError(msg)
    if sub_blocks < 1 or bitmap_blocks < 2:  # noqa: PLR2004 -- the sub header, and the two bitmaps
        msg = "the header names no sub header or bitmaps"
        raise ExpandError(msg)
    sub = read(block_size, _MAX_MAPNR_64_OFFSET + 8)
    if struct.unpack_from("<i", sub, _SPLIT_OFFSET[status_offset])[0]:
        msg = "a split dump is not read"
        raise ExpandError(msg)
    if version >= _MAX_MAPNR_64_VERSION and status_offset == _STATUS_OFFSETS[0]:
        max_mapnr = struct.unpack_from("<Q", sub, _MAX_MAPNR_64_OFFSET)[0] or max_mapnr
    return _KdumpHeader(block_size, sub_blocks, bitmap_blocks, max_mapnr)


def _kdump(handle: IO[bytes], check: Callable[[], None]) -> Expansion:
    handle.seek(0)
    if handle.read(len(_FLATTENED_SIGNATURE)) == _FLATTENED_SIGNATURE:
        flattened = _Flattened(handle, check)
        read: Callable[[int, int], bytes] = flattened.read
        available = flattened.end
    else:
        available = handle.seek(0, 2)

        def read(offset: int, length: int) -> bytes:
            return _exactly(handle, offset, length)

    header = _kdump_header(read)
    block_size, sub_blocks, bitmap_blocks, max_mapnr = header.block_size, header.sub_blocks, header.bitmap_blocks, header.frames

    # The second bitmap says which page frames the dump holds; their descriptors follow both bitmaps, in frame order.
    bitmap_bytes = bitmap_blocks // 2 * block_size
    if max_mapnr > bitmap_bytes * 8:
        msg = f"the bitmaps are too small for {max_mapnr} page frames"
        raise ExpandError(msg)
    first_bitmap = (1 + sub_blocks) * block_size
    # The header sizes the bitmaps, so they are held against what is there before anything of that size is asked for.
    if first_bitmap + 2 * bitmap_bytes > available:
        msg = f"the file is cut short: its header places the bitmaps up to offset {first_bitmap + 2 * bitmap_bytes}, past its end"
        raise ExpandError(msg)
    bitmap = read(first_bitmap + bitmap_bytes, (max_mapnr + 7) // 8)
    runs = _frame_runs(bitmap, max_mapnr, check)
    ranges = merged_ranges([(first * block_size, count * block_size) for first, count in runs])
    descriptors = first_bitmap + bitmap_blocks * block_size
    pages = sum(count for _, count in runs)

    def chunks() -> Iterator[bytes]:
        for batch_start in range(0, pages, _DESCRIPTOR_BATCH):
            count = min(_DESCRIPTOR_BATCH, pages - batch_start)
            table = read(descriptors + batch_start * _PAGE_DESCRIPTOR.size, count * _PAGE_DESCRIPTOR.size)
            yield b"".join(_page(read, block_size, *entry) for entry in _PAGE_DESCRIPTOR.iter_unpack(table))

    return Expansion(ranges, chunks)


def _frame_runs(bitmap: bytes, frames: int, check: Callable[[], None]) -> list[tuple[int, int]]:
    """``(first frame, count)`` of each run of set bits."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for index, value in enumerate(bitmap):
        if index % _CHECK_EVERY == 0:
            check()
        if (value == 0xFF and start is not None) or (value == 0 and start is None):  # noqa: PLR2004 -- a byte of set bits
            continue
        for bit in range(8):
            frame = index * 8 + bit
            if frame < frames and value >> bit & 1:
                if start is None:
                    start = frame
            elif start is not None:
                runs.append((start, frame - start))
                start = None
    if start is not None:
        runs.append((start, frames - start))
    return runs


def _page(read: Callable[[int, int], bytes], block_size: int, offset: int, size: int, flags: int, _page_flags: int) -> bytes:
    if offset <= 0 or not 0 < size <= block_size:
        msg = "a page descriptor names no data (the dump was not written whole)"
        raise ExpandError(msg)
    data = read(offset, size)
    if flags not in (0, _PAGE_ZLIB, _PAGE_LZO):
        msg = f"pages compressed in a way that is not read (flags {flags:#x}; zlib and LZO are)"
        raise ExpandError(msg)
    ended = True
    try:
        if flags == _PAGE_ZLIB:
            # Never more than a page is made, whatever the data claims to hold.
            decoder = zlib.decompressobj()
            data = decoder.decompress(data, block_size + 1)
            ended = decoder.eof
        elif flags == _PAGE_LZO:
            data = lzo.decompress(data, False, block_size)  # noqa: FBT003 -- the signature of the native and the Python decoder
    except Exception as exc:  # the decoders raise types of their own
        msg = f"a page does not decompress: {exc}"
        raise ExpandError(msg) from exc
    if not ended:
        msg = f"a page does not end within {block_size} bytes of output"
        raise ExpandError(msg)
    if len(data) != block_size:
        msg = f"a page is {len(data)} bytes where {block_size} were expected"
        raise ExpandError(msg)
    return data


# ---------------------------------------------------------------------------
# AVML's compressed format (version 2)
# ---------------------------------------------------------------------------

#: magic, version, first address, last address (inclusive), padding.
_AVML_HEADER = struct.Struct("<4sIQQQ")
_AVML_VERSION = 2
_AVML_TRAILER = struct.Struct("<Q")
_CHUNK_COMPRESSED = 0x00
_CHUNK_UNCOMPRESSED = 0x01
_CHUNK_FIRST_SKIPPABLE = 0x80
_CHUNK_STREAM_IDENTIFIER = 0xFF
_STREAM_IDENTIFIER = b"sNaPpY"
_CRC_SIZE = 4
#: The most one data chunk of the framing format expands to.
_MAX_CHUNK_OUTPUT = 65536
_CRC_MASK_DELTA = 0xA282EAD8


def _masked_crc(data: bytes) -> int:
    """The CRC-32C of a chunk's data as the framing format stores it."""
    crc = crc32c.crc32c(data)
    return (((crc >> 15) | (crc << 17)) + _CRC_MASK_DELTA) & 0xFFFFFFFF


@dataclass(frozen=True, slots=True)
class _Frame:
    """One data chunk of the snappy framing format: where its payload is, and what it expands to."""

    offset: int
    size: int
    compressed: bool
    length: int
    #: The masked CRC-32C of what it expands to.
    crc: int


def _preamble_length(data: bytes) -> int:
    """The uncompressed length a snappy block starts with (a little-endian base-128 number)."""
    value = 0
    for index, byte in enumerate(data[:5]):
        value |= (byte & 0x7F) << (7 * index)
        if not byte & 0x80:
            return value
    msg = "a snappy block names no length"
    raise ExpandError(msg)


def _avml_block(handle: IO[bytes], position: int, length: int, check: Callable[[], None]) -> tuple[list[_Frame], int]:
    """The data chunks of the stream at ``position`` that expands to ``length`` bytes, and where the stream ends."""
    frames: list[_Frame] = []
    expanded = 0
    identified = False
    while expanded < length:
        check()
        header = _exactly(handle, position, 4)
        kind, size = header[0], int.from_bytes(header[1:], "little")
        body = position + 4
        if kind in (_CHUNK_COMPRESSED, _CHUNK_UNCOMPRESSED):
            if not identified:
                msg = f"a snappy data chunk before the stream identifier at offset {position}"
                raise ExpandError(msg)
            if size <= _CRC_SIZE:
                msg = f"an empty snappy chunk at offset {position}"
                raise ExpandError(msg)
            compressed = kind == _CHUNK_COMPRESSED
            data_size = size - _CRC_SIZE
            produced = _preamble_length(_exactly(handle, body + _CRC_SIZE, min(5, data_size))) if compressed else data_size
            if produced > _MAX_CHUNK_OUTPUT:
                msg = f"a snappy chunk of {produced} bytes at offset {position}; one holds at most {_MAX_CHUNK_OUTPUT}"
                raise ExpandError(msg)
            crc = int.from_bytes(_exactly(handle, body, _CRC_SIZE), "little")
            frames.append(_Frame(body + _CRC_SIZE, data_size, compressed, produced, crc))
            expanded += produced
        elif kind == _CHUNK_STREAM_IDENTIFIER:
            if _exactly(handle, body, size) != _STREAM_IDENTIFIER:
                msg = f"not a snappy stream at offset {position}"
                raise ExpandError(msg)
            identified = True
        elif kind < _CHUNK_FIRST_SKIPPABLE:
            msg = f"a snappy chunk of type {kind:#x}, which may not be skipped, at offset {position}"
            raise ExpandError(msg)
        position = body + size
    if expanded != length:
        msg = f"a block expands to {expanded} bytes where its header says {length}"
        raise ExpandError(msg)
    return frames, position


def _frame_data(handle: IO[bytes], frames: list[_Frame]) -> Iterator[bytes]:
    for frame in frames:
        data = _exactly(handle, frame.offset, frame.size)
        if frame.compressed:
            try:
                data = snappy.decompress(data)
            except Exception as exc:  # the decoder raises whatever a damaged block leads it to
                msg = f"a snappy block at offset {frame.offset} does not decompress: {exc}"
                raise ExpandError(msg) from exc
        if len(data) != frame.length:
            msg = f"the snappy block at offset {frame.offset} is {len(data)} bytes where {frame.length} were expected"
            raise ExpandError(msg)
        if _masked_crc(data) != frame.crc:
            msg = f"the snappy chunk at offset {frame.offset} does not match its CRC-32C"
            raise ExpandError(msg)
        yield data


def _avml(handle: IO[bytes], check: Callable[[], None]) -> Expansion:
    end_of_file = handle.seek(0, 2)
    blocks: list[tuple[int, int]] = []
    frames: list[_Frame] = []
    position = 0
    while position < end_of_file:
        magic, version, first, last, _padding = _AVML_HEADER.unpack(_exactly(handle, position, _AVML_HEADER.size))
        if magic != _AVML_SIGNATURE or version != _AVML_VERSION:
            msg = f"not an AVML version {_AVML_VERSION} header at offset {position} (version {version})"
            raise ExpandError(msg)
        if last < first:
            msg = f"a header at offset {position} ends before it starts"
            raise ExpandError(msg)
        stream = position + _AVML_HEADER.size
        found, after = _avml_block(handle, stream, last - first + 1, check)
        # The trailer holds the size of the compressed stream.
        (declared,) = _AVML_TRAILER.unpack(_exactly(handle, after, _AVML_TRAILER.size))
        if declared != after - stream:
            msg = f"the block at offset {position} is {after - stream} bytes where its trailer says {declared}"
            raise ExpandError(msg)
        blocks.append((first, last - first + 1))
        frames.extend(found)
        position = after + _AVML_TRAILER.size

    return Expansion(merged_ranges(blocks), partial(_frame_data, handle, frames))
