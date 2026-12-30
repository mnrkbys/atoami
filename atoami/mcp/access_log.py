# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Case-level access log (``access_log.sqlite``): the record of what the MCP server was asked to read.

docs/design/03-data-model.md 3.7節 defines the entry; this module is its persistence, written
in the way ``core/operation_log.py`` writes the operations log (WAL, busy timeout, a connection
closed after every append, additive schema reconciliation -- ADR-0010). It lives under ``mcp/``
rather than ``core/`` because the MCP server is the only writer.

Two rules from the chapter shape everything here:

* **Requested values are kept apart from verified ones**, and a refused request is still
  recorded. A refused read is the only trace of who tried to reach what, so an entry that cannot
  meet a requirement is never dropped for it; the requirement is what the entry type fixes
  (:func:`_validate`), and the values that cannot be verified are left ``NULL``.
* **Appending is best-effort for the read it describes.** The caller turns a failure into
  ``W_ACCESS_LOG_WRITE_FAILED`` and the read succeeds anyway (:class:`AccessLogWriteError`).

The file is created by the first append, not with the case: at ``mcp.access_log.level`` ``off`` or
``evidence`` a server that only runs queries never creates it.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from atoami.atomic_io import utc_now_z
from atoami.core.operation_log import ACTOR_ORIGINS
from atoami.core.output_links import require_no_linked_database

if TYPE_CHECKING:
    from pathlib import Path

#: Same wait as the operations log and the normalized store (docs/design/08-runner-contract.md).
ACCESS_LOG_BUSY_TIMEOUT_MS = 5000

#: A requested value is attacker-influenced text and is kept at most this long
#: (docs/design/03-data-model.md 3.7節).
REQUESTED_VALUE_MAX_BYTES = 1024


class AccessEventType(StrEnum):
    EVIDENCE_TREE = "evidence_tree"
    EVIDENCE_READ = "evidence_read"
    EVIDENCE_SEARCH = "evidence_search"
    ADHOC_QUERY = "adhoc_query"
    #: ``get_adhoc_result``: fetching the rows of an accepted Volatility job.
    ADHOC_RESULT = "adhoc_result"
    #: Recorded only at level ``all``.
    QUERY = "query"


class AccessResultStatus(StrEnum):
    SUCCESS = "success"
    DENIED = "denied"
    ERROR = "error"


class AccessFailurePhase(StrEnum):
    """How far a failed request got; what an entry must carry follows from it."""

    INPUT_INVALID = "input_invalid"
    TARGET_NOT_FOUND = "target_not_found"
    NOT_MATERIALIZED = "not_materialized"
    ACCESS_DENIED = "access_denied"
    INTEGRITY_FAILED = "integrity_failed"
    TOOL_UNAVAILABLE = "tool_unavailable"
    EXECUTION_FAILED = "execution_failed"
    READ_FAILED = "read_failed"


class AccessRequestScope(StrEnum):
    """How wide a target the caller asked for; it is what makes a ``NULL`` requested id mean something."""

    ARTIFACT = "artifact"
    HOST = "host"
    CASE = "case"


#: Columns of ``access_entries`` other than the ``id`` surrogate key, in the order a new log
#: declares them. Data rather than only DDL, so one statement produces the CREATE TABLE and the
#: diff that reconciles an older log (the operations log does the same).
ACCESS_ENTRY_COLUMNS: dict[str, str] = {
    "access_id": "TEXT NOT NULL",
    "timestamp": "TEXT NOT NULL",
    "case_id": "TEXT NOT NULL",
    "event_type": "TEXT NOT NULL",
    "result_status": "TEXT NOT NULL",
    "failure_phase": "TEXT",
    "requested_scope": "TEXT NOT NULL",
    "actor_username": "TEXT NOT NULL",
    "actor_origin": "TEXT NOT NULL",
    "actor_client": "TEXT",
    "request_id": "TEXT",
    "host_id": "TEXT",
    "artifact_id": "TEXT",
    "requested_host_id": "TEXT",
    "requested_artifact_id": "TEXT",
    "relative_path": "TEXT",
    "byte_range": "TEXT",
    "sha256": "TEXT",
    "capability": "TEXT",
    "tool": "TEXT",
    "tool_version": "TEXT",
    "args": "TEXT",
    "result_count": "INTEGER",
    "error_code": "TEXT",
    "message": "TEXT",
}

ACCESS_ENTRY_INDEXES: dict[str, str] = {
    "idx_access_entries_case_id_ts": "case_id, timestamp",
    "idx_access_entries_event_type_ts": "event_type, timestamp",
}

_INSERT_COLUMNS = ", ".join(ACCESS_ENTRY_COLUMNS)
_INSERT_PLACEHOLDERS = ", ".join("?" for _ in ACCESS_ENTRY_COLUMNS)

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


#: The warning a result carries when its access-log entry could not be written.
W_ACCESS_LOG_WRITE_FAILED = "W_ACCESS_LOG_WRITE_FAILED"


class AccessLogWriteError(RuntimeError):
    """The entry could not be appended; the read it describes still succeeds."""


@dataclass(frozen=True, slots=True)
class AccessEntry:
    """One reference operation. Field meanings are docs/design/03-data-model.md 3.7節."""

    case_id: str
    event_type: AccessEventType
    result_status: AccessResultStatus
    requested_scope: AccessRequestScope
    actor_username: str
    actor_origin: str
    failure_phase: AccessFailurePhase | None = None
    actor_client: str | None = None
    request_id: str | None = None
    host_id: str | None = None
    artifact_id: str | None = None
    requested_host_id: str | None = None
    requested_artifact_id: str | None = None
    relative_path: str | None = None
    byte_range: str | None = None
    sha256: str | None = None
    capability: str | None = None
    tool: str | None = None
    tool_version: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    result_count: int | None = None
    error_code: str | None = None
    message: str | None = None


def access_log_path(case_dir: Path) -> Path:
    return case_dir / "access_log.sqlite"


def _bounded(value: str | None) -> str | None:
    """Escape control characters and cut to :data:`REQUESTED_VALUE_MAX_BYTES`, never refusing the value.

    A request is recorded even when its text is the reason it was refused, so this only shapes
    the text and cannot reject it.
    """
    if value is None:
        return None
    escaped = _CONTROL_CHARACTERS.sub(lambda match: f"\\x{ord(match.group()):02x}", value)
    return escaped.encode("utf-8")[:REQUESTED_VALUE_MAX_BYTES].decode("utf-8", errors="ignore")


def _validate(entry: AccessEntry) -> None:
    """Refuse an entry that breaks the chapter's conditional-required rules.

    These are rules about what a *recorder* must supply, so a violation is a programming error
    and raises :class:`ValueError` instead of becoming a write warning.
    """
    if not entry.actor_username.strip():
        msg = "actor_username must not be empty"
        raise ValueError(msg)
    if entry.actor_origin not in ACTOR_ORIGINS:
        msg = f"unsupported actor_origin: {entry.actor_origin}"
        raise ValueError(msg)
    failed = entry.result_status is not AccessResultStatus.SUCCESS
    if failed and (not entry.error_code or entry.failure_phase is None):
        msg = "error_code and failure_phase are required when result_status is denied or error"
        raise ValueError(msg)
    if not failed and entry.failure_phase is not None:
        msg = "failure_phase must be null when result_status is success"
        raise ValueError(msg)
    # An entry that says "artifact" with no artifact id would read as "the whole host was scanned"
    # to an auditor, which is the silent gap requested_scope exists to close.
    if entry.requested_scope is AccessRequestScope.ARTIFACT and entry.requested_artifact_id is None:
        msg = "requested_scope=artifact requires requested_artifact_id"
        raise ValueError(msg)
    if entry.requested_scope is AccessRequestScope.HOST and (entry.requested_host_id is None or entry.requested_artifact_id is not None):
        msg = "requested_scope=host requires requested_host_id and no requested_artifact_id"
        raise ValueError(msg)


def _create_table_sql() -> str:
    columns = ", ".join(f"{name} {declaration}" for name, declaration in ACCESS_ENTRY_COLUMNS.items())
    return f"CREATE TABLE IF NOT EXISTS access_entries (id INTEGER PRIMARY KEY, {columns})"


def _configure_connection(conn: sqlite3.Connection) -> None:
    """WAL and a busy timeout, before any DML (docs/design/03-data-model.md 3.7節).

    Several stdio server processes append to one file at once, and under a rollback journal a
    reader would block a writer's commit and lose the entry.
    """
    # The timeout first: switching the journal mode takes a lock, and set after it the wait would not cover it.
    conn.execute(f"PRAGMA busy_timeout={ACCESS_LOG_BUSY_TIMEOUT_MS}")
    # Only a file that is not in WAL mode yet is switched: the switch needs a lock no waiting can always get, and
    # every append after the first would otherwise contend for it.
    if str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
        conn.execute("PRAGMA journal_mode=WAL")


def _reconcile_columns(conn: sqlite3.Connection) -> None:
    """Add the declared columns an older log lacks, nullable and without a default (ADR-0010).

    Only additions: an access log is derived from nothing, so a rewritten row is lost evidence.
    """
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(access_entries)")}
    for name, declaration in ACCESS_ENTRY_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE access_entries ADD COLUMN {name} {declaration.removesuffix(' NOT NULL')}")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(_create_table_sql())
    _reconcile_columns(conn)
    for name, columns in ACCESS_ENTRY_INDEXES.items():
        conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON access_entries({columns})")


#: A collision SQLite reports at once ("database is locked" while another process creates the log) is retried for
#: a moment. The whole append -- every attempt and every wait -- stays within the busy-timeout budget, so a writer
#: that really holds the lock costs the caller what the timeout already said it would, not that many times over.
_SETUP_RETRY_SECONDS = 0.02


def _write(case_dir: Path, values: dict[str, Any]) -> None:
    """Append one row, retrying a collision with another process's first-time setup within one busy-timeout budget."""
    deadline = time.monotonic() + ACCESS_LOG_BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            try:
                require_no_linked_database(case_dir, access_log_path(case_dir))
            except ValueError as exc:
                raise sqlite3.OperationalError(str(exc)) from exc
            # closing(): the connection context manager commits but never closes, and a leaked handle
            # keeps the WAL sidecars alive past the append.
            with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
                _configure_connection(conn)
                _ensure_schema(conn)
                conn.execute(
                    f"INSERT INTO access_entries ({_INSERT_COLUMNS}) VALUES ({_INSERT_PLACEHOLDERS})",  # noqa: S608 -- both lists come from the declaration above
                    tuple(values[name] for name in ACCESS_ENTRY_COLUMNS),
                )
                conn.commit()
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            if ("locked" not in message and "busy" not in message) or time.monotonic() + _SETUP_RETRY_SECONDS >= deadline:
                raise
            time.sleep(_SETUP_RETRY_SECONDS)
        else:
            return


def append_access_entry(case_dir: Path, entry: AccessEntry) -> str:
    """Append ``entry`` and return its ``access_id``.

    Raises :class:`AccessLogWriteError` when the log cannot be written, so the caller can report
    ``W_ACCESS_LOG_WRITE_FAILED`` and carry on. ``ValueError`` means the entry itself broke a rule.
    """
    _validate(entry)
    access_id = uuid.uuid4().hex
    values = {
        "access_id": access_id,
        "timestamp": utc_now_z(),
        "case_id": entry.case_id,
        "event_type": entry.event_type.value,
        "result_status": entry.result_status.value,
        "failure_phase": entry.failure_phase.value if entry.failure_phase else None,
        "requested_scope": entry.requested_scope.value,
        "actor_username": entry.actor_username,
        "actor_origin": entry.actor_origin,
        "actor_client": entry.actor_client,
        "request_id": entry.request_id,
        "host_id": entry.host_id,
        "artifact_id": entry.artifact_id,
        "requested_host_id": _bounded(entry.requested_host_id),
        "requested_artifact_id": _bounded(entry.requested_artifact_id),
        "relative_path": _bounded(entry.relative_path),
        "byte_range": entry.byte_range,
        "sha256": entry.sha256,
        "capability": entry.capability,
        "tool": entry.tool,
        "tool_version": entry.tool_version,
        "args": json.dumps(entry.args, ensure_ascii=False, separators=(",", ":")),
        "result_count": entry.result_count,
        "error_code": entry.error_code,
        "message": entry.message,
    }
    try:
        _write(case_dir, values)
    except (sqlite3.Error, OSError) as exc:
        msg = f"access log of case {entry.case_id!r} could not be written ({type(exc).__name__})"
        raise AccessLogWriteError(msg) from exc
    return access_id
