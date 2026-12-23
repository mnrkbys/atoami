# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""One database page as a header and a list of lines, which replay changes and writes back.

A page holds a header, the lines (a tag per line at the end of the page, the line's bytes between the header and the tags)
and, as tag 0, the page's external header: the key prefix of a page that has one, the space information of a root page.
This module reads that layout into :class:`Page` and writes it back with the lines packed one after the other; the engine's
own page layout leaves free space between lines, which nothing that reads rows depends on. The layout is the one
dissect.database.ese reads and the Extensible Storage Engine source documents (``inc/cpage.hxx``).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

HEADER_SIZE = 40
LARGE_HEADER_EXTRA = 40
SMALL_PAGE_LIMIT = 8192

# Page flags (``CPAGE::fFlags``).
FLAG_ROOT = 0x0001
FLAG_LEAF = 0x0002
FLAG_PARENT_OF_LEAF = 0x0004
FLAG_EMPTY = 0x0008
FLAG_SPACE_TREE = 0x0020
FLAG_INDEX = 0x0040
FLAG_LONG_VALUE = 0x0080
#: Every page the engine makes from a pre-initialized one has ``NewRecordFormat`` whatever the log's flags are (``CPAGE::ConsumePreInitPage``:
#: ``fPageFlags | fPageNewRecordFormat``). ``NewChecksumFormat`` is set when the page is written; the pages ``esentutl /r`` made have it, so the
#: replay's new pages have it too, and their checksum is computed in that format.
FLAG_NEW_RECORD_FORMAT = 0x0800
FLAG_NEW_CHECKSUM_FORMAT = 0x2000
FLAGS_OF_A_NEW_PAGE = FLAG_NEW_RECORD_FORMAT | FLAG_NEW_CHECKSUM_FORMAT

# Node flags (``fND*``): the three bits above a line's 13-bit length.
NODE_VERSION = 0x01
NODE_DELETED = 0x02
NODE_COMPRESSED = 0x04

_FLAG_SHIFT = 13
_FLAG_BYTES = 2  # the bytes of a line a large page keeps the node flags in the top bits of
_LENGTH_MASK = 0x1FFF
_ITAG_COUNT_MASK = 0x0FFF
_ITAG_RESERVED_SHIFT = 12


class PageFormatError(ValueError):
    """The bytes are not a page this module can read."""


@dataclass(slots=True)
class Line:
    """A line of a page: its node flags and its bytes (the key lengths, the key suffix and the data)."""

    flags: int
    data: bytes


@dataclass(slots=True)
class Page:
    """A page: the header fields replay keeps, the external header (tag 0) and the lines (tags 1 and up)."""

    size: int
    dbtime: int = 0
    previous: int = 0
    next: int = 0
    objid: int = 0
    flags: int = 0
    #: The page's own number; large pages record it in their header.
    number: int = 0
    reserved_tags: int = 1
    external_header: bytes = b""
    lines: list[Line] = field(default_factory=list)

    @property
    def is_small(self) -> bool:
        return self.size <= SMALL_PAGE_LIMIT

    @property
    def is_leaf(self) -> bool:
        return bool(self.flags & FLAG_LEAF)

    @property
    def is_root(self) -> bool:
        return bool(self.flags & FLAG_ROOT)

    @property
    def header_size(self) -> int:
        return HEADER_SIZE if self.is_small else HEADER_SIZE + LARGE_HEADER_EXTRA

    @property
    def key_prefix(self) -> bytes:
        """The key prefix the compressed lines of a non-root page share."""
        return b"" if self.is_root else self.external_header

    @classmethod
    def parse(cls, data: bytes, number: int = 0) -> Page:
        """Read a page's bytes; raises :class:`PageFormatError` when its tags do not fit the page."""
        size = len(data)
        small = size <= SMALL_PAGE_LIMIT
        header_size = HEADER_SIZE if small else HEADER_SIZE + LARGE_HEADER_EXTRA
        dbtime, previous, next_page, objid, _free, _uncommitted, mic_free, itag_state, flags = struct.unpack_from("<QIIIHHHHI", data, 8)
        count = itag_state & _ITAG_COUNT_MASK
        reserved = (itag_state >> _ITAG_RESERVED_SHIFT) or 1
        if count < 1 or header_size + count * 4 > size or header_size + mic_free > size:
            msg = "the page's tags do not fit the page"
            raise PageFormatError(msg)
        mask = 0x1FFF if small else 0x7FFF
        entries = []
        for index in range(count):
            length, offset = struct.unpack_from("<HH", data, size - 4 * (index + 1))
            entries.append((length & mask, offset, offset & mask))
        lines = []
        for length, raw_offset, offset in entries[1:]:
            start = header_size + offset
            if start + length > size:
                msg = "a line leaves the page"
                raise PageFormatError(msg)
            body = bytearray(data[start : start + length])
            if small:
                flag_bits = raw_offset >> _FLAG_SHIFT
            else:
                flag_bits = (body[1] >> 5) if len(body) >= _FLAG_BYTES else 0
                if len(body) >= _FLAG_BYTES:
                    body[1] &= 0x1F
            lines.append(Line(flag_bits, bytes(body)))
        ext_length, _, ext_offset = entries[0]
        external = bytes(data[header_size + ext_offset : header_size + ext_offset + ext_length])
        page_number = struct.unpack_from("<I", data, HEADER_SIZE + 24)[0] if not small else number
        return cls(
            size=size,
            dbtime=dbtime,
            previous=previous,
            next=next_page,
            objid=objid,
            flags=flags,
            number=page_number or number,
            reserved_tags=reserved,
            external_header=external,
            lines=lines,
        )

    def serialize(self) -> bytes:
        """The page's bytes with the lines packed after the external header; the checksum field is left zero."""
        small = self.is_small
        header_size = self.header_size
        out = bytearray(self.size)
        cursor = 0
        tags: list[tuple[int, int]] = []
        out[header_size : header_size + len(self.external_header)] = self.external_header
        tags.append((len(self.external_header), cursor))
        cursor += len(self.external_header)
        for line in self.lines:
            body = bytearray(line.data)
            if not small and len(body) >= _FLAG_BYTES:
                body[1] = (body[1] & 0x1F) | (line.flags << 5)
            out[header_size + cursor : header_size + cursor + len(body)] = body
            tags.append((len(body), cursor))
            cursor += len(body)
        if header_size + cursor + 4 * len(tags) > self.size:
            msg = "the lines do not fit the page"
            raise PageFormatError(msg)
        for index, (length, offset) in enumerate(tags):
            stored_offset = offset | ((self.lines[index - 1].flags << _FLAG_SHIFT) if small and index else 0)
            struct.pack_into("<HH", out, self.size - 4 * (index + 1), length, stored_offset)
        free = self.size - header_size - cursor - 4 * len(tags)
        itag_state = (len(tags) & _ITAG_COUNT_MASK) | (self.reserved_tags << _ITAG_RESERVED_SHIFT if self.reserved_tags > 1 else 0)
        struct.pack_into("<QIIIHHHHI", out, 8, self.dbtime, self.previous, self.next, self.objid, free, 0, cursor, itag_state, self.flags)
        if not small:
            struct.pack_into("<I", out, HEADER_SIZE + 24, self.number)
        return bytes(out)
