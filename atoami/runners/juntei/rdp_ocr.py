# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""Text read from the RDP cache sheets with the user's own Tesseract (design 10.19). The rows are inferred leads."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.runners.juntei import rdp_tiles
from atoami.runners.juntei.rdp_cache import _RdpCacheRunner
from atoami.runners.tool_exec import run_tool, run_tool_to_file_with_exit_code

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from atoami.runners.base import RunContext

W_OCR_TOOL_NOT_FOUND = "W_OCR_TOOL_NOT_FOUND"
W_OCR_LANGUAGE_MISSING = "W_OCR_LANGUAGE_MISSING"
LANGUAGES = ("eng", "jpn")
#: Seconds for one image; a sheet takes about 1.5.
IMAGE_TIMEOUT_SECONDS = 60
#: Sheet pixels per pixel Tesseract reads.
_SCALE = 2
#: Tesseract 5 names the data directory in the header of its list, 4 does not.
_LANGUAGES_HEADER = re.compile(r'^List of available languages(?: in "(?P<directory>.+)")? \(\d+\):')
_TSV_COLUMNS = 12
#: The largest weighted sum (in 1024ths, rounding added) that is still a byte.
_WHITE = 256 * 1024 - 1

OCR_COLUMNS = (
    "text",
    "text_compact",
    "confidence_mean",
    "confidence_min",
    "source_file",
    "sheet_index",
    "order",
    "sheet_sha256",
    "left",
    "top",
    "width",
    "height",
    "engine_version",
    "language",
    "line_index",
    "row_index",
)


class RdpCacheTextRunner(_RdpCacheRunner):
    """``rdp_cache_dir`` -> rdp_cache_text: one row per line Tesseract recognises on a sheet, in both orders.

    Without Tesseract or its language data the run succeeds with no row and a warning.
    """

    merge_operation = "juntei rdp cache text merge"
    columns = OCR_COLUMNS

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        self._prepare(context, artifact_path)
        engine = self._engine(context)
        shutil.rmtree(self._temp, ignore_errors=True)
        try:
            rows: Iterable[dict[str, Any]] = ()
            if engine is not None:
                self._temp.mkdir(parents=True)
                records = self._records(context, tool_path=tool_path, artifact_path=artifact_path)
                rows = self._lines(context, engine, records)
            return self._merge_and_export(context=context, incoming=rows)
        finally:
            shutil.rmtree(self._temp, ignore_errors=True)

    def _engine(self, context: RunContext) -> _Engine | None:
        """The Tesseract to read with, or None once a warning says why nothing is read."""
        path = context.tesseract_path
        if path is None:
            path = _find_on_path()
        if path is None or not path.is_file():
            reason = "no tesseract on PATH" if path is None else f"tools.tesseract does not exist: {path}"
            context.warnings.append(self._warning(W_OCR_TOOL_NOT_FOUND, context, reason=f"OCR was not run: {reason}", count=1))
            return None
        data = [] if context.tessdata_path is None else ["--tessdata-dir", str(context.tessdata_path)]
        version = run_tool([str(path), "--version"], tool_name="tesseract", timeout_seconds=IMAGE_TIMEOUT_SECONDS).stdout.split()
        # Without data Tesseract still ends with 0 and lists none; any other ending is a failure that keeps the earlier rows.
        listed = run_tool([str(path), "--list-langs", *data], tool_name="tesseract", timeout_seconds=IMAGE_TIMEOUT_SECONDS)
        lines = [line.strip() for line in (listed.stdout + listed.stderr).splitlines()]
        header = next((match for line in lines if (match := _LANGUAGES_HEADER.match(line))), None)
        if header is None:
            msg = "E_TOOL_OUTPUT_INVALID: tesseract --list-langs wrote no list of languages"
            raise RuntimeError(msg)
        languages = [language for language in LANGUAGES if language in lines]
        if missing := [language for language in LANGUAGES if language not in languages]:
            reason = f"no language data for {', '.join(missing)}" + ("" if languages else "; OCR was not run")
            context.warnings.append(self._warning(W_OCR_LANGUAGE_MISSING, context, reason=reason, count=len(missing)))
        if not languages:
            return None
        directory = context.tessdata_path or (Path(header["directory"]) if header["directory"] else None)
        digests = {}
        for language in languages:
            if directory is not None and (file := directory / f"{language}.traineddata").is_file():
                with file.open("rb") as handle:
                    digests[language] = hashlib.file_digest(handle, "sha256").hexdigest()
        return _Engine(path, data, version[1] if len(version) > 1 else None, "+".join(languages), digests)

    def _lines(self, context: RunContext, engine: _Engine, records: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        counts: dict[str, int] = {}
        for (_, sheet_index), held in self._sheet_tiles(records):
            cells = [(int(r["tile_index"]) % rdp_tiles.TILES_PER_SHEET, Path(r["tile_image"])) for r in held if r.get("tile_image")]
            if not cells:
                continue
            source_file = held[0]["source_file"]
            try:
                canvases = rdp_tiles.compose(cells)
            except (FileNotFoundError, ValueError) as exc:
                msg = f"E_TOOL_OUTPUT_INVALID: juntei's tile image is missing or cannot be read: {exc}"
                raise RuntimeError(msg) from exc
            for order, canvas in canvases.items():
                digest = hashlib.sha256(rdp_tiles.png(canvas)).hexdigest()
                for line_index, words in enumerate(self._read(engine, canvas)):
                    row_index = counts[source_file] = counts.get(source_file, -1) + 1
                    yield {
                        **self._common(context),
                        **_line(words),
                        "source_file": source_file,
                        "sheet_index": sheet_index,
                        "order": order,
                        "sheet_sha256": digest,
                        "engine_version": engine.version,
                        "language": engine.language,
                        "line_index": line_index,
                        "row_index": row_index,
                        "timestamp": None,
                        "timestamp_unix_ms": None,
                        "details": json.dumps(
                            {"inferred": True, "words": words, "language_data_sha256": engine.digests}, ensure_ascii=False, separators=(",", ":")
                        ),
                    }

    def _read(self, engine: _Engine, canvas: bytearray) -> list[list[dict[str, Any]]]:
        """The lines of one sheet, each a list of words with their boxes in sheet pixels."""
        image, output = self._temp / "ocr.pgm", self._temp / "ocr.tsv"
        image.write_bytes(_prepared(canvas, rdp_tiles.SIDE))
        command = [str(engine.path), str(image), "stdout", "-l", engine.language, "--psm", "11", *engine.data]
        run_tool_to_file_with_exit_code(
            # The config variable, not the ``tsv`` config file: a language data directory of the user's own may hold no configs.
            [*command, "-c", "tessedit_create_tsv=1"],
            tool_name="tesseract",
            stdout_path=output,
            timeout_seconds=IMAGE_TIMEOUT_SECONDS,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        try:
            tsv = output.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            msg = f"E_TOOL_OUTPUT_INVALID: tesseract's TSV is not UTF-8: {exc}"
            raise RuntimeError(msg) from exc
        return _words(tsv)


class _Engine:
    def __init__(self, path: Path, data: list[str], version: str | None, language: str, digests: dict[str, str]) -> None:
        self.path, self.data, self.version, self.language, self.digests = path, data, version, language, digests


def _find_on_path() -> Path | None:
    """``tesseract`` in an absolute entry of PATH: never the current directory, which may be inside evidence."""
    name = "tesseract.exe" if os.name == "nt" else "tesseract"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        directory = Path(entry)
        if entry and directory.is_absolute() and (candidate := directory / name).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _words(tsv: str) -> list[list[dict[str, Any]]]:
    rows = [line.removesuffix("\r").split("\t") for line in tsv.split("\n") if line]
    if not rows or rows[0][0] != "level" or len(rows[0]) != _TSV_COLUMNS:
        msg = "E_TOOL_OUTPUT_INVALID: tesseract wrote no TSV"
        raise RuntimeError(msg)
    lines: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in rows[1:]:
        if len(row) != _TSV_COLUMNS:
            msg = f"E_TOOL_OUTPUT_INVALID: tesseract wrote a TSV line of {len(row)} columns"
            raise RuntimeError(msg)
        # Level 5 is a word.
        if row[0] != "5" or not (text := row[11].strip()):
            continue
        try:
            left, top, width, height = (int(value) for value in row[6:10])
            confidence = round(float(row[10]), 1)
        except ValueError as exc:
            msg = f"E_TOOL_OUTPUT_INVALID: tesseract wrote a word with a box or a confidence that is no number: {exc}"
            raise RuntimeError(msg) from exc
        # In sheet pixels, outwards: the box still covers every pixel the word touches.
        right, bottom = -(-(left + width) // _SCALE), -(-(top + height) // _SCALE)
        left, top = left // _SCALE, top // _SCALE
        width, height = right - left, bottom - top
        word = {"text": text, "confidence": confidence, "left": left, "top": top, "width": width, "height": height}
        lines.setdefault(tuple(row[1:5]), []).append(word)
    return list(lines.values())


def _line(words: list[dict[str, Any]]) -> dict[str, Any]:
    text = " ".join(word["text"] for word in words)
    left, top = min(word["left"] for word in words), min(word["top"] for word in words)
    return {
        "text": text,
        "text_compact": "".join(text.split()),
        "confidence_mean": round(sum(word["confidence"] for word in words) / len(words), 1),
        "confidence_min": min(word["confidence"] for word in words),
        "left": left,
        "top": top,
        "width": max(word["left"] + word["width"] for word in words) - left,
        "height": max(word["top"] + word["height"] for word in words) - top,
    }


def _prepared(canvas: bytearray, side: int) -> bytes:
    """The PGM Tesseract reads: a square RGBA canvas as gray on white, twice as large with a bicubic filter."""
    gray = bytes(
        255 if a == 0 else (77 * r + 150 * g + 29 * b) >> 8 for r, g, b, a in zip(canvas[0::4], canvas[1::4], canvas[2::4], canvas[3::4], strict=True)
    )
    wide = []
    for y in range(side):
        row = gray[y * side : (y + 1) * side]
        padded = row[:1] * 2 + row + row[-1:] * 2
        out = bytearray(2 * side)
        out[0::2] = _near(padded[0 : side + 0], padded[1 : side + 1], padded[2 : side + 2], padded[3 : side + 3])
        out[1::2] = _far(padded[1 : side + 1], padded[2 : side + 2], padded[3 : side + 3], padded[4 : side + 4])
        wide.append(bytes(out))
    rows = []
    for y in range(side):
        a, b, c, d, e = (wide[min(max(y + k, 0), side - 1)] for k in range(-2, 3))
        rows += [_near(a, b, c, d), _far(b, c, d, e)]
    return b"P5\n%d %d\n255\n" % (2 * side, 2 * side) + b"".join(rows)


def _near(a: bytes, b: bytes, c: bytes, d: bytes) -> bytes:
    """The new sample a quarter of a pixel before ``c``: the cubic weights (a = -0.5) in 1024ths."""
    return bytes(
        0 if (v := 232 * q + 888 * r - 24 * p - 72 * s + 512) < 0 else 255 if v > _WHITE else v >> 10 for p, q, r, s in zip(a, b, c, d, strict=True)
    )


def _far(a: bytes, b: bytes, c: bytes, d: bytes) -> bytes:
    """The new sample a quarter of a pixel after ``b``: the mirror of :func:`_near`."""
    return bytes(
        0 if (v := 888 * q + 232 * r - 72 * p - 24 * s + 512) < 0 else 255 if v > _WHITE else v >> 10 for p, q, r, s in zip(a, b, c, d, strict=True)
    )
