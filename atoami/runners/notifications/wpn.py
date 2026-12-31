# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Windows notification databases (``wpndatabase.db``) read into ``windows_notifications`` rows (10.20, ADR-0304).

The database is read from a working copy with its ``-wal`` and ``-journal``; the evidence is never opened. Values are
stored as they are, and a payload is untrusted XML. ``windows_notifications_removed`` is what the main file shows and
the database with its ``-wal`` does not (ADR-0311).
"""

from __future__ import annotations

import base64
import errno
import itertools
import json
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from xml.parsers import expat

from atoami.core.failure import is_disk_full
from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner
from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso, filetime_to_unix_ms
from atoami.runners.onedrive.files import Notes, artifact_files, is_artifact_file, relative
from atoami.runners.tool_exec import require_input_dir
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator

    from atoami.runners.base import RunContext

DATABASE_NAME = "wpndatabase.db"
W_UNREADABLE = "W_WPN_DATABASE_UNREADABLE"
W_NOT_PARSED = "W_WPN_PAYLOAD_NOT_PARSED"
#: There are databases and not one of them could be read; a re-run reads the same bytes.
E_INVALID = "E_PARSE_NOTIFICATION_INVALID"

#: A larger payload is neither stored nor parsed; the samples stay below 5 KB.
MAX_PAYLOAD_BYTES = 1024 * 1024

_SIDECARS = ("-wal", "-journal")
_REQUIRED = ("order", "handlerid", "payload")
_IDENTITY = ("order", "handlerid", "id")
_NOTIFICATION_COLUMNS = (
    "order",
    "id",
    "handlerid",
    "type",
    "payloadtype",
    "tag",
    "group",
    "arrivaltime",
    "expirytime",
    "bootid",
    "expiresonreboot",
)
_HANDLER_COLUMNS = ("recordid", "primaryid", "handlertype", "createdtime", "modifiedtime")


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _text(value: object) -> str | None:
    if value is None:
        return None
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value)


class _RefusedError(Exception):
    """The payload is XML this reader does not take."""


class _Texts:
    """The expat handlers that collect the strings of the ``text`` elements."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.current: list[str] | None = None
        #: Elements open below the current ``text``.
        self.depth = 0

    def refuse(self, *_: object) -> None:
        raise _RefusedError

    def start(self, name: str, _attributes: dict[str, str]) -> None:
        if self.current is not None:
            if name == "text":
                raise _RefusedError
            self.depth += 1
        elif name == "text":
            self.current = []

    def end(self, _name: str) -> None:
        if self.current is None:
            return
        if self.depth:
            self.depth -= 1
            return
        self.texts.append("".join(self.current))
        self.current = None

    def data(self, chunk: str) -> None:
        if self.current is not None:
            self.current.append(chunk)


def payload_texts(payload: bytes) -> list[str]:
    """The strings of the ``text`` elements, in document order.

    Raises ``ValueError`` for XML that is malformed, declares a document type, or nests one ``text`` in another.
    """
    handlers = _Texts()
    parser = expat.ParserCreate()
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = handlers.refuse
    parser.StartElementHandler = handlers.start
    parser.EndElementHandler = handlers.end
    parser.CharacterDataHandler = handlers.data
    try:
        parser.Parse(payload, True)  # noqa: FBT003 -- expat's own signature
    except (expat.ExpatError, _RefusedError, LookupError) as exc:  # LookupError: an encoding the XML names that is unknown
        msg = "not XML this reader takes"
        raise ValueError(msg) from exc
    return handlers.texts


def _named_sidecars(path: Path, suffix: str) -> list[Path]:
    """The files beside ``path`` with its name and ``suffix``, whatever their case."""
    wanted = (path.name + suffix).lower()
    return sorted(sibling for sibling in path.parent.iterdir() if sibling.name.lower() == wanted)


def _sidecar(path: Path, suffix: str, artifact_path: Path, notes: Notes) -> Path | None:
    """The sidecar to read, or None when there is none or the one there cannot be taken."""
    found = _named_sidecars(path, suffix)
    if not found:
        return None
    exact = [sibling for sibling in found if sibling.name == path.name + suffix]
    if len(found) > 1:
        reason = f"several files differ only in case from the {suffix} name; " + ("the exact one was read" if exact else "none was read")
        notes.add(W_UNREADABLE, reason, relative(path, artifact_path))
        if not exact:
            return None
    sidecar = (exact or found)[0]
    if not is_artifact_file(sidecar, artifact_path):
        notes.add(W_UNREADABLE, f"a {suffix} file is not a file of the artifact and was not read", relative(path, artifact_path))
        return None
    return sidecar


@contextmanager
def _open_copy(path: Path, scratch: Path, sidecars: dict[str, Path], *, main_only: bool = False) -> Iterator[sqlite3.Connection]:
    """A connection to a working copy of the database and ``sidecars``; ``main_only`` has SQLite look at no other file."""
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        copy = Path(directory) / "database"
        shutil.copyfile(path, copy)
        for suffix, sidecar in sidecars.items():
            shutil.copyfile(sidecar, Path(directory) / f"database{suffix}")
        connection = sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro&immutable=1", uri=True) if main_only else sqlite3.connect(copy)
        try:
            connection.text_factory = bytes
            yield connection
        finally:
            connection.close()


def _columns(connection: sqlite3.Connection, table: str) -> dict[str, str]:
    """The columns of ``table`` by lower-case name; empty when there is no such table."""
    rows = connection.execute(f"PRAGMA table_info({_quote(table)})").fetchall()
    return {(_text(row[1]) or "").lower(): _text(row[1]) or "" for row in rows}


def _select(columns: dict[str, str], wanted: tuple[str, ...]) -> str:
    return ", ".join(_quote(columns[name]) if name in columns else "NULL" for name in wanted)


def _handlers(connection: sqlite3.Connection) -> dict[object, dict[str, Any]]:
    columns = _columns(connection, "NotificationHandler")
    if "recordid" not in columns:
        return {}
    query = f"SELECT {_select(columns, _HANDLER_COLUMNS)} FROM NotificationHandler"  # noqa: S608 -- quoted names of the database
    return {row[0]: dict(zip(_HANDLER_COLUMNS, row, strict=True)) for row in connection.execute(query)}


def _notifications(connection: sqlite3.Connection, columns: dict[str, str]) -> Iterator[dict[str, Any]]:
    """Each notification with its payload, which is fetched only when it is small enough."""
    payload = _quote(columns["payload"])
    size = f"length(CAST({payload} AS BLOB))"
    query = (
        f"SELECT {_select(columns, _NOTIFICATION_COLUMNS)}, {size}, "  # noqa: S608 -- quoted names of the database
        f"CASE WHEN {size} <= {MAX_PAYLOAD_BYTES} THEN CAST({payload} AS BLOB) END FROM Notification"
    )
    for row in connection.execute(query):
        yield dict(zip((*_NOTIFICATION_COLUMNS, "payload_size", "payload"), row, strict=True))


def _identities(connection: sqlite3.Connection, columns: dict[str, str]) -> set[tuple[object, ...]]:
    """What tells one notification from another: ``Order``, ``HandlerId`` and ``Id``."""
    query = f"SELECT {_select(columns, _IDENTITY)} FROM Notification"  # noqa: S608 -- quoted names of the database
    return set(connection.execute(query))


def _time(value: object, name: str, mismatched: dict[str, object]) -> tuple[str | None, int | None]:
    """A FILETIME as text and Unix milliseconds; 0 and no value are no time."""
    if value is None or value == 0:
        return None, None
    if isinstance(value, int) and (text := filetime_to_iso(value)) is not None:
        return text, filetime_to_unix_ms(value)
    mismatched[name] = _text(value)
    return None, None


def _integer(value: object, name: str, mismatched: dict[str, object]) -> int | None:
    if value is None or isinstance(value, int):
        return value
    mismatched[name] = _text(value)
    return None


@dataclass(slots=True)
class _Outcome:
    """What came of the databases of one task."""

    opened: int = 0
    #: A failure of this host's files or memory, which a re-run may not meet again.
    io_error: OSError | sqlite3.Error | None = None


def _of_this_host(error: OSError | sqlite3.Error) -> bool:
    """Whether the failure says nothing about the database: an I/O error of ours or of SQLite on the working copy."""
    if isinstance(error, OSError):
        return True
    code = getattr(error, "sqlite_errorcode", None)
    # The primary code is the low byte of an extended one.
    return code is not None and code & 0xFF in {sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_NOMEM}


class WindowsNotificationsRunner(BaseRunner):
    """Reads the ``Notification`` table of each ``wpndatabase.db`` of a ``windows_notification_dir``."""

    supported_artifact_types = (ArtifactType.WINDOWS_NOTIFICATION_DIR,)
    merge_operation = "windows notifications merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path  # read in-process
        require_input_dir(artifact_path, "windows_notification_dir")
        notes = Notes()

        def all_rows() -> Iterator[dict[str, object]]:
            files = self._databases(artifact_path)
            scratch = context.output_dir / context.capability / "_tmp"
            outcome = _Outcome()
            for path in files:
                raise_if_canceled(f"reading {path.name}")
                source_file = relative(path, artifact_path)
                parts = source_file.split("/")
                common = {
                    "_source": self.source_name,
                    "_artifact_id": context.artifact_id,
                    "_host_id": context.host_id,
                    "action": None,
                    "user": parts[0] if len(parts) > 1 else None,
                    "source_file": source_file,
                }
                for row in self._database_rows(path, artifact_path, scratch, notes, outcome):
                    yield {**common, **row}
            shutil.rmtree(scratch, ignore_errors=True)
            notes.flush(context, self.source_name)
            if files and not outcome.opened:
                if outcome.io_error is not None:
                    # It may pass on a re-run, unlike a database that cannot be parsed. An sqlite3.Error that leaves this
                    # generator is reported as a failed write of normalized.sqlite, so it goes out as an OSError.
                    if isinstance(outcome.io_error, sqlite3.Error):
                        raise OSError(errno.EIO, f"SQLite could not use the working copy: {outcome.io_error}") from outcome.io_error
                    raise outcome.io_error
                msg = f"{E_INVALID}: none of the {len(files)} notification databases could be read; first: {relative(files[0], artifact_path)}"
                raise RuntimeError(msg)

        return self._merge_and_export(context=context, incoming=all_rows())

    def _databases(self, artifact_path: Path) -> list[Path]:
        return artifact_files(artifact_path, lambda name: name == DATABASE_NAME)

    def _database_rows(self, path: Path, artifact_path: Path, scratch: Path, notes: Notes, outcome: _Outcome) -> Iterator[dict[str, object]]:
        """The rows of one database, with ``outcome`` told whether it was read."""
        source_file = relative(path, artifact_path)
        try:
            sidecars = {suffix: found for suffix in _SIDECARS if (found := _sidecar(path, suffix, artifact_path, notes)) is not None}
            with _open_copy(path, scratch, sidecars) as connection:
                yield from self._table_rows(connection, source_file, notes, outcome)
        except (OSError, sqlite3.Error) as error:
            self._failed(error, source_file, notes, outcome)

    def _table_rows(
        self, connection: sqlite3.Connection, source_file: str, notes: Notes, outcome: _Outcome, *, excluded: set[tuple[object, ...]] | None = None
    ) -> Iterator[dict[str, object]]:
        """The rows of the open database; with ``excluded``, only those whose identity is not in it."""
        columns = _columns(connection, "Notification")
        if any(name not in columns for name in (_REQUIRED if excluded is None else (*_REQUIRED, "id"))):
            notes.add(W_UNREADABLE, "it has no Notification table with the columns that are read", source_file)
            return
        handlers = _handlers(connection)
        records = _notifications(connection, columns)
        # A database counts as read once its first row, or its empty end, has come out of it.
        first = next(records, None)
        outcome.opened += 1
        if first is not None:
            for record in itertools.chain((first,), records):
                if excluded is None or tuple(record[name] for name in _IDENTITY) not in excluded:
                    yield self._row(record, handlers, source_file, notes)

    @staticmethod
    def _failed(error: OSError | sqlite3.Error, source_file: str, notes: Notes, outcome: _Outcome) -> None:
        if is_disk_full(error):
            raise error
        if _of_this_host(error):
            outcome.io_error = error
        notes.add(W_UNREADABLE, f"a database could not be read ({type(error).__name__})", source_file)

    @staticmethod
    def _row(record: dict[str, Any], handlers: dict[object, dict[str, Any]], source_file: str, notes: Notes) -> dict[str, object]:
        mismatched: dict[str, object] = {}
        details: dict[str, object] = {}
        handler = handlers.get(record["handlerid"], {})
        payload: bytes | None = record["payload"]
        size: int | None = record["payload_size"]
        text: str | None = None
        texts: list[str] | None = None
        if size is not None and size > MAX_PAYLOAD_BYTES:
            notes.add(W_NOT_PARSED, "a payload is larger than 1 MiB and was not stored", source_file)
        elif payload is not None:
            try:
                text = payload.decode("utf-8")
            except UnicodeDecodeError:
                text = payload.decode("utf-8", errors="replace")
                details["payload_base64"] = base64.b64encode(payload).decode("ascii")
            if payload:
                try:
                    texts = payload_texts(payload)
                except ValueError:
                    notes.add(W_NOT_PARSED, "a payload is not XML that can be parsed", source_file)
        arrival = _time(record["arrivaltime"], "ArrivalTime", mismatched)
        row = {
            "notification_order": record["order"],
            "notification_id": _integer(record["id"], "Id", mismatched),
            "app_id": _text(handler.get("primaryid")),
            "handler_type": _text(handler.get("handlertype")),
            "handler_created_time": _text(handler.get("createdtime")),
            "handler_modified_time": _text(handler.get("modifiedtime")),
            "notification_type": _text(record["type"]),
            "payload_type": _text(record["payloadtype"]),
            "tag": _text(record["tag"]),
            "group_name": _text(record["group"]),
            "texts": None if texts is None else json.dumps(texts, ensure_ascii=False),
            "payload": text,
            "payload_size": size,
            "expires_on_reboot": _integer(record["expiresonreboot"], "ExpiresOnReboot", mismatched),
            "expiry_time": _time(record["expirytime"], "ExpiryTime", mismatched)[0],
            "boot_time": _time(record["bootid"], "BootId", mismatched)[0],
            "timestamp": arrival[0],
            "timestamp_unix_ms": arrival[1],
        }
        if mismatched:
            details["mismatched_columns"] = mismatched
        row["details"] = json.dumps(details, ensure_ascii=False, separators=(",", ":")) if details else None
        return row


class WindowsRemovedNotificationsRunner(WindowsNotificationsRunner):
    """The notifications of the main database file that are gone once its ``-wal`` is applied (ADR-0311).

    No rollback journal is read: what it would undo was never committed.
    """

    merge_operation = "removed windows notifications merge"

    def _databases(self, artifact_path: Path) -> list[Path]:
        return [path for path in super()._databases(artifact_path) if _named_sidecars(path, "-wal")]

    def _database_rows(self, path: Path, artifact_path: Path, scratch: Path, notes: Notes, outcome: _Outcome) -> Iterator[dict[str, object]]:
        source_file = relative(path, artifact_path)
        try:
            wal = _sidecar(path, "-wal", artifact_path, notes)
            if wal is None:
                return
            # Every identity of the current state is read before a row is called removed.
            with _open_copy(path, scratch, {"-wal": wal}) as current:
                columns = _columns(current, "Notification")
                if any(name not in columns for name in (*_REQUIRED, "id")):
                    notes.add(W_UNREADABLE, "it has no Notification table with the columns that are compared", source_file)
                    return
                present = _identities(current, columns)
            with _open_copy(path, scratch, {}, main_only=True) as main:
                yield from self._table_rows(main, source_file, notes, outcome, excluded=present)
        except (OSError, sqlite3.Error) as error:
            self._failed(error, source_file, notes, outcome)
