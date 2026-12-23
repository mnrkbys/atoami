# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Builders for synthetic ``$MFT`` and ``$J`` files used by the path-map tests.

FILE records here carry a real update sequence array (the last two bytes of every sector are
replaced on disk), because the reader has to undo it before it can read an attribute that
crosses a sector end.
"""

from __future__ import annotations

import struct

from tests.synthetic_logfile import attributes_offset, file_name_attribute

RECORD_SIZE = 1024
SECTOR = 512
USA_OFFSET = 0x30
ENTRY_NUMBER_OFFSET = 0x2C


def mft_record(
    sequence: int,
    *names: str | tuple[str, int],
    parent: tuple[int, int] = (5, 5),
    directory: bool = True,
    in_use: bool = True,
    base: tuple[int, int] | None = None,
    broken_usa: bool = False,
    record_size: int = RECORD_SIZE,
    tail: bytes = b"",
    lsn: int = 0,
) -> bytes:
    """One FILE record. ``base`` makes it an extension record of ``(entry, sequence)``; ``tail`` is attributes after the names.

    ``lsn`` is the ``$LogFile`` LSN of the last operation written to the record.
    """
    attributes = b""
    for item in names:
        name, namespace = (item, 1) if isinstance(item, str) else item
        attributes += file_name_attribute(name, parent=parent, namespace=namespace)
    attributes += tail
    attributes += struct.pack("<I", 0xFFFFFFFF)
    flags = (1 if in_use else 0) | (2 if directory else 0)
    record = bytearray(record_size)
    record[0:4] = b"FILE"
    usa_count = record_size // SECTOR + 1
    first_attribute = attributes_offset(record_size, USA_OFFSET)
    struct.pack_into("<HH", record, 4, USA_OFFSET, usa_count)
    struct.pack_into("<Q", record, 0x08, lsn)
    struct.pack_into("<H", record, 0x10, sequence)
    struct.pack_into("<H", record, 0x12, 1)
    struct.pack_into("<HHII", record, 0x14, first_attribute, flags, first_attribute + len(attributes), record_size)
    if base is not None:
        struct.pack_into("<Q", record, 0x20, base[0] | (base[1] << 48))
    record[first_attribute : first_attribute + len(attributes)] = attributes
    usn = b"\x01\x00"
    record[USA_OFFSET : USA_OFFSET + 2] = usn
    for index in range(1, usa_count):
        end = index * SECTOR - 2
        record[USA_OFFSET + 2 * index : USA_OFFSET + 2 * index + 2] = record[end : end + 2]
        record[end : end + 2] = b"\x77\x77" if broken_usa else usn
    return bytes(record)


def mft_image(records: dict[int, bytes], *, record_size: int = RECORD_SIZE) -> bytes:
    """A ``$MFT`` holding the given records at their entry numbers (other entries are zeros).

    Entry 0 describes the file itself, as a real ``$MFT`` does, so the record size can be read back.
    """
    size = (max(records) + 1) * record_size
    image = bytearray(size)
    for entry, record in records.items():
        image[entry * record_size : (entry + 1) * record_size] = record
        # NTFS 3.1 headers repeat their own entry number; readers use it to catch a wrong cluster-to-entry conversion.
        struct.pack_into("<I", image, entry * record_size + ENTRY_NUMBER_OFFSET, entry)
    if 0 not in records:
        image[0:record_size] = mft_record(1, "$MFT", directory=False, record_size=record_size)
    return bytes(image)


def usn_record(
    usn: int,
    entry: int,
    sequence: int,
    name: str,
    *,
    parent: tuple[int, int] = (5, 5),
    directory: bool = False,
    version: int = 2,
    reason: int = 0x100,
    timestamp: int = 0x01D0000000000000,
    security_id: int = 0,
    source_info: int = 0,
    attributes: int | None = None,
    extents: tuple[tuple[int, int], ...] = ((0, 16384),),
    remaining_extents: int = 0,
) -> bytes:
    """A ``USN_RECORD_V2``, ``V3`` or ``V4``; a V4 ignores the name, time, attributes and security ID and carries ``extents``."""
    encoded = name.encode("utf-16-le")
    if attributes is None:
        attributes = 0x10 if directory else 0x20
    file_ref = entry | (sequence << 48)
    parent_ref = parent[0] | (parent[1] << 48)
    if version == 2:  # noqa: PLR2004
        length = (60 + len(encoded) + 7) & ~7
        return struct.pack(
            "<IHHQQQQIIIIHH", length, 2, 0, file_ref, parent_ref, usn, timestamp, reason, source_info, security_id, attributes, len(encoded), 60
        ) + encoded.ljust(length - 60, b"\0")
    if version == 3:  # noqa: PLR2004
        length = (76 + len(encoded) + 7) & ~7
        return struct.pack(
            "<IHH16s16sQQIIIIHH",
            length,
            3,
            0,
            struct.pack("<QQ", file_ref, 0),
            struct.pack("<QQ", parent_ref, 0),
            usn,
            timestamp,
            reason,
            source_info,
            security_id,
            attributes,
            len(encoded),
            76,
        ) + encoded.ljust(length - 76, b"\0")
    # V4: header, 128-bit refs, usn, reason, source, remaining extents, extent count and extent size, then the extents.
    return struct.pack(
        "<IHH16s16sQIIIHH",
        64 + 16 * len(extents),
        4,
        0,
        struct.pack("<QQ", file_ref, 0),
        struct.pack("<QQ", parent_ref, 0),
        usn,
        reason,
        source_info,
        remaining_extents,
        len(extents),
        16,
    ) + b"".join(struct.pack("<qq", offset, length) for offset, length in extents)


def journal_image(blocks: list[bytes], *, sparse_head: int = 0) -> bytes:
    """A collected ``$J``: records packed into 4 KiB blocks that end in zero padding, behind an optional sparse head."""
    out = bytearray(sparse_head)
    block = bytearray()
    for record in blocks:
        if len(block) + len(record) > 4096:
            out += block.ljust(4096, b"\0")
            block = bytearray()
        block += record
    out += block.ljust(4096, b"\0")
    return bytes(out)
