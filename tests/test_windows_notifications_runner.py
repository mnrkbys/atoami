# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""WindowsNotificationsRunner (docs/design/14-quality-and-ops.md 14.106). Every payload here is made up."""

from __future__ import annotations

import errno
import json
import shutil
import sqlite3
from typing import TYPE_CHECKING

import pytest

from atoami.core.failure import is_retryable
from atoami.runners.base import RunContext
from atoami.runners.notifications import wpn
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

_ARRIVAL = 132_000_000_000_000_000
_TOAST = b"<toast><visual><binding><text>Sample <b>title</b></text><text></text><text>body</text></binding></visual></toast>"


def _database(path: Path, payloads: list[bytes], *, arrival: object = _ARRIVAL) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE NotificationHandler(RecordId INTEGER PRIMARY KEY, PrimaryId TEXT, HandlerType TEXT, CreatedTime DATETIME, ModifiedTime DATETIME);"
        'CREATE TABLE Notification("Order" INTEGER PRIMARY KEY, Id INTEGER, HandlerId INTEGER, Type TEXT, Payload BLOB, Tag TEXT, "Group" TEXT,'
        " ExpiryTime INT64, ArrivalTime INT64, PayloadType TEXT, BootId INT64, ExpiresOnReboot BOOLEAN);"
        "INSERT INTO NotificationHandler VALUES (1, 'Example.App', 'app:desktop', '2026-01-01 00:00:00', NULL);"
    )
    for index, payload in enumerate(payloads):
        connection.execute(
            "INSERT INTO Notification VALUES (?, ?, 1, 'toast', ?, 't', 'g', 0, ?, 'Xml', 0, 0)",
            (index + 1, index + 10, payload, arrival),
        )
    connection.commit()
    connection.close()


def _run(tmp_path: Path, runner_class: type[wpn.WindowsNotificationsRunner] = wpn.WindowsNotificationsRunner) -> tuple[list[dict], list[str]]:
    runner = runner_class()
    context = RunContext(
        host_id="h1",
        artifact_id="a1",
        artifact_type=ArtifactType.WINDOWS_NOTIFICATION_DIR,
        capability="windows_notifications_removed" if runner_class is wpn.WindowsRemovedNotificationsRunner else "windows_notifications",
        output_dir=tmp_path / "out",
    )
    database = runner.run(context=context, tool_path=tmp_path, artifact_path=tmp_path / "artifact")
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in connection.execute("SELECT * FROM records ORDER BY source_file, notification_order")]
    finally:
        connection.close()
    return rows, context.warnings


def test_a_row_holds_the_stored_values_and_the_text_elements(tmp_path: Path) -> None:
    path = tmp_path / "artifact" / "alice" / "wpndatabase.db"
    _database(path, [_TOAST])
    before = path.read_bytes()

    rows, warnings = _run(tmp_path)

    (row,) = rows
    assert (row["user"], row["source_file"], row["app_id"]) == ("alice", "alice/wpndatabase.db", "Example.App")
    assert json.loads(row["texts"]) == ["Sample title", "", "body"]
    assert row["payload"] == _TOAST.decode()
    assert row["timestamp"] == "2019-04-17T18:40:00.000000Z"
    assert row["expiry_time"] is None
    assert row["boot_time"] is None
    assert row["handler_created_time"] == "2026-01-01 00:00:00"
    assert warnings == []
    assert path.read_bytes() == before
    assert sorted(entry.name for entry in path.parent.iterdir()) == ["wpndatabase.db"]


@pytest.mark.parametrize("main", ["wpndatabase.db", "WPNDATABASE.DB"])
def test_the_rows_are_those_of_the_database_with_its_wal(tmp_path: Path, main: str) -> None:
    live = tmp_path / "live" / "wpndatabase.db"
    _database(live, [b"<toast><text>old</text></toast>"])
    connection = sqlite3.connect(live)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute('DELETE FROM Notification WHERE "Order" = 1')
    connection.execute('INSERT INTO Notification ("Order", HandlerId, Payload) VALUES (2, 1, ?)', (b"<toast><text>new</text></toast>",))
    connection.commit()
    artifact = tmp_path / "artifact" / "alice"
    artifact.mkdir(parents=True)
    shutil.copyfile(live, artifact / main)
    shutil.copyfile(live.with_name("wpndatabase.db-wal"), artifact / "wpndatabase.db-wal")
    connection.close()

    rows, _ = _run(tmp_path)

    assert [json.loads(row["texts"]) for row in rows] == [["new"]]


@pytest.mark.parametrize(
    "payload",
    [
        b'<!DOCTYPE toast [<!ENTITY a "x">]><toast><text>&a;</text></toast>',
        b"<toast><text>a<text>b</text></text></toast>",
        b"<toast><text>",
        b"<toast><text>\xff</text></toast>",
    ],
)
def test_a_payload_that_is_not_taken_keeps_its_row(tmp_path: Path, payload: bytes) -> None:
    _database(tmp_path / "artifact" / "alice" / "wpndatabase.db", [payload])

    rows, warnings = _run(tmp_path)

    (row,) = rows
    assert row["texts"] is None
    assert row["payload_size"] == len(payload)
    assert [warning.split(":")[0] for warning in warnings] == [wpn.W_NOT_PARSED]
    assert ("payload_base64" in (row["details"] or "")) == (b"\xff" in payload)


def test_a_payload_over_the_limit_is_not_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wpn, "MAX_PAYLOAD_BYTES", 8)
    _database(tmp_path / "artifact" / "alice" / "wpndatabase.db", [_TOAST])

    rows, warnings = _run(tmp_path)

    assert (rows[0]["payload"], rows[0]["texts"], rows[0]["payload_size"]) == (None, None, len(_TOAST))
    assert len(warnings) == 1


def test_a_value_that_is_no_time_goes_to_details(tmp_path: Path) -> None:
    _database(tmp_path / "artifact" / "alice" / "wpndatabase.db", [_TOAST], arrival="soon")

    rows, _ = _run(tmp_path)

    assert rows[0]["timestamp"] is None
    assert json.loads(rows[0]["details"])["mismatched_columns"] == {"ArrivalTime": "soon"}


def test_no_database_is_no_row(tmp_path: Path) -> None:
    (tmp_path / "artifact").mkdir()

    assert _run(tmp_path) == ([], [])


def test_an_unreadable_database_beside_a_good_one_is_named(tmp_path: Path) -> None:
    _database(tmp_path / "artifact" / "alice" / "wpndatabase.db", [_TOAST])
    bad = tmp_path / "artifact" / "bob" / "wpndatabase.db"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"not a database")

    rows, warnings = _run(tmp_path)

    assert [row["user"] for row in rows] == ["alice"]
    assert [warning.split(":")[0] for warning in warnings] == [wpn.W_UNREADABLE]


def test_a_task_that_reads_no_database_fails(tmp_path: Path) -> None:
    path = tmp_path / "artifact" / "alice" / "wpndatabase.db"
    path.parent.mkdir(parents=True)
    sqlite3.connect(path).execute("CREATE TABLE other(a)").connection.close()

    with pytest.raises(RuntimeError, match=wpn.E_INVALID):
        _run(tmp_path)
    assert not is_retryable(wpn.E_INVALID)


def test_a_database_whose_first_row_cannot_be_read_counts_as_unread(tmp_path: Path) -> None:
    path = tmp_path / "artifact" / "alice" / "wpndatabase.db"
    _database(path, [_TOAST])
    connection = sqlite3.connect(path)
    (page_size,) = connection.execute("PRAGMA page_size").fetchone()
    (root,) = connection.execute("SELECT rootpage FROM sqlite_master WHERE name = 'Notification'").fetchone()
    connection.close()
    with path.open("r+b") as handle:
        handle.seek((root - 1) * page_size)
        handle.write(b"\xff" * page_size)

    with pytest.raises(RuntimeError, match=wpn.E_INVALID):
        _run(tmp_path)


@pytest.mark.parametrize("code", [sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_IOERR_READ])
def test_an_io_error_of_sqlite_on_the_copy_stays_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    _database(tmp_path / "artifact" / "alice" / "wpndatabase.db", [_TOAST])

    def fail(*_: object) -> None:
        error = sqlite3.OperationalError("copy not opened")
        error.sqlite_errorcode = code
        raise error

    monkeypatch.setattr(wpn, "_columns", fail)

    with pytest.raises(OSError, match="copy not opened"):
        _run(tmp_path)


@pytest.mark.parametrize("code", [errno.EIO, errno.ENOSPC])
def test_a_failed_copy_is_not_a_database_that_cannot_be_parsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    _database(tmp_path / "artifact" / "alice" / "wpndatabase.db", [_TOAST])

    def fail(*_: object) -> None:
        raise OSError(code, "copy failed")

    monkeypatch.setattr(wpn.shutil, "copyfile", fail)

    with pytest.raises(OSError, match="copy failed"):
        _run(tmp_path)


def _orders(database: Path) -> list[int]:
    connection = sqlite3.connect(database)
    try:
        return [order for (order,) in connection.execute("SELECT notification_order FROM records ORDER BY notification_order")]
    finally:
        connection.close()


def _logged(tmp_path: Path, *statements: str) -> Path:
    """An artifact whose main file holds four notifications and whose ``-wal`` holds ``statements``."""
    live = tmp_path / "live" / "wpndatabase.db"
    _database(live, [f"<toast><text>{index}</text></toast>".encode() for index in range(1, 5)])
    connection = sqlite3.connect(live)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    for statement in statements:
        connection.execute(statement)
        connection.commit()
    artifact = tmp_path / "artifact" / "alice"
    artifact.mkdir(parents=True)
    for name in ("wpndatabase.db", "wpndatabase.db-wal"):
        shutil.copyfile(live.with_name(name), artifact / name)
    connection.close()
    return artifact


def test_removed_rows_are_those_the_wal_takes_away(tmp_path: Path) -> None:
    artifact = _logged(
        tmp_path,
        'DELETE FROM Notification WHERE "Order" = 1',
        """UPDATE Notification SET Payload = CAST('<toast><text>changed</text></toast>' AS BLOB) WHERE "Order" = 2""",
        'DELETE FROM Notification WHERE "Order" = 3',
        'INSERT INTO Notification ("Order", Id, HandlerId, Payload) VALUES (3, 99, 1, NULL)',
        'INSERT INTO Notification ("Order", Id, HandlerId, Payload) VALUES (5, 100, 1, NULL)',
    )
    (artifact / "wpndatabase.db-journal").write_bytes(b"not a journal")
    before = {path.name: path.read_bytes() for path in artifact.iterdir()}

    rows, warnings = _run(tmp_path, wpn.WindowsRemovedNotificationsRunner)

    assert [(row["notification_order"], json.loads(row["texts"])) for row in rows] == [(1, ["1"]), (3, ["3"])]
    assert rows[0]["app_id"] == "Example.App"
    assert warnings == []
    # The current state goes to its own table under the same output root, and leaves the removed rows alone.
    _run(tmp_path)
    stored = {path.parent.name: _orders(path) for path in (tmp_path / "out").rglob("normalized.sqlite")}
    assert stored == {"windows_notifications": [2, 3, 4, 5], "windows_notifications_removed": [1, 3]}
    assert {path.name: path.read_bytes() for path in artifact.iterdir()} == before


@pytest.mark.parametrize("sidecar", [None, "wpndatabase.db-journal"])
def test_without_a_wal_nothing_is_removed(tmp_path: Path, sidecar: str | None) -> None:
    _database(tmp_path / "artifact" / "alice" / "wpndatabase.db", [_TOAST])
    if sidecar:
        (tmp_path / "artifact" / "alice" / sidecar).write_bytes(b"x")

    assert _run(tmp_path, wpn.WindowsRemovedNotificationsRunner) == ([], [])


def test_no_row_is_removed_when_the_current_state_cannot_be_read_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _logged(tmp_path, 'DELETE FROM Notification WHERE "Order" = 1')

    def fail(*_: object) -> None:
        msg = "database disk image is malformed"
        raise sqlite3.DatabaseError(msg)

    monkeypatch.setattr(wpn, "_identities", fail)

    with pytest.raises(RuntimeError, match=wpn.E_INVALID):
        _run(tmp_path, wpn.WindowsRemovedNotificationsRunner)


def test_a_database_without_ids_is_not_compared(tmp_path: Path) -> None:
    _logged(tmp_path, "ALTER TABLE Notification DROP COLUMN Id")

    with pytest.raises(RuntimeError, match=wpn.E_INVALID):
        _run(tmp_path, wpn.WindowsRemovedNotificationsRunner)


def test_a_main_file_that_cannot_be_read_alone_is_named(tmp_path: Path) -> None:
    artifact = _logged(tmp_path, "UPDATE Notification SET Tag = 'x'")
    (artifact / "wpndatabase.db").write_bytes(b"not a database")

    with pytest.raises(RuntimeError, match=wpn.E_INVALID):
        _run(tmp_path, wpn.WindowsRemovedNotificationsRunner)
