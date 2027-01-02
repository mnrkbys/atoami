# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Synthetic ``.msg`` files (MS-OXMSG on a compound file) for the Outlook tests. Only the tests' own made-up values go into them."""

from __future__ import annotations

import struct
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

_SECTOR = 512
_MINI = 64
_END, _FREE, _FATSECT = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
_DIRECTORY_ENTRY = "<64sHBBIII16sIQQIQ"


def _compound(tree: dict[str, Any]) -> bytes:  # noqa: C901, PLR0915 -- one file layout, written top to bottom
    """A compound file holding ``tree``: a dict is a storage, bytes are a stream."""
    entries: list[dict[str, Any]] = [{"name": "Root Entry", "type": 5, "data": b"", "kids": []}]

    def add(node: dict[str, Any], parent: int) -> None:
        for name, value in node.items():
            index = len(entries)
            storage = isinstance(value, dict)
            entries.append({"name": name, "type": 1 if storage else 2, "data": b"" if storage else value, "kids": []})
            entries[parent]["kids"].append(index)
            if storage:
                add(value, index)

    add(tree, 0)
    sectors: list[bytes] = []
    fat: list[int] = []

    def chain(data: bytes) -> int:
        if not data:
            return _END
        start = len(sectors)
        count = (len(data) + _SECTOR - 1) // _SECTOR
        for i in range(count):
            sectors.append(data[i * _SECTOR : (i + 1) * _SECTOR].ljust(_SECTOR, b"\0"))
            fat.append(start + i + 1 if i + 1 < count else _END)
        return start

    mini = bytearray()
    minifat: list[int] = []
    for entry in entries[1:]:
        data = entry["data"]
        entry["size"] = len(data)
        entry["start"] = 0 if entry["type"] == 1 else _END
        if not data:
            continue
        if len(data) < 4096:
            entry["start"] = len(minifat)
            count = (len(data) + _MINI - 1) // _MINI
            minifat += [entry["start"] + i + 1 if i + 1 < count else _END for i in range(count)]
            mini += data.ljust(count * _MINI, b"\0")
        else:
            entry["start"] = chain(data)
    entries[0]["start"], entries[0]["size"] = chain(bytes(mini)), len(mini)
    minifat_start = chain(b"".join(struct.pack("<I", v) for v in minifat)) if minifat else _END
    minifat_count = (len(minifat) * 4 + _SECTOR - 1) // _SECTOR

    # The members of a storage as a chain of right siblings, in the order compound files compare names.
    right = [_FREE] * len(entries)
    child = [_FREE] * len(entries)
    for i, entry in enumerate(entries):
        kids = sorted(entry["kids"], key=lambda k: (len(entries[k]["name"]), entries[k]["name"].upper()))
        if kids:
            child[i] = kids[0]
            for a, b in pairwise(kids):
                right[a] = b
    directory = bytearray()
    for i, entry in enumerate(entries):
        name = (entry["name"] + "\0").encode("utf-16-le")
        directory += struct.pack(
            _DIRECTORY_ENTRY, name, len(name), entry["type"], 1, _FREE, right[i], child[i], b"", 0, 0, 0, entry["start"], entry["size"]
        )
    while len(directory) % _SECTOR:
        directory += struct.pack(_DIRECTORY_ENTRY, b"", 0, 0, 0, _FREE, _FREE, _FREE, b"", 0, 0, 0, 0, 0)
    directory_start = chain(bytes(directory))

    per_sector = _SECTOR // 4
    fat_count = 1
    while fat_count * per_sector < len(sectors) + fat_count:
        fat_count += 1
    fat_start = len(sectors)
    fat += [_FATSECT] * fat_count
    fat += [_FREE] * (fat_count * per_sector - len(fat))
    sectors += [struct.pack(f"<{per_sector}I", *fat[i * per_sector : (i + 1) * per_sector]) for i in range(fat_count)]
    difat = [fat_start + i for i in range(fat_count)] + [_FREE] * (109 - fat_count)
    header = struct.pack(
        "<8s16sHHHHH6sIIIIIIIII109I",
        bytes.fromhex("D0CF11E0A1B11AE1"), b"", 0x3E, 3, 0xFFFE, 9, 6, b"", 0, fat_count, directory_start, 0, 4096,
        minifat_start, minifat_count, _END, 0, *difat,
    )  # fmt: skip
    return header + b"".join(sectors)


def _object(header: bytes, properties: dict[int, Any]) -> dict[str, Any]:
    """The streams of one object: fixed-size values in its property stream, the others in a stream each."""
    stream = bytearray(header)
    streams: dict[str, Any] = {}
    for tag, value in properties.items():
        kind = tag & 0xFFFF
        if kind in (0x001F, 0x0102):
            data = value.encode("utf-16-le") if kind == 0x001F else value
            streams[f"__substg1.0_{tag:08X}"] = data
            stream += struct.pack("<IIII", tag, 6, len(data) + (2 if kind == 0x001F else 0), 0)
        else:
            stored = int((value - datetime(1601, 1, 1, tzinfo=UTC)).total_seconds() * 10_000_000) if kind == 0x0040 else value
            stream += struct.pack("<IIQ", tag, 6, stored)
    streams["__properties_version1.0"] = bytes(stream)
    return streams


def msg_file(
    *,
    message_class: str = "IPM.Note",
    subject: str = "synthetic subject",
    sent: datetime | None = None,
    body: str = "",
    recipients: tuple[tuple[int, str, str], ...] = (),
    attachments: tuple[tuple[str, bytes], ...] = (),
) -> bytes:
    """A message; ``recipients`` are (1 To, 2 Cc or 3 Bcc, name, address) and ``attachments`` (name, content)."""
    properties: dict[int, Any] = {
        0x001A001F: message_class,
        0x0037001F: subject,
        0x0C1A001F: "Sender Example",
        0x0C1E001F: "SMTP",
        0x0C1F001F: "sender@example.com",
        0x1000001F: body,
        0x1035001F: "<synthetic-1@example.com>",
        0x30070040: datetime(2024, 3, 5, 9, 0, 0, tzinfo=UTC),
        0x340D0003: 0x00040000,  # the strings are Unicode
    }
    if sent:
        properties[0x00390040] = sent
    counts = struct.pack("<8xIIII8x", len(recipients), len(attachments), len(recipients), len(attachments))
    tree = _object(counts, properties)
    tree["__nameid_version1.0"] = {"__substg1.0_00020102": b"", "__substg1.0_00030102": b"", "__substg1.0_00040102": b""}
    for i, (kind, name, address) in enumerate(recipients):
        values = {0x0C150003: kind, 0x3001001F: name, 0x3002001F: "SMTP", 0x3003001F: address, 0x30000003: i}
        tree[f"__recip_version1.0_#{i:08X}"] = _object(bytes(8), values)
    for i, (name, data) in enumerate(attachments):
        values = {0x37050003: 1, 0x3707001F: name, 0x3704001F: name, 0x37010102: data, 0x0E210003: i, 0x0E200003: len(data)}
        tree[f"__attach_version1.0_#{i:08X}"] = _object(bytes(8), values)
    return _compound(tree)
