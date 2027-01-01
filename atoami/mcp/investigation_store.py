# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The investigation record's file: one append-only SQLite store per case generation (ADR-0260).

docs/design/03-data-model.md 3.8節 is the contract. The file is ``investigation-<generation>.sqlite``
in the case directory, where ``<generation>`` is a digest of the ``creation_operation_id`` of
``case.yaml``: a case deleted and created again under the same ``case_id`` is another file, so a
late call of the old case can at most create a file nothing reads.

The module holds the schema, how the file is published, the identity checks and the reads of
"an entity as of an update". What a call may write and what a view returns live in
:mod:`atoami.mcp.investigation_ops` and
:mod:`atoami.mcp.investigation_views`.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing, suppress
from typing import TYPE_CHECKING, Any

from atoami.core.failure import is_disk_full
from atoami.core.output_links import require_no_linked_database
from atoami.mcp.catalog import case_creation_operation_id
from atoami.mcp.errors import ToolFailure

if TYPE_CHECKING:
    from pathlib import Path

SCHEMA_VERSION = 1
BUSY_TIMEOUT_MS = 5000

#: Capacity limits of docs/design/03-data-model.md 3.8節「容量」. Sizes are UTF-8 bytes.
MAX_SECTION_BYTES = 32 * 1024
MAX_REPORT_BYTES = 256 * 1024
MAX_CALL_BYTES = 1024 * 1024
MAX_OPS = 100
#: The rows the sections of one report may name (ADR-0318).
MAX_REPORT_ROWS = 1000

#: The tables nothing may update or delete. ``staging`` is the only mutable one.
_APPEND_ONLY = ("meta", "investigation", "updates", "entity_version", "question", "change", "report", "report_section", "report_ref", "report_cite")

#: The rows a section names (ADR-0318). They were added without a new schema version: a record written before has neither table,
#: is read as naming no rows, and gets them at its next write.
_ROW_TABLES = """
CREATE TABLE IF NOT EXISTS report_rows (
    investigation_id TEXT NOT NULL, report_no INTEGER NOT NULL, section_id TEXT NOT NULL, named TEXT NOT NULL,
    PRIMARY KEY (investigation_id, report_no, section_id)
);
CREATE TABLE IF NOT EXISTS staging_rows (
    investigation_id TEXT NOT NULL, staging_id TEXT NOT NULL, section_id TEXT NOT NULL, named TEXT NOT NULL,
    PRIMARY KEY (investigation_id, staging_id, section_id)
);
CREATE TRIGGER IF NOT EXISTS report_rows_no_update BEFORE UPDATE ON report_rows BEGIN SELECT RAISE(ABORT, 'report_rows is append-only'); END;
CREATE TRIGGER IF NOT EXISTS report_rows_no_delete BEFORE DELETE ON report_rows BEGIN SELECT RAISE(ABORT, 'report_rows is append-only'); END;
"""


def report_rows(conn: sqlite3.Connection, investigation_id: str, report_no: int) -> dict[str, list[dict[str, Any]]]:
    """``section_id`` to the rows the section of report ``report_no`` names, for the sections that name any."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='report_rows'").fetchone() is None:
        return {}
    found = conn.execute("SELECT section_id, named FROM report_rows WHERE investigation_id=? AND report_no=?", (investigation_id, report_no))
    return {row["section_id"]: json.loads(row["named"]) for row in found}


SCHEMA_SQL = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE investigation (
    investigation_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_update_no INTEGER NOT NULL
);
CREATE TABLE updates (
    investigation_id TEXT NOT NULL,
    update_no INTEGER NOT NULL,
    update_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    result TEXT NOT NULL,
    kind TEXT NOT NULL,
    base INTEGER NOT NULL,
    recorded_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    declared_label TEXT,
    server_version TEXT NOT NULL,
    PRIMARY KEY (investigation_id, update_no),
    UNIQUE (investigation_id, update_id)
);
CREATE TABLE entity_version (
    investigation_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    update_no INTEGER NOT NULL,
    body TEXT NOT NULL,
    withdrawn INTEGER NOT NULL,
    reason TEXT,
    PRIMARY KEY (investigation_id, kind, entity_id, version)
);
CREATE INDEX entity_version_by_update ON entity_version (investigation_id, update_no);
CREATE TABLE question (
    investigation_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    update_no INTEGER NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    report_no INTEGER,
    PRIMARY KEY (investigation_id, question_id)
);
CREATE TABLE change (
    change_no INTEGER PRIMARY KEY AUTOINCREMENT,
    investigation_id TEXT NOT NULL,
    update_no INTEGER NOT NULL,
    question_id TEXT,
    entity_kind TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    from_version INTEGER,
    to_version INTEGER NOT NULL,
    change_kind TEXT NOT NULL,
    reason TEXT,
    evidence_ids TEXT NOT NULL,
    sections TEXT NOT NULL
);
CREATE INDEX change_by_update ON change (investigation_id, update_no);
CREATE TABLE report (
    investigation_id TEXT NOT NULL,
    report_no INTEGER NOT NULL,
    update_no INTEGER NOT NULL,
    label TEXT,
    PRIMARY KEY (investigation_id, report_no)
);
CREATE TABLE report_section (
    investigation_id TEXT NOT NULL,
    report_no INTEGER NOT NULL,
    section_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    heading TEXT NOT NULL,
    text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    PRIMARY KEY (investigation_id, report_no, section_id)
);
CREATE TABLE report_ref (
    investigation_id TEXT NOT NULL,
    report_no INTEGER NOT NULL,
    section_id TEXT NOT NULL,
    entity_kind TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    role TEXT NOT NULL
);
CREATE INDEX report_ref_by_report ON report_ref (investigation_id, report_no);
CREATE TABLE report_cite (
    investigation_id TEXT NOT NULL,
    report_no INTEGER NOT NULL,
    section_id TEXT NOT NULL,
    observation_id TEXT NOT NULL
);
CREATE TABLE staging (
    investigation_id TEXT NOT NULL,
    staging_id TEXT NOT NULL,
    section_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    heading TEXT NOT NULL,
    text TEXT NOT NULL,
    finding_refs TEXT NOT NULL,
    candidate_refs TEXT NOT NULL,
    observation_ids TEXT NOT NULL,
    PRIMARY KEY (investigation_id, staging_id, section_id)
);
"""


def _append_only_triggers() -> str:
    statements: list[str] = []
    for table in _APPEND_ONLY:
        statements.extend(
            f"CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;"
            for action in ("UPDATE", "DELETE")
        )
    return "\n".join(statements)


def generation_of(creation_operation_id: str) -> str:
    """The first 32 hex digits of the SHA-256 of the case's ``creation_operation_id``: the file's name part."""
    return hashlib.sha256(creation_operation_id.encode("utf-8")).hexdigest()[:32]


def store_path(case_dir: Path, creation_operation_id: str) -> Path:
    return case_dir / f"investigation-{generation_of(creation_operation_id)}.sqlite"


def unavailable(*, reason: str, message: str) -> ToolFailure:
    """``E_RECORD_UNAVAILABLE``: the current generation's file cannot be used. ``reason`` is one of the documented values."""
    return ToolFailure(
        error_code="E_RECORD_UNAVAILABLE",
        message=f"the investigation record cannot be used ({message}); the server's operator has to look at the case directory, and the same call works once it is fixed",
        details={"reason": reason},
    )


def _initialise(path: Path, creation_operation_id: str) -> None:
    """Build the schema in a rollback-journal file and close it, so the main file alone holds everything."""
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("BEGIN IMMEDIATE")
        for statement in (part for part in SCHEMA_SQL.split(";\n") if part.strip()):
            conn.execute(statement)
        for statement in _append_only_triggers().splitlines():
            conn.execute(statement)
        conn.execute("INSERT INTO meta (key, value) VALUES ('creation_operation_id', ?)", (creation_operation_id,))
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.execute("COMMIT")


def publish_store(case_dir: Path, creation_operation_id: str) -> Path:
    """Create the file for this generation if it is not there; never replace one, and never publish a half-built file.

    Built under a temporary name in rollback-journal mode, closed, then linked into place without replacing. A writer that
    loses the race drops its temporary file and uses the published one.
    """
    path = store_path(case_dir, creation_operation_id)
    require_no_linked_database(case_dir, path)
    if path.exists():
        return path
    temporary = case_dir / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        _initialise(temporary, creation_operation_id)
        with suppress(FileExistsError):
            os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _configure(conn: sqlite3.Connection, *, writer: bool) -> None:
    """The busy timeout for everyone; the switch to WAL (which changes the file) only for the writer."""
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    if writer and str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
        conn.execute("PRAGMA journal_mode=WAL")


def _verify(conn: sqlite3.Connection, creation_operation_id: str) -> None:
    """The file is of this generation and a version this server knows; anything else is ``E_RECORD_UNAVAILABLE``."""
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        row = conn.execute("SELECT value FROM meta WHERE key='creation_operation_id'").fetchone()
    except sqlite3.DatabaseError as exc:
        if is_disk_full(exc):
            raise
        raise unavailable(reason="corrupt", message=f"the file is not readable ({type(exc).__name__})") from exc
    if version != SCHEMA_VERSION:
        raise unavailable(reason="schema_mismatch", message=f"schema version {version} is not {SCHEMA_VERSION}")
    if row is None:
        raise unavailable(reason="corrupt", message="the meta table does not name its case generation")
    if row[0] != creation_operation_id:
        raise unavailable(reason="corrupt", message="the file names another case generation than its own name says")


def _open_existing(path: Path, creation_operation_id: str, *, writer: bool) -> sqlite3.Connection | None:
    """Open a file that must already exist, never creating one; ``None`` when it is gone, and the connection closed on any failure."""
    require_no_linked_database(path.parent, path)
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, isolation_level=None)
    except sqlite3.OperationalError:
        if not path.exists():
            return None
        raise
    try:
        conn.row_factory = sqlite3.Row
        _configure(conn, writer=writer)
        _verify(conn, creation_operation_id)
    except BaseException:
        conn.close()
        raise
    return conn


def open_for_read(case_dir: Path, creation_operation_id: str) -> sqlite3.Connection | None:
    """Open the current generation's file for reading; ``None`` when no investigation has been recorded yet."""
    path = store_path(case_dir, creation_operation_id)
    require_no_linked_database(case_dir, path)
    if not path.exists():
        return None
    try:
        conn = _open_existing(path, creation_operation_id, writer=False)
        if conn is not None:
            conn.execute("PRAGMA query_only=ON")
    except sqlite3.Error as exc:
        if is_disk_full(exc):
            raise
        raise unavailable(reason="open_failed", message=f"the file cannot be opened ({type(exc).__name__})") from exc
    return conn


def open_for_write(case_dir: Path, creation_operation_id: str) -> sqlite3.Connection:
    """Open (and first publish) the current generation's file for appending."""
    try:
        # A file that vanished between publishing and opening (the case was deleted) is published again whole, never created empty.
        conn = None
        for _attempt in range(2):
            conn = _open_existing(publish_store(case_dir, creation_operation_id), creation_operation_id, writer=True)
            if conn is not None:
                break
        if conn is None:
            raise unavailable(reason="write_failed", message="the file vanished while it was opened")
        conn.executescript(_ROW_TABLES)
    except (sqlite3.Error, OSError) as exc:
        if is_disk_full(exc):
            raise
        raise unavailable(reason="write_failed", message=f"the file cannot be opened for writing ({type(exc).__name__})") from exc
    return conn


def require_same_generation(case_dir_parent: Path, case_id: str, expected: str) -> None:
    """Inside an append: ``case.yaml`` still names the generation the call started with (``E_QUERY_CASE_MANIFEST_CHANGED``)."""
    current = case_creation_operation_id(case_dir_parent, case_id)
    if current != expected:
        raise ToolFailure(
            error_code="E_QUERY_CASE_MANIFEST_CHANGED",
            message=f"case {case_id!r} was created again while the call ran; nothing was written, and the call can be made again against the new case",
            details={"case_id": case_id},
        )


# --- small shared helpers ------------------------------------------------------------------------------------


def dump(value: Any) -> str:  # noqa: ANN401 -- any JSON value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def utc_now() -> str:
    seconds = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + f".{int((seconds % 1) * 1_000_000):06d}Z"


def latest_update_no(conn: sqlite3.Connection, investigation_id: str) -> int:
    row = conn.execute("SELECT MAX(update_no) FROM updates WHERE investigation_id=?", (investigation_id,)).fetchone()
    return int(row[0] or 0)


def investigation_exists(conn: sqlite3.Connection, investigation_id: str) -> bool:
    return conn.execute("SELECT 1 FROM investigation WHERE investigation_id=?", (investigation_id,)).fetchone() is not None


def latest_report(conn: sqlite3.Connection, investigation_id: str, as_of: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM report WHERE investigation_id=? AND update_no<=? ORDER BY report_no DESC LIMIT 1", (investigation_id, as_of)
    ).fetchone()


def entity_row(conn: sqlite3.Connection, investigation_id: str, kind: str, entity_id: str, as_of: int) -> sqlite3.Row | None:
    """The newest version of one entity at or before ``as_of``."""
    return conn.execute(
        "SELECT * FROM entity_version WHERE investigation_id=? AND kind=? AND entity_id=? AND update_no<=? ORDER BY version DESC LIMIT 1",
        (investigation_id, kind, entity_id, as_of),
    ).fetchone()


def version_row(conn: sqlite3.Connection, investigation_id: str, kind: str, entity_id: str, version: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM entity_version WHERE investigation_id=? AND kind=? AND entity_id=? AND version=?", (investigation_id, kind, entity_id, version)
    ).fetchone()


def current_entities(conn: sqlite3.Connection, investigation_id: str, kind: str, as_of: int) -> list[sqlite3.Row]:
    """The newest version, at or before ``as_of``, of every entity of ``kind``, ascending by id."""
    return conn.execute(
        """
        SELECT e.* FROM entity_version e
        JOIN (SELECT entity_id, MAX(version) AS v FROM entity_version
              WHERE investigation_id=? AND kind=? AND update_no<=? GROUP BY entity_id) m
          ON e.entity_id = m.entity_id AND e.version = m.v
        WHERE e.investigation_id=? AND e.kind=?
        ORDER BY e.entity_id
        """,
        (investigation_id, kind, as_of, investigation_id, kind),
    ).fetchall()
