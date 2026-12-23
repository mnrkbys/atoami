# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The decisions of ``pe_headers``: what a PE header is and how a module is laid out, as pure functions over a ``read_at`` function.

This file is the one source of those decisions for two programs that cannot import this package: the Volatility plugin ``pe_headers.PEHeaders``
(which runs in Volatility's environment) and the MemProcFS driver's ``pe-headers`` (which runs in the ``memprocfs`` venv). Both load it by its path, so
it uses the standard library only and imports nothing of this package (docs/mcp/06-evidence-access.md「対象とするプラグインと引数」, ADR-0166, ADR-0218).

``read_at(offset, length)`` gives the ``length`` bytes at ``offset`` from the start of the region, or ``None`` when any of them is not in memory or lies
past the region's end.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

#: ``e_lfanew`` must be below this to count: it keeps a stray ``MZ`` followed by noise from pointing anywhere (06章).
MAX_LFANEW = 4096
#: The PE format's own limit on the number of sections.
MAX_SECTIONS = 96
#: How much of the range between ``raw0`` and ``va0`` the layout test reads.
LAYOUT_PROBE_BYTES = 512
#: The size of one section header, and the offsets inside the headers this file reads.
SECTION_HEADER_SIZE = 40
_PE32_MAGIC, _PE32_PLUS_MAGIC = 0x10B, 0x20B
_DOS_HEADER_SIZE = 0x40
#: The signature and the file header, which the optional header follows.
_NT_FILE_HEADER_END = 24
_MIN_OPTIONAL_HEADER = 60
_SIZE_OF_IMAGE_AT = 56
_IMAGE_FILE_DLL = 0x2000
_CLR_DIRECTORY_INDEX = 14
#: How much of a region is read at a time while looking for ``MZ``.
SCAN_CHUNK = 1 << 20


@dataclass(frozen=True, slots=True)
class PEHeader:
    """What the headers of one module say."""

    machine: int
    is_dll: bool
    is_dotnet: bool
    size_of_image: int
    #: The largest ``PointerToRawData + SizeOfRawData`` of the sections that have contents: where the file layout ends; ``None`` when
    #: the table cannot be read or no section has contents (06章 ``file_layout_size``).
    file_layout_size: int | None
    time_date_stamp: int
    #: Where the section table starts (from the header's first byte) and how many sections it has.
    section_table: int
    number_of_sections: int


def parse_header(read_at: Callable[[int, int], bytes | None], position: int) -> PEHeader | None:
    """The PE header at ``position`` of the region, or ``None`` when there is none or it is cut off by the region or the memory.

    A header is ``MZ``, an ``e_lfanew`` below :data:`MAX_LFANEW` that points at ``PE\\0\\0``, and an optional header whose
    magic is ``0x10b`` (PE32) or ``0x20b`` (PE32+). The file header and the whole optional header must be readable.
    """
    e_lfanew = _e_lfanew(read_at, position)
    nt = None if e_lfanew is None else read_at(position + e_lfanew, _NT_FILE_HEADER_END)
    if e_lfanew is None or nt is None or nt[:4] != b"PE\0\0":
        return None
    machine, number_of_sections, time_date_stamp, _symbols, _count, optional_size, characteristics = struct.unpack_from("<HHIIIHH", nt, 4)
    # An optional header too short to hold SizeOfImage is not one a loader accepts.
    optional = read_at(position + e_lfanew + _NT_FILE_HEADER_END, optional_size) if optional_size >= _MIN_OPTIONAL_HEADER else None
    if optional is None or struct.unpack_from("<H", optional, 0)[0] not in (_PE32_MAGIC, _PE32_PLUS_MAGIC):
        return None
    directories_at = 96 if struct.unpack_from("<H", optional, 0)[0] == _PE32_MAGIC else 112
    return PEHeader(
        machine=machine,
        is_dll=bool(characteristics & _IMAGE_FILE_DLL),
        is_dotnet=_has_clr_directory(optional, directories_at),
        size_of_image=struct.unpack_from("<I", optional, _SIZE_OF_IMAGE_AT)[0],
        file_layout_size=_file_layout_size(read_at, position, e_lfanew + _NT_FILE_HEADER_END + optional_size, number_of_sections),
        time_date_stamp=time_date_stamp,
        section_table=e_lfanew + _NT_FILE_HEADER_END + optional_size,
        number_of_sections=number_of_sections,
    )


def _file_layout_size(read_at: Callable[[int, int], bytes | None], position: int, table_at: int, count: int) -> int | None:
    """Where the sections' contents end in the file: the largest ``PointerToRawData + SizeOfRawData`` of those that have both (06章)."""
    table = None if count == 0 or count > MAX_SECTIONS else read_at(position + table_at, count * SECTION_HEADER_SIZE)
    if table is None:
        return None
    ends = []
    for index in range(count):
        raw_size, raw_pointer = struct.unpack_from("<II", table, index * SECTION_HEADER_SIZE + 16)
        if raw_size > 0 and raw_pointer > 0:
            ends.append(raw_pointer + raw_size)
    return max(ends, default=None)


def _e_lfanew(read_at: Callable[[int, int], bytes | None], position: int) -> int | None:
    """``e_lfanew`` of the DOS header at ``position``, or ``None`` when it is no ``MZ`` header or points too far."""
    dos = read_at(position, _DOS_HEADER_SIZE)
    if dos is None or dos[:2] != b"MZ":
        return None
    (e_lfanew,) = struct.unpack_from("<I", dos, 0x3C)
    return e_lfanew if e_lfanew < MAX_LFANEW else None


def _has_clr_directory(optional: bytes, directories_at: int) -> bool:
    """Whether the 15th data directory (the CLR header) is present and not empty."""
    count_at = directories_at - 4
    if len(optional) < count_at + 4:
        return False
    (count,) = struct.unpack_from("<I", optional, count_at)
    entry = directories_at + _CLR_DIRECTORY_INDEX * 8
    if count <= _CLR_DIRECTORY_INDEX or len(optional) < entry + 8:
        return False
    rva, size = struct.unpack_from("<II", optional, entry)
    return rva != 0 and size != 0


def layout_of(header: PEHeader, read_at: Callable[[int, int], bytes | None], position: int) -> str:
    """``file``, ``image``, ``same`` or ``unknown``: where the sections' contents lie relative to the header (06章 ``layout``).

    Decided from one fact. Of the sections that have both a ``SizeOfRawData`` and a ``PointerToRawData``, ``raw0`` is the
    smallest ``PointerToRawData`` and ``va0`` the smallest ``VirtualAddress``; the first of these that applies is the answer:
    nothing usable (an unreadable table, 0 or more than 96 sections, no such section, ``raw0`` above ``va0``) is ``unknown``;
    ``raw0 == va0`` is ``same``; a range between them that cannot be read is ``unknown``; a non-zero byte in it is ``file`` (the
    layout of the file on disk) and all zero is ``image`` (expanded to the layout in memory). It is a hint for choosing the
    extraction, not a verdict that the PE is sound.
    """
    origins = _section_origins(header, read_at, position)
    if origins is None:
        return "unknown"
    raw0, va0 = origins
    if raw0 == va0:
        return "same"
    probe = read_at(position + raw0, min(LAYOUT_PROBE_BYTES, va0 - raw0))
    if probe is None:
        return "unknown"
    return "file" if any(probe) else "image"


def _section_origins(header: PEHeader, read_at: Callable[[int, int], bytes | None], position: int) -> tuple[int, int] | None:
    """``(raw0, va0)`` of the sections that have contents, or ``None`` when they cannot be told or ``raw0`` is above ``va0``."""
    count = header.number_of_sections
    table = None if count == 0 or count > MAX_SECTIONS else read_at(position + header.section_table, count * SECTION_HEADER_SIZE)
    if table is None:
        return None
    sections = []
    for index in range(count):
        virtual_address, raw_size, raw_pointer = struct.unpack_from("<III", table, index * SECTION_HEADER_SIZE + 12)
        if raw_size > 0 and raw_pointer > 0:
            sections.append((virtual_address, raw_pointer))
    if not sections:
        return None
    va0 = min(virtual_address for virtual_address, _pointer in sections)
    raw0 = min(raw_pointer for _address, raw_pointer in sections)
    return (raw0, va0) if raw0 <= va0 else None


def find_headers(read_at: Callable[[int, int], bytes | None], readable: list[tuple[int, int]]) -> Iterator[tuple[int, PEHeader, str]]:
    """``(offset, header, layout)`` of every PE header in a region, in order of offset.

    ``readable`` are the ``(offset, length)`` stretches of the region that are in memory; the rest is never read. ``MZ`` is
    looked for in each stretch, so a header in the middle of a region is found as well as one at its start.
    """
    for start, length in readable:
        offset = start
        end = start + length
        while offset < end:
            size = min(SCAN_CHUNK, end - offset)
            # One byte past the chunk, so that an ``MZ`` that straddles two chunks is seen once, by the first.
            data = read_at(offset, min(size + 1, end - offset))
            if data is None:
                offset += size
                continue
            at = data.find(b"MZ")
            while at != -1 and at < size:
                header = parse_header(read_at, offset + at)
                if header is not None:
                    yield offset + at, header, layout_of(header, read_at, offset + at)
                at = data.find(b"MZ", at + 1)
            offset += size
