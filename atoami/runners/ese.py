# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Opening ESE databases, checking their state and reading their rows, for the runners of SRUM and UAL.

Both read a database of the evidence with dissect.database.ese (docs/design/10-normalized-schema.md 10.8 and 10.9). A database
that was not shut down cleanly is read from a copy to which its transaction logs have been applied, or as it is, with a
warning that says why, when they cannot be (docs/design/08-runner-contract.md「ESEのトランザクションログの適用」,
ADR-0074). The evidence is never written.
"""

from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from dissect.database.ese import ESE
from dissect.database.ese.exception import Error as EseError
from dissect.database.ese.record import Record

from atoami.core.operation_control import OperationCanceledError, raise_if_canceled
from atoami.runners import ese_replay, file_lock
from atoami.runners.common import source_warning
from atoami.runners.registry.hive_state import display_name

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import ExitStack
    from pathlib import Path

    from dissect.database.ese.page import LeafNode, Page
    from dissect.database.ese.table import Table

REASON_FILE_INPUT = "the artifact is a single file, and the logs beside it are not part of it"
W_DIRTY = "W_ESE_DATABASE_DIRTY"
W_LOGS_UNUSED = "W_ESE_LOGS_UNUSED"

#: The directory under the artifact's output that holds the shared results of replays, and what it holds per database.
SHARED_DIR = "_ese"
RECORD_FILE = "replay.json"
LOCK_FILE = "replay.lock"

#: Raised when a change to the replay changes the rows or the decision for the same input (docs/design/08-runner-contract.md).
REPLAY_VERSION = 3

#: ``DBSTATE`` of a database that was shut down cleanly (offset 0x34 of the header).
STATE_CLEAN_SHUTDOWN = 3


class PageLoopError(Exception):
    """A page of a table's tree was reached a second time: a child names an ancestor, or two parents name one page."""


#: What a read of damaged ESE pages raises. The conversion of a value raises ``ValueError`` itself, which must not be
#: swallowed, so the reads and the conversions are kept apart (see :func:`read_rows`). ``RecursionError`` is a loop in the page
#: tree: the page walk recurses into each child page and never ends when a page names an ancestor.
READ_ERRORS = (
    EseError,
    EOFError,
    IndexError,
    KeyError,
    ValueError,
    OverflowError,
    struct.error,
    UnicodeError,
    NotImplementedError,
    OSError,
    RecursionError,
    PageLoopError,
)

_INT64_LIMIT = 1 << 63
_SYSTEM_TABLE_PREFIX = "msys"


@dataclass(slots=True)
class Database:
    """One opened ESE database: where it sits in the artifact and its tables by upper-cased name."""

    source_file: str
    ese: ESE
    tables: dict[str, Table]
    #: The header's shutdown state is not "clean shutdown", and the transaction logs were not applied: the logs hold what the
    #: file does not yet. ``dirty_reason`` says why they were not.
    dirty: bool = False
    dirty_reason: str = ""
    #: The log generations a replay did not use because one before them is missing.
    logs_unused: str | None = None

    def user_tables(self) -> Iterator[Table]:
        """The tables other than ESE's own (``MSys*``)."""
        return (table for upper, table in self.tables.items() if not upper.lower().startswith(_SYSTEM_TABLE_PREFIX))


@dataclass(slots=True)
class Notes:
    """The warnings of a run, merged by (code, reason): a count and the first file (14章)."""

    entries: dict[tuple[str, str], list[Any]] = field(default_factory=dict)

    def add(self, code: str, reason: str, source_file: str, count: int = 1) -> None:
        entry = self.entries.setdefault((code, reason), [0, source_file])
        entry[0] += count

    def warnings(self, *, capability: str, source: str) -> list[str]:
        return [
            source_warning(code, capability=capability, source=source, reason=reason, count=count, first=first)
            for (code, reason), (count, first) in self.entries.items()
        ]


def check_int64(table: str, column: str, value: int) -> int:
    """An integer that fits in SQLite's signed 64 bits; any other fails with the column named."""
    if -_INT64_LIMIT <= value < _INT64_LIMIT:
        return value
    msg = f"E_PARSE_FAILED: {table}: column {column!r} holds {value}, which does not fit in a signed 64-bit integer"
    raise ValueError(msg)


def guid_text(value: object) -> str:
    """A GUID as lower-case text without braces."""
    return str(value).strip("{}").lower()


def find_files(artifact_path: Path, wanted: Callable[[Path], bool]) -> list[Path]:
    """The file itself when the artifact is one, otherwise the files below it that ``wanted`` accepts, in path order."""
    if artifact_path.is_file():
        return [artifact_path]
    return sorted(path for path in artifact_path.rglob("*") if path.is_file() and wanted(path))


def _leaf_nodes(page: Page, seen: set[int]) -> Iterator[LeafNode]:
    """The leaf nodes of ``page``'s tree in the order ``Page.iter_leaf_nodes`` gives them, raising :class:`PageLoopError` at a page reached twice.

    ``Page.iter_leaf_nodes`` recurses into each child with no memory of the pages it has been through, so a page that names an
    ancestor makes it yield the leaves before the loop again and again until the recursion limit. A walk that remembers its
    pages yields each leaf once, then stops.
    """
    if page.num in seen:
        msg = f"page {page.num} is reached a second time"
        raise PageLoopError(msg)
    seen.add(page.num)
    leaf = None
    for node in page.nodes():
        if page.is_leaf:
            yield node
        else:
            for leaf in _leaf_nodes(page.db.page(node.child), seen):
                yield leaf
    if page.is_root and leaf and leaf.tag.page.next_page:  # the engine's own tail: the page after the last leaf of the root
        yield from _leaf_nodes(page.db.page(leaf.tag.page.next_page), seen)


def _records(table: Table) -> Iterator[Record]:
    """The records of ``table`` as ``Table.records`` gives them, but with the page walk of :func:`_leaf_nodes`."""
    seen: set[int] = set()
    for node in _leaf_nodes(table.root, seen):
        yield Record(table, node)


def read_rows(table: Table, *, failed: list[bool], raw_columns: frozenset[str] = frozenset()) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """The rows of one table as (values by column, raw bytes of ``raw_columns``); a break in the pages ends the iteration.

    Each value is read with ``Record.get``, which raises on damaged data. ``Record.as_dict`` would not: it stores the
    failure as the text ``!ERROR! …`` in the column, which is indistinguishable from a value of the evidence.
    """
    names = [column.name for column in table.columns]
    iterator = _records(table)
    while True:
        try:
            record = next(iterator)
            values = {name: value for name in names if (value := record.get(name)) is not None}
            raws = {name: record.get(name, raw=True) for name in raw_columns}
        except StopIteration:
            return
        except READ_ERRORS:
            failed.append(True)
            return
        yield values, raws


def _read(path: Path, stack: ExitStack) -> tuple[ESE, dict[str, Table]] | None:
    try:
        handle = stack.enter_context(path.open("rb"))
        ese = ESE(handle)
        return ese, {table.name.upper(): table for table in ese.tables()}
    except READ_ERRORS:
        return None


def _input_identity(path: Path, source_file: str) -> dict[str, Any]:
    """What a replay of ``path`` depends on: the database and every log beside it, by size and modification time."""

    def stat(item: Path) -> dict[str, Any]:
        info = item.stat()
        return {"name": item.name, "size": info.st_size, "mtime_ns": info.st_mtime_ns}

    logs = sorted(
        (item for item in path.parent.iterdir() if item.suffix.lower() == ese_replay.LOG_SUFFIX and item.is_file()),
        key=lambda item: item.name,
    )
    return {"version": REPLAY_VERSION, "database": {**stat(path), "path": source_file}, "logs": [stat(item) for item in logs]}


def _recorded(directory: Path, identity: dict[str, Any]) -> dict[str, Any] | None:
    """The outcome recorded in ``directory`` when it was made for exactly ``identity``."""
    try:
        record = json.loads((directory / RECORD_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(record, dict) and record.get("input") == identity and isinstance(record.get("outcome"), dict):
        return record["outcome"]
    return None


def _shared_outcome(path: Path, source_file: str, shared_dir: Path) -> tuple[Path, dict[str, Any]]:
    """The outcome of replaying ``path``, made once and kept for every task and run with the same input (ADR-0080)."""
    directory = shared_dir / hashlib.sha256(source_file.encode("utf-8")).hexdigest()[:16]
    identity = _input_identity(path, source_file)
    outcome = _recorded(directory, identity)
    if outcome is not None:
        return directory, outcome
    directory.mkdir(parents=True, exist_ok=True)
    with file_lock.exclusive(directory / LOCK_FILE):
        outcome = _recorded(directory, identity)
        if outcome is None:
            # A failure to read or write a file is not a decision about the input, so it is not recorded: the next task tries again.
            for stale in directory.iterdir():
                if stale.name != LOCK_FILE:
                    stale.unlink()
            result = ese_replay.replay(path, directory, path.name)
            try:
                # A decision reached while the operation is canceled may be only the first thing a stopped replay found: do not record it.
                raise_if_canceled("recording the result of replaying the ESE transaction logs")
            except OperationCanceledError:
                if result.path is not None:
                    result.path.unlink(missing_ok=True)
                raise
            outcome = {"copy": result.path.name if result.path else None, "reason": result.reason, "unused": result.unused}
            if not result.transient:
                temporary = directory / f"{RECORD_FILE}.tmp"
                temporary.write_text(json.dumps({"input": identity, "outcome": outcome}), encoding="utf-8")
                temporary.replace(directory / RECORD_FILE)
    return directory, outcome


def _open(path: Path, source_file: str, stack: ExitStack, shared_dir: Path | None) -> Database | None:
    """Open ``path`` as an ESE database; None when it is not one.

    A database that was not shut down cleanly is opened from a copy with its transaction logs applied when that can be done;
    ``shared_dir`` is where the copy is kept for the other tasks and runs that read the same database.
    """
    original = _read(path, stack)
    if original is None:
        return None
    ese, tables = original
    if ese.header.dbstate == STATE_CLEAN_SHUTDOWN:
        return Database(source_file=source_file, ese=ese, tables=tables)
    if shared_dir is None:
        return Database(source_file=source_file, ese=ese, tables=tables, dirty=True, dirty_reason=REASON_FILE_INPUT)
    directory, outcome = _shared_outcome(path, source_file, shared_dir)
    reason = outcome["reason"]
    if outcome["copy"] is not None:
        replayed = _read(directory / outcome["copy"], stack)
        if replayed is not None:
            return Database(source_file=source_file, ese=replayed[0], tables=replayed[1], logs_unused=outcome["unused"])
        reason = "the database made by applying the logs could not be read"
    return Database(source_file=source_file, ese=ese, tables=tables, dirty=True, dirty_reason=reason or "")


def open_databases(  # noqa: PLR0913 -- the two codes are the caller's own warning vocabulary
    paths: list[Path],
    artifact_path: Path,
    stack: ExitStack,
    notes: Notes,
    *,
    invalid_code: str,
    unreadable_code: str,
    shared_dir: Path | None = None,
) -> list[Database]:
    """Open every path; note the ones that are no ESE database.

    Fails with ``invalid_code`` when not one of them opens, the way a runner fails when it has nothing to read. A database
    that was not shut down cleanly is opened all the same: from a copy with its logs applied when ``shared_dir`` is given (the
    artifact is a directory) and that works. The runner says what was not done with :func:`note_dirty` for the ones it reads.
    """
    databases: list[Database] = []
    unreadable: list[str] = []
    for path in paths:
        source_file = display_name(path, artifact_path)
        database = _open(path, source_file, stack, shared_dir)
        if database is None:
            unreadable.append(source_file)
            continue
        databases.append(database)
    if not databases:
        msg = f"{invalid_code}: none of the {len(paths)} files in {artifact_path} could be opened as an ESE database; first: {unreadable[0]}"
        raise RuntimeError(msg)
    for name in unreadable:
        notes.add(unreadable_code, "the file could not be opened as an ESE database", name)
    return databases


def note_dirty(databases: list[Database], notes: Notes) -> None:
    """Note the databases that were not shut down cleanly and are read without their transaction logs, and why."""
    for database in databases:
        if database.dirty:
            notes.add(
                W_DIRTY,
                f"the database was not shut down cleanly; its transaction logs were not applied: {database.dirty_reason}",
                database.source_file,
            )
        if database.logs_unused:
            notes.add(W_LOGS_UNUSED, database.logs_unused, database.source_file)


def shared_dir(artifact_path: Path, output_dir: Path) -> Path | None:
    """Where the replays of the artifact's databases are kept: ``_ese/`` beside the capability directories, only for a directory.

    A single file is the whole input, so the logs beside it are not part of it (docs/design/03-data-model.md 3.1.8 and 3.1.9).
    """
    return output_dir / SHARED_DIR if artifact_path.is_dir() else None
