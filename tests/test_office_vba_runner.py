# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The VBA module runner (docs/design/10-normalized-schema.md 10.17). Every input is written here and runs nothing."""

from __future__ import annotations

import io
import sqlite3
import struct
import zipfile
from typing import TYPE_CHECKING

import pytest

from atoami.config import OfficeVbaOptions, RunnerConfig
from atoami.runners.base import RunContext
from atoami.runners.office.vba import OfficeVbaRunner
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

_END = 0xFFFFFFFE
_FREE = 0xFFFFFFFF
_SOURCE = 'Attribute VB_Name = "Module1"\r\nSub Hello()\r\n    MsgBox "こんにちは"\r\nEnd Sub\r\n'


def _compress(data: bytes) -> bytes:
    """An MS-OVBA container of literals only."""
    out = bytearray(b"\x01")
    for start in range(0, len(data), 3000):
        chunk = data[start : start + 3000]
        body = b"".join(b"\x00" + chunk[i : i + 8] for i in range(0, len(chunk), 8))
        out += struct.pack("<H", 0xB000 | (len(body) - 1)) + body
    return bytes(out)


def _record(identifier: int, value: bytes) -> bytes:
    return struct.pack("<HI", identifier, len(value)) + value


def _dir_stream(name: str) -> bytes:
    raw, wide = name.encode("cp932"), name.encode("utf-16-le")
    u32 = struct.Struct("<I").pack
    u16 = struct.Struct("<H").pack
    out = _record(1, u32(1)) + _record(2, u32(0x409)) + _record(0x14, u32(0x409)) + _record(3, u16(932)) + _record(4, b"Project")
    out += _record(5, b"") + _record(0x40, b"") + _record(6, b"") + _record(0x3D, b"") + _record(7, u32(0)) + _record(8, u32(0))
    out += struct.pack("<HIIH", 9, 4, 1, 0) + _record(0x0C, b"") + _record(0x3C, b"")
    out += _record(0x0F, u16(1)) + _record(0x13, u16(0xFFFF))
    out += _record(0x19, raw) + _record(0x47, wide) + _record(0x1A, raw) + _record(0x32, wide) + _record(0x1C, b"") + _record(0x48, b"")
    out += _record(0x31, u32(0)) + _record(0x1E, u32(0)) + _record(0x2C, u16(0xFFFF)) + _record(0x21, b"") + _record(0x2B, b"")
    return out + _record(0x10, b"")


def _compound_file(streams: dict[str, bytes]) -> bytes:  # noqa: C901, PLR0915 -- one writer of one format
    """A version 3 compound file. Streams under 4096 bytes are in the mini stream, so each keeps its size."""
    entries: list[dict] = [{"name": "Root Entry", "type": 5, "children": [], "data": b""}]
    storages = {"": 0}
    for path, data in streams.items():
        parts = path.split("/")
        parent = 0
        for depth, part in enumerate(parts[:-1]):
            key = "/".join(parts[: depth + 1])
            if key not in storages:
                entries.append({"name": part, "type": 1, "children": [], "data": b""})
                entries[parent]["children"].append(len(entries) - 1)
                storages[key] = len(entries) - 1
            parent = storages[key]
        entries.append({"name": parts[-1], "type": 2, "children": [], "data": data})
        entries[parent]["children"].append(len(entries) - 1)

    fat: list[int] = []
    body = bytearray()

    def chain(data: bytes) -> int:
        if not data:
            return _END
        first = len(fat)
        count = (len(data) + 511) // 512
        fat.extend(range(first + 1, first + count))
        fat.append(_END)
        body.extend(data.ljust(count * 512, b"\x00"))
        return first

    mini_fat: list[int] = []
    mini = bytearray()
    for entry in entries[1:]:
        data = entry["data"]
        if entry["type"] != 2:
            entry["start"] = 0
        elif len(data) >= 4096:
            entry["start"] = chain(data)
        else:
            count = (len(data) + 63) // 64
            entry["start"] = len(mini_fat) if count else _END
            if count:
                mini_fat.extend(range(len(mini_fat) + 1, len(mini_fat) + count))
                mini_fat.append(_END)
            mini.extend(data.ljust(count * 64, b"\x00"))
    entries[0]["start"] = chain(bytes(mini))
    entries[0]["size"] = len(mini)
    mini_table = struct.pack(f"<{len(mini_fat)}I", *mini_fat)
    mini_table += b"\xff" * (-len(mini_table) % 512)
    mini_fat_start = chain(mini_table)

    def tree(ids: list[int]) -> int:
        """The children of a storage as a binary tree ordered as the format orders names."""
        ordered = sorted(ids, key=lambda i: (len(entries[i]["name"]), entries[i]["name"].upper()))

        def build(low: int, high: int) -> int:
            if low >= high:
                return _FREE
            middle = (low + high) // 2
            node = entries[ordered[middle]]
            node["left"], node["right"] = build(low, middle), build(middle + 1, high)
            return ordered[middle]

        return build(0, len(ordered))

    for entry in entries:
        entry["child"] = tree(entry["children"])
    directory = bytearray()
    for entry in entries:
        name = entry["name"].encode("utf-16-le")
        directory += name.ljust(64, b"\x00") + struct.pack(
            "<HBBIII16sIQQIQ",
            len(name) + 2,
            entry["type"],
            1,
            entry.get("left", _FREE),
            entry.get("right", _FREE),
            entry["child"],
            b"",
            0,
            0,
            0,
            entry["start"],
            entry.get("size", len(entry["data"])),
        )
    directory_start = chain(bytes(directory))
    fat_sectors = 1
    while fat_sectors * 128 < len(fat) + fat_sectors:
        fat_sectors += 1
    fat_start = len(fat)
    fat.extend([0xFFFFFFFD] * fat_sectors)
    table = struct.pack(f"<{len(fat)}I", *fat).ljust(fat_sectors * 512, b"\xff")
    difat = [fat_start + i for i in range(fat_sectors)] + [_FREE] * (109 - fat_sectors)
    header = struct.pack(
        "<8s16sHHHHH6sIIIIIIIII",
        bytes.fromhex("d0cf11e0a1b11ae1"),
        b"",
        0x3E,
        3,
        0xFFFE,
        9,
        6,
        b"",
        0,
        fat_sectors,
        directory_start,
        0,
        4096,
        mini_fat_start,
        len(mini_table) // 512,
        _END,
        0,
    )
    return header + struct.pack("<109I", *difat) + bytes(body) + table


def _project(source: str = _SOURCE, *, listed: str = "Module=Module1\r\n") -> bytes:
    return _compound_file(
        {
            "PROJECT": f'ID="{{0}}"\r\n{listed}Name="Project"\r\n'.encode("cp932"),
            "VBA/_VBA_PROJECT": bytes.fromhex("cc61ffff000000"),
            "VBA/dir": _compress(_dir_stream("Module1")),
            "VBA/Module1": _compress(source.encode("cp932")),
        }
    )


def _zip(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return out.getvalue()


def _run(tmp_path: Path, files: dict[str, bytes], **options: int) -> tuple[list[dict], list[str]]:
    artifact = tmp_path / "artifact"
    for name, data in files.items():
        path = artifact / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    artifact.mkdir(exist_ok=True)
    runner = OfficeVbaRunner()
    config = RunnerConfig.model_validate({"class": runner.source_name, "os": ["windows"], "office_vba": OfficeVbaOptions(**options)})
    context = RunContext(
        host_id="h1",
        artifact_id="a1",
        artifact_type=ArtifactType.OFFICE_MACRO_DIR,
        capability="office_vba_modules",
        output_dir=tmp_path / "out",
        runner_config=config,
    )
    database = runner.run(context=context, tool_path=tmp_path, artifact_path=artifact)
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in connection.execute("SELECT * FROM records ORDER BY source_file, row_index")]
    finally:
        connection.close()
    return rows, context.warnings


def test_modules_of_ole_and_zip_files_are_stored_as_they_are(tmp_path: Path) -> None:
    files = {
        "Users/a/VbaProject.OTM": _project(),
        "Users/a/Add.xlam": _zip({"xl/renamed.bin": _project(), "[Content_Types].xml": b"<x/>"}),
        "Users/a/Book.xlsx": _zip({"xl/workbook.xml": b"<x/>"}),
        "Users/a/readme.txt": b"Sub NotOffice()\r\nEnd Sub\r\n",
    }

    rows, warnings = _run(tmp_path, files)

    assert [(r["source_file"], r["container_member"], r["module_name"], r["module_type"]) for r in rows] == [
        ("Users/a/Add.xlam", "xl/renamed.bin", "Module1", "bas"),
        ("Users/a/VbaProject.OTM", "", "Module1", "bas"),
    ]
    assert rows[0]["code"] == _SOURCE
    assert rows[0]["code_chars"] == len(_SOURCE)
    assert warnings == []


def test_what_cannot_be_read_is_named(tmp_path: Path) -> None:
    files = {
        "good.OTM": _project(),
        "missing.OTM": _project(listed="Module=Module1\r\nModule=Gone\r\n"),
        "broken.docm": _zip({"a": b"x"})[:20],
        "text.docm": b"not a document",
        "addin.xll": b"MZ",
    }

    rows, warnings = _run(tmp_path, files)

    assert {r["source_file"] for r in rows} == {"good.OTM", "missing.OTM"}
    named = {(w.split(":", 1)[0], w.rsplit("first=", 1)[1]) for w in warnings}
    assert named == {
        ("W_OFFICE_PARTIALLY_READ", "missing.OTM"),
        ("W_OFFICE_UNREADABLE", "broken.docm"),
        ("W_OFFICE_NOT_OFFICE_FILE", "text.docm"),
    }
    assert not any(str(tmp_path) in w for w in warnings)


def test_no_eligible_file_gives_no_rows(tmp_path: Path) -> None:
    assert _run(tmp_path, {"a.txt": b"x"}) == ([], [])


def test_the_task_fails_when_no_eligible_file_can_be_read(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        _run(tmp_path, {"broken.docm": _zip({"a": b"x"})[:20]})
