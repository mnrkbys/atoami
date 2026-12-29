# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
import csv
import json
import re
import sqlite3
from pathlib import Path

import pytest

from atoami.runners.base import RunContext
from atoami.runners.common import _normalize_to_iso_z, _to_unix_ms, iter_csv_rows
from atoami.runners.jumplist.jlecmd import (
    CSVF_PREFIX,
    W_TOOL_ERROR,
    JLECmdRunner,
)
from atoami.runners.schema import CHILD_TABLE_SPECS
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch
from tests.tool_output import jlecmd_destlist_row


def _make_context(
    host_id: str = "host-001",
    artifact_id: str = "jumplist-001",
    capability: str = "jumplist_access",
    output_dir: Path | None = None,
    export_json: bool = False,
):
    return RunContext(
        host_id=host_id,
        artifact_id=artifact_id,
        capability=capability,
        artifact_type=ArtifactType.JUMPLIST_DIR,
        output_dir=output_dir or Path("/tmp/output"),
        export_normalized_json=export_json,
    )


class TestToUnixMs:
    def test_convert_iso_z_to_ms(self):
        result = _to_unix_ms("2024-06-15T10:30:00.000000Z")
        assert result == 1718447400000

    def test_convert_with_microseconds(self):
        result = _to_unix_ms("2024-01-01T00:00:00.123456Z")
        assert result == 1704067200123


class TestParseJlecmdDatetimeUtcZ:
    def test_none_input(self):
        assert _normalize_to_iso_z(None) is None

    def test_empty_string(self):
        assert _normalize_to_iso_z("") is None
        assert _normalize_to_iso_z("   ") is None

    def test_normalize_iso_8601_with_z(self):
        result = _normalize_to_iso_z("2024-06-15T10:30:00.123456Z")
        assert result == "2024-06-15T10:30:00.123456Z"

    def test_invalid_date_returns_none(self):
        assert _normalize_to_iso_z("not-a-date") is None

    def test_space_separated_with_zero_microseconds(self):
        result = _normalize_to_iso_z("2026-04-20 09:06:02.0000000")
        assert result == "2026-04-20T09:06:02.000000Z"

    def test_t_separated_with_zero_microseconds_and_z(self):
        result = _normalize_to_iso_z("2026-04-20T09:06:02.000000Z")
        assert result == "2026-04-20T09:06:02.000000Z"

    def test_nonzero_microseconds_preserved(self):
        result = _normalize_to_iso_z("2026-06-05 03:18:36.4804320")
        assert result == "2026-06-05T03:18:36.480432Z"


class TestReadCsvAsDicts:
    def test_read_simple_csv(self, tmp_path: Path):
        csv_file = tmp_path / "test.csv"
        csv_file.write_text("a,b,c\n1,2,3\n", encoding="utf-8-sig")
        result = list(iter_csv_rows(csv_file))
        assert len(result) == 1
        assert result[0]["a"] == "1"
        assert result[0]["b"] == "2"


class TestResolveCsvFilenames:
    def test_find_deterministic_filenames(self, tmp_path: Path):
        raw_dir = tmp_path / "raw"
        raw_dir.mkdir()
        prefix_base = CSVF_PREFIX.rsplit(".", 1)[0]  # "jlecmd_output"
        auto_file = raw_dir / f"{prefix_base}_AutomaticDestinations.csv"
        auto_file.write_text("", encoding="utf-8")
        custom_file = raw_dir / f"{prefix_base}_CustomDestinations.csv"
        custom_file.write_text("", encoding="utf-8")
        auto, custom = JLECmdRunner._resolve_csv_filenames(raw_dir=raw_dir)
        assert auto == auto_file
        assert custom == custom_file

    def test_fallback_extensionless_files(self, tmp_path: Path):
        raw_dir = tmp_path / "empty"
        raw_dir.mkdir()
        prefix_base = CSVF_PREFIX.rsplit(".", 1)[0]  # "jlecmd_output"
        auto_file = raw_dir / f"{prefix_base}_AutomaticDestinations"
        auto_file.write_text("", encoding="utf-8")
        custom_file = raw_dir / f"{prefix_base}_CustomDestinations"
        custom_file.write_text("", encoding="utf-8")
        auto, custom = JLECmdRunner._resolve_csv_filenames(raw_dir=raw_dir)
        assert auto == auto_file
        assert custom == custom_file

    def test_prefer_csv_over_extensionless(self, tmp_path: Path):
        raw_dir = tmp_path / "mixed"
        raw_dir.mkdir()
        prefix_base = CSVF_PREFIX.rsplit(".", 1)[0]  # "jlecmd_output"
        auto_csv = raw_dir / f"{prefix_base}_AutomaticDestinations.csv"
        auto_noext = raw_dir / f"{prefix_base}_AutomaticDestinations"
        auto_csv.write_text("csv", encoding="utf-8")
        auto_noext.write_text("noext", encoding="utf-8")
        auto, _ = JLECmdRunner._resolve_csv_filenames(raw_dir=raw_dir)
        assert auto == auto_csv


class TestBuildJumplistRecord:
    def test_build_entry_from_auto_source(self):
        runner = JLECmdRunner()
        context = _make_context()
        source = {
            "SourceFile": "AutomaticDestinations-test.cdb",
            "AppId": "{1AC14E77-02D7-44FE-B4B1-4BBA9C88DC5A}",
            "TargetCreated": "2024-06-15T10:30:00.000000Z",
            "TargetModified": "2024-06-15T11:00:00.000000Z",
            "TargetAccessed": "2024-06-15T12:00:00.000000Z",
            "AppIdDescription": "Example App",
            "EntryNumber": "42",
            "MRU": "5",
            "InteractionCount": "10",
            "PinStatus": "True",
            "Path": "C:\\Users\\test\\AppData\\Roaming\\Microsoft\\Windows\\Recent\\AutomaticDestinations\\{...}.cdb",
            "LocalPath": "",
            "TargetIDAbsolutePath": "C:\\Projects\\example.exe",
            "Arguments": "",
            "FileSize": "0",
            "MachineID": "MACHINE-001",
            "MachineMACAddress": "AA:BB:CC:DD:EE:FF",
            "DriveType": "3",
            "VolumeSerialNumber": "1234-5678",
            "VolumeLabel": "System",
        }
        record = runner._build_jumplist_record(source=source, context=context, entry_type="automatic")
        assert record is not None
        assert record["_host_id"] == "host-001"
        assert record["entry_type"] == "automatic"
        assert record["entry_number"] == 0x42  # JLECmd writes the DestList entry number in hexadecimal (ADR-0142)
        assert int(record["mru"]) == 5
        assert int(record["interaction_count"]) == 10
        assert record["pin_status"] == 1
        timestamps = record.get("_timestamps", [])
        assert len(timestamps) > 0
        assert ("ACCESS", "2024-06-15T12:00:00.000000Z", "target_accessed") in timestamps

    def test_build_entry_from_custom_source(self):
        runner = JLECmdRunner()
        context = _make_context()
        source = {
            "SourceFile": "CustomDestinations-test.cdb",
            "AppId": "{1AC14E77-02D7-44FE-B4B1-4BBA9C88DC5A}",
            "TargetCreated": "2024-06-15T10:30:00.000000Z",
            "TargetModified": "2024-06-15T11:00:00.000000Z",
            "TargetAccessed": "2024-06-15T12:00:00.000000Z",
            "LastModified": "2024-06-15T13:00:00.000000Z",
            "TrackerCreatedOn": "2024-06-15T09:00:00.000000Z",
            "EntryName": "最近開いたファイル",
            "LocalPath": "C:\\Documents\\report.docx",
            "TargetIDAbsolutePath": "C:\\Documents\\report.docx",
            "Arguments": "/edit",
        }
        record = runner._build_jumplist_record(source=source, context=context, entry_type="custom")
        assert record is not None
        assert record["entry_type"] == "custom"
        assert record["entry_name"] == "最近開いたファイル"
        assert record["entry_number"] is None
        timestamps = record.get("_timestamps", [])
        assert len(timestamps) == 5  # TargetCreated, TrackerCreatedOn, TargetModified, TargetAccessed, LastModified

    def test_fields_agreeing_on_one_time_are_two_events(self):
        """TargetAccessed == LastModified is two events, told apart by time_kind (ADR-0133)."""
        runner = JLECmdRunner()
        context = _make_context()
        source = {
            "SourceFile": "AutomaticDestinations-test.cdb",
            "AppId": "test-app",
            "EntryNumber": "55",
            "TargetCreated": "2026-06-08T06:23:17.942638Z",
            "TargetModified": "2026-06-08T06:25:23.901077Z",
            "TargetAccessed": "2026-06-08T15:33:07.611398Z",
            "LastModified": "2026-06-08T15:33:07.611398Z",
            "TrackerCreatedOn": "2026-06-08T07:49:08.768578Z",
        }
        record = runner._build_jumplist_record(source=source, context=context, entry_type="automatic")
        timestamps = record["_timestamps"]
        assert ("ACCESS", "2026-06-08T15:33:07.611398Z", "target_accessed") in timestamps
        assert ("ACCESS", "2026-06-08T15:33:07.611398Z", "destlist_last_modified") in timestamps
        assert len(timestamps) == 5

    def test_entry_without_timestamps_has_no_events(self):
        runner = JLECmdRunner()
        context = _make_context()
        source = {
            "SourceFile": "test.cdb",
            "AppId": "test-app",
            "TargetCreated": "",
            "TargetModified": "",
            "TargetAccessed": "",
            "LastModified": "",
            "TrackerCreatedOn": "",
        }
        record = runner._build_jumplist_record(source=source, context=context, entry_type="custom")
        assert record["_timestamps"] == []

    def test_details_field_contains_expected_keys(self):
        runner = JLECmdRunner()
        context = _make_context()
        source = {
            "SourceFile": "test.cdb",
            "AppId": "test-app",
            "TargetCreated": "2024-06-15T10:30:00.000000Z",
            "DriveType": "3",
            "CommonPath": "C:\\common",
            "TargetMFTEntryNumber": "123",
            "TargetMFTSequenceNumber": "4",
            "RelativePath": "relative\\path",
            "WorkingDirectory": "C:\\working",
            "ExtraBlocksPresent": "1",
            "FileAttributes": "32",
            "HeaderFlags": "1",
            "FileBirthDroid": "100",
            "FileDroid": "200",
            "VolumeBirthDroid": "300",
            "VolumeDroid": "400",
        }
        record = runner._build_jumplist_record(source=source, context=context, entry_type="automatic")
        assert record is not None
        details = json.loads(record["details"])
        # DriveType, RelativePath and WorkingDirectory are columns (ADR-0134), not details.
        assert record["drive_type"] == "3"
        assert record["relative_path"] == "relative\\path"
        assert record["working_directory"] == "C:\\working"
        assert not {"DriveType", "RelativePath", "WorkingDirectory"} & details.keys()
        assert details["CommonPath"] == "C:\\common"
        assert details["ExtraBlocksPresent"] == "1"
        # Promoted out of details so mft_entries can be joined on it.
        assert "TargetMFTEntryNumber" not in details
        assert (record["target_mft_entry"], record["target_mft_sequence"]) == (123, 4)


class TestMergeAndExport:
    def test_merge_creates_tables_and_inserts(self, tmp_path: Path):
        runner = JLECmdRunner()
        context = _make_context(output_dir=tmp_path / "output")
        incoming = [
            {
                "_host_id": "host-001",
                "_artifact_id": "jumplist-001",
                "_source": runner.source_name,
                "entry_type": "automatic",
                "source_file": "test.cdb",
                "app_id": "test-app",
                "entry_number": "1",
                "arguments": "",
                "details": "{}",
                "_timestamps": [("ACCESS", "2024-06-15T10:30:00.000000Z", "target_accessed")],
            },
        ]
        result_path = runner._merge_and_export(context=context, incoming=incoming)
        assert result_path.exists()
        conn = sqlite3.connect(str(result_path))
        try:
            auto_count = conn.execute("SELECT COUNT(*) FROM jumplist_files WHERE entry_type='automatic'").fetchone()[0]
            assert auto_count == 1
            record_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            assert record_count == 1
        finally:
            conn.close()

    def test_duplicate_timestamp_not_inserted_twice(self, tmp_path: Path):
        runner = JLECmdRunner()
        context = _make_context(output_dir=tmp_path / "output")
        ts_entry = {
            "_host_id": "host-001",
            "_artifact_id": "jumplist-001",
            "_source": runner.source_name,
            "entry_type": "automatic",
            "source_file": "test.cdb",
            "app_id": "test-app",
            "entry_number": "1",
            "arguments": "",
            "details": "{}",
            "_timestamps": [("ACCESS", "2024-06-15T10:30:00.000000Z", "target_accessed")],
        }
        result_path = runner._merge_and_export(context=context, incoming=[ts_entry, ts_entry])
        conn = sqlite3.connect(str(result_path))
        try:
            record_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            assert record_count == 1
        finally:
            conn.close()

    def test_merge_without_export_json(self, tmp_path: Path):
        runner = JLECmdRunner()
        context = _make_context(export_json=False, output_dir=tmp_path / "output")
        incoming = [
            {
                "_host_id": "host-001",
                "_artifact_id": "jumplist-001",
                "_source": runner.source_name,
                "entry_type": "automatic",
                "source_file": "test.cdb",
                "app_id": "test-app",
                "entry_number": "1",
                "arguments": "",
                "details": '{"key":"value"}',
                "_timestamps": [("ACCESS", "2024-06-15T10:30:00.000000Z", "target_accessed")],
            },
        ]
        result_path = runner._merge_and_export(context=context, incoming=incoming)
        assert result_path.exists()
        conn = sqlite3.connect(str(result_path))
        try:
            file_count = conn.execute("SELECT COUNT(*) FROM jumplist_files").fetchone()[0]
            assert file_count == 1
            record_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            assert record_count == 1
        finally:
            conn.close()
        json_path = context.output_dir / context.capability / "normalized.json"
        assert not json_path.exists()

    def test_records_have_correct_fk(self, tmp_path: Path):
        runner = JLECmdRunner()
        context = _make_context(output_dir=tmp_path / "output")
        incoming = [
            {
                "_host_id": "host-001",
                "_artifact_id": "jumplist-001",
                "_source": runner.source_name,
                "entry_type": "automatic",
                "source_file": "test.cdb",
                "app_id": "test-app",
                "entry_number": "1",
                "arguments": "",
                "details": "{}",
                "_timestamps": [
                    ("CREATE", "2024-06-15T10:00:00.000000Z", "target_created"),
                    ("MODIFY", "2024-06-15T11:00:00.000000Z", "target_modified"),
                    ("ACCESS", "2024-06-15T12:00:00.000000Z", "target_accessed"),
                ],
            },
        ]
        result_path = runner._merge_and_export(context=context, incoming=incoming)
        conn = sqlite3.connect(str(result_path))
        try:
            files = conn.execute("SELECT id FROM jumplist_files").fetchall()
            assert len(files) == 1
            file_id = files[0][0]

            records = conn.execute("SELECT jumplist_file_id, action, timestamp FROM records").fetchall()
            assert len(records) == 3
            for row in records:
                assert row[0] == file_id
                assert row[1] in ("CREATE", "MODIFY", "ACCESS")
        finally:
            conn.close()

    def test_multiple_entries_separate_records(self, tmp_path: Path):
        runner = JLECmdRunner()
        context = _make_context(output_dir=tmp_path / "output")
        incoming = [
            {
                "_host_id": "host-001",
                "_artifact_id": "jumplist-001",
                "_source": runner.source_name,
                "entry_type": "automatic",
                "source_file": "test.cdb",
                "entry_index": 0,
                "app_id": "app1",
                "arguments": "",
                "details": "{}",
                "_timestamps": [("ACCESS", "2024-06-15T10:00:00.000000Z", "target_accessed")],
            },
            {
                "_host_id": "host-001",
                "_artifact_id": "jumplist-001",
                "_source": runner.source_name,
                "entry_type": "automatic",
                "source_file": "test.cdb",
                "entry_index": 1,
                "app_id": "app2",
                "arguments": "",
                "details": "{}",
                "_timestamps": [("ACCESS", "2024-06-15T11:00:00.000000Z", "target_accessed")],
            },
        ]
        result_path = runner._merge_and_export(context=context, incoming=incoming)
        conn = sqlite3.connect(str(result_path))
        try:
            file_count = conn.execute("SELECT COUNT(*) FROM jumplist_files").fetchone()[0]
            assert file_count == 2
            record_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            assert record_count == 2
        finally:
            conn.close()

    def test_duplicate_custom_key_is_merged(self, tmp_path: Path):
        runner = JLECmdRunner()
        context = _make_context(output_dir=tmp_path / "output")
        custom_entry = {
            "_host_id": "host-001",
            "_artifact_id": "jumplist-001",
            "_source": runner.source_name,
            "entry_type": "custom",
            "source_file": "custom.cdb",
            "app_id": "custom-app",
            "entry_index": 0,
            "entry_name": "",
            "local_path": "",
            "arguments": "",
            "details": "{}",
            "_timestamps": [("ACCESS", "2024-06-15T10:30:00.000000Z", "target_accessed")],
        }
        result_path = runner._merge_and_export(context=context, incoming=[custom_entry, custom_entry])
        conn = sqlite3.connect(str(result_path))
        try:
            custom_count = conn.execute("SELECT COUNT(*) FROM jumplist_files WHERE entry_type='custom'").fetchone()[0]
            assert custom_count == 1
            record_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            assert record_count == 1
        finally:
            conn.close()

    def test_custom_entries_sharing_a_target_stay_separate(self, tmp_path: Path):
        """Custom entries differing only outside the key are kept apart by entry_index.

        PowerShell's Jump List holds a normal and a "run as administrator" entry for the
        same executable whose CSV rows differ only in HeaderFlags, so entry_name /
        local_path / arguments cannot tell them apart (docs/design/10-normalized-schema.md).
        """
        runner = JLECmdRunner()
        context = _make_context(output_dir=tmp_path / "output")
        base = {
            "_host_id": "host-001",
            "_artifact_id": "jumplist-001",
            "_source": runner.source_name,
            "entry_type": "custom",
            "source_file": "custom.cdb",
            "app_id": "custom-app",
            "entry_name": "",
            "local_path": r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell_ise.exe",
            "arguments": "",
            "_timestamps": [("ACCESS", "2024-06-15T10:30:00.000000Z", "target_accessed")],
        }
        incoming = [
            {**base, "entry_index": 0, "details": '{"HeaderFlags":"HasTargetIdList, RunAsUser"}'},
            {**base, "entry_index": 1, "details": '{"HeaderFlags":"HasTargetIdList"}'},
        ]
        result_path = runner._merge_and_export(context=context, incoming=incoming)
        conn = sqlite3.connect(str(result_path))
        try:
            custom_count = conn.execute("SELECT COUNT(*) FROM jumplist_files WHERE entry_type='custom'").fetchone()[0]
            assert custom_count == 2
            record_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            assert record_count == 2
        finally:
            conn.close()
        assert context.warnings == []


def _ensure_jumplist_tables(db_path: Path) -> None:
    """Create the jumplist tables in a standalone DB, as a merge would."""
    conn = sqlite3.connect(str(db_path))
    try:
        JLECmdRunner._ensure_tables(conn, CHILD_TABLE_SPECS["jumplist_access"])
        conn.commit()
    finally:
        conn.close()


class TestEnsureJumplistTables:
    def test_create_tables(self, tmp_path: Path):
        db_path = tmp_path / "test.db"
        _ensure_jumplist_tables(db_path)
        conn = sqlite3.connect(str(db_path))
        try:
            tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            table_names = [t[0] for t in tables]
            assert "jumplist_files" in table_names
            assert "records" in table_names
        finally:
            conn.close()

    def test_create_indexes(self, tmp_path: Path):
        db_path = tmp_path / "test.db"
        _ensure_jumplist_tables(db_path)
        conn = sqlite3.connect(str(db_path))
        try:
            indexes = conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            index_names = [i[0] for i in indexes]
            assert "ux_jumplist_files" in index_names
            assert not {"ux_jumplist_auto", "ux_jumplist_custom"} & set(index_names)
        finally:
            conn.close()

    def test_safe_to_call_twice(self, tmp_path: Path):
        db_path = tmp_path / "test.db"
        _ensure_jumplist_tables(db_path)
        _ensure_jumplist_tables(db_path)


def _jumplist_files_schema_before_the_mft_columns(db_path: Path) -> None:
    """Create jumplist_files as it stood before the target MFT columns were added."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE jumplist_files (
                id INTEGER PRIMARY KEY,
                _host_id TEXT,
                _artifact_id TEXT,
                _source TEXT,
                source_file TEXT,
                app_id TEXT,
                app_id_description TEXT,
                entry_type TEXT,
                entry_index INTEGER,
                entry_number TEXT,
                mru INTEGER,
                interaction_count INTEGER,
                pin_status TEXT,
                entry_name TEXT,
                destlist_path TEXT,
                local_path TEXT,
                target_id_path TEXT,
                arguments TEXT,
                size INTEGER,
                machine_id TEXT,
                mac_addr TEXT,
                volume_serial TEXT,
                volume_label TEXT,
                details TEXT
            )
            """,
        )
        conn.execute(
            """
            CREATE TABLE records (
                id INTEGER PRIMARY KEY,
                jumplist_file_id INTEGER,
                action TEXT,
                timestamp TEXT,
                timestamp_unix_ms INTEGER,
                FOREIGN KEY (jumplist_file_id) REFERENCES jumplist_files(id)
            )
            """,
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX ux_jumplist_auto
            ON jumplist_files(_host_id, _artifact_id, _source, source_file, app_id, entry_number)
            WHERE entry_type = 'automatic'
            """,
        )
        conn.commit()
    finally:
        conn.close()


def test_jlecmd_recreates_a_jumplist_files_table_predating_the_mft_columns(tmp_path: Path) -> None:
    """The stale table — and the partial indexes built on the previous key — go with it."""
    runner = JLECmdRunner()
    context = _make_context(output_dir=tmp_path / "output")
    _jumplist_files_schema_before_the_mft_columns(tmp_path / "output" / "jumplist_access" / "normalized.sqlite")
    incoming = [
        {
            "_host_id": "host-001",
            "_artifact_id": "jumplist-001",
            "_source": runner.source_name,
            "entry_type": "automatic",
            "source_file": "test.automaticDestinations-ms",
            "app_id": "test-app",
            "entry_number": "1",
            "arguments": "",
            "details": "{}",
            "target_mft_entry": 0x3DD44,
            "target_mft_sequence": 5,
            "_timestamps": [("ACCESS", "2024-06-15T10:30:00.000000Z", "target_accessed")],
        },
    ]

    result_path = runner._merge_and_export(context=context, incoming=incoming)

    conn = sqlite3.connect(str(result_path))
    try:
        assert conn.execute("SELECT target_mft_entry, target_mft_sequence FROM jumplist_files").fetchall() == [(0x3DD44, 5)]
        index_names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert "ux_jumplist_files" in index_names
        assert not {"ux_jumplist_auto", "ux_jumplist_custom"} & index_names
    finally:
        conn.close()


def test_jlecmd_recreates_a_jumplist_files_table_whose_unique_key_changed(tmp_path: Path) -> None:
    """The columns still match here: only the unique index predates the key on the entry's position.

    entry_name is empty for most CustomDestinations entries, so a key on it
    collapsed the several entries one file can hold for the same target.
    """
    runner = JLECmdRunner()
    context = _make_context(output_dir=tmp_path / "output")
    db_path = tmp_path / "output" / "jumplist_access" / "normalized.sqlite"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db_path))
    try:
        runner._ensure_tables(conn, CHILD_TABLE_SPECS["jumplist_access"])
        conn.execute("DROP INDEX ux_jumplist_files")
        conn.execute(
            """
            CREATE UNIQUE INDEX ux_jumplist_files
            ON jumplist_files(_host_id, _artifact_id, _source, source_file, app_id, entry_name)
            """,
        )
        conn.commit()
    finally:
        conn.close()

    base = {
        "_host_id": "host-001",
        "_artifact_id": "jumplist-001",
        "_source": runner.source_name,
        "entry_type": "custom",
        "source_file": "custom.customDestinations-ms",
        "app_id": "custom-app",
        "entry_name": "",
        "arguments": "",
        "details": "{}",
        "_timestamps": [("ACCESS", "2024-06-15T10:30:00.000000Z", "target_accessed")],
    }

    result_path = runner._merge_and_export(
        context=context,
        incoming=[{**base, "entry_index": 0}, {**base, "entry_index": 1}],
    )

    conn = sqlite3.connect(str(result_path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM jumplist_files").fetchone()[0] == 2
    finally:
        conn.close()
    assert context.warnings == []


def _run_jlecmd_over(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    row: dict[str, str],
    *,
    console: str = "",
    warnings: list[str] | None = None,
) -> Path:
    """Run the capability over one AutomaticDestinations row, returning the db path.

    ``console`` is what the fake JLECmd prints on stdout; ``warnings``, when given,
    receives the warnings the run recorded.
    """
    jlecmd_path = tmp_path / "JLECmd.exe"
    jlecmd_path.write_text("", encoding="utf-8")
    jumplist_dir = tmp_path / "jumplist"
    jumplist_dir.mkdir(parents=True)
    # An error line counts only for a file of the input (ADR-0242), so the files the console names exist.
    for name in re.findall(r"\{jumplist_dir\}/([\w/.\-]+?\.(?:automaticDestinations|customDestinations)-ms)", console):
        (jumplist_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (jumplist_dir / name).write_bytes(b"")

    def _fake_jlecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        raw_dir = Path(command[command.index("--csv") + 1])
        assert "--mp" not in command
        assert command[command.index("--dt") + 1] == "yyyy-MM-dd HH':'mm':'ss.fffffffK"
        raw_dir.mkdir(parents=True, exist_ok=True)
        prefix = CSVF_PREFIX.rsplit(".", 1)[0]
        # The tool prints the full path of the file it read.
        printed = {**row, "SourceFile": str(jumplist_dir / row["SourceFile"])}
        header = ",".join(printed)
        values = ",".join(printed.values())
        (raw_dir / f"{prefix}_AutomaticDestinations.csv").write_text(f"{header}\n{values}\n", encoding="utf-8")
        return 0, console.replace("{jumplist_dir}", str(jumplist_dir)), ""

    patch_tool_launch(monkeypatch, _fake_jlecmd)

    context = _make_context(output_dir=tmp_path / "output")
    db_path = JLECmdRunner().run(context=context, tool_path=jlecmd_path, artifact_path=jumplist_dir)
    if warnings is not None:
        warnings.extend(context.warnings)
    return db_path


def _events(db_path: Path) -> set[tuple[str, str, str]]:
    with sqlite3.connect(str(db_path)) as conn:
        return set(conn.execute("SELECT action, timestamp, time_kind FROM records"))


def test_jlecmd_stores_the_tracker_mac_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """JLECmd's field is MachineMACAddress; reading MACAddress left the column empty."""
    db_path = _run_jlecmd_over(tmp_path, monkeypatch, jlecmd_destlist_row())

    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("SELECT mac_addr FROM jumplist_files").fetchall() == [("00:50:56:c0:00:08",)]
    finally:
        conn.close()


def test_jlecmd_records_the_destlist_entry_creation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first time an application opened a target had no record at all."""
    events = _events(_run_jlecmd_over(tmp_path, monkeypatch, jlecmd_destlist_row()))

    assert ("CREATE", "2026-06-11T20:35:36.386610Z", "destlist_creation_time") in events


def test_jlecmd_keeps_both_destlist_timestamps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CreationTime and LastModified are the first and last open, so both are events."""
    events = _events(_run_jlecmd_over(tmp_path, monkeypatch, jlecmd_destlist_row()))

    assert ("CREATE", "2026-06-11T20:35:36.386610Z", "destlist_creation_time") in events
    assert ("ACCESS", "2026-06-12T06:53:47.813584Z", "destlist_last_modified") in events


def test_jlecmd_keeps_a_creation_time_matching_the_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two CREATE fields agreeing are two events, named apart by time_kind (ADR-0133)."""
    shared = "2026-06-08 06:12:02.9461365"
    row = jlecmd_destlist_row(CreationTime=shared, TargetCreated=shared)
    warnings: list[str] = []

    events = _events(_run_jlecmd_over(tmp_path, monkeypatch, row, warnings=warnings))

    assert {kind for action, _, kind in events if action == "CREATE"} >= {"target_created", "destlist_creation_time"}
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in warnings)


def _identity(db_path: Path) -> tuple[object, object, object, object]:
    with sqlite3.connect(str(db_path)) as conn:
        return conn.execute("SELECT machine_id, mac_addr, destlist_hostname, destlist_mac_addr FROM jumplist_files").fetchone()


def test_jlecmd_stores_both_machine_identities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The DestList entry and the embedded LNK's tracker are separate structures."""
    row = jlecmd_destlist_row(Hostname="testhost-n0", MacAddress="00:00:5e:00:53:01")

    machine_id, mac_addr, hostname, destlist_mac = _identity(_run_jlecmd_over(tmp_path, monkeypatch, row))

    assert (machine_id, mac_addr) == ("testhost-n0", "00:50:56:c0:00:08")
    assert (hostname, destlist_mac) == ("testhost-n0", "00:00:5e:00:53:01")


def test_jlecmd_keeps_a_disagreeing_mac_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry recorded away from where its shortcut was made has to stay selectable."""
    row = jlecmd_destlist_row(MacAddress="00:00:5e:00:53:01", MachineMACAddress="00:00:5e:00:53:02")

    _, mac_addr, _, destlist_mac = _identity(_run_jlecmd_over(tmp_path, monkeypatch, row))

    assert mac_addr != destlist_mac
    assert (mac_addr, destlist_mac) == ("00:00:5e:00:53:02", "00:00:5e:00:53:01")


def test_jlecmd_nulls_the_unset_destlist_mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An all-zero MAC is the DestList recording none, not an address."""
    row = jlecmd_destlist_row(MacAddress="00:00:00:00:00:00")

    *_, destlist_mac = _identity(_run_jlecmd_over(tmp_path, monkeypatch, row))

    assert destlist_mac is None


def test_jlecmd_leaves_the_destlist_identity_null_without_a_destlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CustomDestinations carries a tracker block and no DestList at all."""
    row = {key: value for key, value in jlecmd_destlist_row().items() if key not in {"Hostname", "MacAddress"}}

    machine_id, mac_addr, hostname, destlist_mac = _identity(_run_jlecmd_over(tmp_path, monkeypatch, row))

    assert (machine_id, mac_addr) == ("testhost-n0", "00:50:56:c0:00:08")
    assert hostname is None
    assert destlist_mac is None


def test_jlecmd_stores_the_jump_list_file_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """DestListVersion / LastUsedEntryNumber / HasSps describe the file, and went nowhere."""
    row = jlecmd_destlist_row(DestListVersion="6", LastUsedEntryNumber="111", HasSps="False")

    db_path = _run_jlecmd_over(tmp_path, monkeypatch, row)
    with sqlite3.connect(str(db_path)) as conn:
        details = json.loads(conn.execute("SELECT details FROM jumplist_files").fetchone()[0])

    assert details["DestListVersion"] == "6"
    assert details["LastUsedEntryNumber"] == "111"
    assert details["HasSps"] == "False"


#: What JLECmd prints for two jump lists it cannot open, one it opens but finds empty,
#: and a CSV it cannot write, followed by its own summary (JLECmd 2026.5.0, at exit 0).
_JLECMD_CONSOLE_WITH_ERRORS = """Processing {jumplist_dir}/AutomaticDestinations/1111111111111111.automaticDestinations-ms
Error opening {jumplist_dir}/AutomaticDestinations/1111111111111111.automaticDestinations-ms. Message: Invalid signature (footer missing)
System.Exception: Invalid signature (footer missing)
   at JumpList.Custom.CustomDestination..ctor(Byte[] rawBytes, String sourceFile, Int32 codepage)
Error opening {jumplist_dir}/CustomDestinations/2222222222222222.customDestinations-ms. Message: Invalid signature (footer missing)
Error processing {jumplist_dir}/CustomDestinations/3333333333333333.customDestinations-ms. Message: Empty custom destinations jump list
Unable to write to /out/jlecmd_output_CustomDestinations.csv. Custom CSV export canceled. Error: disk full
Processed 1 out of 3 files in 0.0219 seconds
Failed files
  {jumplist_dir}/AutomaticDestinations/1111111111111111.automaticDestinations-ms ==> (Invalid signature (footer missing))
"""


def test_the_errors_jlecmd_prints_become_warnings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """JLECmd reports a jump list it could not read on stdout and still exits 0.

    The task used to complete as if the file had held nothing. Each distinct message now
    becomes one warning, counting its lines and naming the first jump list it concerns;
    an empty custom destinations file is well formed and is not one
    (docs/design/14 14.2, the JLECmd runner warning codes).
    """
    warnings: list[str] = []

    _run_jlecmd_over(tmp_path, monkeypatch, jlecmd_destlist_row(), console=_JLECMD_CONSOLE_WITH_ERRORS, warnings=warnings)

    source = "atoami.runners.jumplist.jlecmd.JLECmdRunner"
    assert warnings == [
        (
            f"{W_TOOL_ERROR}: capability=jumplist_access source={source} reason=Invalid signature (footer missing) count=2 "
            "first=AutomaticDestinations/1111111111111111.automaticDestinations-ms"
        ),
        (
            f"{W_TOOL_ERROR}: capability=jumplist_access source={source} "
            "reason=Unable to write to /out/jlecmd_output_CustomDestinations.csv. Custom CSV export canceled. Error: disk full count=1"
        ),
    ]


def test_one_kind_of_failure_is_one_warning_whichever_file_it_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """JLECmd repeats the jump list's own path inside some messages.

    Grouped as printed, every file would be a warning of its own; the path becomes
    "<file>" first (docs/design/14 14.2, the JLECmd runner warning codes).
    """
    short = "Message: The file length (8) is less than the length of an OLESS header (512 bytes) - this file ({file}) is either not an OLE structured storage document or is corrupt."
    console = "".join(
        f"Error opening {{jumplist_dir}}/AutomaticDestinations/{name}. " + short.format(file=f"{{jumplist_dir}}/AutomaticDestinations/{name}") + "\n"
        for name in ("3333333333333333.automaticDestinations-ms", "4444444444444444.automaticDestinations-ms")
    )
    warnings: list[str] = []

    _run_jlecmd_over(tmp_path, monkeypatch, jlecmd_destlist_row(), console=console, warnings=warnings)

    assert warnings == [
        (
            f"{W_TOOL_ERROR}: capability=jumplist_access source=atoami.runners.jumplist.jlecmd.JLECmdRunner "
            "reason=The file length (8) is less than the length of an OLESS header (512 bytes) - this file (<file>) "
            "is either not an OLE structured storage document or is corrupt. count=2 "
            "first=AutomaticDestinations/3333333333333333.automaticDestinations-ms"
        ),
    ]


def test_an_empty_custom_destinations_file_is_not_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows leaves such files behind routinely; four of 21 on the reference host."""
    console = (
        "Error processing {jumplist_dir}/CustomDestinations/7e4dca80246863e3.customDestinations-ms. Message: Empty custom destinations jump list\n"
    )
    warnings: list[str] = []

    _run_jlecmd_over(tmp_path, monkeypatch, jlecmd_destlist_row(), console=console, warnings=warnings)

    assert warnings == []


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(dict.fromkeys(key for row in rows for key in row)))
        writer.writeheader()
        writer.writerows(rows)


def _run_both_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: tuple[int, str, str]) -> tuple[list[tuple], list[str]]:
    """A first run that reads one DestList entry, and a second (``--withDir``) that ends as ``second`` says."""
    jlecmd_path = tmp_path / "JLECmd.exe"
    jlecmd_path.write_text("", encoding="utf-8")
    jumplist_dir = tmp_path / "jumplist"
    jumplist_dir.mkdir()
    name = "1bc392b8e104a00e.automaticDestinations-ms"
    (jumplist_dir / name).write_bytes(b"")
    listed = jlecmd_destlist_row(SourceFile=str(jumplist_dir / name), EntryNumber="9")
    outside = {**listed, "EntryNumber": "2", "Notes": "Found in Directory, not DestList"}

    def _fake_jlecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        output = Path(command[command.index("--csv") + 1]) / f"{CSVF_PREFIX.rsplit('.', 1)[0]}_AutomaticDestinations.csv"
        if "--withDir" not in command:
            _write_csv(output, [{**listed, "Notes": ""}])
            return 0, "", ""
        if second[0] == 0:
            # A row the first run already has is not taken again from this one.
            _write_csv(output, [{**listed, "Notes": ""}, outside])
        if second[1] == "cut":
            # A CSV that ends inside a UTF-8 character.
            _write_csv(output, [outside])
            output.write_bytes(output.read_bytes() + "あ".encode()[:1])
        return second[0], second[1].replace("<file>", str(jumplist_dir / name)), second[2]

    patch_tool_launch(monkeypatch, _fake_jlecmd)
    context = _make_context(output_dir=tmp_path / "output")
    db_path = JLECmdRunner().run(context=context, tool_path=jlecmd_path, artifact_path=jumplist_dir)
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute("SELECT entry_index, entry_number, details FROM jumplist_files ORDER BY entry_index").fetchall()
    return [(index, number, json.loads(details).get("Notes")) for index, number, details in rows], context.warnings


def test_entries_outside_the_destlist_are_added_after_the_listed_ones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows, warnings = _run_both_passes(tmp_path, monkeypatch, (0, "", ""))

    assert rows == [(0, 9, None), (1, 2, "Found in Directory, not DestList")]
    assert [w for w in warnings if w.startswith("W_JLECMD")] == [
        f"W_JLECMD_ENTRY_NOT_IN_DESTLIST: capability=jumplist_access source={JLECmdRunner().source_name} count=1"
    ]


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        ((0, "Error opening <file>. Message: Invalid Signature!\n", ""), "reason=Invalid Signature!"),
        ((2, "", "boom"), "reason=--withDir run failed: E_TOOL_EXEC_FAILED"),
        ((1, "", "write failed"), "reason=--withDir run exited with code 1"),
        ((1, "cut", ""), "reason=--withDir output unreadable: "),
    ],
)
def test_a_failing_second_run_keeps_the_rows_of_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: tuple[int, str, str], reason: str
) -> None:
    """``--withDir`` fails a whole file over one entry outside the DestList that cannot be read (ADR-0291)."""
    rows, warnings = _run_both_passes(tmp_path, monkeypatch, second)

    assert rows[0] == (0, 9, None)
    assert any(w.startswith("W_JLECMD_ERROR: ") and reason in w for w in warnings)
