# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""OCR of the RDP cache sheets with a stand-in Tesseract (design 10.19)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.runners.juntei import rdp_cache, rdp_ocr
from tests.test_rdp_cache import _CACHE, _RED, _analyze, _context, _fake_juntei, _rows

if TYPE_CHECKING:
    from atoami.runners.base import RunContext

_HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
_WORDS = ("1\t1\t0\t0\t0\t0\t0\t0\t2048\t2048\t-1\t", "5\t1\t1\t1\t1\t1\t20\t40\t60\t24\t90.5\t管", "5\t1\t1\t1\t1\t2\t90\t44\t40\t20\t30\t理")

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in Tesseract is a shell script")


@pytest.fixture
def tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(rdp_cache, "run_tool", _fake_juntei([(0, _RED[:3])]))
    path = tmp_path / "juntei"
    path.write_text("")
    return path


def _tesseract(tmp_path: Path, *, languages: tuple[str, ...] = ("eng", "jpn")) -> Path:
    data = tmp_path / "tessdata"
    data.mkdir(exist_ok=True)
    for language in languages:
        (data / f"{language}.traineddata").write_bytes(language.encode())
    listed = "\n".join([f'List of available languages in "{data}/" ({len(languages)}):', *languages])
    tsv = "\n".join([_HEADER, *_WORDS])
    path = tmp_path / "bin" / "tesseract"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        "#!/bin/sh\n"
        f"case \"$1\" in\n--version) echo 'tesseract 5.5.0' ;;\n--list-langs) cat <<'END'\n{listed}\nEND\n;;\n"
        f"*) head -c 17 \"$1\" | grep -q '2048 2048' || exit 3\ncat <<'END'\n{tsv}\nEND\n;;\nesac\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _run(tmp_path: Path, tool: Path, tesseract: Path | None) -> tuple[list[dict], RunContext]:
    context = _context(tmp_path)
    context.capability = "rdp_cache_text"
    context.tesseract_path = tesseract
    cache = tmp_path / "artifact" / _CACHE
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(b"cache")
    store = rdp_ocr.RdpCacheTextRunner().run(context=context, tool_path=tool, artifact_path=tmp_path / "artifact")
    assert not (store.parent / "_tmp").exists()
    return _rows(store), context


def test_each_recognised_line_of_both_orders_is_a_row(tmp_path: Path, tool: Path) -> None:
    rows, context = _run(tmp_path, tool, _tesseract(tmp_path))

    assert context.warnings == []
    assert [(row["order"], row["row_index"], row["line_index"]) for row in rows] == [("rtl", 0, 0), ("ltr", 1, 0)]
    row = rows[0]
    assert (row["text"], row["text_compact"], row["confidence_mean"], row["confidence_min"]) == ("管 理", "管理", 60.2, 30.0)
    assert (row["left"], row["top"], row["width"], row["height"]) == (10, 20, 55, 12)
    assert (row["source_file"], row["sheet_index"], row["engine_version"], row["language"]) == (_CACHE, 0, "5.5.0", "eng+jpn")
    details = json.loads(row["details"])
    assert details["inferred"] is True
    assert [word["confidence"] for word in details["words"]] == [90.5, 30.0]
    assert details["language_data_sha256"]["eng"] == hashlib.sha256(b"eng").hexdigest()


def test_the_sheet_digest_is_the_one_the_image_rows_hold(tmp_path: Path, tool: Path) -> None:
    text, _ = _run(tmp_path, tool, _tesseract(tmp_path))
    _, store = _analyze(tmp_path / "tiles", tool)
    tiles = _rows(store)

    assert {row["order"]: row["sheet_sha256"] for row in text} == {
        "rtl": tiles[0]["sheet_rtl_sha256"],
        "ltr": tiles[0]["sheet_ltr_sha256"],
    }


@pytest.mark.parametrize("configured", [True, False])
def test_without_tesseract_the_run_succeeds_with_a_warning_and_drops_earlier_rows(
    tmp_path: Path, tool: Path, monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    assert _run(tmp_path, tool, _tesseract(tmp_path))[0]
    shutil.rmtree(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    rows, context = _run(tmp_path, tool, tmp_path / "bin" / "tesseract" if configured else None)

    assert rows == []
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_OCR_TOOL_NOT_FOUND"]


@pytest.mark.parametrize(("languages", "rows_expected"), [(("eng",), 2), ((), 0)])
def test_missing_language_data_is_warned_about(tmp_path: Path, tool: Path, languages: tuple[str, ...], rows_expected: int) -> None:
    rows, context = _run(tmp_path, tool, _tesseract(tmp_path, languages=languages))

    assert len(rows) == rows_expected
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_OCR_LANGUAGE_MISSING"]


def test_tesseract_is_looked_for_in_absolute_path_entries_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = _tesseract(tmp_path)
    monkeypatch.chdir(found.parent)
    monkeypatch.setenv("PATH", os.pathsep.join(["", "."]))
    assert rdp_ocr._find_on_path() is None  # noqa: SLF001
    monkeypatch.setenv("PATH", str(found.parent))
    assert rdp_ocr._find_on_path() == found  # noqa: SLF001


def test_the_upscale_keeps_a_flat_image_and_stays_in_range() -> None:
    side = 4
    flat = bytearray((100, 100, 100, 255) * side * side)
    assert rdp_ocr._prepared(flat, side) == b"P5\n8 8\n255\n" + bytes([100]) * 64  # noqa: SLF001
    # An edge between black and white overshoots and is clipped; a transparent pixel is white.
    edge = bytearray(((0, 0, 0, 255) * 2 + (0, 0, 0, 0) * 2) * side)
    assert rdp_ocr._prepared(edge, side)[-8:] == bytes([0, 0, 0, 52, 203, 255, 255, 255])  # noqa: SLF001
