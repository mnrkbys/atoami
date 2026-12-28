# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The access log store (docs/design/03-data-model.md 3.7節).

What is protected here: a refused or malformed request is still recorded (the entry is shaped,
never rejected for its text), the file is operated under WAL with a busy timeout so concurrent
server processes lose no entries, and an older log is brought forward by additions alone.
"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from atoami.mcp import access_log
from atoami.mcp.access_log import (
    ACCESS_ENTRY_COLUMNS,
    REQUESTED_VALUE_MAX_BYTES,
    AccessEntry,
    AccessEventType,
    AccessFailurePhase,
    AccessLogWriteError,
    AccessRequestScope,
    AccessResultStatus,
    access_log_path,
    append_access_entry,
)


def _entry(**overrides: object) -> AccessEntry:
    values = {
        "case_id": "IR-1",
        "event_type": AccessEventType.QUERY,
        "result_status": AccessResultStatus.SUCCESS,
        "requested_scope": AccessRequestScope.CASE,
        "actor_username": "analyst",
        "actor_origin": "mcp_stdio",
    }
    return AccessEntry(**{**values, **overrides})


def _rows(case_dir: Path) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT * FROM access_entries ORDER BY id").fetchall()


@pytest.fixture
def patient_appenders(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let queued appenders outwait a slow disk.

    Every append syncs the file several times, so the last of many concurrent ones can wait past the product's budget on a loaded
    machine and give up as designed. The budget itself is checked by the test of a writer that holds the lock.
    """
    monkeypatch.setattr(access_log, "ACCESS_LOG_BUSY_TIMEOUT_MS", 60_000)


def test_the_log_does_not_exist_until_the_first_append(tmp_path: Path) -> None:
    assert not access_log_path(tmp_path).exists()
    append_access_entry(tmp_path, _entry())
    assert access_log_path(tmp_path).exists()


def test_an_appended_entry_is_stored_with_its_fields(tmp_path: Path) -> None:
    access_id = append_access_entry(
        tmp_path,
        _entry(
            requested_scope=AccessRequestScope.ARTIFACT,
            requested_host_id="DC01",
            requested_artifact_id="evtx-001",
            host_id="DC01",
            artifact_id="evtx-001",
            capability="event_timeline",
            args={"order": "time", "limit": 20},
            result_count=7,
            actor_client="some-client",
        ),
    )
    (row,) = _rows(tmp_path)
    assert row["access_id"] == access_id
    assert row["timestamp"].endswith("Z")
    assert (row["event_type"], row["result_status"], row["failure_phase"]) == ("query", "success", None)
    assert (row["requested_scope"], row["requested_host_id"], row["requested_artifact_id"]) == ("artifact", "DC01", "evtx-001")
    assert (row["actor_username"], row["actor_origin"], row["actor_client"]) == ("analyst", "mcp_stdio", "some-client")
    assert row["args"] == '{"order":"time","limit":20}'
    assert row["result_count"] == 7


def test_the_log_runs_under_wal_with_a_busy_timeout(tmp_path: Path) -> None:
    append_access_entry(tmp_path, _entry())
    with closing(sqlite3.connect(access_log_path(tmp_path))) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.usefixtures("patient_appenders")
def test_concurrent_appenders_lose_no_entry(tmp_path: Path) -> None:
    """Several stdio server processes append to one file at once (docs/mcp/01-api-overview.md)."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(lambda _: append_access_entry(tmp_path, _entry()), range(80)))
    assert len({row["access_id"] for row in _rows(tmp_path)}) == len(ids) == 80


def test_a_request_is_recorded_even_when_its_text_is_the_reason_it_was_refused(tmp_path: Path) -> None:
    hostile = "..\\..\\evil\x00\x1b[31m" + "x" * 5000
    append_access_entry(
        tmp_path,
        _entry(
            result_status=AccessResultStatus.ERROR,
            failure_phase=AccessFailurePhase.TARGET_NOT_FOUND,
            error_code="E_INPUT_NOT_FOUND",
            requested_scope=AccessRequestScope.ARTIFACT,
            requested_host_id=hostile,
            requested_artifact_id=hostile,
        ),
    )
    (row,) = _rows(tmp_path)
    for column in ("requested_host_id", "requested_artifact_id"):
        value = row[column]
        assert "\x00" not in value
        assert "\x1b" not in value
        assert value.startswith("..\\..\\evil\\x00\\x1b[31m")
        assert len(value.encode("utf-8")) <= REQUESTED_VALUE_MAX_BYTES


def test_truncation_never_leaves_half_a_character(tmp_path: Path) -> None:
    append_access_entry(
        tmp_path,
        _entry(requested_scope=AccessRequestScope.ARTIFACT, requested_artifact_id="あ" * 2000),
    )
    (row,) = _rows(tmp_path)
    assert set(row["requested_artifact_id"]) == {"あ"}


@pytest.mark.parametrize(
    "overrides",
    [
        {"result_status": AccessResultStatus.ERROR},  # no error_code / failure_phase
        {"result_status": AccessResultStatus.DENIED, "error_code": "E_X"},  # no failure_phase
        {"failure_phase": AccessFailurePhase.READ_FAILED},  # a success with a failure phase
        {"requested_scope": AccessRequestScope.ARTIFACT},  # "artifact" with no artifact id
        {"requested_scope": AccessRequestScope.HOST},  # "host" with no host id
        {"requested_scope": AccessRequestScope.HOST, "requested_host_id": "h", "requested_artifact_id": "a"},
        {"actor_username": " "},
        {"actor_origin": "nowhere"},
    ],
)
def test_an_entry_that_breaks_the_recording_rules_is_refused(tmp_path: Path, overrides) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 -- each case is a different rule; the point is that none is written
        append_access_entry(tmp_path, _entry(**overrides))
    assert not access_log_path(tmp_path).exists()


def test_an_older_log_is_brought_forward_by_adding_columns_only(tmp_path: Path) -> None:
    with closing(sqlite3.connect(access_log_path(tmp_path))) as conn:
        conn.execute("CREATE TABLE access_entries (id INTEGER PRIMARY KEY, access_id TEXT NOT NULL, timestamp TEXT NOT NULL, case_id TEXT NOT NULL)")
        conn.execute("INSERT INTO access_entries (access_id, timestamp, case_id) VALUES ('old', '2026-01-01T00:00:00Z', 'IR-1')")
        conn.commit()
    append_access_entry(tmp_path, _entry())
    old, new = _rows(tmp_path)
    assert old["access_id"] == "old"
    assert old["event_type"] is None  # predates the column: NULL, never an invented value
    assert new["event_type"] == "query"
    with closing(sqlite3.connect(access_log_path(tmp_path))) as conn:
        assert {row[1] for row in conn.execute("PRAGMA table_info(access_entries)")} == {"id", *ACCESS_ENTRY_COLUMNS}


def test_a_write_failure_is_reported_as_one_the_caller_can_survive(tmp_path: Path) -> None:
    with pytest.raises(AccessLogWriteError):
        append_access_entry(tmp_path / "missing-case-dir", _entry())


@pytest.mark.usefixtures("patient_appenders")
def test_processes_starting_together_do_not_lose_the_first_entries(tmp_path: Path) -> None:
    """Switching a new file to WAL takes a lock: with the busy timeout set after it, the first appenders raced and lost entries."""
    for round_number in range(12):
        case_dir = tmp_path / f"round-{round_number}"
        case_dir.mkdir()
        with ThreadPoolExecutor(max_workers=16) as pool:
            ids = list(pool.map(lambda _, case_dir=case_dir: append_access_entry(case_dir, _entry()), range(48)))
        assert len({row["access_id"] for row in _rows(case_dir)}) == len(ids) == 48


def test_a_writer_that_holds_the_lock_costs_one_busy_timeout_not_many(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The retry for an immediate first-time collision must not multiply the wait for a lock that is really held."""
    import time  # noqa: PLC0415

    append_access_entry(tmp_path, _entry())  # the file exists and is in WAL mode
    monkeypatch.setattr(access_log, "ACCESS_LOG_BUSY_TIMEOUT_MS", 1000)
    holder = sqlite3.connect(access_log_path(tmp_path), isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        with pytest.raises(AccessLogWriteError):
            append_access_entry(tmp_path, _entry())
        elapsed = time.monotonic() - started
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    # Waiting twice over would take 2 s or more; the rest is room for a loaded machine.
    assert elapsed < 1.9, f"waited {elapsed:.2f}s for a lock that was never going to be free"
    append_access_entry(tmp_path, _entry())  # once it is free, appending works again
