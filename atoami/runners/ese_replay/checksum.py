# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The checksum of a log segment (docs/design/08-runner-contract.md, ADR-0074).

A segment is a "page" of the engine: its first eight bytes hold a 64-bit checksum, and the page-flag word at offset 36 says
which of two formats it is. The new format (flag ``0x2000``) has an error-correcting code (a Hsiao code) in the upper 32 bits
and the XOR of the page's words but the first two, XORed with the segment number, in the lower; the old format has the
segment number in the upper bits and the XOR of every word but the first (the checksum) seeded with ``0x89ABCDEF`` in the lower. The engine
(``checksum/checksum_amd64.cxx`` of ``microsoft/Extensible-Storage-Engine``, ``ChecksumNewFormatSlowly``) is the specification;
the code here is written from its description. A damaged segment is not corrected: it ends the log.
"""

from __future__ import annotations

import struct

_FLAGS_OFFSET = 36
_NEW_FORMAT_FLAG = 0x2000
_OLD_SEED = 0x89ABCDEF
_MASK32 = 0xFFFFFFFF


def _parity_mask(value: int) -> int:
    """All ones when ``value`` has an odd number of bits set."""
    return _MASK32 if value.bit_count() & 1 else 0


def _ecc(words: tuple[int, ...], size: int, *, holds_checksum: bool = True) -> int:
    """The error-correcting code of a block; its first 64 bits are the checksum itself unless ``holds_checksum`` is false."""
    rows = len(words) // 4
    parity = 0
    columns = [0, 0, 0, 0]
    index = 0xFF800000
    for row in range(rows):
        t = words[4 * row : 4 * row + 4]
        if row == 0 and holds_checksum:
            t = (0, 0, t[2], t[3])
        for column in range(4):
            columns[column] ^= t[column]
        parity ^= index & _parity_mask(t[0] ^ t[1] ^ t[2] ^ t[3])
        index = (index + 0xFF800080) & _MASK32
    c0, c1, c2, c3 = columns
    parity |= 0x00400000 & _parity_mask(c0 ^ c1)
    parity |= 0x00000040 & _parity_mask(c2 ^ c3)
    r0, r1 = c0 ^ c2, c1 ^ c3
    parity |= 0x00200000 & _parity_mask(r0)
    parity |= 0x00000020 & _parity_mask(r1)
    folded = r0 ^ r1
    low = 0
    index = 0xFFFF0000
    for bit in range(32):
        if folded >> bit & 1:
            low ^= index
        index = (index + 0xFFFF0001) & _MASK32
    mask = ((size << 19) - 1) & _MASK32
    return (parity & 0xFFE0FFE0 & mask) | (low & 0x001F001F)


def segment_checksum(segment: bytes, number: int) -> int:
    """The 64-bit checksum the segment must hold in its first eight bytes if it is segment ``number`` of its log."""
    words = struct.unpack_from(f"<{len(segment) // 4}I", segment)
    flags = struct.unpack_from("<I", segment, _FLAGS_OFFSET)[0]
    xor = 0
    for word in words[2:]:
        xor ^= word
    if flags & _NEW_FORMAT_FLAG:
        return _ecc(words, len(segment)) << 32 | (xor ^ number)
    return number << 32 | (xor ^ words[1] ^ _OLD_SEED)


#: A page above this size keeps four checksums: the header's, over the first quarter of the page, and ``rgChecksum[0..2]`` of the
#: second header, over the other three quarters. The layout is the engine's (``cpage.cxx``, ``PGHDR2``) and was checked
#: against every page of a 32 KiB database the Windows engine wrote.
_LARGE_PAGE_LIMIT = 8192
_BLOCKS_OF_A_LARGE_PAGE = 4
_CHECKSUM_SLOTS_OFFSET = 40


def _later_block_checksum(block: bytes, number: int) -> int:
    """The checksum of one of the second to fourth quarters of a large page: every word counts, the page number is mixed in."""
    words = struct.unpack_from(f"<{len(block) // 4}I", block)
    xor = 0
    for word in words:
        xor ^= word
    return _ecc(words, len(block), holds_checksum=False) << 32 | (xor ^ number)


def set_page_checksum(page: bytearray, number: int) -> None:
    """Write the checksum(s) a database page must hold as page ``number``, in the format its flags name (new for a large page)."""
    if len(page) <= _LARGE_PAGE_LIMIT:
        struct.pack_into("<Q", page, 0, segment_checksum(bytes(page), number))
        return
    block = len(page) // _BLOCKS_OF_A_LARGE_PAGE
    later = [_later_block_checksum(bytes(page[index * block : (index + 1) * block]), number) for index in range(1, _BLOCKS_OF_A_LARGE_PAGE)]
    struct.pack_into("<3Q", page, _CHECKSUM_SLOTS_OFFSET, *later)  # inside the first quarter, so before its checksum
    struct.pack_into("<Q", page, 0, segment_checksum(bytes(page[:block]), number))
