# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""RDP bitmap caches read by ``juntei parse-file rdp-cache``: a row per tile and PNG sheets of the tiles (design 10.17).

The sheets are published like the string tables of memory images (design 8 「rawの公開」): under a directory no earlier run
used, renamed into place as the last step before the rows that point at it are committed.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from atoami.core.meta import NORMALIZED_DB_FILENAME
from atoami.runners.juntei import rdp_tiles
from atoami.runners.juntei.juntei import _FlatJunteiRunner
from atoami.runners.tool_exec import require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from atoami.runners.base import RunContext

#: Below the Capability directory. ``sheet`` in a row is relative to it.
RAW_DIR = PurePosixPath("raw/juntei")
GENERATION_PREFIX = "sheets-"
_TEMP_DIR = "_tmp"

RDP_COLUMNS = (
    "user",
    "tile_index",
    "width",
    "height",
    "single_color",
    "key",
    "format",
    "format_version",
    "bits_per_pixel",
    "compressed",
    "flags",
    "offset",
    "problems",
    "source_file",
    "row_index",
)


class RdpCacheTilesRunner(_FlatJunteiRunner):
    """``rdp_cache_dir`` -> rdp_cache_tiles. A tile has no time and no destination."""

    supported_artifact_types = (ArtifactType.RDP_CACHE_DIR,)
    merge_operation = "juntei rdp cache merge"
    subcommand = "rdp-cache"
    label = "rdp_cache_dir"
    fields = frozenset(
        {
            "SourceFile",
            "User",
            "TileIndex",
            "Width",
            "Height",
            "SingleColor",
            "TileImage",
            "Collage",
            "RemnantImage",
            "Key",
            "Format",
            "FormatVersion",
            "BitsPerPixel",
            "Compressed",
            "Flags",
            "Offset",
            "Problems",
        }
    )
    columns = RDP_COLUMNS

    def __init__(self) -> None:
        super().__init__()
        self._artifact = Path()
        self._temp = Path()
        #: The directory this run publishes, once it is in place.
        self._published: Path | None = None

    @staticmethod
    def is_input(path: Path) -> bool:
        name = path.name.lower()
        cache = (name.startswith("cache") and name.endswith(".bin")) or (name.startswith("bcache") and name.endswith(".bmc"))
        # An empty cache file is common and holds nothing to warn about.
        return cache and path.stat().st_size > 0

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        capability_dir = context.output_dir / context.capability
        self._artifact = artifact_path
        self._temp = capability_dir / _TEMP_DIR
        _remove_generations(capability_dir, keep=_referenced_generations(capability_dir / NORMALIZED_DB_FILENAME))
        shutil.rmtree(self._temp, ignore_errors=True)
        try:
            self._temp.mkdir(parents=True)
            records = self._records(context, tool_path=tool_path, artifact_path=artifact_path)
            return self._merge_and_export(context=context, incoming=self._rows(context, records))
        finally:
            shutil.rmtree(self._temp, ignore_errors=True)

    def _launch(self, context: RunContext, *, tool_path: Path, artifact_path: Path, output: Path, inputs: set[str]) -> bool:
        del context, inputs
        command = [str(tool_path), "parse-file", self.subcommand, "-d", str(artifact_path), "-t", "jsonl", "-o", str(output)]
        run_tool([*command, "-x", str(self._temp / "images"), "-C", "-q", "-K"], tool_name="juntei")
        require_tool_output(output, "juntei")
        return True

    def _source_name_of(self, source_file: str, output: Path) -> str:
        del output
        # Juntei names the file below the folder it was given.
        return source_file.removeprefix(str(self._artifact).replace("\\", "/").rstrip("/") + "/")

    def _rows(self, context: RunContext, records: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        """Build the sheets in ``_tmp/``, yield the rows, and then publish the directory the rows point at."""
        rows = []
        sheets: dict[tuple[str, int], list[tuple[dict[str, Any], Path]]] = {}
        for record in records:
            row = self._row(context, record)
            row.update({"sheet": None, "sheet_cell": None, "sheet_rtl_sha256": None, "sheet_ltr_sha256": None})
            if record.get("remnant_image"):
                row["details"] = json.dumps({**record["unknown_fields"], "remnant": True}, ensure_ascii=False, separators=(",", ":"))
            rows.append(row)
            if image := record.get("tile_image"):
                block = int(record["tile_index"]) // rdp_tiles.TILES_PER_SHEET
                sheets.setdefault((record["source_file"], block), []).append((row, Path(image)))

        mark = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        generation = f"{GENERATION_PREFIX}{mark}"
        staged = self._temp / generation
        staged.mkdir()
        files: dict[str, int] = {}
        names: list[str] = []
        for (source_file, block), tiles in sorted(sheets.items()):
            stem = f"{files.setdefault(source_file, len(files)):03d}-{block:05d}"
            targets = {order: staged / f"{stem}.{order}.png" for order in rdp_tiles.ORDERS}
            cells = [(int(row["tile_index"]) % rdp_tiles.TILES_PER_SHEET, image) for row, image in tiles]
            try:
                rdp_tiles.write_sheets(cells, targets)
            except (FileNotFoundError, ValueError) as exc:
                msg = f"E_TOOL_OUTPUT_INVALID: juntei's tile image for {source_file} is missing or cannot be read: {exc}"
                raise RuntimeError(msg) from exc
            digests = {order: hashlib.sha256(path.read_bytes()).hexdigest() for order, path in targets.items()}
            names.extend(path.name for path in targets.values())
            for (row, _), (cell, _) in zip(tiles, cells, strict=True):
                row["sheet"] = f"{generation}/{stem}"
                row["sheet_cell"] = cell
                row["sheet_rtl_sha256"], row["sheet_ltr_sha256"] = digests["rtl"], digests["ltr"]

        yield from rows
        if names:
            target = self.raw_dir(context, "juntei") / generation
            # The same file system as ``_tmp/``, and a name never used before: a rename that replaces nothing.
            staged.replace(target)
            self._published = target
            context.raw_output_paths = [(RAW_DIR / generation / name).as_posix() for name in names]

    def _merge_records(self, *, normalized_db_path: Path, incoming: Iterable[dict[str, Any]], context: RunContext) -> None:
        """Commit the rows; a failure before the commit takes the new sheets back, a success lets the earlier ones go."""
        try:
            super()._merge_records(normalized_db_path=normalized_db_path, incoming=incoming, context=context)
        except BaseException:
            if self._published is not None:
                shutil.rmtree(self._published, ignore_errors=True)
            context.raw_output_paths = []
            raise
        _remove_generations(normalized_db_path.parent, keep=set() if self._published is None else {self._published.name})


def _remove_generations(capability_dir: Path, *, keep: set[str] | None) -> None:
    """Delete the sheet directories no committed row points at; with an unreadable store nothing can be told."""
    directory = capability_dir / RAW_DIR
    if keep is None or not directory.is_dir():
        return
    for entry in directory.iterdir():
        if entry.name.startswith(GENERATION_PREFIX) and entry.name not in keep and not entry.is_symlink():
            with contextlib.suppress(OSError):
                shutil.rmtree(entry)


def _referenced_generations(store: Path) -> set[str] | None:
    """The generation directories the committed rows point at; None when the store cannot be read."""
    if not store.is_file():
        return set()
    try:
        with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as conn:
            return {str(row[0]).split("/", 1)[0] for row in conn.execute("SELECT DISTINCT sheet FROM records WHERE sheet IS NOT NULL")}
    except sqlite3.Error:
        return None
