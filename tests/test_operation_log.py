# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Concurrency PRAGMAs of the case-level operations log (docs/design/09-result-store.md)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from atoami.core.operation_log import ACTOR_ORIGIN_CLI, append_operation_entry, operation_log_path

CASE_ID = "IR-LOG-001"


def _append(case_dir: Path, *, message: str) -> str | None:
    """Append one entry and return the warning code, or None on success."""
    return append_operation_entry(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type="case_create",
        result_status="success",
        actor_username="tester",
        actor_origin=ACTOR_ORIGIN_CLI,
        operation_id="op-1",
        message=message,
    )


def test_operation_log_runs_in_wal_mode(tmp_path):
    """9章: ログDBはWALで運用する。リーダーが別プロセスになりうるため。"""
    case_dir = tmp_path / CASE_ID
    assert _append(case_dir, message="case created") is None

    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]

    assert journal_mode == "wal"


def test_operation_log_append_leaves_no_wal_sidecars(tmp_path):
    """9章: 追記ごとに接続をクローズする。閉じた時点でWALは主ファイルへ統合される。

    4.7節のログ退避が`wal_checkpoint`後の主ファイルのコピーだけで完結する前提であり、
    Windowsでケースディレクトリを削除する際に残るハンドルを作らないための条件でもある。
    """
    case_dir = tmp_path / CASE_ID
    _append(case_dir, message="case created")

    log_path = operation_log_path(case_dir)
    assert log_path.exists()
    assert not log_path.with_name(f"{log_path.name}-wal").exists()
    assert not log_path.with_name(f"{log_path.name}-shm").exists()


def test_operation_log_append_succeeds_while_a_reader_holds_a_transaction(tmp_path):
    """9章: 開いたままの読み取りトランザクションが追記を妨げない。

    rollback journalではリーダーのSHAREDロックがコミットの排他ロック取得を妨げ、
    best-effort規約により`W_OPERATION_LOG_WRITE_FAILED`へ落ちて証跡が欠損する。
    """
    case_dir = tmp_path / CASE_ID
    _append(case_dir, message="first")

    with closing(sqlite3.connect(operation_log_path(case_dir))) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM operation_entries").fetchone()

        # The read transaction is still open across this append.
        assert _append(case_dir, message="second") is None

    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        messages = [row[0] for row in conn.execute("SELECT message FROM operation_entries ORDER BY id")]

    assert messages == ["first", "second"]
