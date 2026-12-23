# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A builder for small synthetic ``$SDS`` streams (docs/design/14-quality-and-ops.md 14.12).

The hash is computed here, not by the reader under test, so a bug in the reader's hash does not make the
tests agree with it.
"""

from __future__ import annotations

import struct
import uuid

BLOCK = 0x40000

#: ACE types.
ALLOWED, DENIED, AUDIT, ALLOWED_OBJECT, ALLOWED_CALLBACK, MANDATORY_LABEL = 0x00, 0x01, 0x02, 0x05, 0x09, 0x11
#: Descriptor control bits.
DACL_PRESENT, SACL_PRESENT, SELF_RELATIVE = 0x0004, 0x0010, 0x8000


def sid(authority: int, *subauthorities: int, revision: int = 1) -> bytes:
    return bytes([revision, len(subauthorities)]) + authority.to_bytes(6, "big") + b"".join(struct.pack("<I", value) for value in subauthorities)


SYSTEM = sid(5, 18)
ADMINISTRATORS = sid(5, 32, 544)
EVERYONE = sid(1, 0)


def ace(ace_type: int, flags: int, mask: int, trustee: bytes, *, trailing: bytes = b"") -> bytes:
    body = struct.pack("<I", mask) + trustee + trailing
    return struct.pack("<BBH", ace_type, flags, 4 + len(body)) + body


def object_ace(
    ace_type: int, flags: int, mask: int, trustee: bytes, *, object_type: uuid.UUID | None = None, inherited: uuid.UUID | None = None
) -> bytes:
    present = (1 if object_type else 0) | (2 if inherited else 0)
    guids = (object_type.bytes_le if object_type else b"") + (inherited.bytes_le if inherited else b"")
    body = struct.pack("<II", mask, present) + guids + trustee
    return struct.pack("<BBH", ace_type, flags, 4 + len(body)) + body


def acl(*aces: bytes) -> bytes:
    body = b"".join(aces)
    return struct.pack("<BBHHH", 2, 0, 8 + len(body), len(aces), 0) + body


def descriptor(
    *,
    owner: bytes | None = SYSTEM,
    group: bytes | None = ADMINISTRATORS,
    dacl: bytes | None = None,
    sacl: bytes | None = None,
    control: int | None = None,
    revision: int = 1,
) -> bytes:
    """A self-relative descriptor laid out as Windows does: header, SACL, DACL, owner, group."""
    if control is None:
        control = SELF_RELATIVE | (DACL_PRESENT if dacl is not None else 0) | (SACL_PRESENT if sacl is not None else 0)
    position = 20
    offsets = {}
    parts = []
    for name, part in (("sacl", sacl), ("dacl", dacl), ("owner", owner), ("group", group)):
        offsets[name] = position if part is not None else 0
        if part is not None:
            parts.append(part)
            position += len(part)
    header = struct.pack("<BBHIIII", revision, 0, control, offsets["owner"], offsets["group"], offsets["sacl"], offsets["dacl"])
    return header + b"".join(parts)


def sds_hash(data: bytes) -> int:
    """The stored hash: for every whole dword, rotate the running value left by 3 bits and add the dword."""
    value = 0
    for position in range(0, len(data) - len(data) % 4, 4):
        (word,) = struct.unpack_from("<I", data, position)
        value = (((value << 3) & 0xFFFFFFFF) | (value >> 29)) + word & 0xFFFFFFFF
    return value


class SdsBuilder:
    """Lays entries out in primary/mirror block pairs and returns the stream."""

    def __init__(self) -> None:
        #: Primary blocks, as bytearrays; the mirror is the same bytes 0x40000 later.
        self._pair = 0
        self._cursor = 0
        self._primary = bytearray()
        self._mirror = bytearray()
        self._blocks: list[tuple[bytearray, bytearray]] = []

    def add(
        self,
        security_id: int,
        body: bytes,
        *,
        hash_value: int | None = None,
        mirror_body: bytes | None = None,
        mirror_hash: int | None = None,
        new_block: bool = False,
        fill_block: bool = False,
    ) -> int:
        """Append an entry and return its position in the stream.

        ``hash_value`` replaces the primary's hash and ``mirror_hash`` the mirror's (each is computed when None);
        ``mirror_body`` makes the mirror's descriptor differ from the primary's. ``fill_block`` pads the
        descriptor so that the entry ends exactly at the end of the block.
        """
        if new_block and self._cursor:
            self._next_pair()
        length = 20 + len(body)
        if fill_block:
            padding = BLOCK - self._cursor - length
            assert padding >= 0
            body += bytes(padding)
            length += padding
            if mirror_body is not None:
                mirror_body += bytes(BLOCK - self._cursor - 20 - len(mirror_body))
        if self._cursor + length > BLOCK:
            self._next_pair()
        position = self._pair * 2 * BLOCK + self._cursor
        self._write(self._primary, position, security_id, body, hash_value)
        other = body if mirror_body is None else mirror_body
        self._write(self._mirror, position, security_id, other, mirror_hash)
        self._cursor += (length + 15) & ~15
        if self._cursor >= BLOCK:
            self._next_pair()
        return position

    def _write(self, block: bytearray, position: int, security_id: int, body: bytes, hash_value: int | None) -> None:
        offset = position % BLOCK
        entry = struct.pack("<IIQI", sds_hash(body) if hash_value is None else hash_value, security_id, position, 20 + len(body)) + body
        block.extend(bytes(offset - len(block)))
        block[offset : offset + len(entry)] = entry

    def _next_pair(self) -> None:
        self._blocks.append((self._primary, self._mirror))
        self._primary, self._mirror = bytearray(), bytearray()
        self._pair += 1
        self._cursor = 0

    def build(self, *, with_mirror: bool = True) -> bytes:
        blocks = [*self._blocks, (self._primary, self._mirror)] if self._primary else self._blocks
        out = bytearray()
        for primary, mirror in blocks:
            out += primary.ljust(BLOCK, b"\0")
            if with_mirror:
                out += mirror.ljust(BLOCK, b"\0")
        return bytes(out)
