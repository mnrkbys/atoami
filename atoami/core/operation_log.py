# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Case-level operations log persistence backed by SQLite."""

from __future__ import annotations

import getpass
import json
import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

from atoami.atomic_io import utc_now_z
from atoami.core.failure import is_disk_full
from atoami.core.output_links import require_no_linked_database
from atoami.core.store import append_case_warnings

logger = logging.getLogger(__name__)

#: Accepted ``event_type`` values; docs/design/09-result-store.md 「enum規約」 is the
#: canonical list and this set mirrors it exactly.  A runner task reports its outcome
#: through ``task_run_finish`` plus ``result_status``/``error_code``, never through a
#: per-outcome event type.  The two entries no code emits yet belong to features whose
#: implementation is deferred: ``performance_slo_breach`` (14章) and
#: ``runner_cleanup_orphan_sources`` (08章).
EVENT_TYPES = {
    "operation_accepted",
    "operation_aborted",
    "case_create",
    "case_run_start",
    "case_run_complete",
    "case_cancel",
    "task_run_start",
    "task_run_finish",
    "host_add",
    "host_delete",
    "artifact_add",
    "artifact_replace",
    "artifact_delete",
    "artifact_extract",
    "artifact_extract_start",
    "artifact_extract_prune",
    "case_verify_start",
    "case_verify",
    "case_delete",
    "run_lock_released",
    "adhoc_analysis_start",
    "adhoc_analysis_finish",
    "indicator_search_start",
    "indicator_search_finish",
    "adhoc_derivation_start",
    "adhoc_derivation_finish",
    "adhoc_job_delete",
    "performance_slo_breach",
    "scheduler_reconcile",
    "runner_cleanup_orphan_sources",
}

RESULT_STATUSES = {"success", "failed", "rejected"}

ACTOR_ORIGIN_CLI = "cli"
ACTOR_ORIGIN_API = "api"
ACTOR_ORIGIN_MCP_STDIO = "mcp_stdio"
ACTOR_ORIGIN_MCP_HTTP = "mcp_http"
ACTOR_ORIGINS = {ACTOR_ORIGIN_CLI, ACTOR_ORIGIN_API, ACTOR_ORIGIN_MCP_STDIO, ACTOR_ORIGIN_MCP_HTTP}


def current_actor_username() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "unknown"


#: How long a writer waits for a busy log DB before giving up.  Same value as the
#: normalized.sqlite store (docs/design/08-runner-contract.md) so both behave alike.
OPERATION_LOG_BUSY_TIMEOUT_MS = 5000


def operation_log_path(case_dir: Path) -> Path:
    """Return absolute path to the case-level operation log DB."""
    return case_dir / "operations_log.sqlite"


def _configure_connection(conn: sqlite3.Connection) -> None:
    """Apply the PRAGMAs the log DB is operated under (docs/design/09-result-store.md).

    WAL is what keeps a reader from blocking the writer: under a rollback journal an
    open read transaction (an MCP server tailing the log while a run appends to it)
    holds a SHARED lock that the writer's COMMIT cannot upgrade past, and the append
    would degrade to ``W_OPERATION_LOG_WRITE_FAILED`` -- silently losing audit trail.
    Both PRAGMAs must run before any DML opens an implicit transaction, so this is
    called immediately after connect().
    """
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={OPERATION_LOG_BUSY_TIMEOUT_MS}")


#: Columns of ``operation_entries`` other than the ``id`` surrogate key, in the order a
#: freshly created log declares them (docs/design/09-result-store.md
#: 「`operation_entries`テーブル」).  Declared as data rather than only as DDL text so the
#: same statement produces the CREATE TABLE and the diff that reconciles an older log.
OPERATION_ENTRY_COLUMNS: dict[str, str] = {
    "timestamp": "TEXT NOT NULL",
    "case_id": "TEXT NOT NULL",
    "event_type": "TEXT NOT NULL",
    "result_status": "TEXT NOT NULL",
    "actor_username": "TEXT NOT NULL",
    "actor_origin": "TEXT NOT NULL",
    "actor_client": "TEXT",
    "operation_id": "TEXT NOT NULL",
    "request_id": "TEXT",
    "host_id": "TEXT",
    "artifact_id": "TEXT",
    "capability": "TEXT",
    "runner": "TEXT",
    "task_id": "TEXT",
    "error_code": "TEXT",
    "retryable": "INTEGER",
    "message": "TEXT",
    "details": "TEXT",
}

#: Indexes the log carries, mapped to the columns they cover.
OPERATION_ENTRY_INDEXES: dict[str, str] = {
    "idx_operation_entries_case_id_ts": "case_id, timestamp",
    "idx_operation_entries_operation_id": "operation_id",
}


#: The columns an append writes, and their placeholders, derived from the same
#: declaration the table is created from so the two cannot drift apart.
_INSERT_COLUMNS = ", ".join(OPERATION_ENTRY_COLUMNS)
_INSERT_PLACEHOLDERS = ", ".join("?" for _ in OPERATION_ENTRY_COLUMNS)


def _create_table_sql() -> str:
    """Return the CREATE TABLE for a log that does not exist yet."""
    columns = ", ".join(f"{name} {declaration}" for name, declaration in OPERATION_ENTRY_COLUMNS.items())
    return f"CREATE TABLE IF NOT EXISTS operation_entries (id INTEGER PRIMARY KEY, {columns})"


def _reconcile_columns(conn: sqlite3.Connection) -> None:
    """Add the declared columns an older log is missing (docs/design/09「スキーマ追随規約」).

    ``CREATE TABLE IF NOT EXISTS`` does nothing to a table that already exists, so a log
    created before a column was introduced keeps its old shape and every later INSERT
    fails on the missing column -- which the best-effort rule turns into a warning,
    leaving the case with no audit trail at all rather than a degraded one.

    Only additions are performed.  The rebuild ``normalized.sqlite`` uses is not
    available here: that store is re-derived from ``raw/`` on every run, while an
    operations log is derived from nothing, so a destroyed row is destroyed evidence
    (docs/design/09「ログ保全規約」, ADR-0010).

    Added columns are nullable and take no default.  SQLite cannot add a NOT NULL column
    without one, and supplying a default would be worse than dropping the constraint:
    writing ``'cli'`` into ``actor_origin`` for rows recorded before the column existed
    would assert an operation origin that was never observed.  NULL says "predates this
    column", and ``_validate_event()`` still rejects a missing origin on the way in.
    """
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(operation_entries)")}
    for name, declaration in OPERATION_ENTRY_COLUMNS.items():
        if name in existing:
            continue
        nullable_type = declaration.removesuffix(" NOT NULL")
        conn.execute(f"ALTER TABLE operation_entries ADD COLUMN {name} {nullable_type}")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(_create_table_sql())
    _reconcile_columns(conn)
    for name, columns in OPERATION_ENTRY_INDEXES.items():
        conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON operation_entries({columns})")


def _to_retryable_int(*, retryable: bool | None) -> int | None:
    if retryable is None:
        return None
    return 1 if retryable else 0


def _validate_task_event_fields(
    *,
    task_id: str | None,
    host_id: str | None,
    artifact_id: str | None,
    capability: str | None,
    runner: str | None,
) -> None:
    if not task_id or not task_id.strip():
        msg = "E_CASE_SCHEMA_INVALID: task_id must not be empty for task events"
        raise ValueError(msg)
    if not host_id or not host_id.strip():
        msg = "E_CASE_SCHEMA_INVALID: host_id must not be empty for task events"
        raise ValueError(msg)
    if not artifact_id or not artifact_id.strip():
        msg = "E_CASE_SCHEMA_INVALID: artifact_id must not be empty for task events"
        raise ValueError(msg)
    if not capability or not capability.strip():
        msg = "E_CASE_SCHEMA_INVALID: capability must not be empty for task events"
        raise ValueError(msg)
    if not runner or not runner.strip():
        msg = "E_CASE_SCHEMA_INVALID: runner must not be empty for task events"
        raise ValueError(msg)


def _validate_event(  # noqa: PLR0913 -- same as append_operation_entry: many arguments because it validates required audit-log fields
    event_type: str,
    result_status: str,
    actor_username: str,
    actor_origin: str,
    operation_id: str,
    *,
    host_id: str | None = None,
    artifact_id: str | None = None,
    capability: str | None = None,
    runner: str | None = None,
    task_id: str | None = None,
) -> None:
    if event_type not in EVENT_TYPES:
        msg = f"E_CASE_SCHEMA_INVALID: unsupported operation event_type: {event_type}"
        raise ValueError(msg)
    if result_status not in RESULT_STATUSES:
        msg = f"E_CASE_SCHEMA_INVALID: unsupported operation result_status: {result_status}"
        raise ValueError(msg)
    if not actor_username.strip():
        msg = "E_CASE_SCHEMA_INVALID: actor_username must not be empty"
        raise ValueError(msg)
    if actor_origin not in ACTOR_ORIGINS:
        msg = f"E_CASE_SCHEMA_INVALID: unsupported actor_origin: {actor_origin}"
        raise ValueError(msg)
    if not operation_id.strip():
        msg = "E_CASE_SCHEMA_INVALID: operation_id must not be empty"
        raise ValueError(msg)
    if event_type in {"task_run_start", "task_run_finish"}:
        _validate_task_event_fields(task_id=task_id, host_id=host_id, artifact_id=artifact_id, capability=capability, runner=runner)
    if event_type.startswith("host_") and (not host_id or not host_id.strip()):
        msg = "E_CASE_SCHEMA_INVALID: host_id must not be empty for host events"
        raise ValueError(msg)
    if event_type.startswith("artifact_") and (not host_id or not host_id.strip() or not artifact_id or not artifact_id.strip()):
        msg = "E_CASE_SCHEMA_INVALID: host_id and artifact_id must not be empty for artifact events"
        raise ValueError(msg)


class OperationLogUnreadableError(RuntimeError):
    """An existing operations log could not be read.

    Distinguished from an empty answer because the two lead to opposite decisions: a
    recovery that asks whether a completion is already recorded may not treat "the log
    would not open" as "the entry is not there" (4.7節).
    """


@dataclass(frozen=True, slots=True)
class OperationEntry:
    """What a reader deriving an operation's state takes from one row of the log."""

    event_type: str
    result_status: str
    timestamp: str
    host_id: str | None
    artifact_id: str | None
    error_code: str | None
    message: str | None
    details: str | None


def _refuse_linked_log(case_dir: Path) -> None:
    """A log that is a link is not opened: to its callers it is a log that will not open (docs/design/07「出力先の検査」)."""
    try:
        require_no_linked_database(case_dir, operation_log_path(case_dir))
    except ValueError as exc:
        raise sqlite3.OperationalError(str(exc)) from exc


def read_operation_entries(case_dir: Path, operation_id: str) -> list[OperationEntry]:
    """Every entry of ``operation_id``, oldest first. An absent log is an empty answer; one that will not open is not."""
    path = operation_log_path(case_dir)
    try:
        _refuse_linked_log(case_dir)
        if not path.exists():
            return []
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as conn:
            conn.execute(f"PRAGMA busy_timeout={OPERATION_LOG_BUSY_TIMEOUT_MS}")
            rows = conn.execute(
                "SELECT event_type, result_status, timestamp, host_id, artifact_id, error_code, message, details "
                "FROM operation_entries WHERE operation_id = ? ORDER BY id",
                (operation_id,),
            ).fetchall()
    except sqlite3.Error as exc:
        detail = str(exc) if exc.args else "unknown error"
        msg = f"{path} could not be read: {detail}"
        raise OperationLogUnreadableError(msg) from exc
    return [OperationEntry(*row) for row in rows]


def accepted_operation_name(entries: list[OperationEntry]) -> str | None:
    """The ``details.operation`` of the acceptance record among ``entries``, or ``None`` when the operation was never accepted."""
    accepted = next((entry for entry in entries if entry.event_type == "operation_accepted"), None)
    if accepted is None:
        return None
    try:
        name = json.loads(accepted.details or "{}").get("operation")
    except (ValueError, AttributeError):
        return None
    return name if isinstance(name, str) else None


def has_operation_entry(*, case_dir: Path, event_type: str, result_status: str, operation_id: str) -> bool:
    """Return whether the log already holds this exact entry.

    Recovery needs this because one operation can reach the same append twice: once
    before an interruption and once from the recovery that follows it. Without the
    question, finishing an interrupted deletion either records a second completion for
    an operation that completed once, or -- if it declines to record -- drops the
    record that was the last evidence the deletion happened at all (4.7節).

    Unlike appending, this is not best effort. A log that will not open cannot be shown
    to be missing an entry, so that is raised rather than answered ``False``.
    """
    log_path = operation_log_path(case_dir)
    try:
        _refuse_linked_log(case_dir)
        if not log_path.exists():
            return False
        with closing(sqlite3.connect(log_path)) as conn:
            _configure_connection(conn)
            _ensure_schema(conn)
            found = conn.execute(
                "SELECT 1 FROM operation_entries WHERE event_type = ? AND result_status = ? AND operation_id = ? LIMIT 1",
                (event_type, result_status, operation_id),
            ).fetchone()
    except sqlite3.Error as exc:
        detail = str(exc) if exc.args else "unknown error"
        msg = f"{log_path} could not be read: {detail}"
        raise OperationLogUnreadableError(msg) from exc
    return found is not None


def append_operation_entry(  # noqa: PLR0913
    *,
    case_dir: Path,
    case_id: str,
    event_type: str,
    result_status: str,
    actor_username: str,
    actor_origin: str,
    operation_id: str,
    actor_client: str | None = None,
    request_id: str | None = None,
    host_id: str | None = None,
    artifact_id: str | None = None,
    capability: str | None = None,
    runner: str | None = None,
    task_id: str | None = None,
    error_code: str | None = None,
    retryable: bool | None = None,
    message: str | None = None,
    details: dict[str, Any] | None = None,
    only_if_absent: bool = False,
    raise_on_error: bool = False,
) -> str | None:
    """Append one operation entry to the case-level SQLite log.

    This function is best-effort for persistence: write/commit failures are
    converted to a warning code so the caller can continue and surface the
    failure in status warnings. ``raise_on_error`` is for the one caller that
    cannot continue: the warning is logged as here, but the ``sqlite3.Error``
    is raised instead of becoming a warning string, so a full disk stays on the
    exception chain for the CLI to read (11.1節「容量不足の表示」).

    ``only_if_absent`` makes the append idempotent for one
    ``(event_type, result_status, operation_id)`` identity: the entry is written
    only if the log does not already hold it. Recovery needs that because one
    operation can reach the same append twice -- once before an interruption and
    once from the recovery that follows -- and because two recoveries can run at
    the same time. Asking first and appending second cannot express it: both
    callers read the same absence and both write (4.7節). So the question and the
    write are one statement, and SQLite's write lock decides between them.

    Ordinary appends must stay unconditional. Repeated events with one operation
    ID are normal -- a deletion that keeps failing records ``case_delete: failed``
    each time -- so the identity is not unique in the schema and only the caller
    knows when it should be.
    """
    _validate_event(
        event_type,
        result_status,
        actor_username,
        actor_origin,
        operation_id,
        host_id=host_id,
        artifact_id=artifact_id,
        capability=capability,
        runner=runner,
        task_id=task_id,
    )

    log_path = operation_log_path(case_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    details_text = json.dumps(details or {}, ensure_ascii=False, separators=(",", ":"))

    try:
        # closing(), not `with sqlite3.connect(...)`: the connection context manager
        # commits but never closes, and a leaked handle keeps the WAL sidecars alive
        # past the append -- which case deletion (4.7節) then has to retry past.
        _refuse_linked_log(case_dir)
        with closing(sqlite3.connect(log_path)) as conn:
            _configure_connection(conn)
            _ensure_schema(conn)
            values = (
                utc_now_z(),
                case_id,
                event_type,
                result_status,
                actor_username,
                actor_origin,
                actor_client,
                operation_id,
                request_id,
                host_id,
                artifact_id,
                capability,
                runner,
                task_id,
                error_code,
                _to_retryable_int(retryable=retryable),
                message,
                details_text,
            )
            if only_if_absent:
                # One statement, so the existence test runs under the write lock this
                # INSERT already holds. A separate SELECT would be read by both callers
                # before either wrote, and both would then write.
                conn.execute(
                    f"""
                    INSERT INTO operation_entries ({_INSERT_COLUMNS})
                    SELECT {_INSERT_PLACEHOLDERS}
                    WHERE NOT EXISTS (
                        SELECT 1 FROM operation_entries
                        WHERE event_type = ? AND result_status = ? AND operation_id = ?
                    )
                    """,  # noqa: S608 -- both fragments are module constants, not caller input
                    (*values, event_type, result_status, operation_id),
                )
            else:
                conn.execute(
                    f"INSERT INTO operation_entries ({_INSERT_COLUMNS}) VALUES ({_INSERT_PLACEHOLDERS})",  # noqa: S608 -- same
                    values,
                )
            conn.commit()
    except sqlite3.Error as exc:
        detail = str(exc) if exc.args else "unknown error"
        logger.warning(
            "W_OPERATION_LOG_WRITE_FAILED: %s (case_dir=%s, event_type=%s, operation_id=%s)",
            detail,
            case_dir,
            event_type,
            operation_id,
        )
        if raise_on_error:
            raise
        return f"W_OPERATION_LOG_WRITE_FAILED: {detail}"

    return None


def append_operation_accepted(  # noqa: PLR0913 -- the scope and identity of the operation are separate columns
    *,
    case_dir: Path,
    case_id: str,
    operation: str,
    operation_id: str,
    actor_username: str,
    actor_origin: str = ACTOR_ORIGIN_CLI,
    actor_client: str | None = None,
    host_id: str | None = None,
    artifact_id: str | None = None,
    basis: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> str | None:
    """Append the acceptance record of an asynchronous operation; returns the write warning, or ``None`` once it is stored.

    This record is what ``get_operation_status`` derives everything from, and the only source of an operation's
    acceptance time once its ``run.lock`` is gone (docs/design/09-result-store.md「enum規約」). The caller that
    hands the ``operation_id`` back as a handle must treat a warning as "not accepted"; one that does not
    (a foreground command) carries on and lets the warning be aggregated like any other.

    ``host_id`` / ``artifact_id`` are the scope as it was accepted, both ``None`` for the whole case. The
    operation's name travels in ``details`` because the entry's ``event_type`` is the same for all of them.
    An ad-hoc job's accepted ``basis`` (docs/mcp/06-evidence-access.md「根拠の記録」) travels there too, and so do the
    ``extra`` facts a tool's request is recorded by (``cyberchef.bake``'s operations, recipe hash and input form).
    """
    details: dict[str, Any] = {"operation": operation} if basis is None else {"operation": operation, "basis": basis}
    return append_operation_entry(
        case_dir=case_dir,
        case_id=case_id,
        event_type="operation_accepted",
        result_status="success",
        actor_username=actor_username,
        actor_origin=actor_origin,
        actor_client=actor_client,
        operation_id=operation_id,
        host_id=host_id,
        artifact_id=artifact_id,
        details={**details, **(extra or {})},
    )


def record_operation_aborted(  # noqa: PLR0913 -- same columns as append_operation_accepted, plus how it ended
    *,
    case_dir: Path,
    case_id: str,
    operation_id: str,
    actor_username: str,
    error_code: str,
    message: str,
    actor_origin: str = ACTOR_ORIGIN_CLI,
) -> None:
    """Record that an accepted operation ended without ever writing a start record, aggregating a failed append.

    Written by whoever releases the reservation, and before releasing it: with the order reversed, an
    interruption in between leaves neither a reservation nor a terminal record, and the operation's fate is
    unknowable for good (docs/design/03-data-model.md 3.6節). The append stays best-effort -- the one case where
    it fails is exactly the case the status derivation reports as indeterminate -- so a failure is aggregated
    into the case warnings and does not stop the release.
    """
    record_case_operation(
        case_dir=case_dir,
        case_id=case_id,
        event_type="operation_aborted",
        result_status="failed",
        actor_username=actor_username,
        actor_origin=actor_origin,
        operation_id=operation_id,
        error_code=error_code,
        retryable=False,
        message=message,
    )


def record_case_operation(  # noqa: PLR0913 -- same audit-log fields as append_operation_entry
    *,
    case_dir: Path,
    case_id: str,
    event_type: str,
    result_status: str,
    actor_username: str,
    actor_origin: str,
    operation_id: str,
    host_id: str | None = None,
    artifact_id: str | None = None,
    error_code: str | None = None,
    retryable: bool | None = None,
    message: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Log one case-level operation and aggregate a failed append into the case warnings.

    Appending is best-effort, so a write that fails has to leave a trace the operator
    can find later: an operation whose audit record is missing must not look clean in
    ``status.json`` (運用規約, docs/design/03-data-model.md 3.5節). Reaching the
    terminal is not enough on its own -- ``run`` and ``extract`` can be detached with
    ``--background``, and their stderr goes to a log file nobody is watching.

    Task events go through the scheduler instead: their warning belongs to the runner
    that produced them, not to the case (docs/design/07-job-scheduler.md).
    """
    warning = append_operation_entry(
        case_dir=case_dir,
        case_id=case_id,
        event_type=event_type,
        result_status=result_status,
        actor_username=actor_username,
        actor_origin=actor_origin,
        operation_id=operation_id,
        host_id=host_id,
        artifact_id=artifact_id,
        error_code=error_code,
        retryable=retryable,
        message=message,
        details=details,
    )
    if warning is not None:
        try:
            append_case_warnings(case_dir=case_dir, case_id=case_id, warnings=[warning])
        except Exception as exc:
            # A status file that cannot be updated must not turn "the record was lost" into a failed operation: the
            # caller is usually ending one, and raising here would replace its outcome (or its own error).
            if is_disk_full(exc):
                # A full disk is the outcome 11.1節「容量不足の表示」already tells the investigator about; the
                # traceback would only bury that answer (docs/design/11-entrypoints.md).
                logger.warning("could not add %s to the case warnings of %s: %s", warning, case_id, exc)
            else:
                logger.warning("could not add %s to the case warnings of %s", warning, case_id, exc_info=True)
