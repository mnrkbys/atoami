# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""OneDrive runners over an ``onedrive_dir`` (docs/design/10-normalized-schema.md 10.14, ODR-*).

Every input is written here from the layout in the chapter, without calling the readers: a person's OneDrive data is
never used.
"""

from __future__ import annotations

import base64
import gzip
import io
import json
import sqlite3
import struct
from pathlib import Path

import pytest
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from atoami.runners.base import RunContext
from atoami.runners.onedrive.logs import OneDriveLogsRunner
from atoami.runners.onedrive.sync import OneDriveDeletionsRunner, OneDriveItemsRunner
from atoami.vocabulary import ArtifactType

KEY = bytes(range(32))
#: 2024-11-01T15:24:53.123Z
MILLISECONDS = 1_730_474_693_123
SECONDS = 1_694_537_066


def _run(runner: type, tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, object]]]:
    context = RunContext(
        host_id="host-1",
        artifact_id="onedrive_dir-001",
        artifact_type=ArtifactType.ONEDRIVE_DIR,
        capability=capability,
        output_dir=tmp_path / "out",
    )
    db_path = runner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    runner.export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _folder(tmp_path: Path, *parts: str) -> Path:
    directory = tmp_path.joinpath("onedrive", "alice", "AppData/Local/Microsoft/OneDrive", *parts)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _database(path: Path, tables: dict[str, list[dict[str, object]]], *, keep_wal: bool = False) -> None:
    connection = sqlite3.connect(path)
    if keep_wal:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
    for table, rows in tables.items():
        columns = list(dict.fromkeys(key for row in rows for key in row)) or ["resourceID"]
        connection.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
        for row in rows:
            connection.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
    connection.commit()
    if keep_wal:
        # The rows are only in the -wal file; keep it as a host that was not shut down would.
        wal = path.with_name(path.name + "-wal").read_bytes()
        main = path.read_bytes()
        connection.close()
        path.write_bytes(main)
        path.with_name(path.name + "-wal").write_bytes(wal)
    else:
        connection.close()


def _sync_tables(**extra: list[dict[str, object]]) -> dict[str, list[dict[str, object]]]:
    return {
        "od_ScopeInfo_Records": [{"scopeID": "scope", "webURL": "https://example.invalid/p", "libraryType": 2}],
        "od_ClientFolder_Records": [
            {"resourceID": "d1", "parentResourceID": "scope", "parentScopeID": "scope", "folderName": "Documents", "folderStatus": 7}
        ],
        "od_ClientFile_Records": [
            {
                "resourceID": "f1",
                "parentResourceID": "d1",
                "fileName": "a.txt",
                "size": 5,
                "fileStatus": 8,
                "lastChange": SECONDS,
                "diskCreationTime": 0,
                "localHashAlgorithm": 5,
                "localHashDigest": b"\x01\x02",
                "serverHashAlgorithm": 1,
                "serverHashDigest": b"\x03",
                "newColumn": "kept",
            },
            {"resourceID": "f2", "parentResourceID": "gone", "fileName": "orphan.txt"},
            {"resourceID": "f3", "parentResourceID": "scope", "fileName": "top.txt"},
        ],
        "od_GraphMetadata_Records": [{"resourceID": "f1", "createdBy": "someone"}],
        "od_HydrationData": [{"resourceID": "f1", "firstHydrationTime": SECONDS + 1, "hydrationCount": 2}],
        **extra,
    }


def test_items_hold_the_stored_values_and_paths(tmp_path: Path) -> None:
    """ODR-001: scopes, folders and files with their paths, times and unknown columns."""
    _database(_folder(tmp_path, "settings", "Personal") / "SyncEngineDatabase.db", _sync_tables(__oddbm_schema=[{"name": "version"}]))
    context, rows = _run(OneDriveItemsRunner, tmp_path, tmp_path / "onedrive", "onedrive_items")

    by_id = {}
    for row in rows:
        by_id.setdefault(row["resource_id"], []).append(row)
    assert {row["item_type"] for row in rows} == {"scope", "folder", "file"}
    first = by_id["f1"]
    assert {(row["time_kind"], row["timestamp"]) for row in first} == {
        ("last_change", "2023-09-12T16:44:26Z"),
        ("first_hydration", "2023-09-12T16:44:27Z"),
    }
    assert first[0]["account"] == "Personal"
    assert first[0]["path"] == "Documents/a.txt"
    assert (first[0]["local_hash_algorithm"], first[0]["local_hash_digest"]) == (5, "0102")
    assert (first[0]["server_hash_algorithm"], first[0]["server_hash_digest"]) == (1, "03")
    assert (first[0]["file_status"], first[0]["disk_creation_time"], first[0]["created_by"], first[0]["hydration_count"]) == (8, 0, "someone", 2)
    assert first[0]["details"]["newColumn"] == "kept"
    assert by_id["f2"][0]["path"] is None
    assert by_id["f3"][0]["path"] == "top.txt"
    assert by_id["scope"][0]["web_url"] == "https://example.invalid/p"
    assert context.warnings == []


def test_items_read_the_wal_and_name_what_they_leave_out(tmp_path: Path) -> None:
    """ODR-002: rows that are only in the -wal are read; unread tables, missing tables and .dat files are named."""
    personal = _folder(tmp_path, "settings", "Personal")
    tables = _sync_tables(od_SelectiveSync_Records=[{"resourceID": "x"}])
    del tables["od_ScopeInfo_Records"]
    _database(personal / "SyncEngineDatabase.db", tables, keep_wal=True)
    original = (personal / "SyncEngineDatabase.db").read_bytes()
    (_folder(tmp_path, "settings", "Business1") / "0123456789abcdef.dat").write_bytes(b"x")

    context, rows = _run(OneDriveItemsRunner, tmp_path, tmp_path / "onedrive", "onedrive_items")

    assert {row["resource_id"] for row in rows} == {"d1", "f1", "f2", "f3"}
    assert (personal / "SyncEngineDatabase.db").read_bytes() == original
    codes = sorted(warning.split(":", 1)[0] for warning in context.warnings)
    assert codes == ["W_ONEDRIVE_DAT_NOT_READ", "W_ONEDRIVE_SCHEMA_UNSUPPORTED", "W_ONEDRIVE_TABLE_NOT_READ"]


def test_a_database_that_cannot_be_read_fails_the_task(tmp_path: Path) -> None:
    """ODR-003: files that exist and none of which can be read are not an empty result."""
    (_folder(tmp_path, "settings", "Personal") / "SyncEngineDatabase.db").write_bytes(b"not a database" * 100)
    with pytest.raises(RuntimeError, match="E_PARSE_ONEDRIVE_INVALID"):
        _run(OneDriveItemsRunner, tmp_path, tmp_path / "onedrive", "onedrive_items")


def test_deletions_read_seconds_only_where_the_reference_does(tmp_path: Path) -> None:
    """ODR-004: the raw notification time stays; only two tables give a time."""
    _database(
        _folder(tmp_path, "settings", "Personal") / "SafeDelete.db",
        {
            "items_moved_to_recycle_bin": [{"itemName": "a.txt", "resourceId": "r1", "notificationTime": SECONDS}],
            "placeholder_deletes_info": [{"resourceId": "r2", "originalFileName": "b.txt", "notificationTime": SECONDS, "fsid": 3}],
        },
    )
    _, rows = _run(OneDriveDeletionsRunner, tmp_path, tmp_path / "onedrive", "onedrive_deletions")

    by_table = {row["deletion_table"]: row for row in rows}
    moved = by_table["items_moved_to_recycle_bin"]
    assert (moved["name"], moved["resource_id"], moved["timestamp"]) == ("a.txt", "r1", "2023-09-12T16:44:26Z")
    placeholder = by_table["placeholder_deletes_info"]
    assert (placeholder["name"], placeholder["notification_time"], placeholder["timestamp"]) == ("b.txt", SECONDS, None)
    assert placeholder["details"] == {"fsid": 3}


def _sized(value: bytes) -> bytes:
    return struct.pack("<I", len(value)) + value


def _record(params: list[str], *, version: int = 3, milliseconds: int = MILLISECONDS) -> bytes:
    payload = _sized(b"file.cpp") + struct.pack("<I", 0) + _sized(b"Cls::Function")
    payload += struct.pack("<I", 7) + b"".join(_sized(value.encode()) for value in params)
    signature = b"\xcc\xdd\xee\xff"
    if version == 2:
        return struct.pack("<4sIQII20sIII", signature, 0, milliseconds, 0, 0, b"", 1, len(payload), 0) + payload
    return struct.pack("<4sHHQIIII", signature, 0, 0, milliseconds, 0, 0, len(payload) + 24, 0) + bytes(24) + payload


def _log(body: bytes, *, version: int = 3) -> bytes:
    header = b"EBFGONED" + struct.pack("<IIQI", version, 0, 0, 0) + b"24.1".ljust(64, b"\x00") + b"10.0".ljust(64, b"\x00")
    return header.ljust(256, b"\x00") + body


def _obfuscated(text: str) -> str:
    cipher = AES.new(KEY, AES.MODE_CBC, iv=bytes(16))
    return base64.urlsafe_b64encode(cipher.encrypt(pad(text.encode("utf-16-le"), 16))).decode().rstrip("=")


def test_logs_keep_every_record_and_reveal_names(tmp_path: Path) -> None:
    """ODR-005: versions 2 and 3, gzip, the keystore of the folder, the map for another folder, non-ASCII text."""
    personal = _folder(tmp_path, "logs", "Personal")
    common = _folder(tmp_path, "logs", "Common")
    secret = _obfuscated("報告書")
    (personal / "general.keystore").write_text(json.dumps([{"Key": base64.b64encode(KEY).decode(), "Version": 1}]), encoding="utf-16-le")
    (personal / "ObfuscationStringMap.txt").write_text("Fox\tdocs\nFox\tpictures\n", encoding="utf-16-le")
    (personal / "SyncEngine-1.odlgz").write_bytes(_log(gzip.compress(_record([f"C:\\{secret}.docx", "plain"]) + _record([]))))
    (common / "Telemetry-1.odl").write_bytes(_log(_record(["Fox\\x", "日本語"], version=2), version=2))

    context, rows = _run(OneDriveLogsRunner, tmp_path, tmp_path / "onedrive", "onedrive_logs")

    assert context.warnings == []
    by_key = {(row["account"], row["record_index"]): row for row in rows}
    first = by_key["Personal", 0]
    assert json.loads(first["params"]) == ["C:\\報告書.docx", "plain"]
    assert json.loads(first["params_raw"]) == [f"C:\\{secret}.docx", "plain"]
    assert (first["key_state"], first["log_type"], first["code_file"], first["function"]) == (
        "keystore+map",
        "SyncEngine",
        "file.cpp",
        "Cls::Function",
    )
    assert first["timestamp"] == "2024-11-01T15:24:53.123Z"
    assert (first["onedrive_version"], first["windows_version"]) == ("24.1", "10.0")
    assert json.loads(by_key["Personal", 1]["params"]) == []
    other = by_key["Common", 0]
    assert json.loads(other["params"]) == ["docs|pictures\\x", "日本語"]
    assert other["key_state"] == "map"
    assert KEY.hex() not in json.dumps(rows)


def test_logs_keep_what_precedes_a_cut_and_name_what_they_cannot_read(tmp_path: Path) -> None:
    """ODR-006: a cut-off record, a cut-off gzip stream, a foreign file and a broken keystore."""
    personal = _folder(tmp_path, "logs", "Personal")
    (personal / "a-1.aodl").write_bytes(_log(_record(["one"]) + _record(["two"])[:40]))
    compressed = gzip.compress(_record(["three"]) * 3)
    (personal / "b-1.odlgz").write_bytes(_log(compressed[:-12]))
    (personal / "c-1.odl").write_bytes(b"something else" * 40)
    (personal / "general.keystore").write_text("not json", encoding="utf-8")

    context, rows = _run(OneDriveLogsRunner, tmp_path, tmp_path / "onedrive", "onedrive_logs")

    assert '["one"]' in [row["params"] for row in rows]
    assert "a-1.aodl" in {row["source_file"].rsplit("/", 1)[-1] for row in rows}
    assert {row["key_state"] for row in rows} == {"none"}
    warnings = "\n".join(context.warnings)
    assert "W_ONEDRIVE_LOG_TRUNCATED" in warnings
    assert "count=2" in warnings
    assert "W_ONEDRIVE_LOG_UNREADABLE" in warnings
    assert "W_ONEDRIVE_KEY_UNREADABLE" in warnings
    assert "not json" not in warnings


def test_a_dir_without_logs_or_databases_gives_no_row(tmp_path: Path) -> None:
    """ODR-007: a user may have logs and no database; no file is not an error."""
    _folder(tmp_path, "logs", "Personal")
    for runner, capability in (
        (OneDriveItemsRunner, "onedrive_items"),
        (OneDriveDeletionsRunner, "onedrive_deletions"),
        (OneDriveLogsRunner, "onedrive_logs"),
    ):
        _, rows = _run(runner, tmp_path, tmp_path / "onedrive", capability)
        assert rows == []


def test_every_gzip_member_and_every_string_is_read(tmp_path: Path) -> None:
    """ODR-005: a log of two gzip members gives both records; one-byte strings and line ends are kept."""
    members = gzip.compress(_record(["x", "行末\n", "another item"])) + gzip.compress(_record(["second"]))
    (_folder(tmp_path, "logs", "Personal") / "a-1.odlgz").write_bytes(_log(members))

    context, rows = _run(OneDriveLogsRunner, tmp_path, tmp_path / "onedrive", "onedrive_logs")

    assert [json.loads(row["params"]) for row in rows] == [["x", "行末\n", "another item"], ["second"]]
    assert context.warnings == []


def test_the_wal_is_found_by_the_windows_name_rule(tmp_path: Path) -> None:
    """ODR-002: a -wal spelled in another case than its database is still read."""
    personal = _folder(tmp_path, "settings", "Personal")
    _database(personal / "SyncEngineDatabase.db", _sync_tables(), keep_wal=True)
    (personal / "SyncEngineDatabase.db-wal").rename(personal / "syncenginedatabase.db-wal")

    _, rows = _run(OneDriveItemsRunner, tmp_path, tmp_path / "onedrive", "onedrive_items")

    assert {row["resource_id"] for row in rows} == {"scope", "d1", "f1", "f2", "f3"}


def test_a_name_that_was_not_read_gives_no_path(tmp_path: Path) -> None:
    """ODR-002: a folder without a name leaves the paths below it unknown rather than holding the text None."""
    tables = _sync_tables()
    del tables["od_ClientFolder_Records"][0]["folderName"]
    _database(_folder(tmp_path, "settings", "Personal") / "SyncEngineDatabase.db", tables)

    context, rows = _run(OneDriveItemsRunner, tmp_path, tmp_path / "onedrive", "onedrive_items")

    assert {row["resource_id"]: row["path"] for row in rows if row["resource_id"] in {"d1", "f1", "f3"}} == {"d1": None, "f1": None, "f3": "top.txt"}
    assert any("W_ONEDRIVE_SCHEMA_UNSUPPORTED" in warning for warning in context.warnings)


def test_a_missing_id_is_not_a_scope_or_a_folder(tmp_path: Path) -> None:
    """ODR-002: without scopeID, a file without a parent id is not placed directly below a scope."""
    tables = _sync_tables()
    del tables["od_ScopeInfo_Records"][0]["scopeID"]
    tables["od_ClientFile_Records"].append({"resourceID": "f4", "parentResourceID": None, "fileName": "no-parent.txt"})
    _database(_folder(tmp_path, "settings", "Personal") / "SyncEngineDatabase.db", tables)

    _, rows = _run(OneDriveItemsRunner, tmp_path, tmp_path / "onedrive", "onedrive_items")

    assert {row["path"] for row in rows} == {None}


def test_a_log_that_fails_after_opening_leaves_the_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ODR-006: a read error on the header is a warning for that file, and its handle is closed."""
    personal = _folder(tmp_path, "logs", "Personal")
    (personal / "a-1.odl").write_bytes(_log(_record(["kept"])))
    (personal / "b-1.odl").write_bytes(_log(_record(["lost"])))
    real_open = Path.open
    opened = []

    class Failing(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise OSError

    def fake_open(path: Path, *args: object, **kwargs: object) -> object:
        if path.name != "b-1.odl":
            return real_open(path, *args, **kwargs)
        opened.append(Failing())
        return opened[-1]

    monkeypatch.setattr(Path, "open", fake_open)
    context, rows = _run(OneDriveLogsRunner, tmp_path, tmp_path / "onedrive", "onedrive_logs")

    assert [json.loads(row["params"]) for row in rows] == [["kept"]]
    assert any("W_ONEDRIVE_LOG_UNREADABLE" in warning for warning in context.warnings)
    assert [handle.closed for handle in opened] == [True]


def test_rows_without_an_id_are_not_joined(tmp_path: Path) -> None:
    """ODR-002: a file without resourceID takes nothing from joined rows without one."""
    tables = _sync_tables()
    tables["od_ClientFile_Records"].append({"resourceID": None, "parentResourceID": "scope", "fileName": "no-id.txt"})
    tables["od_GraphMetadata_Records"].append({"resourceID": None, "createdBy": "another"})
    tables["od_HydrationData"].append({"resourceID": None, "firstHydrationTime": SECONDS})
    _database(_folder(tmp_path, "settings", "Personal") / "SyncEngineDatabase.db", tables)

    context, rows = _run(OneDriveItemsRunner, tmp_path, tmp_path / "onedrive", "onedrive_items")

    (row,) = [row for row in rows if row["name"] == "no-id.txt"]
    assert (row["created_by"], row["time_kind"], row["path"]) == (None, None, "no-id.txt")
    assert sum("W_ONEDRIVE_TABLE_NOT_READ" in warning for warning in context.warnings) == 2
