# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Attributes as ``0x05`` (CreateAttribute) and ``0x06`` (DeleteAttribute) carry them, and the values the events report (ADR-0062).

The redo of a ``0x05`` and the undo of a ``0x06`` hold the whole attribute: its header and, when resident, its value.
The type and name are read from that data, so no layout of the FILE record has to be rebuilt
(docs/design/10-normalized-schema.md 10.6「属性の作成と削除」).
"""

from __future__ import annotations

import struct
import uuid
from typing import NamedTuple

TYPE_DATA = 0x80
TYPE_OBJECT_ID = 0x40
TYPE_REPARSE_POINT = 0xC0
TYPE_EA_INFORMATION = 0xD0
TYPE_EA = 0xE0
TYPE_FILE_NAME = 0x30
TYPE_LOGGED_UTILITY_STREAM = 0x100

_HEADER_SIZE = 0x18
#: A non-resident header is longer; the name and a resident value both start after the header.
_NONRESIDENT_HEADER_SIZE = 0x40
_TAG_WIDTH = 4
_GUID_WIDTH = 16
_EA_INFORMATION_WIDTH = 8
_FILE_NAME_TIMES_END = 40
#: The reparse buffer header (tag, data length, reserved) and the four name offsets and lengths after it.
_NAME_FIELDS_END = 16
_NONRESIDENT = 1

#: ``$LOGGED_UTILITY_STREAM`` names that have an event.
STREAM_TXF_DATA = "$TXF_DATA"
STREAM_DSC = "$DSC"

#: [MS-FSCC] 2.1.2.1 reparse tags, without ``IO_REPARSE_TAG_``.
REPARSE_TAG_NAMES = {
    0xA0000003: "MountPoint",
    0xC0000004: "Hsm",
    0x80000006: "Hsm2",
    0x80000007: "Sis",
    0x80000008: "Wim",
    0x80000009: "Csv",
    0x8000000A: "Dfs",
    0xA000000C: "Symlink",
    0x80000012: "Dfsr",
    0x80000013: "Dedup",
    0x80000014: "Nfs",
    0x80000015: "FilePlaceholder",
    0x80000017: "Wof",
    0x80000018: "Wci",
    0xA0000019: "GlobalReparse",
    0x9000001A: "Cloud",
    0x8000001B: "AppExecLink",
    0x9000001C: "Projfs",
    0xA000001D: "LxSymlink",
    0x8000001E: "StorageSync",
    0xA000001F: "WciTombstone",
    0x80000020: "Unhandled",
    0x80000021: "Onedrive",
    0xA0000022: "ProjfsTombstone",
    0x80000023: "AfUnix",
    0x80000024: "LxFifo",
    0x80000025: "LxChr",
    0x80000026: "LxBlk",
    0xA0000027: "WciLink",
}
_TAG_SYMLINK = 0xA000000C
_TAG_MOUNT_POINT = 0xA0000003
#: ``Cloud`` carries a variant in bits 12-15 (``0x9000x01A``).
_CLOUD_MASK = 0xFFFF0FFF
_TAG_CLOUD = 0x9000001A
#: A symbolic link has a flags word between the name fields and the path buffer, a mount point does not.
_PATH_BUFFER_OFFSET = {_TAG_SYMLINK: 20, _TAG_MOUNT_POINT: 16}


class Attribute(NamedTuple):
    type_code: int
    name: str
    resident: bool
    #: The resident value; None for a non-resident attribute or a value the data does not hold.
    value: bytes | None


def _name_of(data: bytes | bytearray, start: int, length: int) -> str | None:
    """The name of the attribute at ``start`` that is ``length`` bytes long; the name must lie after the header and inside the attribute."""
    name_length = data[start + 9]
    (name_offset,) = struct.unpack_from("<H", data, start + 0x0A)
    header = _HEADER_SIZE if data[start + 8] != _NONRESIDENT else _NONRESIDENT_HEADER_SIZE
    if name_length == 0:
        return ""
    if name_offset < header or name_offset + 2 * name_length > length:
        return None
    return bytes(data[start + name_offset : start + name_offset + 2 * name_length]).decode("utf-16-le", errors="replace")


def parse_attribute(data: bytes) -> Attribute | None:
    """The type, name and resident value of an attribute whose data is whole in ``data``; None when it is not.

    A record with flags 0x2/0x4 declares data that the log does not hold, so a length the data falls short of is not whole.
    A name or value that does not lie after the header and inside the attribute is not read.
    """
    if len(data) < _HEADER_SIZE:
        return None
    type_code, length = struct.unpack_from("<II", data)
    if length < _HEADER_SIZE or len(data) < length:
        return None
    name = _name_of(data, 0, length)
    if name is None:
        return None
    resident = data[8] != _NONRESIDENT
    value = None
    if resident:
        value_length, value_offset = struct.unpack_from("<IH", data, 0x10)
        if value_offset >= _HEADER_SIZE and value_offset + value_length <= length:
            value = data[value_offset : value_offset + value_length]
    return Attribute(type_code, name, resident, value)


def attribute_name_at(image: bytes, offset: int) -> str | None:
    """The name of the attribute whose header is at ``offset`` in a FILE record image."""
    if offset + _HEADER_SIZE > len(image):
        return None
    (length,) = struct.unpack_from("<I", image, offset + 4)
    if length < _HEADER_SIZE or offset + length > len(image):
        return None
    return _name_of(image, offset, length)


def reparse_tag_name(tag: int) -> str:
    name = REPARSE_TAG_NAMES.get(tag)
    if name is not None:
        return name
    if tag & _CLOUD_MASK == _TAG_CLOUD:
        return REPARSE_TAG_NAMES[_TAG_CLOUD]
    return f"0x{tag:08X}"


def reparse_point(value: bytes | None) -> tuple[str | None, dict[str, str]]:
    """The tag name of a resident ``$REPARSE_POINT`` value and, for a symbolic link or mount point, its target names."""
    if value is None or len(value) < _TAG_WIDTH:
        return None, {}
    (tag,) = struct.unpack_from("<I", value)
    details: dict[str, str] = {}
    base = _PATH_BUFFER_OFFSET.get(tag)
    if base is not None and len(value) >= _NAME_FIELDS_END:
        substitute_offset, substitute_length, print_offset, print_length = struct.unpack_from("<4H", value, 8)
        for key, offset, length in (("substitute_name", substitute_offset, substitute_length), ("print_name", print_offset, print_length)):
            raw = value[base + offset : base + offset + length]
            if len(raw) == length and length:
                details[key] = raw.decode("utf-16-le", errors="replace")
    return reparse_tag_name(tag), details


def extended_attribute_names(value: bytes | None) -> list[str] | None:
    """The names in a resident ``$EA`` value, a chain of FILE_FULL_EA_INFORMATION; None for a value that is not there."""
    if value is None:
        return None
    names = []
    position = 0
    while position + 8 <= len(value):
        next_offset, _flags, name_length, _value_length = struct.unpack_from("<IBBH", value, position)
        raw = value[position + 8 : position + 8 + name_length]
        if len(raw) < name_length:
            break
        names.append(raw.decode("utf-8", errors="replace"))
        if next_offset == 0:
            break
        position += next_offset
    return names


def ea_information(value: bytes | None) -> dict[str, int]:
    """The three values of a resident ``$EA_INFORMATION``: packed EA size, count of EAs flagged NEED_EA, unpacked EA size."""
    if value is None or len(value) < _EA_INFORMATION_WIDTH:
        return {}
    packed, need, unpacked = struct.unpack_from("<HHI", value)
    return {"packed_ea_size": packed, "need_ea_count": need, "unpacked_ea_size": unpacked}


def file_name_times(raw: bytes) -> tuple[int, int, int, int] | None:
    """The four FILETIMEs of the ``$FILE_NAME`` attribute a ``0x05``/``0x06`` record carries: created, modified, MFT-modified, accessed."""
    found = parse_attribute(raw)
    if found is None or found.type_code != TYPE_FILE_NAME or found.value is None or len(found.value) < _FILE_NAME_TIMES_END:
        return None
    return struct.unpack_from("<4Q", found.value, 8)


def object_id(value: bytes | None) -> str | None:
    """The object ID GUID at the start of a resident ``$OBJECT_ID`` value."""
    return str(uuid.UUID(bytes_le=bytes(value[:_GUID_WIDTH]))) if value is not None and len(value) >= _GUID_WIDTH else None
