# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading one source of a search: a normalized store, a TSV of extracted strings, or a text file (docs/mcp/06「走査」).

A source is read in a worker process; what it is given and what it answers are plain values.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.indicators import textfiles
from atoami.indicators.scan import BATCH_CHARACTERS, MAX_SAMPLES, ScanFailed, Scanner, Tally, excerpt, full
from atoami.mcp.query_profile import capability_fields, filterable
from atoami.mcp.record_sql import Row, column_expr, contains_holds, from_clause, open_store
from atoami.mcp.row_ref import encode_row_ref, id_fields, ref_of_row

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

SCAN_FAILED = "scan_failed"
UNREADABLE = "unreadable"
CHANGED = "changed"

STRINGS_TOOL = "search_strings"
_BATCH_ROWS = 50_000
_SEARCH_MIN_CHARACTERS = 3
#: The columns a hash of each length is stored in.
_HASH_COLUMNS = {
    ("amcache_file_entries", "sha1"): 40,
    ("vol_windows_registry_amcache", "sha1"): 40,
    ("amcache_file_entries", "sha256"): 64,
    ("chromium_cache", "body_sha256"): 64,
    ("chromium_cache_storage", "body_sha256"): 64,
    ("firefox_cache", "data_sha256"): 64,
}
_DETAIL_HASH = re.compile(r"\b(?:SHA1=[0-9A-Fa-f]{40}|SHA256=[0-9A-Fa-f]{64}|MD5=[0-9A-Fa-f]{32})\b")
_CONTROLS = bytes.maketrans(b"\0\r", b"\x1f\x1f")
_CODECS = {"utf-8": "utf-8", "utf-16le": "utf-16-le", "utf-16be": "utf-16-be", "cp932": "cp932"}


@dataclass(frozen=True, slots=True)
class Source:
    """Where a part of the search reads: a store (``capability``), or a file of evidence (``path``)."""

    host_id: str
    artifact_id: str
    kind: str  # "store" | "strings" | "file"
    capability: str | None = None
    path: str | None = None
    offset_space: str | None = None

    @property
    def name(self) -> str:
        return self.capability if self.path is None else self.path  # type: ignore[return-value]

    def key(self) -> tuple[str, str, str, str, str]:
        return (self.host_id, self.artifact_id, self.kind, self.name, self.offset_space or "")

    def to_json(self) -> dict[str, Any]:
        return {name: value for name, value in asdict(self).items() if value is not None}


@dataclass(frozen=True, slots=True)
class Unit:
    """One source and the file it is read from."""

    source: Source
    file: str
    case_id: str
    #: ``store``: the store's generation digest (what a ``_ref`` carries).
    generation: str = ""
    store_id: str | None = None
    #: ``strings``: the size the TSV must have.
    size: int = -1
    #: ``file``: the sha256 the verification measured.
    sha256: str = ""


@dataclass(slots=True)
class Scanned:
    """What reading one unit found."""

    source: Source
    #: Whether any of the content was read: such a source is one the result is derived from.
    read: bool = False
    #: Why the source was not read to the end (``None`` when it was).
    reason: str | None = None
    hits: dict[int, Tally] = field(default_factory=dict)
    rows: int = 0
    #: How many values each length of hash was stored as.
    hashes: dict[int, int] = field(default_factory=dict)


def file_stamp(path: str) -> list[int]:
    info = os.stat(path)  # noqa: PTH116 -- every field, ctime and the inode included
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev]


# --- normalized stores ------------------------------------------------------------------


def _decoded_strings(value: str) -> Iterator[str]:
    """The strings of a cell: the cell, or, for a cell of JSON, every key and value however deeply JSON is nested in its strings."""
    pending: list[Any] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if item[:1] in ("{", "["):
                try:
                    document = json.loads(item, parse_int=str, parse_float=str, parse_constant=str)
                except (ValueError, RecursionError):
                    yield item
                    continue
                pending.append(document)
                continue
            yield item
        elif isinstance(item, dict):
            yield from item.keys()
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif item is not None:
            yield json.dumps(item)


@dataclass(slots=True)
class _Batch:
    """Rows waiting to be scanned: the distinct strings of their cells, and which row has which."""

    strings: dict[str, int] = field(default_factory=dict)
    rows: list[tuple[tuple[Any, ...], list[tuple[str, int]]]] = field(default_factory=list)
    characters: int = 0

    def add(self, row: tuple[Any, ...], columns: list[str]) -> None:
        cells: list[tuple[str, int]] = []
        for column, value in zip(columns, row, strict=False):
            if not isinstance(value, str) or not value:
                continue
            for text in _decoded_strings(value):
                index = self.strings.get(text)
                if index is None:
                    index = self.strings[text] = len(self.strings)
                    self.characters += len(text)
                cells.append((column, index))
        self.rows.append((row, cells))


def _record_hits(unit: Unit, scanner: Scanner, batch: _Batch, columns: list[str], result: Scanned) -> None:
    strings = list(batch.strings)
    found = scanner.scan_strings(strings)
    if not found:
        return
    capability = unit.source.capability
    assert capability is not None  # noqa: S101 -- a store unit names its Capability
    accepts = filterable(capability)
    ids = id_fields(capability)
    for row, cells in batch.rows:
        per_value: dict[int, list[tuple[str, int]]] = {}
        for column, index in cells:
            for value in found.get(index, ()):
                per_value.setdefault(value, []).append((column, index))
        for value, matched in per_value.items():
            tally = result.hits.setdefault(value, Tally())
            if not tally.add_unit():
                continue
            tally.columns += [column for column in dict.fromkeys(column for column, _ in matched) if column not in tally.columns]
            if len(tally.samples) >= MAX_SAMPLES and tally.query is not None:
                continue
            column, index = matched[0]
            text = strings[index]
            start, end = found[index][value]
            if len(tally.samples) < MAX_SAMPLES:
                source_name = row[len(columns)]
                values = dict(zip(ids, row[len(columns) + 1 :], strict=True))
                values |= {"_host_id": unit.source.host_id, "_artifact_id": unit.source.artifact_id, "_source": source_name}
                ref = ref_of_row(case_id=unit.case_id, capability=capability, row=Row(values, []), generation=unit.generation)
                tally.samples.append({"_ref": encode_row_ref(ref), "column": column, "text": excerpt(text, start, end)})
            if tally.query is None:
                texts = [(column, strings[index][slice(*found[index][value])]) for column, index in matched]
                tally.query = _record_query(unit, accepts, {column: row[columns.index(column)] for column, _ in texts}, texts)


def _record_query(unit: Unit, accepts: Mapping[str, Sequence[str]], cells: dict[str, Any], matched: list[tuple[str, str]]) -> dict[str, Any] | None:
    """A ``query_records`` call that returns the row, by the first column whose ``contains`` can be told to find what matched."""
    for column, actual in matched:
        if "contains" in accepts.get(column, ()) and contains_holds(column, cells[column], actual):
            arguments: dict[str, Any] = {"case_id": unit.case_id, "host_id": unit.source.host_id, "artifact_id": unit.source.artifact_id}
            # Without a source the query answers from the default one only, which may not be the one that matched.
            arguments |= {"capability": unit.source.capability, "source": "all", "where": {column: {"contains": actual}}}
            return {"tool": "query_records", "arguments": arguments}
    return None


def _note_hashes(capability: str, columns: list[str], row: tuple[Any, ...], result: Scanned) -> None:
    for column, value in zip(columns, row, strict=False):
        if not value or not isinstance(value, str):
            continue
        if (length := _HASH_COLUMNS.get((capability, column))) is not None:
            result.hashes[length] = result.hashes.get(length, 0) + 1
        elif column == "details":
            for found in _DETAIL_HASH.findall(value):
                length = len(found.partition("=")[2])
                result.hashes[length] = result.hashes.get(length, 0) + 1


def _scan_store(unit: Unit, scanner: Scanner, result: Scanned) -> None:
    capability = unit.source.capability
    assert capability is not None  # noqa: S101
    with contextlib.closing(open_store(Path(unit.file))) as conn:
        statement = from_clause(capability)
        present = {str(row[0]) for row in conn.execute(f"SELECT * FROM {statement} LIMIT 0").description}  # noqa: S608 -- schema names
        columns = [name for name in capability_fields(capability) if not name.startswith("_") and name in present]
        selected = [column_expr(capability, name) for name in [*columns, "_source", *id_fields(capability)]]
        cursor = conn.execute(f"SELECT {', '.join(selected)} FROM {statement} ORDER BY r.id")  # noqa: S608 -- names come from the profile
        result.read = True
        batch = _Batch()
        for row in cursor:
            batch.add(row, columns)
            result.rows += 1
            _note_hashes(capability, columns, row, result)
            if batch.characters >= BATCH_CHARACTERS or len(batch.rows) >= _BATCH_ROWS:
                scanner.check()
                _record_hits(unit, scanner, batch, columns, result)
                batch = _Batch()
        _record_hits(unit, scanner, batch, columns, result)


# --- extracted strings and text files ---------------------------------------------------


def _strings_query(unit: Unit, actual: str, extra: dict[str, Any], *, longest: int) -> dict[str, Any] | None:
    """A ``search_strings`` call that hits where ``actual`` was found, or ``None`` when the tool would not take it."""
    if not _SEARCH_MIN_CHARACTERS <= len(actual) <= longest or any(mark in actual for mark in "\t\r\n\0"):
        return None
    arguments: dict[str, Any] = {"case_id": unit.case_id, "host_id": unit.source.host_id, "artifact_id": unit.source.artifact_id}
    arguments |= {"path": unit.source.path, "pattern": actual, "ignore_case": True} | extra
    return {"tool": STRINGS_TOOL, "arguments": arguments}


def _add_string_hits(unit: Unit, scanner: Scanner, result: Scanned, line: bytes, *, skip: frozenset[int]) -> None:
    """What the string of one TSV line (offset, encoding, string) matches."""
    extra: dict[str, Any] = {} if unit.source.offset_space != "compressed_store" else {"offset_space": "compressed_store", "store_id": unit.store_id}
    fields = line.rstrip(b"\n").split(b"\t", 2)
    if len(fields) != 3:  # noqa: PLR2004
        return
    text = fields[2].decode("utf-8", errors="replace")
    for value, (start, end) in scanner.find(text, skip).items():
        tally = result.hits.setdefault(value, Tally())
        if not tally.add_unit():
            continue
        if len(tally.samples) < MAX_SAMPLES:
            sample: dict[str, Any] = {"offset": int(fields[0]), "text": excerpt(text, start, end)}
            if unit.source.offset_space is not None:
                sample["offset_space"] = unit.source.offset_space
            if unit.store_id is not None:
                sample["store_id"] = unit.store_id
            tally.samples.append(sample)
        tally.query = tally.query or _strings_query(unit, text[start:end], extra, longest=scanner.max_pattern)


def _scan_strings_file(unit: Unit, scanner: Scanner, result: Scanned) -> None:
    path = Path(unit.file)
    before = file_stamp(unit.file)
    if path.stat().st_size != unit.size:
        result.reason = UNREADABLE
        return
    result.read = True
    result.rows = int(unit.size > 0)
    with path.open("rb") as handle:
        # By pieces, so that a value counted to the limit is left out of what is searched next.
        while piece := handle.read(textfiles.BLOCK_BYTES):
            piece += handle.readline()
            skip = full(result.hits)
            wanted = scanner.candidates_in(piece, ignore_case=True, skip=skip)
            if not wanted:
                scanner.check()
                continue
            lines = piece.split(b"\n")
            for number in wanted:
                _add_string_hits(unit, scanner, result, lines[number - 1], skip=skip)
    if file_stamp(unit.file) != before:
        result.hits.clear()
        result.reason = CHANGED


def _folded(block: textfiles.Block, charset: str) -> bytes:
    """The block as ripgrep is given it: casefolded UTF-8, one line for each of its lines."""
    if charset in ("utf-8", "cp932") and block.data.isascii():
        return block.data.translate(_CONTROLS).lower()
    text = block.data.decode(_CODECS[charset], errors="replace").casefold()
    return text.replace("\0", "\x1f").replace("\r", "\x1f").encode("utf-8", errors="replace")


def _scan_block(unit: Unit, scanner: Scanner, reader: textfiles.TextFileReader, block: textfiles.Block, result: Scanned) -> None:
    skip = full(result.hits)
    wanted = scanner.candidates_in(_folded(block, reader.charset), skip=skip)
    if not wanted:
        return
    lines = block.lines(reader.newline)
    carriage = "\r".encode(_CODECS[reader.charset])
    for position in wanted:
        number, offset, data = lines[position - 1]
        text = data.removesuffix(carriage).decode(_CODECS[reader.charset], errors="replace")
        for value, (start, end) in scanner.find(text, skip).items():
            tally = result.hits.setdefault(value, Tally())
            if not tally.add_unit():
                continue
            if len(tally.samples) < MAX_SAMPLES:
                tally.samples.append({"line": number, "offset": offset, "text": excerpt(text, start, end)})
            if tally.query is None and not reader.compressed:
                tally.query = _strings_query(unit, text[start:end], {"offset_from": offset, "offset_to": offset}, longest=scanner.max_pattern)


def _scan_text_file(unit: Unit, scanner: Scanner, result: Scanned) -> None:
    before = file_stamp(unit.file)
    reader, handle = textfiles.read_text_file(Path(unit.file), scanner.check)
    with handle:
        result.read = True
        if reader.compressed:
            result.source = Source(**{**result.source.to_json(), "offset_space": "decompressed"})
        if reader.kind == textfiles.TEXT:
            for block in reader.blocks():
                result.rows += 1
                _scan_block(unit, scanner, reader, block, result)
            result.reason = reader.problem
        else:
            result.reason = reader.problem or reader.kind
        digest = reader.finish()
    if digest != unit.sha256 or file_stamp(unit.file) != before:
        result.hits.clear()
        result.reason = CHANGED


_READERS = {"store": _scan_store, "strings": _scan_strings_file, "file": _scan_text_file}


def scan_unit(unit: Unit, scanner: Scanner) -> Scanned:
    """Read one source. A source that cannot be read says so; only a cancellation or the deadline ends the job."""
    result = Scanned(unit.source)
    scanner.check()
    try:
        _READERS[unit.source.kind](unit, scanner, result)
    except ScanFailed:
        result.hits.clear()
        result.reason = SCAN_FAILED
    except (OSError, sqlite3.Error, ValueError):
        result.hits.clear()
        result.reason = UNREADABLE
    return result
