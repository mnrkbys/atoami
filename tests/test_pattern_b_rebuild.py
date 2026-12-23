# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""PBR-001 to PBR-008: a pattern-B store rebuilt for a changed DDL keeps the other sources' rows (docs/design/08, ADR-0162)."""

# ruff: noqa: S101, SLF001

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.prefetch._scca_reader import parse_prefetch
from atoami.runners.prefetch.scca import SccaPrefetchRunner
from atoami.runners.schema import CHILD_TABLE_SPECS
from atoami.vocabulary import ArtifactType
from tests.synthetic_prefetch import Prefetch, build

if TYPE_CHECKING:
    from pathlib import Path

SPEC = CHILD_TABLE_SPECS["prefetch_execution"]
#: A key that is wider than the current ``(…, source_file)``: narrowing to the current one can merge rows.
WIDE_KEY = "(_host_id, _artifact_id, _source, source_file, pf_hash)"
#: The same columns as the current key, so the DDL differs only in the index's text.
SAME_KEY_OTHER_DDL = "(_host_id, _artifact_id, _source, source_file) WHERE source_file <> ''"


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="h", artifact_id="a", artifact_type=ArtifactType.PREFETCH_DIR, capability="prefetch_execution", output_dir=tmp_path / "out"
    )


class _OtherRunner(SccaPrefetchRunner):
    """A second source of the same store: the same runner under another ``_source``."""


def _record(runner: SccaPrefetchRunner, context: RunContext, name: str, *, source_file: str | None = None) -> dict[str, Any]:
    """A prefetch record of ``runner``'s source."""
    parsed = parse_prefetch(build(Prefetch(executable=name, path_hash=1, run_times=[134_000_000_000_000_000])))
    return runner._record(parsed=parsed, source_file=source_file or f"{name}-1.pf", context=context)


class _Store:
    """One ``prefetch_execution`` store that two sources wrote to."""

    def __init__(self, tmp_path: Path) -> None:
        self.context = _context(tmp_path)
        self.db = tmp_path / "out" / "prefetch_execution" / "normalized.sqlite"
        self.db.parent.mkdir(parents=True)
        self.other = _OtherRunner()
        self.scca = SccaPrefetchRunner()
        self.other._merge_records(normalized_db_path=self.db, incoming=[_record(self.other, self.context, "P.EXE")], context=self.context)
        self.scca._merge_records(normalized_db_path=self.db, incoming=[_record(self.scca, self.context, "S.EXE")], context=_context(tmp_path))

    def sql(self, statement: str, *args: object) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute(statement, args).fetchall()
            conn.commit()
        return rows

    def set_index(self, definition: str) -> None:
        self.sql("DROP INDEX ux_pf_files")
        self.sql(f"CREATE UNIQUE INDEX ux_pf_files ON pf_files {definition}")

    def scca_rows(self) -> list[tuple[Any, ...]]:
        """The SCCA parent rows with their events, in a form that changes when an id, a value or an event does."""
        return self.sql(
            "SELECT p.id, p.executable_name, p.source_file, p.directories, p.details, r.action, r.timestamp, r.time_kind "
            "FROM pf_files p LEFT JOIN records r ON r.pf_file_id = p.id WHERE p._source = ? ORDER BY p.id, r.id",
            self.scca.source_name,
        )

    def rerun_other(self, *records: str) -> RunContext:
        context = _context(self.db.parent.parent.parent)
        incoming = [_record(self.other, context, name) for name in records]
        self.other._merge_records(normalized_db_path=self.db, incoming=incoming, context=context)
        return context


@pytest.fixture
def store(tmp_path: Path) -> _Store:
    return _Store(tmp_path)


def _warnings(context: RunContext) -> list[str]:
    return [warning for warning in context.warnings if warning.startswith("W_STORE_ROWS_NOT_CARRIED")]


def test_the_skipped_sources_rows_survive_a_changed_unique_index(store: _Store) -> None:
    """PBR-001 and PBR-007: the same columns, a changed index of the same name, only the other runs again."""
    store.set_index(SAME_KEY_OTHER_DDL)
    before = store.scca_rows()
    assert before
    assert len(store.sql("SELECT * FROM records")) == 2

    context = store.rerun_other("P.EXE")

    assert store.scca_rows() == before
    assert not _warnings(context)
    assert store.sql("SELECT sql FROM sqlite_master WHERE name = 'ux_pf_files'") == [
        ('CREATE UNIQUE INDEX "ux_pf_files" ON "pf_files" ("_host_id", "_artifact_id", "_source", "source_file")',)
    ]
    assert store.sql("SELECT COUNT(*) FROM pf_files WHERE _source = ?", store.other.source_name) == [(1,)]


def test_a_column_missing_from_the_old_table_is_null_in_the_carried_rows(store: _Store) -> None:
    """PBR-002: the other source's other columns are kept, the one new to the table is NULL until it runs again."""
    before = store.scca_rows()
    store.sql("ALTER TABLE pf_files DROP COLUMN directories")

    store.rerun_other("P.EXE")

    after = store.scca_rows()
    assert [row[:3] + row[4:] for row in after] == [row[:3] + row[4:] for row in before]
    assert {row[3] for row in after} == {None}


def test_columns_the_declaration_no_longer_has_are_dropped(store: _Store) -> None:
    """PBR-003."""
    before = store.scca_rows()
    store.sql("ALTER TABLE pf_files ADD COLUMN legacy TEXT")
    store.sql("ALTER TABLE records ADD COLUMN legacy_kind TEXT")

    store.rerun_other("P.EXE")

    assert store.scca_rows() == before
    assert "legacy" not in {row[1] for row in store.sql("PRAGMA table_info(pf_files)")}
    assert "legacy_kind" not in {row[1] for row in store.sql("PRAGMA table_info(records)")}


def test_a_row_that_breaks_a_narrowed_key_is_not_carried_and_is_reported(store: _Store) -> None:
    """PBR-004: two rows of another source meet under the new key; the first stays, with its events."""
    store.set_index(WIDE_KEY)
    store.sql(
        "INSERT INTO pf_files (_host_id, _artifact_id, _source, executable_name, pf_hash, source_file) VALUES ('h', 'a', ?, 'S.EXE', '2', ?)",
        store.scca.source_name,
        store.scca_rows()[0][2],
    )
    second = store.sql("SELECT MAX(id) FROM pf_files")[0][0]
    store.sql("INSERT INTO records (pf_file_id, action, timestamp) VALUES (?, 'EXECUTE', '2026-01-01T00:00:00Z')", second)
    first_rows = store.scca_rows()
    assert {row[0] for row in first_rows} == {first_rows[0][0], second}

    context = store.rerun_other("P.EXE")

    kept = store.scca_rows()
    assert {row[0] for row in kept} == {first_rows[0][0]}
    # The id the lost row had is free again, so the events are counted by the source they belong to.
    assert len(kept) == 1
    assert store.sql("SELECT COUNT(*) FROM records") == [(2,)]
    assert _warnings(context) == [f"W_STORE_ROWS_NOT_CARRIED: capability=prefetch_execution source={store.scca.source_name} count=1"]
    assert store.sql("SELECT COUNT(*) FROM pf_files WHERE _source = ?", store.other.source_name) == [(1,)]


def test_the_running_sources_own_colliding_rows_are_not_carried_or_reported(store: _Store) -> None:
    """PBR-005: they are rewritten by the run, so nothing about them is carried."""
    store.set_index(WIDE_KEY)
    store.sql(
        "INSERT INTO pf_files (_host_id, _artifact_id, _source, executable_name, pf_hash, source_file) "
        "SELECT _host_id, _artifact_id, _source, 'OLD.EXE', '9', source_file FROM pf_files WHERE _source = ?",
        store.other.source_name,
    )
    assert store.sql("SELECT COUNT(*) FROM pf_files WHERE _source = ?", store.other.source_name) == [(2,)]

    context = store.rerun_other("NEW.EXE")

    assert store.sql("SELECT executable_name FROM pf_files WHERE _source = ?", store.other.source_name) == [("NEW.EXE",)]
    assert not _warnings(context)


def test_a_failed_rebuild_leaves_the_original_store(store: _Store, monkeypatch: pytest.MonkeyPatch) -> None:
    """PBR-006: the rebuild is part of the merge transaction, and no leftover table or index remains."""
    store.set_index(SAME_KEY_OTHER_DDL)
    schema_before = store.sql("SELECT type, name, sql FROM sqlite_master ORDER BY type, name")
    rows_before = store.sql("SELECT * FROM pf_files ORDER BY id")
    real = ChildTableRunner._ensure_tables

    def _fail_after_creating(conn: sqlite3.Connection, spec: Any) -> None:  # noqa: ANN401 -- the spec of whichever capability
        real(conn, spec)
        msg = "injected"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(ChildTableRunner, "_ensure_tables", staticmethod(_fail_after_creating))
    with pytest.raises(RuntimeError):
        store.rerun_other("P.EXE")
    monkeypatch.undo()

    assert store.sql("SELECT type, name, sql FROM sqlite_master ORDER BY type, name") == schema_before
    assert store.sql("SELECT * FROM pf_files ORDER BY id") == rows_before
    assert not store.sql("SELECT name FROM sqlite_master WHERE name LIKE '%_rebuild_src'")

    store.rerun_other("P.EXE")
    assert store.sql("SELECT COUNT(*) FROM pf_files WHERE _source = ?", store.scca.source_name) == [(1,)]


def test_a_store_with_the_current_ddl_is_not_rebuilt(store: _Store) -> None:
    """PBR-008: ids and rows stay as they are, and nothing is reported."""
    before = store.scca_rows()
    schema = store.sql("SELECT name, sql FROM sqlite_master ORDER BY name")

    context = store.rerun_other("P.EXE")

    assert store.scca_rows() == before
    assert store.sql("SELECT name, sql FROM sqlite_master ORDER BY name") == schema
    assert not _warnings(context)
