# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The text files of a file collection as whole lines, decompressed with bounds (docs/mcp/06「テキストのファイルの走査」)."""

from __future__ import annotations

import bz2
import gzip
import hashlib
import lzma
from typing import TYPE_CHECKING

import pytest

from atoami.indicators import textfiles

if TYPE_CHECKING:
    from pathlib import Path

_LINES = b"".join(b"line %d\n" % number for number in range(100_000))


def _read(tmp_path: Path, data: bytes) -> tuple[textfiles.TextFileReader, list[tuple[int, int, bytes]]]:
    path = tmp_path / "file"
    path.write_bytes(data)
    reader, handle = textfiles.read_text_file(path, lambda: None)
    with handle:
        lines = [line for block in reader.blocks() for line in block.lines(reader.newline)] if reader.kind == textfiles.TEXT else []
        assert reader.finish() == hashlib.sha256(data).hexdigest()
    return reader, lines


@pytest.mark.parametrize(
    "data",
    [
        _LINES,
        gzip.compress(_LINES[:5000]) + gzip.compress(_LINES[5000:]) + b"\0" * 7,
        bz2.compress(_LINES[:5000]) + bz2.compress(_LINES[5000:]),
        lzma.compress(_LINES[:5000]) + b"\0" * 8 + lzma.compress(_LINES[5000:]) + b"\0" * 4,
    ],
    ids=["plain", "gzip", "bzip2", "xz"],
)
def test_every_line_is_read_with_its_number_and_place(tmp_path: Path, data: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(textfiles, "BLOCK_BYTES", 4096)

    reader, lines = _read(tmp_path, data)

    assert reader.problem is None
    assert len(lines) == 100_000
    assert lines[-1] == (100_000, len(_LINES) - len(b"line 99999\n"), b"line 99999")


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (gzip.compress(_LINES)[:-20], textfiles.DECOMPRESS_FAILED),
        (gzip.compress(_LINES) + b"trailing", textfiles.DECOMPRESS_FAILED),
        (lzma.compress(_LINES) + b"\0" * 3, textfiles.DECOMPRESS_FAILED),
    ],
    ids=["cut-off", "trailing-bytes", "xz-padding"],
)
def test_a_damaged_compressed_file_keeps_its_whole_lines_and_says_why(tmp_path: Path, data: bytes, problem: str) -> None:
    reader, lines = _read(tmp_path, data)

    assert reader.problem == problem
    assert lines
    assert all(line.startswith(b"line ") and line[5:].isdigit() for _, _, line in lines)
    assert [number for number, _, _ in lines] == list(range(1, len(lines) + 1))


def test_output_beyond_the_limit_stops_the_reading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(textfiles, "MAX_DECOMPRESSED_BYTES", 300_000)
    monkeypatch.setattr(textfiles, "_OUTPUT_PIECE", 65536)

    reader, lines = _read(tmp_path, gzip.compress(_LINES))

    assert reader.problem == textfiles.DECOMPRESS_LIMIT
    assert 0 < len(lines) < 100_000


def test_a_line_too_long_is_passed_over_and_the_rest_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(textfiles, "BLOCK_BYTES", 1024)
    monkeypatch.setattr(textfiles, "MAX_LINE_BYTES", 4096)

    reader, lines = _read(tmp_path, b"first\n" + b"x" * 100_000 + b"\nthird\n")

    assert reader.problem == textfiles.LINE_TOO_LONG
    assert [(number, data) for number, _, data in lines] == [(1, b"first"), (3, b"third")]


def test_the_lines_within_the_limit_are_read_from_the_piece_that_passes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(textfiles, "MAX_DECOMPRESSED_BYTES", 14)

    reader, lines = _read(tmp_path, gzip.compress(b"confirmed IOC\nand much more\n"))

    assert reader.problem == textfiles.DECOMPRESS_LIMIT
    assert [line for _, _, line in lines] == [b"confirmed IOC"]


def test_xz_that_needs_more_memory_than_allowed_is_over_a_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(textfiles, "MAX_XZ_MEMORY", 1024)

    reader, _ = _read(tmp_path, lzma.compress(_LINES))

    assert reader.problem == textfiles.DECOMPRESS_LIMIT


def test_a_text_that_says_ustar_where_a_tar_header_does_is_not_an_archive(tmp_path: Path) -> None:
    reader, lines = _read(tmp_path, b"x" * 256 + b"\nustar test.example\n")

    assert reader.kind == textfiles.TEXT
    assert lines[-1][2] == b"ustar test.example"
