# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""RDP bitmap caches read by ``juntei parse-file rdp-cache``: a row per tile and PNG sheets of the tiles (design 10.17).

The sheets are published like the string tables of memory images (design 8 「rawの公開」): under a directory no earlier run
used, renamed into place as the last step before the rows that point at it are committed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from atoami.core.meta import NORMALIZED_DB_FILENAME
from atoami.core.orphan_cleanup import is_link, remove_published_sheets
from atoami.runners.juntei import rdp_tiles
from atoami.runners.juntei.juntei import W_NO_RECORDS, _FlatJunteiRunner
from atoami.runners.tool_exec import require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from atoami.runners.base import RunContext

#: Below the Capability directory. ``sheet`` in a row is relative to it.
RAW_DIR = PurePosixPath("raw/juntei")
GENERATION_PREFIX = "sheets-"
_TEMP_DIR = "_tmp"
#: The names Juntei takes for a cache (seen with 1.5.1).
_CACHE_NAME = re.compile(r"cache[0-9]+\.bin|bcache[0-9]*\.bmc", re.IGNORECASE)
#: What Juntei prints, ending with 1 and writing no file, when files have cache names and it read a tile cache from none of them.
_NOTHING_MESSAGES = ("None of the files with cache names are RDP bitmap caches.", "Cache files parsed: 0 (")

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


class _RdpCacheRunner(_FlatJunteiRunner):
    """What reads the tiles of ``rdp_cache_dir`` with Juntei, into a temporary directory below the Capability's own."""

    supported_artifact_types = (ArtifactType.RDP_CACHE_DIR,)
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

    def __init__(self) -> None:
        super().__init__()
        self._artifact = Path()
        self._temp = Path()

    @staticmethod
    def is_input(path: Path) -> bool:
        # An empty cache file is common and holds nothing to warn about.
        return _CACHE_NAME.fullmatch(path.name) is not None and path.stat().st_size > 0

    def _prepare(self, context: RunContext, artifact_path: Path) -> Path:
        """Set where this run works and return the Capability directory; refuse one that leads elsewhere."""
        capability_dir = context.output_dir / context.capability
        self._artifact = artifact_path
        self._temp = capability_dir / _TEMP_DIR
        # Juntei's output, the images and the deletions all go below these: a link would take them out of the case.
        for directory in (capability_dir, capability_dir / "raw", capability_dir / RAW_DIR, self._temp):
            if is_link(directory):
                msg = f"E_PATH_INVALID: the output directory is a link: {directory}"
                raise RuntimeError(msg)
        return capability_dir

    def _launch(self, context: RunContext, *, tool_path: Path, artifact_path: Path, output: Path, inputs: set[str]) -> bool:
        command = [str(tool_path), "parse-file", self.subcommand, "-d", str(artifact_path), "-t", "jsonl", "-o", str(output)]
        completed = run_tool([*command, "-x", str(self._temp / "images"), "-C", "-q", "-K"], tool_name="juntei", accepted_exit_codes=(0, 1))
        if completed.returncode:
            if output.exists() or not any(message in completed.stdout for message in _NOTHING_MESSAGES):
                msg = f"E_TOOL_EXEC_FAILED: juntei exited with code {completed.returncode}: {completed.stdout.strip()[-500:]}"
                raise RuntimeError(msg)
            warning = self._warning(W_NO_RECORDS, context, reason="Juntei wrote no record for a file", count=len(inputs), first=min(inputs))
            context.warnings.append(warning)
            return False
        require_tool_output(output, "juntei")
        return True

    def _source_name_of(self, source_file: str, output: Path) -> str:
        del output
        # Juntei names the file below the folder it was given.
        return source_file.removeprefix(str(self._artifact).replace("\\", "/").rstrip("/") + "/")

    def _sheet_tiles(self, records: Iterable[dict[str, Any]]) -> Iterator[tuple[tuple[int, int], list[dict[str, Any]]]]:
        """The records of one sheet at a time, as ``((file number, sheet number), records)``.

        Juntei writes the tiles of a file together and in order, so only one sheet is held.
        """
        files: dict[str, int] = {}
        done: set[tuple[int, int]] = set()
        current: tuple[int, int] | None = None
        held: list[dict[str, Any]] = []
        for record in records:
            key = (files.setdefault(record["source_file"], len(files)), int(record["tile_index"]) // rdp_tiles.TILES_PER_SHEET)
            if key != current:
                if current is not None:
                    yield current, held
                    done.add(current)
                if key in done:
                    msg = f"E_TOOL_OUTPUT_INVALID: juntei's tiles of {record['source_file']} are not in order"
                    raise RuntimeError(msg)
                current, held = key, []
            held.append(record)
        if current is not None:
            yield current, held


class RdpCacheTilesRunner(_RdpCacheRunner):
    """``rdp_cache_dir`` -> rdp_cache_tiles. A tile has no time and no destination."""

    merge_operation = "juntei rdp cache merge"
    columns = RDP_COLUMNS

    def __init__(self) -> None:
        super().__init__()
        #: The directory this run publishes, once it is in place, and the files in it.
        self._published: Path | None = None
        self._names: list[str] = []

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        capability_dir = self._prepare(context, artifact_path)
        if (keep := _referenced_generations(capability_dir / NORMALIZED_DB_FILENAME)) is not None:
            remove_published_sheets(capability_dir, keep=keep)
        self._published, self._names = None, []
        shutil.rmtree(self._temp, ignore_errors=True)
        try:
            self._temp.mkdir(parents=True)
            records = self._records(context, tool_path=tool_path, artifact_path=artifact_path)
            return self._merge_and_export(context=context, incoming=self._rows(context, records))
        finally:
            shutil.rmtree(self._temp, ignore_errors=True)

    def _rows(self, context: RunContext, records: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        """Build the sheets in ``_tmp/`` one at a time, yield their rows, and then publish the directory the rows point at."""
        mark = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        generation = f"{GENERATION_PREFIX}{mark}"
        staged = self._temp / generation
        staged.mkdir()
        for key, held in self._sheet_tiles(records):
            rows: list[dict[str, Any]] = []
            cells: list[tuple[int, Path]] = []
            for record in held:
                row = self._row(context, record)
                row.update({"sheet": None, "sheet_cell": None, "sheet_rtl_sha256": None, "sheet_ltr_sha256": None})
                if record.get("remnant_image"):
                    row["details"] = json.dumps({**record["unknown_fields"], "remnant": True}, ensure_ascii=False, separators=(",", ":"))
                rows.append(row)
                if image := record.get("tile_image"):
                    row["sheet_cell"] = int(record["tile_index"]) % rdp_tiles.TILES_PER_SHEET
                    cells.append((row["sheet_cell"], Path(image)))
            self._write_sheet(staged, key, rows, cells)
            yield from rows
        if self._names:
            target = self.raw_dir(context, "juntei") / generation
            # The same file system as ``_tmp/``, and a name never used before: a rename that replaces nothing.
            staged.replace(target)
            self._published = target

    def _write_sheet(self, staged: Path, key: tuple[int, int], rows: list[dict[str, Any]], cells: list[tuple[int, Path]]) -> None:
        """Write both sheets of one block of tiles and point the rows that have an image at them."""
        if not cells:
            return
        stem = f"{key[0]:03d}-{key[1]:05d}"
        targets = {order: staged / f"{stem}.{order}.png" for order in rdp_tiles.ORDERS}
        try:
            rdp_tiles.write_sheets(cells, targets)
        except (FileNotFoundError, ValueError) as exc:
            msg = f"E_TOOL_OUTPUT_INVALID: juntei's tile image is missing or cannot be read: {exc}"
            raise RuntimeError(msg) from exc
        digests = {order: hashlib.sha256(path.read_bytes()).hexdigest() for order, path in targets.items()}
        self._names.extend(path.name for path in targets.values())
        for row in rows:
            if row["sheet_cell"] is not None:
                row["sheet"] = f"{staged.name}/{stem}"
                row["sheet_rtl_sha256"], row["sheet_ltr_sha256"] = digests["rtl"], digests["ltr"]

    def _merge_records(self, *, normalized_db_path: Path, incoming: Iterable[dict[str, Any]], context: RunContext) -> None:
        """Commit the rows; a failure before the commit takes the new sheets back, a success lets the earlier ones go."""
        try:
            super()._merge_records(normalized_db_path=normalized_db_path, incoming=incoming, context=context)
        except BaseException:
            # ``raw_output_paths`` stays None: the sheets the store points at, and their record, are still the earlier ones.
            if self._published is not None:
                shutil.rmtree(self._published, ignore_errors=True)
            raise
        generation = None if self._published is None else self._published.name
        context.raw_output_paths = [] if generation is None else [(RAW_DIR / generation / name).as_posix() for name in self._names]
        remove_published_sheets(normalized_db_path.parent, keep=set() if generation is None else {generation})


def _referenced_generations(store: Path) -> set[str] | None:
    """The generation directories the committed rows point at; None when the store cannot be read."""
    if not store.is_file():
        return set()
    try:
        with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as conn:
            return {str(row[0]).split("/", 1)[0] for row in conn.execute("SELECT DISTINCT sheet FROM records WHERE sheet IS NOT NULL")}
    except sqlite3.Error:
        return None
