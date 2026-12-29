# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""OneDrive runners for ``SyncEngineDatabase.db`` and ``SafeDelete.db`` (docs/design/10-normalized-schema.md 10.14, ADR-0295).

No external tool is started. A database is read from a working copy with its ``-wal`` and ``-journal``; the evidence is
never opened with SQLite.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner, ChildTableRunner, RunContext
from atoami.runners.common import safe_int
from atoami.runners.onedrive.files import E_INVALID, Notes, account_of, artifact_files, is_artifact_file, relative
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator

W_UNREADABLE = "W_ONEDRIVE_DATABASE_UNREADABLE"
W_SCHEMA = "W_ONEDRIVE_SCHEMA_UNSUPPORTED"
W_NOT_READ = "W_ONEDRIVE_TABLE_NOT_READ"
W_DAT = "W_ONEDRIVE_DAT_NOT_READ"

SYNC_DATABASE = "syncenginedatabase.db"
DELETE_DATABASE = "safedelete.db"
_SIDECARS = ("-wal", "-journal")
_TEMP_DIR = "_tmp"
_DAT = re.compile(r"(?:[0-9a-f]{16}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.dat")

SCOPES = "od_ScopeInfo_Records"
FOLDERS = "od_ClientFolder_Records"
FILES = "od_ClientFile_Records"
GRAPH = "od_GraphMetadata_Records"
HYDRATION = "od_HydrationData"
#: Required tables and the columns that identify their rows.
_REQUIRED = {SCOPES: ("scopeID",), FOLDERS: ("resourceID", "folderName"), FILES: ("resourceID", "fileName")}
_ADMIN_TABLES = frozenset({"__oddbm_schema", "od_graphmetadata_lastwrite"})

DELETE_TABLES = (
    "items_moved_to_recycle_bin",
    "filter_delete_info",
    "unvalidated_deletes_displayed_in_ux",
    "placeholder_deletes_info",
    "deletes_last_touched_by_sync_engine",
)
#: Only these two hold a time the reference implementation reads as Unix seconds; no sample has a row in any table.
_SECONDS_TABLES = frozenset({"items_moved_to_recycle_bin", "filter_delete_info"})

#: Source column to the column of the row, by item type; every other column goes to ``details``.
_SCOPE_COLUMNS = {"scopeID": "resource_id", "webURL": "web_url", "libraryType": "library_type"}
_FOLDER_COLUMNS = {
    "resourceID": "resource_id",
    "parentResourceID": "parent_resource_id",
    "parentScopeID": "parent_scope_id",
    "folderName": "name",
    "folderStatus": "folder_status",
    "volumeID": "volume_id",
    "itemIndex": "item_index",
    "sharedItem": "shared_item",
    "eTag": "etag",
}
_FILE_COLUMNS = {
    "resourceID": "resource_id",
    "parentResourceID": "parent_resource_id",
    "fileName": "name",
    "size": "size",
    "fileStatus": "file_status",
    "lastKnownPinState": "last_known_pin_state",
    "diskCreationTime": "disk_creation_time",
    "localHashAlgorithm": "local_hash_algorithm",
    "localHashDigest": "local_hash_digest",
    "serverHashAlgorithm": "server_hash_algorithm",
    "serverHashDigest": "server_hash_digest",
    "volumeID": "volume_id",
    "itemIndex": "item_index",
    "sharedItem": "shared_item",
    "eTag": "etag",
}
_JOINED_COLUMNS = {
    "createdBy": "created_by",
    "modifiedBy": "modified_by",
    "hydrationCount": "hydration_count",
    "lastHydrationType": "last_hydration_type",
}
_FILE_TIMES = (("lastChange", "last_change"), ("diskCreationTime", "disk_creation"), ("diskLastAccessTime", "disk_last_access"))
_HYDRATION_TIMES = (
    ("firstHydrationTime", "first_hydration"),
    ("lastHydrationTime", "last_hydration"),
    ("notificationTime", "hydration_notification"),
)


def unix_seconds(value: object) -> tuple[str, int] | None:
    """ISO 8601 and milliseconds of a Unix time in seconds; ``None`` for no value, 0 or a value out of range."""
    seconds = safe_int(value, None)
    if not seconds or seconds < 0:
        return None
    try:
        moment = datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ"), seconds * 1000


def _plain(value: object) -> object:
    return value.hex() if isinstance(value, bytes) else value


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


@contextmanager
def _open_copy(path: Path, artifact_path: Path, scratch: Path, notes: Notes) -> Iterator[sqlite3.Connection]:
    """A connection to a working copy of the database and its sidecars."""
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        copy = Path(directory) / "database"
        shutil.copyfile(path, copy)
        siblings = sorted(path.parent.iterdir())
        for suffix in _SIDECARS:
            wanted = path.name + suffix
            found = [sibling for sibling in siblings if sibling.name.lower() == wanted.lower()]
            if not found:
                continue
            exact = [sibling for sibling in found if sibling.name == wanted]
            if len(found) > 1:
                reason = f"several files differ only in case from the {suffix} name; " + ("the exact one was read" if exact else "none was read")
                notes.add(W_UNREADABLE, reason, relative(path, artifact_path))
                if not exact:
                    continue
            sidecar = (exact or found)[0]
            if is_artifact_file(sidecar, artifact_path):
                shutil.copyfile(sidecar, Path(directory) / f"database{suffix}")
            else:
                notes.add(W_UNREADABLE, f"a {suffix} file is not a file of the artifact and was not read", relative(path, artifact_path))
        connection = sqlite3.connect(copy)
        try:
            connection.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
            connection.row_factory = sqlite3.Row
            yield connection
        finally:
            connection.close()


def _table_names(connection: sqlite3.Connection) -> dict[str, str]:
    """The tables by lower-case name."""
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(row[0]).lower(): str(row[0]) for row in rows}


def _rows(connection: sqlite3.Connection, table: str | None, source_file: str, notes: Notes) -> Iterator[dict[str, Any]]:
    """The rows of ``table``, one at a time; an error is noted and ends the table. No table gives no row."""
    if table is None:
        return
    try:
        for row in connection.execute(f"SELECT * FROM {_quote(table)}"):  # noqa: S608 -- a name from the database, quoted
            yield dict(row)
    except sqlite3.Error as error:
        notes.add(W_UNREADABLE, f"table {table} could not be read ({type(error).__name__})", source_file)


def _note_unread(connection: sqlite3.Connection, tables: dict[str, str], handled: set[str], source_file: str, notes: Notes) -> None:
    """Name every table with rows that no row of this capability comes from."""
    for lower, name in sorted(tables.items()):
        if lower in handled or lower in _ADMIN_TABLES or lower.startswith("sqlite_"):
            continue
        try:
            (count,) = connection.execute(f"SELECT count(*) FROM {_quote(name)}").fetchone()  # noqa: S608 -- quoted
        except sqlite3.Error as error:
            notes.add(W_UNREADABLE, f"table {name} could not be read ({type(error).__name__})", source_file)
            continue
        if count:
            notes.add(W_NOT_READ, f"table {name} has {count} rows", source_file)


def _split(row: dict[str, Any], columns: dict[str, str]) -> tuple[dict[str, object], dict[str, object]]:
    """The declared columns of ``row`` under their own names, and the rest."""
    named = {target: _plain(row[source]) for source, target in columns.items() if source in row}
    rest = {key: _plain(value) for key, value in row.items() if key not in columns and value is not None}
    return named, rest


def _path_of(name: object, parent: object, folders: dict[object, tuple[object, object]], scopes: set[object]) -> str | None:
    """``name`` below the folders that lead from ``parent`` to a scope.

    ``folders`` holds (name, parent) by id. ``None`` when the chain does not reach a scope or a name in it was not read.
    """
    parts = [name]
    seen: set[object] = set()
    while parent in folders and parent not in seen:
        seen.add(parent)
        name, parent = folders[parent]
        parts.append(name)
    if parent not in scopes or any(part is None for part in parts):
        return None
    return "/".join(str(part) for part in reversed(parts))


def _by_resource_id(rows: Iterator[dict[str, Any]], table: str, source_file: str, notes: Notes) -> dict[object, dict[str, Any]]:
    """The rows of a joined table by id; a row without one belongs to no file and is named."""
    found: dict[object, dict[str, Any]] = {}
    for row in rows:
        if (identifier := row.get("resourceID")) is None:
            notes.add(W_NOT_READ, f"a row of table {table} has no resourceID", source_file)
        else:
            found[identifier] = row
    return found


def _joined(resource_id: object, *tables: dict[object, dict[str, Any]]) -> dict[str, Any]:
    """The columns the tables beside the files hold for one file."""
    joined: dict[str, Any] = {}
    for table in tables:
        joined.update({key: value for key, value in table.get(resource_id, {}).items() if key != "resourceID"})
    return joined


def _events(values: dict[str, Any]) -> list[tuple[None, str, str]]:
    """The child rows of a file: (action, time, time_kind) for each time it holds."""
    moments = ((unix_seconds(values.get(column)), kind) for column, kind in (*_FILE_TIMES, *_HYDRATION_TIMES))
    return [(None, moment[0], kind) for moment, kind in moments if moment]


class _DatabaseRunnerMixin:
    """The loop over the databases of one name shared by both runners."""

    def _databases(self, context: RunContext, artifact_path: Path, name: str, notes: Notes) -> Iterator[tuple[Path, str, sqlite3.Connection]]:
        require_input_path(artifact_path, "onedrive_dir")
        files = artifact_files(artifact_path, lambda candidate: candidate == name)
        scratch = context.output_dir / context.capability / _TEMP_DIR
        opened = 0
        for path in files:
            raise_if_canceled(f"reading {path.name}")
            source_file = relative(path, artifact_path)
            try:
                with _open_copy(path, artifact_path, scratch, notes) as connection:
                    _table_names(connection)
                    opened += 1
                    yield path, source_file, connection
            except (OSError, sqlite3.Error) as error:
                notes.add(W_UNREADABLE, f"a database could not be read ({type(error).__name__})", source_file)
        shutil.rmtree(scratch, ignore_errors=True)
        if files and not opened:
            msg = f"{E_INVALID}: none of the {len(files)} databases in {artifact_path} could be read; first: {relative(files[0], artifact_path)}"
            raise RuntimeError(msg)


class OneDriveItemsRunner(_DatabaseRunnerMixin, ChildTableRunner):
    """Reads the scopes, folders and files of ``SyncEngineDatabase.db`` into onedrive_items."""

    supported_artifact_types = (ArtifactType.ONEDRIVE_DIR,)
    merge_operation = "onedrive items merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path  # read in-process
        notes = Notes()

        def all_rows() -> Iterator[dict[str, object]]:
            for path, source_file, connection in self._databases(context, artifact_path, SYNC_DATABASE, notes):
                common = {
                    "_source": self.source_name,
                    "_artifact_id": context.artifact_id,
                    "_host_id": context.host_id,
                    "account": account_of(path),
                    "source_file": source_file,
                }
                for row in self._items(connection, source_file, notes):
                    yield {**common, **row}
            self._note_dat(artifact_path, notes)
            notes.flush(context, self.source_name)

        return self._merge_and_export(context=context, incoming=all_rows())

    def _items(self, connection: sqlite3.Connection, source_file: str, notes: Notes) -> Iterator[dict[str, object]]:
        """The rows of one database. Only what paths and joins look up is held; the items themselves pass through."""
        tables = self._check_tables(connection, source_file, notes)

        def rows(table: str) -> Iterator[dict[str, Any]]:
            return _rows(connection, tables.get(table.lower()), source_file, notes)

        graph = _by_resource_id(rows(GRAPH), GRAPH, source_file, notes)
        hydration = _by_resource_id(rows(HYDRATION), HYDRATION, source_file, notes)
        folders = self._folder_names(connection, tables.get(FOLDERS.lower()))

        scopes = set()
        for row in rows(SCOPES):
            if (identifier := row.get("scopeID")) is not None:
                scopes.add(identifier)
            named, rest = _split(row, _SCOPE_COLUMNS)
            yield {"item_type": "scope", **named, "details": rest, "events": []}
        for item_type, table, columns in (("folder", FOLDERS, _FOLDER_COLUMNS), ("file", FILES, _FILE_COLUMNS)):
            for row in rows(table):
                raise_if_canceled("reading the OneDrive items")
                named, rest = _split(row, columns)
                events: list[tuple[None, str, str]] = []
                if item_type == "file":
                    joined = _joined(row.get("resourceID"), graph, hydration)
                    events = _events({**row, **joined})
                    for key, value in joined.items():
                        if key in _JOINED_COLUMNS:
                            named[_JOINED_COLUMNS[key]] = _plain(value)
                        elif value is not None:
                            rest[key] = _plain(value)
                path = _path_of(row.get("folderName" if item_type == "folder" else "fileName"), row.get("parentResourceID"), folders, scopes)
                yield {"item_type": item_type, **named, "path": path, "details": rest, "events": events}

    @staticmethod
    def _folder_names(connection: sqlite3.Connection, table: str | None) -> dict[object, tuple[object, object]]:
        """(name, parent) of each folder by id, read ahead of the rows: a parent may come after its child."""
        folders: dict[object, tuple[object, object]] = {}
        if table is None:
            return folders
        try:
            for row in connection.execute(f"SELECT * FROM {_quote(table)}"):  # noqa: S608 -- quoted
                values = dict(row)
                if (identifier := values.get("resourceID")) is not None:
                    folders[identifier] = (values.get("folderName"), values.get("parentResourceID"))
        except sqlite3.Error:
            pass  # noted when the folder rows themselves are read
        return folders

    @staticmethod
    def _check_tables(connection: sqlite3.Connection, source_file: str, notes: Notes) -> dict[str, str]:
        """The tables of the database, noting what is missing or left unread."""
        tables = _table_names(connection)
        for table, required in _REQUIRED.items():
            name = tables.get(table.lower())
            if name is None:
                notes.add(W_SCHEMA, f"table {table} is missing", source_file)
                continue
            columns = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({_quote(name)})")}
            for column in set(required) - columns:
                notes.add(W_SCHEMA, f"table {table} has no column {column}", source_file)
        _note_unread(connection, tables, {table.lower() for table in (SCOPES, FOLDERS, FILES, GRAPH, HYDRATION)}, source_file, notes)
        return tables

    @staticmethod
    def _note_dat(artifact_path: Path, notes: Notes) -> None:
        """Name the legacy ``<UserCid>.dat`` files of a folder without the database: they are then the only record."""
        for path in artifact_files(artifact_path, lambda name: _DAT.fullmatch(name) is not None):
            if not any(sibling.name.lower() == SYNC_DATABASE for sibling in path.parent.iterdir()):
                notes.add(W_DAT, "a .dat file without SyncEngineDatabase.db is not read", relative(path, artifact_path))


class OneDriveDeletionsRunner(_DatabaseRunnerMixin, BaseRunner):
    """Reads the deletion records of ``SafeDelete.db`` into onedrive_deletions."""

    supported_artifact_types = (ArtifactType.ONEDRIVE_DIR,)
    merge_operation = "onedrive deletions merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path  # read in-process
        notes = Notes()

        def all_rows() -> Iterator[dict[str, object]]:
            for path, source_file, connection in self._databases(context, artifact_path, DELETE_DATABASE, notes):
                tables = _table_names(connection)
                _note_unread(connection, tables, set(DELETE_TABLES), source_file, notes)
                for table in DELETE_TABLES:
                    # the set of tables differs between versions
                    for index, row in enumerate(_rows(connection, tables.get(table), source_file, notes)):
                        yield {
                            "_source": self.source_name,
                            "_artifact_id": context.artifact_id,
                            "_host_id": context.host_id,
                            "action": None,
                            "account": account_of(path),
                            "deletion_table": table,
                            "row_index": index,
                            "source_file": source_file,
                            **self._deletion(table, row),
                        }
            notes.flush(context, self.source_name)

        return self._merge_and_export(context=context, incoming=all_rows())

    @staticmethod
    def _deletion(table: str, row: dict[str, Any]) -> dict[str, object]:
        by_lower = {key.lower(): key for key in row}
        used: set[str] = set()

        def take(*names: str) -> object:
            for name in names:
                if name in by_lower:
                    used.add(by_lower[name])
                    return _plain(row[by_lower[name]])
            return None

        columns = {
            "name": take("itemname", "originalfilename"),
            "path": take("path"),
            "resource_id": take("resourceid"),
            "parent_resource_id": take("parentresourceid"),
            "volume_id": take("volumeid"),
            "file_id": take("fileid"),
            "process": take("process"),
            "notification_time": take("notificationtime"),
        }
        moment = unix_seconds(columns["notification_time"]) if table in _SECONDS_TABLES else None
        rest = {key: _plain(value) for key, value in row.items() if key not in used and value is not None}
        return {
            **columns,
            "timestamp": moment[0] if moment else None,
            "timestamp_unix_ms": moment[1] if moment else None,
            "details": json.dumps(rest, ensure_ascii=False, separators=(",", ":")) if rest else None,
        }
