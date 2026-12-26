# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Write-transaction contract of normalized.sqlite (docs/design/08-runner-contract.md)."""

from __future__ import annotations

import sqlite3
import tracemalloc
from contextlib import closing

import pytest

from atoami.runners.base import BaseRunner, bump_store_generation, normalized_db_connection, store_generation
from atoami.runners.evtx.hayabusa import HayabusaRunner
from atoami.runners.schema import CAPABILITY_COLUMNS, CHILD_TABLE_SPECS, TIME_INDEX_COLUMNS

_INJECTED = "injected failure before commit"


def test_store_connection_holds_the_write_lock_from_the_start(tmp_path):
    """8章: `BEGIN IMMEDIATE`で開始する。

    既定のdeferredトランザクションは最初の書き込みまでロックを取らず、WALではその昇格が
    `SQLITE_BUSY_SNAPSHOT`となってbusy handlerを迂回するため、同章「契約違反の検出」が
    定める`busy_timeout`超過という判定条件が成立しない。
    """
    db_path = tmp_path / "normalized.sqlite"

    with normalized_db_connection(db_path, operation="merge") as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS records (id INTEGER PRIMARY KEY)")

        with closing(sqlite3.connect(db_path)) as other:
            other.execute("PRAGMA busy_timeout=100")
            with pytest.raises(sqlite3.OperationalError, match="database is locked"):
                other.execute("BEGIN IMMEDIATE")


def test_store_connection_rolls_back_when_the_block_raises(tmp_path):
    """マージ中の失敗は書き込みを残さない。再実行が同じ`_source`を書き直せる前提。"""
    db_path = tmp_path / "normalized.sqlite"

    with normalized_db_connection(db_path, operation="merge") as conn:
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY)")
        conn.commit()

    def _failing_merge() -> None:
        with normalized_db_connection(db_path, operation="merge") as conn:
            conn.execute("INSERT INTO records (id) VALUES (1)")
            conn.execute("INSERT INTO no_such_table (id) VALUES (1)")

    with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
        _failing_merge()

    with closing(sqlite3.connect(db_path)) as verify:
        assert verify.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def test_a_new_store_reports_generation_zero(tmp_path):
    """未書き込みのストアは世代0。読み手が「まだ何も無い」と「変化した」を混同しない。"""
    db_path = tmp_path / "normalized.sqlite"
    with normalized_db_connection(db_path, operation="merge") as conn:
        assert store_generation(conn) == 0


def test_the_generation_moves_with_every_commit(tmp_path):
    """コミットのたびに世代が進む。同じ行を書き直した場合も進む。"""
    db_path = tmp_path / "normalized.sqlite"
    seen = []
    for _ in range(3):
        with normalized_db_connection(db_path, operation="merge") as conn:
            cursor = conn.cursor()
            cursor.execute("CREATE TABLE IF NOT EXISTS records (id INTEGER PRIMARY KEY, v TEXT)")
            cursor.execute("INSERT OR REPLACE INTO records (id, v) VALUES (1, 'x')")
            bump_store_generation(cursor)
            conn.commit()
        with closing(sqlite3.connect(db_path)) as reader:
            seen.append(store_generation(reader))

    assert len(set(seen)) == 3, seen
    assert seen == sorted(seen), seen


def test_the_generation_is_committed_with_the_rows_not_after_them(tmp_path):
    """行が見えるコミットと世代が動くコミットは同一である。

    `_meta.json`の同期失敗は7章「障害時の扱い」が認めた経路であり、
    `normalized.sqlite`のコミット後に起こる。
    完了マーカーを据え置いたまま行だけを差し替える。世代がストアの内側で行と同じ
    トランザクションにあるなら、その経路でも読み手は変化を観測できる。
    """
    db_path = tmp_path / "normalized.sqlite"
    with normalized_db_connection(db_path, operation="merge") as conn:
        cursor = conn.cursor()
        cursor.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, v TEXT)")
        cursor.execute("INSERT INTO records (id, v) VALUES (1, 'before')")
        bump_store_generation(cursor)
        conn.commit()

    with closing(sqlite3.connect(db_path)) as reader:
        before = store_generation(reader)

    # The store commits; the marker update that would normally follow never happens.
    with normalized_db_connection(db_path, operation="merge") as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE records SET v = 'after' WHERE id = 1")
        bump_store_generation(cursor)
        conn.commit()

    with closing(sqlite3.connect(db_path)) as reader:
        assert reader.execute("SELECT v FROM records WHERE id = 1").fetchone()[0] == "after"
        assert store_generation(reader) != before, "rows changed while the generation stood still"


def test_a_rolled_back_merge_leaves_the_generation_where_it_was(tmp_path):
    """失敗したマージは行も世代も残さない。世代だけが進むと偽の変化を報告する。"""
    db_path = tmp_path / "normalized.sqlite"
    with normalized_db_connection(db_path, operation="merge") as conn:
        cursor = conn.cursor()
        cursor.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, v TEXT)")
        bump_store_generation(cursor)
        conn.commit()

    with closing(sqlite3.connect(db_path)) as reader:
        before = store_generation(reader)

    def _failing_merge() -> None:
        with normalized_db_connection(db_path, operation="merge") as conn:
            cursor = conn.cursor()
            cursor.execute("INSERT INTO records (id, v) VALUES (1, 'x')")
            bump_store_generation(cursor)
            raise sqlite3.DatabaseError(_INJECTED)

    with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
        _failing_merge()

    with closing(sqlite3.connect(db_path)) as reader:
        assert store_generation(reader) == before
        assert reader.execute("SELECT count(*) FROM records").fetchone()[0] == 0


def test_a_constraint_violation_the_batch_insert_cannot_resolve_fails_the_merge_and_keeps_the_store(tmp_path):
    """8章: `INSERT OR REPLACE`が解決しない制約違反は、行を捨てずタスクを失敗させる。

    パターンAの`records`はUNIQUE以外の制約を持たないので、トリガーで違反を起こす。前の実行の行は残り、
    新しい行は1行も入らない。
    """
    db_path = tmp_path / "normalized.sqlite"
    runner = HayabusaRunner()
    base = {"_host_id": "host-1", "_artifact_id": "evtx-001", "_source": runner.source_name}
    runner.merge_normalized_records(db_path, "event_timeline", [{**base, "source_file": "old.evtx", "rule_id": "old"}])

    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TRIGGER reject_new BEFORE INSERT ON records WHEN NEW.rule_id = 'bad' BEGIN SELECT RAISE(ABORT, 'rejected'); END")
        before = conn.execute("SELECT * FROM records ORDER BY id").fetchall()

    incoming = [{**base, "source_file": "new.evtx", "rule_id": rule_id} for rule_id in ("good", "bad", "also-good")]
    with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
        runner.merge_normalized_records(db_path, "event_timeline", incoming, return_records=False)

    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT * FROM records ORDER BY id").fetchall() == before


# ---------------------------------------------------------------------------
# Time-axis index (docs/design/10-normalized-schema.md「共通規約」)
# ---------------------------------------------------------------------------


def _index_columns(conn: sqlite3.Connection, index_name: str) -> tuple[str, ...]:
    rows = conn.execute(f'PRAGMA index_info("{index_name}")').fetchall()
    return tuple(str(row[2]) for row in sorted(rows, key=lambda row: row[0]))


@pytest.mark.parametrize(("capability", "time_column"), sorted(TIME_INDEX_COLUMNS.items()))
def test_a_pattern_a_store_indexes_its_time_axis_with_id(tmp_path, capability: str, time_column: str) -> None:
    """A keyset page ordered by time is a range scan over this index, not a sort of the store."""
    with closing(sqlite3.connect(tmp_path / "normalized.sqlite")) as conn:
        BaseRunner._ensure_records_table(conn.cursor(), capability)

        assert _index_columns(conn, f"records_time_{capability}") == (time_column, "id")


@pytest.mark.parametrize("capability", sorted(set(CAPABILITY_COLUMNS) - set(TIME_INDEX_COLUMNS)))
def test_a_capability_without_a_time_axis_gets_no_time_index(tmp_path, capability: str) -> None:
    with closing(sqlite3.connect(tmp_path / "normalized.sqlite")) as conn:
        BaseRunner._ensure_records_table(conn.cursor(), capability)

        names = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        assert not {name for name in names if name.startswith("records_time_")}


def test_rebuilding_an_outdated_store_recreates_the_time_index(tmp_path) -> None:
    """The index follows the table through the rename, so it must be dropped and recreated."""
    db_path = tmp_path / "normalized.sqlite"
    with closing(sqlite3.connect(db_path)) as conn:
        # An event_timeline store from before a column was added: same common columns,
        # a shorter capability column list, and the time index already present.
        conn.execute(
            "CREATE TABLE records (id INTEGER PRIMARY KEY, _host_id TEXT, _artifact_id TEXT, _source TEXT, action TEXT, timestamp TEXT, timestamp_unix_ms INTEGER)"
        )
        conn.execute('CREATE INDEX "records_time_event_timeline" ON records (timestamp_unix_ms, id)')
        conn.execute("INSERT INTO records (_host_id, _artifact_id, _source, timestamp_unix_ms) VALUES ('h', 'a', 's', 1)")
        conn.commit()

        BaseRunner._ensure_records_table(conn.cursor(), "event_timeline")
        conn.commit()

        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "records_rebuild_src" not in tables
        assert _index_columns(conn, "records_time_event_timeline") == ("timestamp_unix_ms", "id")
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1


def test_a_pattern_b_store_indexes_its_event_time_axis(tmp_path) -> None:
    with closing(sqlite3.connect(tmp_path / "normalized.sqlite")) as conn:
        conn.execute(CHILD_TABLE_SPECS["prefetch_execution"].create_parent_table_sql())
        conn.execute(CHILD_TABLE_SPECS["prefetch_execution"].create_records_table_sql())
        for statement in CHILD_TABLE_SPECS["prefetch_execution"].create_index_sql():
            conn.execute(statement)

        assert _index_columns(conn, "records_time") == ("timestamp_unix_ms", "id")


def test_the_flat_merge_holds_one_batch_of_rows_at_the_production_batch_size(tmp_path):
    """MEM-002: the streaming tests of the Runners use a smaller batch to need fewer rows, so this one leaves the batch size as it is.

    The sizes are past one production batch by little on the small side, so that a batch raised to about twice its size already shows.
    The rows are small and go to the merge directly, which keeps them cheap.
    """
    peaks: dict[int, int] = {}
    for count in (6_000, 18_000):
        db_path = tmp_path / f"{count}.sqlite"
        records = ({"_source": "s", "_artifact_id": "a", "_host_id": "h", "record_id": index} for index in range(count))
        tracemalloc.start()
        try:
            HayabusaRunner().merge_normalized_records(db_path, "event_timeline", records, return_records=False)
            peaks[count] = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == count

    assert peaks[18_000] < peaks[6_000] * 1.5, f"the peak followed the rows: {peaks}"


def test_a_pattern_a_store_without_a_provenance_column_fails_and_is_left_as_it_is(tmp_path) -> None:
    with closing(sqlite3.connect(tmp_path / "normalized.sqlite")) as conn:
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, _host_id TEXT, _source TEXT, action TEXT)")
        conn.execute("INSERT INTO records (_host_id, _source, action) VALUES ('h', 's', 'logon')")

        with pytest.raises(RuntimeError, match=r"^E_NORMALIZED_WRITE_FAILED: .*_artifact_id"):
            BaseRunner._ensure_records_table(conn.cursor(), "event_timeline")

        assert [str(row[1]) for row in conn.execute("PRAGMA table_info(records)")] == ["id", "_host_id", "_source", "action"]
        assert conn.execute("SELECT _host_id, _source, action FROM records").fetchall() == [("h", "s", "logon")]
