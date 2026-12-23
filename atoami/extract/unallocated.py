# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Strings of the NTFS free clusters: the ``generate: unallocated_strings`` target (docs/design/15.4「未確保領域の文字列」, ADR-0156).

The clusters ``$Bitmap`` marks free are streamed out of the image into one pstrings process, which writes one TSV per
encoding. Nothing of the free space itself is written, only the strings and the segment table handed to pstrings.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

from atoami.config import load_tool_path
from atoami.runners.strings.tsv import TsvError, check_tsv
from atoami.runners.tool_exec import require_tool, run_tool_with_input

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.extract.image_source import ImageSource, VolumeRef

#: What a string that starts in a free run may read on past the run's end, whatever the bytes there hold.
EXTENSION_LENGTH = 64 * 1024

#: The files of the derived artifact; the two TSVs are pstrings' ``-o`` outputs, one per encoding.
SEGMENTS_NAME = "segments.tsv"
TSV_NAMES = ("strings-ascii.tsv", "strings-utf16le-ascii.tsv")
OUTPUT_PATTERN = "strings-{encoding}.tsv"
ENCODINGS = "ascii,utf16le-ascii"
TOOL_KEY = "pstrings"
TOOL_NAME = "pstrings"
TEMP_DIR_NAME = "_unallocated_tmp"

#: How much of the volume is read at a time on its way to pstrings.
_READ_CHUNK = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Segment:
    """One free run of the volume and the bytes after it a string may run into."""

    base_offset: int
    owned_length: int
    extension_length: int

    @property
    def length(self) -> int:
        """The bytes of the volume this segment sends to pstrings."""
        return self.owned_length + self.extension_length


_ALL_IN_USE = 0xFF


def _scan_bits(value: int, base: int, width: int, start: int | None, runs: list[tuple[int, int]]) -> int | None:
    """Fold the first ``width`` bits of one bitmap byte (cluster ``base`` on) into ``runs``; return the start of the run still open, if any."""
    for bit in range(width):
        if (value >> bit) & 1:
            if start is not None:
                runs.append((start, base + bit - start))
                start = None
        elif start is None:
            start = base + bit
    return start


def free_byte_ranges(bitmap: bytes, cluster_size: int, volume_size: int) -> list[tuple[int, int]]:
    """``(offset, length)`` in bytes on the volume of each run of free clusters, in order.

    A set bit is a cluster in use. Bits past the end of the volume are not looked at (they are padding). A bitmap with fewer
    bits than the volume has clusters says nothing about the clusters it lacks, so it is refused rather than read as a smaller volume.
    """
    covered = volume_size // cluster_size
    if len(bitmap) * 8 < covered:
        msg = f"E_EXTRACT_IO_FAILED: $Bitmap holds {len(bitmap) * 8} bits for {covered} clusters"
        raise RuntimeError(msg)
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for index in range((covered + 7) // 8):
        if bitmap[index] == _ALL_IN_USE and start is None:
            continue
        base = index * 8
        start = _scan_bits(bitmap[index], base, min(8, covered - base), start, runs)
    if start is not None:
        runs.append((start, covered - start))
    return [(first * cluster_size, count * cluster_size) for first, count in runs]


def segments_of(ranges: list[tuple[int, int]], volume_size: int) -> list[Segment]:
    """The pstrings segments of free ranges: each range owned, then up to 64 KiB after it, cut at the end of the volume."""
    return [Segment(offset, length, min(EXTENSION_LENGTH, volume_size - (offset + length))) for offset, length in ranges]


def segments_table(segments: list[Segment]) -> str:
    """The table pstrings' ``--segments`` reads: ``<base_offset>\\t<owned_length>\\t<extension_length>`` per line."""
    return "".join(f"{item.base_offset}\t{item.owned_length}\t{item.extension_length}\n" for item in segments)


def resolve_pstrings(tools_config_path: Path) -> Path:
    """The ``tools.pstrings`` path of the tools config, or the reason it cannot be had."""
    return load_tool_path(
        tools_config_path,
        TOOL_KEY,
        missing_error=f"E_CONFIG_TOOL_{TOOL_NAME.upper()}_REQUIRED: config.tools.{TOOL_KEY} is required",
    )


def _volume_chunks(image: ImageSource, volume_ref: VolumeRef, segments: list[Segment]) -> Iterator[bytes]:
    """The bytes of every segment in order, each segment ``owned + extension`` long."""
    for segment in segments:
        offset = segment.base_offset
        left = segment.length
        while left:
            chunk = image.read_volume(volume_ref, offset, min(left, _READ_CHUNK))
            if not chunk:
                msg = f"E_EXTRACT_IO_FAILED: the volume ended at {offset}, inside a free run"
                raise RuntimeError(msg)
            yield chunk
            offset += len(chunk)
            left -= len(chunk)


def generate(  # noqa: PLR0913 -- the volume to read, the table, the tool, and the two directories are separate facts
    image: ImageSource,
    volume_ref: VolumeRef,
    segments: list[Segment],
    *,
    pstrings: Path,
    output_dir: Path,
    temp_dir: Path,
) -> None:
    """Write ``strings-*.tsv`` and ``segments.tsv`` of ``segments`` into ``output_dir``, using ``temp_dir`` as pstrings' scratch.

    ``temp_dir`` is made empty first and removed whatever happens. The TSVs are written by pstrings straight into it, checked
    there, and only then moved to ``output_dir``. Nothing is published here; the caller publishes the whole staging tree.
    """
    require_tool(pstrings, TOOL_NAME)
    shutil.rmtree(temp_dir, ignore_errors=True)
    temp_dir.mkdir(parents=True)
    try:
        table = temp_dir / SEGMENTS_NAME
        table.write_text(segments_table(segments), encoding="ascii", newline="")
        run_tool_with_input(
            [
                str(pstrings),
                "-",
                "--segments",
                str(table),
                "-e",
                ENCODINGS,
                "--line-ending",
                "lf",
                "-o",
                str(temp_dir / OUTPUT_PATTERN),
                "--temp-dir",
                str(temp_dir),
            ],
            _volume_chunks(image, volume_ref, segments),
            tool_name=TOOL_NAME,
        )
        for name in TSV_NAMES:
            written = temp_dir / name
            try:
                check_tsv(written)
            except FileNotFoundError as exc:
                msg = f"E_PARSE_FAILED: pstrings wrote no {name}"
                raise ValueError(msg) from exc
            except TsvError as exc:
                msg = f"E_PARSE_FAILED: {name} {exc}"
                raise ValueError(msg) from exc
        output_dir.mkdir(parents=True, exist_ok=True)
        for name in (*TSV_NAMES, SEGMENTS_NAME):
            shutil.move(temp_dir / name, output_dir / name)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
