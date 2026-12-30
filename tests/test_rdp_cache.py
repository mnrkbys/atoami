# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""``rdp_cache_tiles`` and ``read_rdp_cache_sheet`` over synthetic tiles (docs/design/10-normalized-schema.md 10.17)."""

from __future__ import annotations

import base64
import json
import sqlite3
import struct
import subprocess
import zlib
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.runners.base import RunContext
from atoami.runners.juntei import rdp_cache, rdp_tiles
from atoami.vocabulary import ArtifactType
from tests.mcp_harness import call_tool, error, host_entry, make_context, ok, write_case

if TYPE_CHECKING:
    from collections.abc import Sequence

_ROOT = Path(__file__).resolve().parents[1]
_VERSION = yaml.safe_load((_ROOT / "config/setup-tools.lock.yaml").read_text(encoding="utf-8"))["tools"]["juntei"]["linux-x86_64"]["version"]
_TOOL = _ROOT / "tools" / "juntei" / _VERSION / "juntei"
_CACHE = "Users/alice/AppData/Local/Microsoft/Terminal Server Client/Cache/Cache0000.bin"
_RED, _BLUE = (255, 0, 0, 255), (0, 0, 255, 255)
_CLEAR = (0, 0, 0, 0)


def _bmp(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    stride = (width * 3 + 3) // 4 * 4
    line = bytes(rgb[::-1]) * width + bytes(stride - width * 3)
    header = struct.pack("<2sIHHIIiiHHI", b"BM", 54 + stride * height, 0, 0, 54, 40, width, height, 1, 24, 0)
    return header + bytes(54 - len(header)) + line * height


def _pixels(png: bytes) -> list[bytes]:
    """The RGBA lines of a sheet, which this module writes with one IDAT chunk and filter 0."""
    position, data = 8, b""
    while position < len(png):
        length = int.from_bytes(png[position : position + 4], "big")
        if png[position + 4 : position + 8] == b"IDAT":
            data += png[position + 8 : position + 8 + length]
        position += length + 12
    raw = zlib.decompress(data)
    stride = rdp_tiles.SIDE * 4 + 1
    return [raw[start + 1 : start + stride] for start in range(0, len(raw), stride)]


def _at(lines: list[bytes], x: int, y: int) -> tuple[int, ...]:
    return tuple(lines[y][x * 4 : x * 4 + 4])


def _fake_juntei(tiles: Sequence[tuple[int, tuple[int, int, int] | None]]) -> Any:  # noqa: ANN401
    """Stands in for ``run_tool``: one record per ``(tile_index, colour)``; no colour is a tile without an image."""

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        root, output, images = (command[command.index(flag) + 1] for flag in ("-d", "-o", "-x"))
        Path(images).mkdir(parents=True)
        records = []
        for index, colour in tiles:
            image = None
            if colour is not None:
                image = Path(images) / f"tile_{index:04d}.bmp"
                image.write_bytes(_bmp(64, 64, colour))
            records.append(
                {
                    "SourceFile": f"{root}/{_CACHE}",
                    "User": "alice",
                    "TileIndex": index,
                    "Width": 64,
                    "Height": 64,
                    "SingleColor": None if colour is None else True,
                    "TileImage": None if image is None else str(image),
                    "Collage": None,
                    "RemnantImage": None,
                    "Key": "0000000200000001",
                    "Format": "bin",
                    "FormatVersion": 6,
                    "BitsPerPixel": 32,
                    "Compressed": None,
                    "Flags": None,
                    "Offset": 12 + index * 16396,
                    "Problems": [] if colour is not None else ["cut short"],
                }
            )
        Path(output).write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    return run


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="WS01",
        artifact_id="rdp-001",
        artifact_type=ArtifactType.RDP_CACHE_DIR,
        capability="rdp_cache_tiles",
        output_dir=tmp_path / "cases" / "IR-1" / "WS01" / "rdp-001",
    )


def _analyze(tmp_path: Path, tool: Path) -> tuple[RunContext, Path]:
    artifact = tmp_path / "artifact"
    (artifact / _CACHE).parent.mkdir(parents=True, exist_ok=True)
    if not (artifact / _CACHE).is_file():
        (artifact / _CACHE).write_bytes(b"x")
    context = _context(tmp_path)
    return context, rdp_cache.RdpCacheTilesRunner().run(context=context, tool_path=tool, artifact_path=artifact)


def _rows(store: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(store)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY source_file, row_index")]


@pytest.fixture
def tool(tmp_path: Path) -> Path:
    path = tmp_path / "juntei"
    path.write_bytes(b"")
    return path


def test_both_orders_keep_each_tile_in_its_cell(tmp_path: Path, tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The tile without an image keeps its cell empty; tile 256 starts the second sheet.
    monkeypatch.setattr(rdp_cache, "run_tool", _fake_juntei([(0, _RED[:3]), (1, None), (2, _BLUE[:3]), (256, _RED[:3])]))

    context, store = _analyze(tmp_path, tool)

    rows = _rows(store)
    assert [(row["tile_index"], row["sheet_cell"], row["source_file"]) for row in rows] == [
        (0, 0, _CACHE),
        (1, None, _CACHE),
        (2, 2, _CACHE),
        (256, 0, _CACHE),
    ]
    assert rows[1]["sheet"] is None
    assert rows[1]["sheet_rtl_sha256"] is None
    assert rows[0]["sheet"] == rows[2]["sheet"] != rows[3]["sheet"]
    raw = store.parent / "raw" / "juntei"
    ltr = _pixels((raw / f"{rows[0]['sheet']}.ltr.png").read_bytes())
    rtl = _pixels((raw / f"{rows[0]['sheet']}.rtl.png").read_bytes())
    assert [_at(ltr, x, 0) for x in (0, 64, 128, 960)] == [_RED, _CLEAR, _BLUE, _CLEAR]
    assert [_at(rtl, x, 0) for x in (960, 896, 832, 0)] == [_RED, _CLEAR, _BLUE, _CLEAR]
    assert len(context.raw_output_paths) == 4
    assert all((store.parent / name).is_file() for name in context.raw_output_paths)
    assert not (store.parent / "_tmp").exists()
    assert not list(raw.rglob("*.bmp"))


def test_a_rerun_replaces_the_sheets_and_a_failed_one_keeps_them(tmp_path: Path, tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rdp_cache, "run_tool", _fake_juntei([(0, _RED[:3])]))
    _, store = _analyze(tmp_path, tool)
    (first,) = (store.parent / "raw" / "juntei").glob("sheets-*")

    monkeypatch.setattr(rdp_cache, "run_tool", _fake_juntei([(0, _BLUE[:3])]))
    _analyze(tmp_path, tool)
    (second,) = (store.parent / "raw" / "juntei").glob("sheets-*")
    assert second != first

    def fail(*_: Any, **__: Any) -> None:  # noqa: ANN401
        msg = "E_TOOL_EXEC_FAILED: no"
        raise RuntimeError(msg)

    monkeypatch.setattr(rdp_cache.RdpCacheTilesRunner, "merge_normalized_records", fail)
    runner, context = rdp_cache.RdpCacheTilesRunner(), _context(tmp_path)
    with pytest.raises(RuntimeError):
        runner.run(context=context, tool_path=tool, artifact_path=tmp_path / "artifact")
    # None keeps the earlier list in _meta.json.
    assert context.raw_output_paths is None
    assert list((store.parent / "raw" / "juntei").glob("sheets-*")) == [second]
    assert _rows(store)[0]["sheet"].startswith(second.name)


def test_the_tool_returns_the_sheet_of_a_row(tmp_path: Path, tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_case(tmp_path / "cases", "IR-1", hosts=[host_entry("WS01", artifacts=(("rdp-001", "rdp_cache_dir"),))])
    monkeypatch.setattr(rdp_cache, "run_tool", _fake_juntei([(0, _RED[:3]), (3, _BLUE[:3])]))
    _, store = _analyze(tmp_path, tool)
    sheet = _rows(store)[0]["sheet"]
    context = make_context(tmp_path / "cases")
    arguments = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "rdp-001", "sheet": sheet}

    result = call_tool(context, "read_rdp_cache_sheet", arguments)

    assert not result.is_error, result.content
    body = result.structured_content
    assert body is not None
    assert (body["order"], body["tile_index_first"], body["tile_index_last"], body["source_file"]) == ("rtl", 0, 3, _CACHE)
    _, image = result.content
    assert image.type == "image"
    assert _at(_pixels(base64.b64decode(image.data)), 960, 0) == _RED
    assert ok(context, "read_rdp_cache_sheet", {**arguments, "order": "ltr"})["sha256"] != body["sha256"]
    assert error(context, "read_rdp_cache_sheet", {**arguments, "sheet": "../../case"})["error_code"] == "E_EVIDENCE_NOT_FOUND"

    (store.parent / "raw" / "juntei" / f"{sheet}.rtl.png").write_bytes(b"changed")
    assert error(context, "read_rdp_cache_sheet", arguments)["error_code"] == "E_QUERY_STORE_CHANGED"


@pytest.mark.skipif(not _TOOL.is_file(), reason=f"juntei {_VERSION} is not installed")
def test_real_tool_over_a_synthetic_cache(tmp_path: Path) -> None:
    def record(key: int, width: int, height: int, bgra: tuple[int, ...]) -> bytes:
        return struct.pack("<IIHH", key, key + 1, width, height) + bytes(bgra) * (width * height)

    cache = tmp_path / "artifact" / _CACHE
    cache.parent.mkdir(parents=True)
    whole = b"RDP8bmp\0" + struct.pack("<I", 6) + record(1, 64, 64, (0, 0, 255, 255)) + record(3, 64, 32, (255, 0, 0, 255))
    # The last tile ends inside its pixels, so it has a row and no image; an empty .bmc is not warned about.
    cache.write_bytes(whole + record(5, 64, 64, (0, 0, 0, 255))[:-100])
    (cache.parent / "bcache24.bmc").write_bytes(b"")

    context, store = _analyze(tmp_path, _TOOL)

    rows = _rows(store)
    assert [(row["tile_index"], row["height"], row["sheet_cell"], row["offset"], row["user"]) for row in rows] == [
        (0, 64, 0, 12, "alice"),
        (1, 32, 1, 16408, "alice"),
        (2, 64, None, 24612, "alice"),
    ]
    assert {row["source_file"] for row in rows} == {_CACHE}
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_PROBLEMS"]
    ltr = _pixels((store.parent / "raw" / "juntei" / f"{rows[0]['sheet']}.ltr.png").read_bytes())
    assert (_at(ltr, 0, 0), _at(ltr, 64, 0), _at(ltr, 64, 40)) == (_RED, _BLUE, _CLEAR)


def test_tiles_out_of_order_fail(tmp_path: Path, tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rdp_cache, "run_tool", _fake_juntei([(0, _RED[:3]), (256, _RED[:3]), (1, _RED[:3])]))

    with pytest.raises(RuntimeError, match="E_TOOL_OUTPUT_INVALID"):
        _analyze(tmp_path, tool)


@pytest.mark.parametrize("linked", ["raw", "raw/juntei"])
@pytest.mark.parametrize("junction", [False, True])
def test_a_linked_output_directory_is_refused_before_anything_is_written(
    tmp_path: Path, tool: Path, monkeypatch: pytest.MonkeyPatch, linked: str, junction: bool
) -> None:
    outside = tmp_path / "outside"
    juntei = outside / "juntei" if linked == "raw" else outside
    generation = juntei / "sheets-20261230T000000Z-1-0123abcd"
    generation.mkdir(parents=True)
    (generation / "000-00000.rtl.png").write_bytes(b"x")
    (juntei / "rdp-cache.jsonl").write_bytes(b"earlier")
    before = sorted(path.relative_to(outside) for path in outside.rglob("*"))
    link = tmp_path / "cases" / "IR-1" / "WS01" / "rdp-001" / "rdp_cache_tiles" / linked
    link.parent.mkdir(parents=True)
    if junction:
        # A junction cannot be made here: the directory only reports itself as one.
        outside.rename(link)
        outside = link
        monkeypatch.setattr(Path, "is_junction", lambda path: path == link)
    else:
        link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(rdp_cache, "run_tool", _fake_juntei([(0, _RED[:3])]))

    with pytest.raises(RuntimeError, match="E_PATH_INVALID"):
        _analyze(tmp_path, tool)

    assert sorted(path.relative_to(outside) for path in outside.rglob("*")) == before
    assert (next(outside.rglob("rdp-cache.jsonl"))).read_bytes() == b"earlier"


@pytest.mark.skipif(not _TOOL.is_file(), reason=f"juntei {_VERSION} is not installed")
@pytest.mark.parametrize("name", ["Cache0000.bin", "bcache.bmc"])
def test_real_tool_warns_about_a_file_it_reads_no_cache_from(tmp_path: Path, name: str) -> None:
    cache = (tmp_path / "artifact" / _CACHE).with_name(name)
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"not a tile cache")
    # A name Juntei does not take is not an input.
    cache.with_name("cache_index.bin").write_bytes(b"x")
    context = _context(tmp_path)

    store = rdp_cache.RdpCacheTilesRunner().run(context=context, tool_path=_TOOL, artifact_path=tmp_path / "artifact")

    assert _rows(store) == []
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_NO_RECORDS"]
