# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Base runner primitives for normalized output handling."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar

from atoami.atomic_io import atomic_write_json_array
from atoami.core.meta import NORMALIZED_DB_FILENAME
from atoami.core.operation_control import raise_if_canceled
from atoami.runners.capability_spec import PROVENANCE_FIELDS
from atoami.runners.common import _to_unix_ms
from atoami.runners.schema import (
    CAPABILITY_COLUMNS,
    CAPABILITY_UNIQUE_COLUMNS,
    CHILD_TABLE_SPECS,
    COMMON_COLUMNS,
    JSON_COLUMNS,
    TIME_INDEX_COLUMNS,
    ChildTableSpec,
)
from atoami.runners.tool_exec import dotnet_host, run_tool

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence
    from pathlib import Path

    from atoami.config import RunnerConfig
    from atoami.core.browser_decryption import BrowserDecryption
    from atoami.vocabulary import ArtifactType

#: Rows per ``executemany`` call. Large enough that per-statement overhead stops
#: mattering for million-row capabilities, small enough to bound the pending list.
_INSERT_BATCH_SIZE = 5_000

__all__ = [
    "CAPABILITY_COLUMNS",
    "CAPABILITY_UNIQUE_COLUMNS",
    "COMMON_COLUMNS",
    "JSON_COLUMNS",
    "BaseRunner",
    "ChildTableRunner",
    "ChildTableSpec",
    "MergeState",
    "RunContext",
    "bump_store_generation",
    "normalized_db_connection",
    "store_generation",
]


class RunnerSkipped(Exception):  # noqa: N818 -- an outcome, not an error
    """Raised by a runner that ran and found its input outside what the tool handles; the task ends ``skipped``.

    The message starts with the error code, like any runner failure (docs/design/08-runner-contract.md「対応していないプラグイン」).
    """


@dataclass(slots=True)
class RunContext:
    """Execution context for a runner invocation."""

    host_id: str
    artifact_id: str
    artifact_type: ArtifactType
    capability: str
    output_dir: Path
    export_normalized_json: bool = True
    warnings: list[str] = field(default_factory=list)
    #: config.yaml entry for this runner; None when no config was wired in.
    runner_config: RunnerConfig | None = None
    # OS of the host the artifact came from. The resolver already matches runners on
    # it; runners whose tool is OS-specific (Volatility's plugin namespaces) need it
    # to pick their configured plugin set (docs/design/07-job-scheduler.md).
    host_os: str | None = None
    # Which memory_dir file is which element of the kernel's paging-file table (table path -> file
    # name), from ArtifactEntry.metadata.swap_files; None when the entry sets none.
    swap_files: dict[str, str] | None = None
    # Volume provenance for artifacts derived from a disk_image (docs/design/15.7).
    # Supplied by the scheduler from ArtifactEntry.metadata.partition; BaseRunner
    # stamps it onto every record so runners never derive _partition themselves.
    partition: dict[str, Any] | None = None
    #: The raw outputs of this run, relative to the Capability directory, when the runner decides them itself (a runner that
    #: publishes under names that differ every run; ``PstringsRunner``). ``None``: the dispatch table's ``raw_output_paths``.
    raw_output_paths: list[str] | None = None
    #: Rows this runner's `_source` owns after the merge, reported to the scheduler
    #: as TaskResult.record_count (docs/design/03-data-model.md 3.4).
    record_count: int | None = None
    #: ``tools.dotnet``, the runtime a ``.dll`` tool is launched through; None when the
    #: run has no ``.dll`` tool (docs/design/08-runner-contract.md「外部ツールの起動」).
    dotnet_path: Path | None = None
    #: ``tools.memprocfs`` when it is set, for the strings extraction to read a hibernation file with; None otherwise
    #: (docs/design/08-runner-contract.md「圧縮されたメモリイメージの展開」). The ``mpfs_*`` runners get it as their own tool.
    memprocfs_path: Path | None = None
    #: ``tools.tesseract`` and ``tools.tessdata`` when they are set, for the OCR of the RDP cache sheets (design 10.19).
    tesseract_path: Path | None = None
    tessdata_path: Path | None = None
    #: The groups this runner declared through ``host_value_groups``, carried over from
    #: ``<host_id>/_host_values.json`` as ``{group: {"entries": ..., "conflicts": ...}}``;
    #: empty for a runner that declares none (docs/design/08-runner-contract.md「ホスト共通の値」).
    host_values: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The decryption inputs of a browser task in a run with ``--secrets`` (docs/design/07-job-scheduler.md「ブラウザ復号素材の構築」); ``None``
    #: otherwise. In memory only: it holds secrets, so it is not printed, written to a file or put in a message.
    browser_decryption: BrowserDecryption | None = field(default=None, repr=False)


def _key_digest(key: tuple[object, ...]) -> bytes:
    """A fixed-size stand-in for a UNIQUE key: 16 bytes of BLAKE2b over its ``repr``.

    The merge only has to tell a key it has seen from one it has not, so it keeps this instead of the
    key (a tuple of strings and numbers, several hundred bytes a row). Two different keys share a digest
    with a probability of about 2**-128 per pair.
    """
    return hashlib.blake2b(repr(key).encode("utf-8", errors="surrogatepass"), digest_size=16).digest()


@dataclass(slots=True)
class MergeState:
    """Per-merge bookkeeping shared by pattern-B upserts.

    It holds one 16-byte digest per distinct parent key and per event, not the keys themselves, so what a
    merge remembers grows by about a hundred bytes a row rather than several hundred
    (docs/design/08-runner-contract.md「ツール出力の逐次処理とメモリ」).
    """

    duplicate_count: int = 0
    seen_events: set[bytes] = field(default_factory=set)
    seen_unique: dict[bytes, int] = field(default_factory=dict)

    def register_event(self, key: tuple[object, ...]) -> bool:
        """Return True when this event was already inserted during this merge."""
        digest = _key_digest(key)
        if digest in self.seen_events:
            self.duplicate_count += 1
            return True
        self.seen_events.add(digest)
        return False

    def register_unique(self, key: tuple[object, ...]) -> None:
        """Count a repeated parent-row UNIQUE key as a duplicate."""
        digest = _key_digest(key)
        seen = self.seen_unique.get(digest, 0)
        if seen and not _key_has_null(key):
            self.duplicate_count += 1
        self.seen_unique[digest] = seen + 1


def _key_has_null(key: tuple[object, ...]) -> bool:
    """Return whether a UNIQUE key tuple contains a value SQLite treats as distinct.

    SQLite considers NULLs in a UNIQUE index distinct from each other, so a repeated
    key holding one never replaces the earlier row — nothing is lost and there is
    nothing to warn about (docs/design/08-runner-contract.md).  ``_upsert_parent_row``
    behaves the same way: its ``column = ?`` lookup never matches a stored NULL.
    """
    return any(value is None for value in key)


def bump_store_generation(cursor: sqlite3.Cursor) -> int:
    """Advance the store's generation counter and return the new value.

    A reader that merges several stores needs to know whether any of them changed while
    it was reading, and ``_meta.json`` cannot answer that: it is written after the store
    commits and is allowed to fail on its own, leaving committed rows behind an unchanged
    marker (docs/design/07-job-scheduler.md「障害時の扱い」).  The counter lives in the
    store's own header and is set inside the write transaction, so the commit that makes
    rows visible is the same commit that moves it -- there is no ordering in which one
    lands without the other (docs/mcp/02-query-contract.md「ストア世代カウンタ」).

    ``PRAGMA user_version`` rather than a table: a table adds pages to the store, and the
    counter's whole job is to describe the rows without altering how they are laid out.
    """
    current = int(cursor.execute("PRAGMA user_version").fetchone()[0])
    # PRAGMA takes no parameters; the value is our own counter, never caller input.
    cursor.execute(f"PRAGMA user_version = {current + 1}")
    return current + 1


def store_generation(conn: sqlite3.Connection) -> int:
    """Return the store's generation, or 0 for a store never written to."""
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


@contextmanager
def normalized_db_connection(db_path: Path, *, operation: str) -> Iterator[sqlite3.Connection]:
    """Open normalized.sqlite with the store PRAGMAs and the store-failure guards.

    The scheduler guarantees a single writer per normalized.sqlite; a lock here means
    that contract was violated, so the raw sqlite error is translated into the
    documented ``E_STORE_SERIALIZATION_CONTRACT_VIOLATION`` failure.  Any other
    sqlite failure is a store problem too, and the Worker classifies an unprefixed
    message as ``E_TOOL_EXEC_FAILED`` — blaming the external tool for a database
    error — so it is translated into ``E_NORMALIZED_WRITE_FAILED``
    (docs/design/14-quality-and-ops.md 14.2).
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        # BEGIN IMMEDIATE, not the implicit deferred transaction: a deferred one starts
        # by reading (the schema check below) and upgrades at the first DELETE, and in
        # WAL that upgrade fails with SQLITE_BUSY_SNAPSHOT *without* consulting the busy
        # handler.  busy_timeout would never be reached, so the detection rule this
        # function implements would not fire (docs/design/08-runner-contract.md).
        conn.execute("BEGIN IMMEDIATE")
        yield conn
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.OperationalError) and "database is locked" in str(exc):
            msg = f"E_STORE_SERIALIZATION_CONTRACT_VIOLATION: database locked during {operation} - scheduler serialization contract may be violated"
            raise RuntimeError(msg) from exc
        msg = f"E_NORMALIZED_WRITE_FAILED: {operation} failed on {db_path}: {exc}"
        raise RuntimeError(msg) from exc
    finally:
        conn.close()


def _time_index_name(capability: str) -> str:
    return f"records_time_{capability}"


def _table_column_names(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    """Return the column names of ``table`` in their stored order; empty when the table does not exist."""
    return tuple(str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall())


def _stored_schema_sql(conn: sqlite3.Connection, tables: Sequence[str]) -> tuple[str, ...]:
    """Return the DDL sqlite holds for ``tables`` and their indexes, whitespace-normalized.

    ``sqlite_master.sql`` is the statement the table was actually created with, so
    comparing it against the DDL the current code emits detects every schema change
    that matters — added columns, a widened UNIQUE key, a changed partial index —
    without the runner declaring its columns a second time.  Auto-indexes backing an
    inline ``UNIQUE(...)`` have a NULL sql and are skipped: the constraint they come
    from is part of the CREATE TABLE text already.
    """
    placeholders = ", ".join("?" for _ in tables)
    rows = conn.execute(
        f"SELECT sql FROM sqlite_master WHERE tbl_name IN ({placeholders}) AND sql IS NOT NULL ORDER BY type, name",  # noqa: S608 -- identifiers are runner-declared table names bound as parameters
        tuple(tables),
    ).fetchall()
    return tuple(" ".join(str(row[0]).split()) for row in rows)


#: How long the attempt to read a tool's version may take before it is given up as unreadable.
TOOL_VERSION_TIMEOUT_SECONDS = 30


class BaseRunner:
    """Base class for runner implementations."""

    source_name: str

    #: Artifact types this runner accepts; anything else fails with E_INPUT_UNSUPPORTED_TYPE.
    supported_artifact_types: ClassVar[tuple[ArtifactType, ...]] = ()

    #: Artifact types recognised but not implemented yet, mapped to the explanatory detail.
    pending_artifact_types: ClassVar[Mapping[ArtifactType, str]] = MappingProxyType({})

    #: This runner's own code/output version (docs/design/08-runner-contract.md「Runner自身の版」).
    #: Raised by one in the same change that alters the rows or values the runner produces. Distinct
    #: from the external-rule-file fingerprint ``current_rules_digest()`` computes (ADR-0130).
    runner_version: ClassVar[int] = 1

    #: The arguments that make this runner's external tool print its version, or ``None`` for a runner that starts no
    #: external tool (docs/design/08-runner-contract.md「外部ツールの版」). The scheduler asks once per run for each runner
    #: class that has a task to execute; the version is recorded, never used to decide a rerun (ADR-0165).
    tool_version_args: ClassVar[tuple[str, ...] | None] = None

    #: Host-shared value groups this runner reads from ``RunContext.host_values``
    #: (docs/design/08-runner-contract.md「ホスト共通の値」); empty means it reads none.
    #: Declaring or undecaring a group changes the row's values, so raise
    #: ``runner_version`` in the same change.
    host_value_groups: ClassVar[tuple[str, ...]] = ()

    #: Human-readable merge name used in E_STORE_SERIALIZATION_CONTRACT_VIOLATION messages.
    merge_operation: ClassVar[str] = "merge_normalized_records"

    def __init__(self) -> None:
        self.source_name = f"{self.__class__.__module__}.{self.__class__.__qualname__}"

    @classmethod
    def current_rules_digest(cls, *, tool_path: Path, runner_config: RunnerConfig | None) -> str | None:  # noqa: ARG003 -- overridden by a runner that has one
        """The current content fingerprint of this runner's external rule files, or ``None``.

        ``None`` means either that this runner declares no external rules (the default) or, for one that
        does, that the current value cannot be determined right now; both are treated the same by the
        differential-run comparison that calls this (docs/design/07-job-scheduler.md「`rules_digest`の食い違い」,
        docs/design/08-runner-contract.md「外部ルールのダイジェスト」, ADR-0130).

        Distinct from ``runner_version``: that is this runner's own code version, raised by hand when a code
        change alters the rows it produces. This is the content of a *rule file* the runner reads at run
        time, recomputed automatically; the two answer different questions and are not interchangeable.
        """
        return None

    @classmethod
    def parse_tool_version(cls, output: str) -> str | None:
        """The version a tool's output says: its first non-empty line by default, which is how the tool introduces itself."""
        return next((line.strip() for line in output.splitlines() if line.strip()), None)

    @classmethod
    def read_tool_version(cls, *, tool_path: Path, dotnet_path: Path | None) -> str | None:
        """Start the external tool with :attr:`tool_version_args` and read its version, or ``None``.

        ``None`` is the answer for a runner without an external tool and for a tool that cannot be started, does not
        answer within :data:`TOOL_VERSION_TIMEOUT_SECONDS` or prints nothing readable; none of these fails a task
        (docs/design/08-runner-contract.md「外部ツールの版」).
        """
        if cls.tool_version_args is None:
            return None
        try:
            with dotnet_host(dotnet_path):
                completed = run_tool([str(tool_path), *cls.tool_version_args], tool_name=cls.__name__, timeout_seconds=TOOL_VERSION_TIMEOUT_SECONDS)
        except (RuntimeError, OSError, ValueError):
            return None
        return cls.parse_tool_version(f"{completed.stdout}\n{completed.stderr}")

    def run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        """Validate the artifact type, then hand off to the runner implementation."""
        if context.artifact_type not in self.supported_artifact_types:
            raise self.unsupported_artifact_type(
                context=context,
                detail=self.pending_artifact_types.get(context.artifact_type),
            )
        raise_if_canceled(f"{type(self).__name__} was starting")
        with dotnet_host(context.dotnet_path):
            return self._run(context=context, tool_path=tool_path, artifact_path=artifact_path)

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        """Execute the external tool and merge its output; returns normalized.sqlite."""
        raise NotImplementedError

    @classmethod
    def unsupported_artifact_type(cls, *, context: RunContext, detail: str | None = None) -> ValueError:
        """Build the normalized unsupported-artifact-type error for runner entrypoints."""
        expected_text = ", ".join(artifact_type.value for artifact_type in cls.supported_artifact_types)
        suffix = "" if detail is None else f" ({detail})"
        return ValueError(
            "E_INPUT_UNSUPPORTED_TYPE: "
            f"{cls.__name__} does not support artifact_type={context.artifact_type} "
            f"for capability={context.capability}; expected one of [{expected_text}]"
            f"{suffix}",
        )

    @staticmethod
    def should_export_normalized_json(context: RunContext) -> bool:
        """Return whether compatibility JSON export is enabled for this run."""
        return context.export_normalized_json

    @staticmethod
    def raw_dir(context: RunContext, tool_name: str) -> Path:
        """Return the directory holding one tool's raw output, creating it.

        ``<capability>/raw/<tool>`` is the layout every runner writes to and the one
        the scheduler clears before each run (docs/design/11-entrypoints.md), so the
        two sides agree on it here rather than in each runner.
        """
        path = context.output_dir / context.capability / "raw" / tool_name
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ------------------------------------------------------------------
    # Normalized output entrypoint
    # ------------------------------------------------------------------

    def _merge_and_export(self, *, context: RunContext, incoming: Iterable[dict[str, Any]]) -> Path:
        """Persist ``incoming`` into the capability's normalized.sqlite and export JSON.

        ``incoming`` may be any iterable, including a generator: the NTFS capabilities
        produce hundreds of thousands to millions of records per artifact and must not
        be materialized as a list (docs/design/08-runner-contract.md).
        """
        capability_dir = context.output_dir / context.capability
        normalized_db_path = capability_dir / NORMALIZED_DB_FILENAME
        normalized_db_path.parent.mkdir(parents=True, exist_ok=True)

        self._merge_records(normalized_db_path=normalized_db_path, incoming=incoming, context=context)

        if self.should_export_normalized_json(context):
            self.export_db_to_json(db_path=normalized_db_path, json_path=capability_dir / "normalized.json", capability=context.capability)
        return normalized_db_path

    def _merge_records(
        self,
        *,
        normalized_db_path: Path,
        incoming: Iterable[dict[str, Any]],
        context: RunContext,
    ) -> None:
        """Write records into the flat ``records`` table; pattern-B runners override this."""
        self.merge_normalized_records(
            normalized_db_path=normalized_db_path,
            capability=context.capability,
            incoming=incoming,
            context=context,
            return_records=False,
        )

    # ------------------------------------------------------------------
    # Flat (pattern A) schema handling
    # ------------------------------------------------------------------

    @classmethod
    def _resolve_capability_schema(cls, capability: str) -> dict[str, str]:
        if capability not in CAPABILITY_COLUMNS:
            msg = f"Unsupported capability for normalized.sqlite schema: {capability}"
            raise ValueError(msg)
        return {**COMMON_COLUMNS, **CAPABILITY_COLUMNS[capability]}

    @staticmethod
    def _table_columns(cursor: sqlite3.Cursor) -> tuple[str, ...]:
        rows = cursor.execute("PRAGMA table_info(records)").fetchall()
        return tuple(str(row[1]) for row in sorted(rows, key=lambda row: row[0]))

    @classmethod
    def _ensure_unique_index(cls, cursor: sqlite3.Cursor, capability: str) -> None:
        unique_columns = CAPABILITY_UNIQUE_COLUMNS.get(capability)
        if not unique_columns:
            return

        index_name = f"records_unique_{capability}"

        # An index left over from an earlier unique key would still be enforced by
        # INSERT OR REPLACE and would silently collapse rows the new key separates,
        # so rebuild it whenever the key changed but the columns did not.
        rows = cursor.execute(f'PRAGMA index_info("{index_name}")').fetchall()
        existing_columns = tuple(str(row[2]) for row in sorted(rows, key=lambda row: row[0]))
        if existing_columns and existing_columns != unique_columns:
            cursor.execute(f'DROP INDEX "{index_name}"')

        quoted_columns = ", ".join(f'"{column}"' for column in unique_columns)
        cursor.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS "{index_name}" ON records ({quoted_columns})')

    @classmethod
    def _ensure_time_index(cls, cursor: sqlite3.Cursor, capability: str) -> None:
        """Index the time axis so a keyset page is a range scan, not a sort of the store.

        Only capabilities with a time axis get one (docs/design/10-normalized-schema.md
        「共通規約」); the paged reader orders by that column first and ``id`` last.
        """
        time_column = TIME_INDEX_COLUMNS.get(capability)
        if time_column is None:
            return
        cursor.execute(f'CREATE INDEX IF NOT EXISTS "{_time_index_name(capability)}" ON records ("{time_column}", id)')

    @classmethod
    def _create_records_table(cls, cursor: sqlite3.Cursor, capability: str) -> None:
        column_defs = [
            "id INTEGER PRIMARY KEY",
            *(f'"{column}" {col_type}' for column, col_type in COMMON_COLUMNS.items()),
            *(f'"{column}" {col_type}' for column, col_type in CAPABILITY_COLUMNS[capability].items()),
        ]
        cursor.execute("CREATE TABLE IF NOT EXISTS records (" + ", ".join(column_defs) + ")")
        cls._ensure_unique_index(cursor=cursor, capability=capability)
        cls._ensure_time_index(cursor=cursor, capability=capability)

    @classmethod
    def _rebuild_records_table(cls, cursor: sqlite3.Cursor, capability: str, existing: tuple[str, ...]) -> None:
        """Recreate ``records`` in canonical column order, carrying existing rows over.

        ``ALTER TABLE ADD COLUMN`` can only append, so a table created before a
        column was inserted mid-schema keeps that column at the far right.  The
        physical order is part of the schema contract (docs/design/10), and the
        table may hold rows from other runners' ``_source`` values, so rebuild
        rather than drop.
        """
        carried = [column for column in cls._resolve_capability_schema(capability) if column in existing]
        columns_sql = ", ".join(f'"{column}"' for column in carried)

        # The swap runs inside the transaction normalized_db_connection() opened, so it
        # needs no BEGIN of its own -- and could not issue one, since sqlite rejects a
        # nested BEGIN.  An interrupted rebuild would otherwise leave
        # records_rebuild_src behind and wedge every later run on "table
        # records_rebuild_src already exists"; on failure the connection is closed,
        # which rolls the whole merge back and leaves the original table untouched.

        # The indexes follow the rename, and index names are database-global, so they
        # have to go before _create_records_table() recreates them.
        cursor.execute(f'DROP INDEX IF EXISTS "records_unique_{capability}"')
        cursor.execute(f'DROP INDEX IF EXISTS "{_time_index_name(capability)}"')
        cursor.execute("ALTER TABLE records RENAME TO records_rebuild_src")
        cls._create_records_table(cursor, capability)
        cursor.execute(
            f"INSERT OR REPLACE INTO records ({columns_sql}) SELECT {columns_sql} FROM records_rebuild_src",  # noqa: S608 -- identifiers come from the schema tables, not user input
        )
        cursor.execute("DROP TABLE records_rebuild_src")

    @classmethod
    def _ensure_records_table(cls, cursor: sqlite3.Cursor, capability: str) -> None:
        existing = cls._table_columns(cursor)

        if not existing:
            cls._create_records_table(cursor, capability)
            return

        # Rows that cannot be told apart by where they came from must not be carried into the current layout.
        missing = [column for column in PROVENANCE_FIELDS if column not in existing]
        if missing:
            msg = f"E_NORMALIZED_WRITE_FAILED: the records table has no {', '.join(missing)} column; the store was left as it is"
            raise RuntimeError(msg)

        if existing != ("id", *cls._resolve_capability_schema(capability)):
            cls._rebuild_records_table(cursor=cursor, capability=capability, existing=existing)
            return

        cls._ensure_unique_index(cursor=cursor, capability=capability)
        cls._ensure_time_index(cursor=cursor, capability=capability)

    @classmethod
    def _infer_capability(cls, table_columns: set[str]) -> str:
        candidates = [
            capability
            for capability, columns in CAPABILITY_COLUMNS.items()
            if {column for column in columns if column != "_partition"}.issubset(table_columns)
        ]
        if len(candidates) == 1:
            return candidates[0]
        msg = "E_NORMALIZED_DB_SCHEMA_UNKNOWN: cannot infer capability schema from records table columns"
        raise RuntimeError(msg)

    @classmethod
    def _serialize_column_value(cls, capability: str, column: str, value: object) -> object:
        if column in JSON_COLUMNS[capability]:
            if value is None:
                return None
            if isinstance(value, str):
                return value
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if isinstance(value, bool):
            return int(value)
        return value

    @classmethod
    def _deserialize_column_value(cls, capability: str, column: str, value: object) -> object:
        if column in JSON_COLUMNS[capability] and isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value

    @classmethod
    def _iter_records(cls, cursor: sqlite3.Cursor, capability: str) -> Iterator[dict[str, object]]:
        """Yield the stored records in ``_source, rowid`` order, one row at a time from the cursor."""
        data_columns = [*COMMON_COLUMNS, *CAPABILITY_COLUMNS[capability]]
        rows = cursor.execute(
            f"SELECT {', '.join(f'"{column}"' for column in data_columns)} FROM records ORDER BY _source, rowid",  # noqa: S608
        )
        for row in rows:
            yield {
                column: cls._deserialize_column_value(capability=capability, column=column, value=value)
                for column, value in zip(data_columns, row, strict=True)
            }

    @classmethod
    def _read_records(cls, cursor: sqlite3.Cursor, capability: str) -> list[dict[str, object]]:
        """Every stored record as a list: for the API that returns the merged rows, not for a Runner's own run or the export."""
        return list(cls._iter_records(cursor, capability))

    @staticmethod
    def _delete_existing_sources(cursor: sqlite3.Cursor, sources: list[str]) -> None:
        try:
            for src in sources:
                cursor.execute("DELETE FROM records WHERE _source = ?", (src,))
        except sqlite3.OperationalError as exc:
            if "database is locked" in str(exc):
                msg = f"E_STORE_SERIALIZATION_CONTRACT_VIOLATION: database locked while deleting source={sources}"
                raise RuntimeError(msg) from exc
            raise

    def _build_record_payload(
        self,
        *,
        capability: str,
        record: dict[str, object],
        context: RunContext | None = None,
    ) -> dict[str, Any]:
        if "_source" not in record or "_artifact_id" not in record or "_host_id" not in record:
            msg = "E_NORMALIZED_RECORD_INVALID: _source, _artifact_id, _host_id are required"
            raise ValueError(msg)
        payload: dict[str, Any] = {
            "_host_id": str(record["_host_id"]),
            "_artifact_id": str(record["_artifact_id"]),
            "_source": str(record["_source"]),
            "action": str(record["action"]) if record.get("action") is not None else None,
        }
        for column in CAPABILITY_COLUMNS[capability]:
            raw_value = record.get(column)
            if column == "_partition" and raw_value is None and context is not None:
                raw_value = context.partition
            payload[column] = self._serialize_column_value(
                capability=capability,
                column=column,
                value=raw_value,
            )
        return payload

    @staticmethod
    def _count_rows_for_sources(cursor: sqlite3.Cursor, sources: list[str]) -> int:
        if not sources:
            return 0
        placeholders = ", ".join("?" for _ in sources)
        row = cursor.execute(
            f"SELECT COUNT(*) FROM records WHERE _source IN ({placeholders})",  # noqa: S608 -- placeholders only
            sources,
        ).fetchone()
        return int(row[0])

    def merge_normalized_records(
        self,
        normalized_db_path: Path,
        capability: str,
        incoming: Iterable[dict[str, object]],
        context: RunContext | None = None,
        *,
        return_records: bool = True,
    ) -> list[dict[str, object]]:
        """Merge incoming records into a persistent SQLite DB (normalized.sqlite).

        ``incoming`` is consumed once and may be a generator. With ``return_records``
        the merged rows are read back and returned (ORDER BY _source, rowid); the
        runner execution path passes False, because reading millions of rows back into
        Python is pure cost (docs/design/08-runner-contract.md).
        """
        with normalized_db_connection(normalized_db_path, operation=self.merge_operation) as conn:
            cursor = conn.cursor()
            self._ensure_records_table(cursor=cursor, capability=capability)

            insert_columns = [*COMMON_COLUMNS, *CAPABILITY_COLUMNS[capability]]
            placeholders = ", ".join("?" for _ in insert_columns)
            columns_sql = ", ".join(f'"{column}"' for column in insert_columns)
            sql = f"INSERT OR REPLACE INTO records ({columns_sql}) VALUES ({placeholders})"  # noqa: S608

            # A runner stamps its own source_name onto every record it emits, so the
            # rows to clear are known without reading `incoming` first -- that is what
            # allows a generator here. A record carrying a different _source is cleared
            # lazily, still before any of its rows are inserted.
            deleted_sources = {self.source_name}
            self._delete_existing_sources(cursor, [self.source_name])

            attempted = 0
            batch: list[list[Any]] = []
            for record in incoming:
                raise_if_canceled(f"{type(self).__name__} was storing rows")
                payload = self._build_record_payload(capability=capability, record=record, context=context)

                source = str(payload["_source"])
                if source not in deleted_sources:
                    cursor.executemany(sql, batch)
                    batch.clear()
                    self._delete_existing_sources(cursor, [source])
                    deleted_sources.add(source)

                batch.append([payload[column] for column in insert_columns])
                attempted += 1
                if len(batch) >= _INSERT_BATCH_SIZE:
                    cursor.executemany(sql, batch)
                    batch.clear()

            cursor.executemany(sql, batch)

            sources = sorted(deleted_sources)
            # Rows lost to INSERT OR REPLACE are exactly what W_STORE_DUPLICATE_RECORDS
            # is meant to surface. Counting them in SQL keeps this O(1) in memory, and
            # rows whose UNIQUE key holds a NULL never collapse, so they cancel out.
            stored_count = self._count_rows_for_sources(cursor, sources)
            duplicate_count = attempted - stored_count
            # After the count, the last step that takes time: a request made during it must still stop the commit.
            raise_if_canceled(f"{type(self).__name__} was storing rows")
            bump_store_generation(cursor)
            conn.commit()

            if context is not None:
                context.record_count = stored_count
                _append_duplicate_warning(
                    context,
                    capability=capability,
                    sources=sources,
                    duplicate_count=duplicate_count,
                )

            if not return_records:
                return []
            return self._read_records(cursor=cursor, capability=capability)

    # ------------------------------------------------------------------
    # JSON compatibility export
    # ------------------------------------------------------------------

    @classmethod
    def export_db_to_json(cls, db_path: Path, json_path: Path, capability: str | None = None) -> None:
        """Export every record from normalized.sqlite to a JSON file (list of dicts, sorted).

        ``capability`` is the store's capability when the caller knows it. Without it the capability is inferred
        from the table's columns, which is ambiguous for capabilities whose columns another one contains.

        The cursor is read and the file written one record at a time, so the memory used does not
        follow the number of rows (docs/design/08-runner-contract.md「ツール出力の逐次処理とメモリ」).
        """
        conn = sqlite3.connect(str(db_path))
        try:
            atomic_write_json_array(json_path, cls._iter_records_for_export(conn.cursor(), capability))
        finally:
            conn.close()

    @staticmethod
    def export_store_to_json(db_path: Path, json_path: Path, *, capability: str, child_spec: ChildTableSpec | None = None) -> None:
        """Write the compatibility JSON of a store from the store alone (no runner involved).

        The scheduler's cleanup of an orphan source rewrites ``normalized.json`` for a capability none of whose
        runners may run; ``child_spec`` is the pattern-B layout, ``None`` for pattern A.
        """
        conn = sqlite3.connect(str(db_path))
        try:
            cursor = conn.cursor()
            records = (
                BaseRunner._iter_records(cursor=cursor, capability=capability)
                if child_spec is None
                else _iter_child_table_records(cursor, child_spec)
            )
            atomic_write_json_array(json_path, records)
        finally:
            conn.close()

    @classmethod
    def _iter_records_for_export(cls, cursor: sqlite3.Cursor, capability: str | None) -> Iterator[dict[str, object]]:
        """Yield every stored record, one at a time; pattern-B runners override this."""
        resolved = capability or cls._infer_capability(set(cls._table_columns(cursor)))
        return cls._iter_records(cursor=cursor, capability=resolved)


class ChildTableRunner(BaseRunner):
    """BaseRunner specialization for the parent/child normalized layout (pattern B).

    The physical layout of a capability is its entry in ``CHILD_TABLE_SPECS``, so one runner class may serve several
    capabilities. Table creation, writing one parent row plus its events, connection handling, per-``_source``
    cleanup and duplicate reporting are shared here.
    """

    #: Overridden so the lock diagnostic stays accurate: this path never calls
    #: ``merge_normalized_records``. Runners should still name their tool ("lecmd merge").
    merge_operation: ClassVar[str] = "parent/child table merge"

    @staticmethod
    def _owned_tables(spec: ChildTableSpec) -> tuple[str, ...]:
        """Tables a capability's store holds, parent first so drops run child-side last."""
        return (spec.parent_table, "records")

    @classmethod
    def _iter_records_for_export(cls, cursor: sqlite3.Cursor, capability: str | None) -> Iterator[dict[str, object]]:
        spec = CHILD_TABLE_SPECS[capability] if capability else _infer_child_table_spec(cursor)
        return _iter_child_table_records(cursor, spec)

    @staticmethod
    def _ensure_tables(conn: sqlite3.Connection, spec: ChildTableSpec) -> None:
        """Create the parent table, the ``records`` table and their unique indexes.

        Generated from ``spec``, the capability's entry in ``CHILD_TABLE_SPECS``, which is the single declaration of
        the physical schema (docs/design/10-normalized-schema.md「パターンB」).
        """
        conn.execute(spec.create_parent_table_sql())
        conn.execute(spec.create_records_table_sql())
        for statement in spec.create_index_sql():
            conn.execute(statement)

    def _upsert_record(self, cursor: sqlite3.Cursor, record: dict[str, Any], *, spec: ChildTableSpec, state: MergeState) -> None:
        """Insert or update one parent row and append its timestamp events.

        The row's columns, their stored form, the key it is matched on and where its
        events come from are all declared by ``spec``.
        """
        [index] = spec.unique_indexes
        parent_id = self._upsert_parent_row(
            cursor,
            spec=spec,
            values=spec.row_values(record),
            unique_columns=index.columns,
            state=state,
        )
        self._insert_events(cursor, spec=spec, parent_id=parent_id, events=spec.events.rows(record), state=state)

    def _declared_schema_sql(self, spec: ChildTableSpec) -> tuple[str, ...]:
        """Return the DDL :meth:`_ensure_tables` emits, read back from a scratch database.

        Applying the runner's own DDL rather than restating its columns here keeps
        ``_ensure_tables`` the single declaration of the physical schema
        (docs/design/10-normalized-schema.md).
        """
        probe = sqlite3.connect(":memory:")
        try:
            self._ensure_tables(probe, spec)
            return _stored_schema_sql(probe, self._owned_tables(spec))
        finally:
            probe.close()

    def _rebuild_stale_tables(self, conn: sqlite3.Connection, spec: ChildTableSpec, *, capability: str) -> list[str]:
        """Rebuild the parent and ``records`` tables when their stored DDL is not the current one; return the warnings.

        ``CREATE TABLE IF NOT EXISTS`` is a no-op against a table created before a
        column was added, so every case opened before the change fails the merge on
        the missing column; a UNIQUE index left over from a previous key is just as
        silent, collapsing the rows the new key was widened to separate.

        The store is shared, so the tables hold the rows of other runners' ``_source`` values, which the scheduler may
        already have decided to skip. They are carried over (docs/design/08「スキーマ変更時のテーブル再作成」, ADR-0162),
        as the flat path does in ``_rebuild_records_table``: columns present in both tables keep their values and parent
        ids, a column new to the declaration is NULL, and this runner's own ``_source`` is left for the run to rewrite.
        A parent row that breaks a narrowed UNIQUE key is not carried and is reported. Nothing is dropped before its
        replacement is filled, and the whole rebuild is part of the merge transaction.
        """
        live = _stored_schema_sql(conn, self._owned_tables(spec))
        if not live or live == self._declared_schema_sql(spec):
            return []
        parent, records = spec.parent_table, "records"
        old_parent, old_records = f"{parent}_rebuild_src", f"{records}_rebuild_src"
        # Index names are global and follow a renamed table, so the old ones go before the new ones are created.
        indexes = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name IN (?, ?) AND sql IS NOT NULL", (parent, records)
        ).fetchall()
        for (name,) in indexes:
            conn.execute(f'DROP INDEX "{name}"')
        old_columns = {table: _table_column_names(conn, table) for table in (parent, records)}
        for table, renamed in ((parent, old_parent), (records, old_records)):
            if old_columns[table]:
                conn.execute(f'ALTER TABLE "{table}" RENAME TO "{renamed}"')
        self._ensure_tables(conn, spec)

        own_source = self.source_name
        if old_columns[parent]:
            carried = [column for column in _table_column_names(conn, parent) if column in old_columns[parent]]
            columns_sql = ", ".join(f'"{column}"' for column in carried)
            conn.execute(
                f'INSERT OR IGNORE INTO "{parent}" ({columns_sql}) SELECT {columns_sql} FROM "{old_parent}" '  # noqa: S608 -- identifiers come from the schema tables, not user input
                "WHERE _source IS NOT ? ORDER BY id",
                (own_source,),
            )
        if old_columns[records] and old_columns[parent]:
            carried = [column for column in (spec.link_column, *spec.child_columns) if column in old_columns[records]]
            if spec.link_column in carried:
                columns_sql = ", ".join(f'"{column}"' for column in carried)
                conn.execute(
                    f'INSERT INTO "{records}" ({columns_sql}) SELECT {columns_sql} FROM "{old_records}" '  # noqa: S608 -- see above
                    f'WHERE "{spec.link_column}" IN (SELECT id FROM "{parent}") ORDER BY id',
                )
        lost = (
            conn.execute(
                f'SELECT _source, COUNT(*) FROM "{old_parent}" WHERE _source IS NOT ? '  # noqa: S608 -- see above
                f'AND id NOT IN (SELECT id FROM "{parent}") GROUP BY _source ORDER BY _source',
                (own_source,),
            ).fetchall()
            if old_columns[parent]
            else []
        )
        for table, renamed in ((records, old_records), (parent, old_parent)):
            if old_columns[table]:
                conn.execute(f'DROP TABLE "{renamed}"')
        return [f"W_STORE_ROWS_NOT_CARRIED: capability={capability} source={source} count={count}" for source, count in lost]

    def _merge_records(
        self,
        *,
        normalized_db_path: Path,
        incoming: Iterable[dict[str, Any]],
        context: RunContext,
    ) -> None:
        spec = CHILD_TABLE_SPECS[context.capability]
        delete_events_sql, delete_parents_sql = spec.delete_source_sql()

        with normalized_db_connection(normalized_db_path, operation=self.merge_operation) as conn:
            rebuild_warnings = self._rebuild_stale_tables(conn, spec, capability=context.capability)
            self._ensure_tables(conn, spec)
            cursor = conn.cursor()

            def delete_source(src: str) -> None:
                cursor.execute(delete_events_sql, (src,))
                cursor.execute(delete_parents_sql, (src,))

            # Same reasoning as the flat path: the runner's own source is known up
            # front and any other source is cleared before its first row, so
            # `incoming` is consumed exactly once and may be a generator.
            deleted_sources = {self.source_name}
            delete_source(self.source_name)

            state = MergeState()
            for record in incoming:
                raise_if_canceled(f"{type(self).__name__} was storing rows")
                source = str(record.get("_source", self.source_name))
                if source not in deleted_sources:
                    delete_source(source)
                    deleted_sources.add(source)
                if "_partition" in spec.parent_columns and record.get("_partition") is None:
                    # The scheduler's volume provenance, stamped as the flat path does (docs/design/10 「共通カラム」).
                    record["_partition"] = context.partition
                self._upsert_record(cursor, record, spec=spec, state=state)

            sources = sorted(deleted_sources)
            count_sql = spec.count_source_sql()
            context.record_count = sum(int(cursor.execute(count_sql, (src,)).fetchone()[0]) for src in sources)
            raise_if_canceled(f"{type(self).__name__} was storing rows")
            bump_store_generation(cursor)
            conn.commit()

            context.warnings.extend(rebuild_warnings)
            _append_duplicate_warning(
                context,
                capability=context.capability,
                sources=sources,
                duplicate_count=state.duplicate_count,
            )

    def _upsert_parent_row(
        self,
        cursor: sqlite3.Cursor,
        *,
        spec: ChildTableSpec,
        values: dict[str, Any],
        unique_columns: Sequence[str],
        state: MergeState,
    ) -> int:
        """Insert the parent row, or update the row already holding the same UNIQUE key.

        Returns the parent row id.  Reusing the existing id — rather than
        ``INSERT OR REPLACE``, which allocates a new one — keeps the ``records``
        rows written earlier in this merge attached to their parent.
        """
        table = spec.parent_table
        key = tuple(values[column] for column in unique_columns)
        state.register_unique(key)

        # Quoted: a column of the memory capabilities may be named like an SQL keyword (``order``).
        where = " AND ".join(f'"{column}" = ?' for column in unique_columns)
        row = cursor.execute(f"SELECT id FROM {table} WHERE {where}", key).fetchone()  # noqa: S608 -- identifiers are runner-declared

        if row is None:
            placeholders = ", ".join("?" for _ in values)
            columns_sql = ", ".join(f'"{column}"' for column in values)
            cursor.execute(
                f"INSERT INTO {table} ({columns_sql}) VALUES ({placeholders})",  # noqa: S608 -- see above
                tuple(values.values()),
            )
            return int(cursor.lastrowid or 0)

        parent_id = int(row[0])
        updatable = [column for column in values if column not in unique_columns]
        if updatable:
            assignments = ", ".join(f'"{column}" = ?' for column in updatable)
            cursor.execute(
                f"UPDATE {table} SET {assignments} WHERE id = ?",  # noqa: S608 -- see above
                (*(values[column] for column in updatable), parent_id),
            )
        return parent_id

    def _insert_events(
        self,
        cursor: sqlite3.Cursor,
        *,
        spec: ChildTableSpec,
        parent_id: int,
        events: Iterable[tuple[str | None, str, tuple[object, ...]]],
        state: MergeState,
    ) -> None:
        """Append ``(action, timestamp, record column values)`` events for one parent row, skipping repeats.

        The record columns are part of an event's identity: two times of one row that are equal (a start and an end
        that coincide) differ in ``time_kind`` and are both kept.
        """
        insert_sql = spec.insert_event_sql()
        for action, timestamp, values in events:
            if state.register_event((parent_id, action, timestamp, *values)):
                continue
            cursor.execute(insert_sql, (parent_id, action, timestamp, _to_unix_ms(timestamp), *spec.stored_event_values(values)))


def _infer_child_table_spec(cursor: sqlite3.Cursor) -> ChildTableSpec:
    """The layout of a store whose capability is not given: the one whose parent table the store holds.

    Capabilities that share a parent table (the SRUM ones) cannot be told apart this way, so they must be named.
    """
    tables = {str(row[0]) for row in cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    candidates = [spec for spec in CHILD_TABLE_SPECS.values() if spec.parent_table in tables]
    if len(candidates) != 1:
        msg = "a pattern-B store whose parent table is shared or unknown is exported with its capability"
        raise ValueError(msg)
    return candidates[0]


def _iter_child_table_records(cursor: sqlite3.Cursor, spec: ChildTableSpec) -> Iterator[dict[str, object]]:
    """Yield every event row joined with its parent file row, per ``spec``, one row at a time from the cursor."""
    parent_columns = spec.parent_data_columns(cursor)
    rows = cursor.execute(spec.select_sql(parent_columns))
    columns = spec.output_columns(parent_columns)
    for row in rows:
        yield {
            column: _decode_child_json(value, spec.json_columns[column]) if column in spec.json_columns else value
            for column, value in zip(columns, row, strict=True)
        }


def _decode_child_json(value: object, default: object) -> object:
    if not isinstance(value, str) or not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _append_duplicate_warning(
    context: RunContext,
    *,
    capability: str,
    sources: list[str],
    duplicate_count: int,
) -> None:
    if duplicate_count <= 0:
        return
    context.warnings.append(
        f"W_STORE_DUPLICATE_RECORDS: capability={capability} source={sources[0] if sources else 'multiple'} count={duplicate_count}",
    )
