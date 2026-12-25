# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Test suite for RECmd runner implementation."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import struct
import sys
from pathlib import Path
from typing import IO, Any
from unittest.mock import MagicMock, patch

import pytest

from atoami.config import RunnerConfig
from atoami.runners import tool_exec
from atoami.runners.base import (
    CAPABILITY_COLUMNS,
    RunContext,
)
from atoami.runners.common import iter_json_objects_in
from atoami.runners.registry.recmd import (
    BatchRun,
    HiveSkip,
    RECmdRunner,
    read_recmd_log,
    run_recmd_on_registry_input,
)
from atoami.vocabulary import ArtifactType
from tests.fake_tool import FakeProcess, patch_tool_launch
from tests.subprocess_support import patch_subprocess


def _iter_recmd_objects(raw_text):
    """Parse output the way RECmdRunner.read_recmd_events does."""
    return list(iter_json_objects_in(io.StringIO(raw_text), invalid_lines=[]))


def _build_records(runner, events, context, **kwargs: object):
    """The records ``build_registry_entries_records`` yields, all of them (and so the warnings its last event earns)."""
    return list(runner.build_registry_entries_records(events, context, **kwargs))


def _times(record):
    """The times a built record carries as ``(time_kind, timestamp)``, in order."""
    return [(kind, timestamp) for _action, timestamp, kind in record["events"]]


def _merge(runner, db_path, records, context=None):
    """Write ``records`` through the runner's pattern-B merge and return the parent rows (``registry_items``) it stored, in order."""
    context = context or RunContext(
        host_id="host-01", artifact_id="art-001", artifact_type=ArtifactType.REGISTRY_DIR, capability="registry_entries", output_dir=db_path.parent
    )
    runner._merge_records(normalized_db_path=db_path, incoming=records, context=context)  # noqa: SLF001
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM registry_items ORDER BY id")]


def _read_events(output):
    """(events, invalid_lines) as ``read_recmd_events`` gives them once the output has been read through."""
    invalid_lines: list[int] = []
    events = list(RECmdRunner().read_recmd_events(output, invalid_lines))
    return events, invalid_lines


def test_read_recmd_events_keeps_the_first_record_despite_the_bom(tmp_path: Path) -> None:
    """RECmd writes a UTF-8 BOM, and U+FEFF is not whitespace.

    Read as plain utf-8 the BOM stays glued to the first line, whose parse then
    fails; a skipped line cannot be told apart from the diagnostics RECmd
    interleaves, so the first record used to disappear without a trace. Measured on
    the shipped sample output: 21,742 records on disk, 21,741 reaching the store.
    """
    rows = [
        {"HivePath": "SOFTWARE", "Category": "Autoruns", "KeyPath": "ROOT\\first", "ValueName": "a"},
        {"HivePath": "SOFTWARE", "Category": "Autoruns", "KeyPath": "ROOT\\second", "ValueName": "b"},
    ]
    output = tmp_path / "recmd_output.json"
    output.write_bytes(b"\xef\xbb\xbf" + "\n".join(json.dumps(row) for row in rows).encode("utf-8"))

    events, invalid_lines = _read_events(output)

    assert [event["ValueName"] for event in events] == ["a", "b"]
    assert invalid_lines == []


def test_read_recmd_events_reports_lines_that_are_not_json(tmp_path: Path) -> None:
    """A line RECmd wrote that is not JSON is counted, not discarded.

    RECmd's diagnostics and a truncated evidence row look alike, so the line numbers
    have to reach the operator: 1-based and against the file on disk.
    """
    output = tmp_path / "recmd_output.json"
    output.write_text(
        'Warning: hive is dirty\n{"HivePath": "SOFTWARE", "ValueName": "a"}\n{"HivePath": "SOFT\n',
        encoding="utf-8",
    )

    events, invalid_lines = _read_events(output)

    assert [event["ValueName"] for event in events] == ["a"]
    assert invalid_lines == [1, 3]


@pytest.fixture
def recmd_runner():
    return RECmdRunner()


def _normalize_ts(ts: str | None) -> str | None:
    """Normalize expected timestamps to match _normalize_to_iso_z output.

    _normalize_to_iso_z preserves microseconds, so 10:30:00 becomes 10:30:00.000000Z.
    """
    if ts is None:
        return None
    if not ts.endswith("Z"):
        return ts + ".000000Z"
    return ts


@pytest.fixture
def mock_context(tmp_path):
    ctx = MagicMock(spec=RunContext)
    ctx.output_dir = tmp_path / "output"
    ctx.artifact_id = "art-001"
    ctx.host_id = "host-01"
    ctx.capability = "registry_entries"
    ctx.artifact_type = ArtifactType.REGISTRY_DIR
    ctx.actor_username = "test-user"
    ctx.runner_config = None
    return ctx


def _recmd_config(**recmd: object) -> RunnerConfig:
    """Build the config.yaml runner entry carrying a ``recmd`` block."""
    return RunnerConfig.model_validate(
        {"class": "atoami.runners.registry.recmd.RECmdRunner", "os": ["windows"], "recmd": recmd},
    )


@pytest.fixture
def sample_recmd_json():
    return [
        {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "HivePath": "C:\\Windows\\System32\\config\\SOFTWARE",
            "HiveType": "HKLM_SOFTWARE",
            "Category": "Software Execution",
            "Description": "Registry Value Modifications",
            "KeyPath": "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run",
            "ValueName": "MyApp",
            "Comment": None,
            "ValueType": "(Default)",
            "ValueData": "C:\\Program Files\\MyApp\\app.exe",
            "Deleted": False,
            "Recursive": True,
        },
    ]


# --- _iter_recmd_objects tests ---


class TestIterRecmdObjects:
    def test_empty_string(self):
        assert _iter_recmd_objects("") == []

    def test_single_object(self):
        payload = json.dumps({"key": "value"})
        result = _iter_recmd_objects(payload)
        assert len(result) == 1
        assert result[0]["key"] == "value"

    def test_array_of_objects(self):
        payload = json.dumps([{"a": 1}, {"b": 2}])
        result = _iter_recmd_objects(payload)
        assert len(result) == 2
        assert result[0]["a"] == 1
        assert result[1]["b"] == 2

    def test_lines(self):
        payload = '{"a": 1}\n{"b": 2}\n'
        result = _iter_recmd_objects(payload)
        assert len(result) == 2
        assert result[0]["a"] == 1
        assert result[1]["b"] == 2

    def test_mixed_arrays_in_lines(self):
        payload = '[1]\n{"a": 1}\n["x"]\n{"b": 2}'
        result = _iter_recmd_objects(payload)
        assert len(result) == 2
        assert result[0]["a"] == 1
        assert result[1]["b"] == 2

    def test_invalid_json_falls_back_to_lines(self):
        payload = 'not valid json\n{"a": 1}\nalso invalid\n'
        result = _iter_recmd_objects(payload)
        assert len(result) == 1
        assert result[0]["a"] == 1


# --- CAPABILITY_COLUMNS schema tests ---


class TestCapabilityColumnsSchema:
    """``registry_entries`` is pattern B (ADR-0187): a parent row of what RECmd wrote and a child row for each time it carries."""

    def test_registry_entries_is_a_pattern_b_capability(self):
        from atoami.runners.schema import CHILD_TABLE_SPECS

        assert "registry_entries" in CHILD_TABLE_SPECS
        assert "registry_entries" not in CAPABILITY_COLUMNS

    def test_registry_entries_has_required_columns(self):
        from atoami.runners.schema import CHILD_TABLE_SPECS

        spec = CHILD_TABLE_SPECS["registry_entries"]
        assert spec.parent_table == "registry_items"
        parent = set(spec.parent_columns)
        assert {
            "hive_path",
            "batch",
            "row_index",
            "hive_type",
            "category",
            "sub_category",
            "key_path",
            "value_name",
            "value_type",
            "is_deleted",
        } <= parent
        assert {"comment", "details"} <= parent
        assert not {"timestamp", "timestamp_unix_ms"} & parent  # the times are the children's
        assert "time_kind" in spec.record_columns

    def test_registry_entries_unique_columns(self):
        from atoami.runners.schema import CHILD_TABLE_SPECS

        [index] = CHILD_TABLE_SPECS["registry_entries"].unique_indexes
        assert tuple(index.columns) == ("_host_id", "_artifact_id", "_source", "hive_path", "batch", "row_index")


# --- _build_entry tests ---


class TestBuildEntry:
    def test_minimal_event(self, recmd_runner, mock_context, tmp_path):
        event = {"LastWriteTimestamp": "2024-01-15 10:30:00"}
        mock_context.output_dir = tmp_path
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        # _normalize_to_iso_z always outputs 6-digit microseconds with Z
        assert _times(result) == [("key_last_write_timestamp", "2024-01-15T10:30:00.000000Z")]
        assert result["hive_path"] == ""
        assert result["category"] == "unknown"
        assert result["details"] is not None
        details = json.loads(result["details"])
        assert details["map_name"] == "unknown"

    def test_null_timestamp_keeps_the_record(self, recmd_runner, mock_context):
        # The key path and value data are the evidence; losing the whole row over a
        # missing timestamp makes a damaged hive look like a clean one.
        event = {"LastWriteTimestamp": None, "KeyPath": "ROOT\\Run", "ValueName": "a"}
        result = recmd_runner._build_entry(event, mock_context)
        assert _times(result) == []
        assert result["key_path"] == "ROOT\\Run"

    def test_empty_timestamp_keeps_the_record(self, recmd_runner, mock_context):
        event = {"LastWriteTimestamp": "", "KeyPath": "ROOT\\Run"}
        result = recmd_runner._build_entry(event, mock_context)
        assert _times(result) == []

    def test_unreadable_timestamp_is_kept_verbatim_in_details(self, recmd_runner, mock_context):
        event = {"LastWriteTimestamp": "not-a-datetime", "KeyPath": "ROOT\\Run"}
        result = recmd_runner._build_entry(event, mock_context)
        assert _times(result) == []
        assert json.loads(result["details"])["LastWriteTimestamp"] == "not-a-datetime"

    def test_comment_blank_becomes_none(self, recmd_runner, mock_context):
        event = {"LastWriteTimestamp": "2024-01-15 10:30:00", "Comment": "   "}
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        assert result["comment"] is None

    def test_plugin_detail_override(self, recmd_runner, mock_context, tmp_path):
        plugin_content = {
            "plugin_key": "plugin_value",
            "ProgramName": "svchost.exe",
            "RunCounter": 5,
            "BatchKeyPath": "HKLM\\SOFTWARE\\Test",
            "BatchValueName": "TestVal",
        }
        plugin_file = tmp_path / "plugin.json"
        plugin_file.write_text(json.dumps(plugin_content, ensure_ascii=False))
        event = {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "ValueType": "(plugin)",
            "ValueName": "Multiple",
            "PluginDetailFile": str(plugin_file),
            "KeyPath": "HKLM\\SOFTWARE\\Test",
            "BatchKeyPath": "should_be_removed",
            "BatchValueName": "should_also_be_removed",
        }
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        details = json.loads(result["details"])
        assert details.get("plugin_key") == "plugin_value"
        assert details.get("ProgramName") == "svchost.exe"
        assert details.get("RunCounter") == 5
        assert details.get("BatchKeyPath") is None, "BatchKeyPath must be excluded per schema spec"
        assert details.get("BatchValueName") is None, "BatchValueName must be excluded per schema spec"

    def test_plugin_values_with_control_characters_stay_strict_json(self, recmd_runner, mock_context, tmp_path):
        """RCM-010: a plugin value holding control characters stays strict JSON (ADR-0150).

        RECmd writes plugin values as it read them, so a string in a detail line
        carries JSON escapes for NUL and the other control bytes it contains.
        The stored details must still parse strictly, and SQLite must accept the
        value and return it whole when json_extract compares it.
        """
        # An MBR-like MountedDevices DeviceData: the disk signature and the
        # partition offset as 12 CP1252 characters, with the control bytes 0x00,
        # 0x01, 0x15 and 0xB5. A second value keeps the terminal NUL a REG_SZ has.
        device_data = "\u0000\u0001\u0015\u00b5\u0010\u0000\u0000\u0000\u001f\u0000\u0000\u0000"
        volume_name = "\\??\\USBSTOR#Disk&Ven_Google&Prod_UGoogle_Virtual#0001&0&0#{53f56307-b6bf-4082-87d5-98d774f3a76c}\u0000"
        plugin_content = {
            "DeviceName": "\\DosDevices\\R:",
            "DeviceData": device_data,
            "VolumeName": volume_name,
            "BatchKeyPath": "HKLM\\SYSTEM\\MountedDevices",
            "BatchValueName": "R:",
        }
        plugin_file = tmp_path / "mounted_devices.json"
        plugin_file.write_text(json.dumps(plugin_content, ensure_ascii=False), encoding="utf-8")
        event = {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "ValueType": "(plugin)",
            "ValueName": "Multiple",
            "PluginDetailFile": str(plugin_file),
            "KeyPath": "HKLM\\SYSTEM\\MountedDevices",
        }
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None

        details = json.loads(result["details"])  # strict: rejects an unescaped control character
        assert details["DeviceName"] == "\\DosDevices\\R:"
        assert details["DeviceData"] == device_data
        assert details["VolumeName"] == volume_name
        assert details.get("BatchKeyPath") is None
        assert details.get("BatchValueName") is None

        with sqlite3.connect(":memory:") as db:
            assert db.execute("SELECT json_valid(?)", (result["details"],)).fetchone()[0] == 1
            # json_extract compares the whole value, past the NUL (docs/design/10「registry_entries」), where this SQLite keeps a NUL
            # in a string it reads out of JSON; an older one (3.43.1, with Python 3.12.2 for Windows) cuts the string there.
            if db.execute("SELECT json_extract(?, '$') = ?", (json.dumps("a\x00b"), "a\x00b")).fetchone()[0]:
                assert db.execute("SELECT json_extract(?, '$.DeviceData') = ?", (result["details"], device_data)).fetchone()[0] == 1

    def test_plugin_detail_used_when_value_name_is_not_multiple(self, recmd_runner, mock_context, tmp_path):
        """ValueName is not part of the plugin condition.

        Plugins such as AppCompatCache/Services/ETW emit "(plugin)" rows whose
        ValueName is never "Multiple"; their PluginDetailFile must still be used.
        """
        plugin_file = tmp_path / "appcompat.json"
        plugin_file.write_text(
            json.dumps({"ProgramName": "notepad.exe", "BatchKeyPath": "HKLM\\SYSTEM\\Test"}, ensure_ascii=False),
            encoding="utf-8",
        )
        event = {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "ValueType": "(plugin)",
            "ValueName": "AppCompatCache",
            "PluginDetailFile": str(plugin_file),
            "KeyPath": "HKLM\\SYSTEM\\Test",
            "ValueData": "should_not_be_used",
        }
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        details = json.loads(result["details"])
        assert details.get("ProgramName") == "notepad.exe"
        assert details.get("ValueData") is None, "plugin detail must replace ValueData, not merge with it"
        assert details.get("BatchKeyPath") is None

    def test_plugin_detail_ignored_when_value_type_is_not_plugin(self, recmd_runner, mock_context, tmp_path):
        """PluginDetailFile alone is not enough: ValueType must be "(plugin)"."""
        plugin_file = tmp_path / "plugin.json"
        plugin_file.write_text(json.dumps({"ProgramName": "notepad.exe"}, ensure_ascii=False), encoding="utf-8")
        event = {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "ValueType": "RegSz",
            "PluginDetailFile": str(plugin_file),
            "ValueData": "plain_value",
        }
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        details = json.loads(result["details"])
        assert details["ValueData"] == "plain_value"
        assert details.get("ProgramName") is None
        assert result["value_type"] == "RegSz"

    def test_a_relative_plugin_detail_file_is_read_relative_to_the_directory_recmd_ran_in(self, recmd_runner, mock_context, tmp_path, monkeypatch):
        """RECmd reports ``PluginDetailFile`` as it was given ``--json`` (relative stays relative, with the timestamp directory in it), and it ran in
        the process's own directory: the file is opened as reported, with no second guess."""
        stamped = tmp_path / "raw" / "recmd" / "20260101000000"
        stamped.mkdir(parents=True)
        (stamped / "DFIRBatch_MountedDevices.json").write_text(
            json.dumps({"BatchKeyPath": "ROOT\\K", "DeviceData": "from the plugin file"}) + "\n", encoding="utf-8"
        )
        monkeypatch.chdir(tmp_path)
        event = {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "ValueType": "(plugin)",
            "ValueName": "Multiple",
            "KeyPath": "ROOT\\K",
            "ValueData": "from ValueData",
            "PluginDetailFile": "raw/recmd/20260101000000/DFIRBatch_MountedDevices.json",
        }

        result = recmd_runner._build_entry(event, mock_context)

        details = json.loads(result["details"])
        assert details["DeviceData"] == "from the plugin file"
        assert "ValueData" not in details

    def test_plugin_detail_missing_file_fallback(self, recmd_runner, mock_context):
        event = {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "ValueType": "(plugin)",
            "ValueName": "Multiple",
            "PluginDetailFile": "/nonexistent/plugin.json",
        }
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        # Fallback path uses default ValueData merging without batch info per schema
        details = json.loads(result["details"])
        assert "Deleted" not in details
        assert details.get("BatchKeyPath") is None
        assert details.get("BatchValueName") is None


# --- build_registry_entries_records tests ---


class TestBuildRegistryEntriesRecords:
    def test_build_multiple_records(self, recmd_runner, mock_context, sample_recmd_json):
        records = _build_records(recmd_runner, sample_recmd_json, mock_context)
        assert len(records) == 1
        record = records[0]
        assert record["_host_id"] == "host-01"
        assert record["_artifact_id"] == "art-001"
        assert record["hive_path"] == "C:\\Windows\\System32\\config\\SOFTWARE"
        assert record["hive_type"] == "HKLM_SOFTWARE"
        assert record["category"] == "Software Execution"
        assert record["sub_category"] == "Registry Value Modifications"
        assert record["key_path"] == "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run"
        assert record["value_name"] == "MyApp"
        assert record["comment"] is None
        details = json.loads(record["details"])
        assert details["ValueData"] == "C:\\Program Files\\MyApp\\app.exe"
        assert details["map_name"] == "Software Execution"
        # Events handed over directly carry no batch, which is then null and not guessed (10.3).
        assert record["batch"] is None
        assert "map_source" not in details
        assert details.get("BatchKeyPath") is None
        assert details.get("BatchValueName") is None
        # Deleted is a column, and so is the value type.
        assert record["is_deleted"] == 0
        assert "Deleted" not in details
        assert record["value_type"] == sample_recmd_json[0]["ValueType"]
        assert record["row_index"] == 0
        assert details["Recursive"] is True

    def test_records_without_a_timestamp_are_kept_and_counted(self, recmd_runner, mock_context):
        mock_context.warnings = []
        events = [
            {"LastWriteTimestamp": "2024-01-15 10:30:00"},
            {"LastWriteTimestamp": None},
            {"LastWriteTimestamp": ""},
        ]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 3
        assert [_times(record) == [] for record in records] == [False, True, True]
        unparsed = [warning for warning in mock_context.warnings if warning.startswith("W_RECMD_TIMESTAMP_UNPARSED")]
        assert len(unparsed) == 1
        assert "count=2" in unparsed[0]

    def test_a_value_name_recmd_could_not_read_is_stored_as_null_and_counted(self, recmd_runner, mock_context):
        """RECmd writes "(Unable to determine name)" for a non-ASCII value name; that is not a name (ADR-0044)."""
        mock_context.warnings = []
        base = {"LastWriteTimestamp": "2024-01-15 10:30:00", "HivePath": "C:\\NTUSER.DAT", "KeyPath": "ROOT\\日本語キー", "ValueType": "RegSz"}
        events = [
            {**base, "ValueName": "(Unable to determine name)", "ValueData": "データ"},
            {**base, "ValueName": "(Unable to determine name)", "ValueData": "別のデータ"},
            {**base, "ValueName": "Readable", "ValueData": "x"},
            {**base, "ValueData": "no name at all"},  # no ValueName: the empty string, as before
        ]

        records = _build_records(recmd_runner, events, mock_context)

        assert [record["value_name"] for record in records] == [None, None, "Readable", ""]
        assert [json.loads(record["details"])["ValueData"] for record in records[:2]] == ["データ", "別のデータ"]  # the evidence is kept
        unreadable = [warning for warning in mock_context.warnings if warning.startswith("W_RECMD_VALUE_NAME_UNREADABLE")]
        assert len(unreadable) == 1
        assert "count=2" in unreadable[0]
        assert f"capability={mock_context.capability}" in unreadable[0]

    def test_a_plugin_row_with_an_unreadable_value_name_keeps_its_plugin_detail(self, recmd_runner, mock_context, tmp_path):
        mock_context.warnings = []
        plugin_file = tmp_path / "plugin.json"
        plugin_file.write_text(json.dumps({"DriverDesc": "Adapter One"}), encoding="utf-8")
        events = [
            {
                "LastWriteTimestamp": "2024-01-15 10:30:00",
                "ValueType": "(plugin)",
                "PluginDetailFile": str(plugin_file),
                "HivePath": "C:\\SOFTWARE",
                "KeyPath": "ROOT\\K",
                "ValueName": "(Unable to determine name)",
            }
        ]

        [record] = _build_records(recmd_runner, events, mock_context)

        assert record["value_name"] is None
        assert record["row_index"] == 0
        assert json.loads(record["details"])["DriverDesc"] == "Adapter One"
        assert any(warning.startswith("W_RECMD_VALUE_NAME_UNREADABLE") and "count=1" in warning for warning in mock_context.warnings)

    def test_several_unreadable_value_names_under_one_key_are_all_stored(self, recmd_runner, tmp_path):
        """A NULL value_name is distinct in the UNIQUE index, so rows of one key are not collapsed and nothing is reported as a duplicate."""
        context = RunContext(
            host_id="host-01",
            artifact_id="art-001",
            artifact_type=ArtifactType.REGISTRY_DIR,
            capability="registry_entries",
            output_dir=tmp_path,
        )
        base = {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "HivePath": "C:\\NTUSER.DAT",
            "KeyPath": "ROOT\\K",
            "ValueType": "RegSz",
            "ValueName": "(Unable to determine name)",
        }
        records = _build_records(recmd_runner, [{**base, "ValueData": f"data {n}"} for n in range(3)], context)

        merged = _merge(recmd_runner, tmp_path / "normalized.sqlite", records, context)

        assert len(merged) == 3
        assert not [warning for warning in context.warnings if "W_STORE_DUPLICATE_RECORDS" in warning], context.warnings

    def test_plugin_detail_jsonl_line_mapping_same_file(self, recmd_runner, mock_context, tmp_path):
        plugin_file = tmp_path / "userassist.json"
        plugin_lines = [
            {
                "ProgramName": "prog-A",
                "RunCounter": 1,
                "BatchKeyPath": "HKCU\\A",
                "BatchValueName": "ValA",
            },
            {
                "ProgramName": "prog-B",
                "RunCounter": 2,
                "BatchKeyPath": "HKCU\\B",
                "BatchValueName": "ValB",
            },
            {
                "ProgramName": "prog-C",
                "RunCounter": 3,
                "BatchKeyPath": "HKCU\\C",
                "BatchValueName": "ValC",
            },
        ]
        plugin_file.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in plugin_lines), encoding="utf-8")

        # Mixed ValueNames: every "(plugin)" row consumes one line regardless of ValueName,
        # so filtering on ValueName == "Multiple" would misalign the cursor.
        events = [
            {
                "LastWriteTimestamp": "2024-01-15 10:30:00",
                "ValueType": "(plugin)",
                "ValueName": "Multiple",
                "PluginDetailFile": str(plugin_file),
                "KeyPath": "HKCU\\A",
            },
            {
                "LastWriteTimestamp": "2024-01-15 10:31:00",
                "ValueType": "(plugin)",
                "ValueName": "HRZR_PGYFRFFVBA",
                "PluginDetailFile": str(plugin_file),
                "KeyPath": "HKCU\\B",
            },
            {
                "LastWriteTimestamp": "2024-01-15 10:32:00",
                "ValueType": "(plugin)",
                "ValueName": "",
                "PluginDetailFile": str(plugin_file),
                "KeyPath": "HKCU\\C",
            },
        ]

        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 3

        details_0 = json.loads(records[0]["details"])
        details_1 = json.loads(records[1]["details"])
        details_2 = json.loads(records[2]["details"])

        assert details_0["ProgramName"] == "prog-A"
        assert details_1["ProgramName"] == "prog-B"
        assert details_2["ProgramName"] == "prog-C"

        assert details_0.get("BatchKeyPath") is None
        assert details_1.get("BatchKeyPath") is None
        assert details_2.get("BatchKeyPath") is None
        assert details_0.get("BatchValueName") is None
        assert details_1.get("BatchValueName") is None
        assert details_2.get("BatchValueName") is None

        assert details_0["map_name"] == "unknown"
        assert details_1["map_name"] == "unknown"
        assert details_2["map_name"] == "unknown"

    def test_plugin_detail_jsonl_line_mapping_multiple_files(self, recmd_runner, mock_context, tmp_path):
        plugin_file_a = tmp_path / "plugin-a.json"
        plugin_file_b = tmp_path / "plugin-b.json"
        plugin_file_a.write_text(
            "\n".join(
                [
                    json.dumps({"ProgramName": "A-1", "BatchKeyPath": "HKCU\\A1", "BatchValueName": "A1"}),
                    json.dumps({"ProgramName": "A-2", "BatchKeyPath": "HKCU\\A2", "BatchValueName": "A2"}),
                ],
            ),
            encoding="utf-8",
        )
        plugin_file_b.write_text(
            "\n".join(
                [
                    json.dumps({"ProgramName": "B-1", "BatchKeyPath": "HKCU\\B1", "BatchValueName": "B1"}),
                    json.dumps({"ProgramName": "B-2", "BatchKeyPath": "HKCU\\B2", "BatchValueName": "B2"}),
                ],
            ),
            encoding="utf-8",
        )

        events = [
            {
                "LastWriteTimestamp": "2024-01-15 10:30:00",
                "ValueType": "(plugin)",
                "ValueName": "Multiple",
                "PluginDetailFile": str(plugin_file_a),
                "KeyPath": "HKCU\\A1",
            },
            {
                "LastWriteTimestamp": "2024-01-15 10:31:00",
                "ValueType": "(plugin)",
                "ValueName": "AppCompatCache",
                "PluginDetailFile": str(plugin_file_b),
                "KeyPath": "HKCU\\B1",
            },
            {
                "LastWriteTimestamp": "2024-01-15 10:32:00",
                "ValueType": "(plugin)",
                "ValueName": "Multiple",
                "PluginDetailFile": str(plugin_file_a),
                "KeyPath": "HKCU\\A2",
            },
            {
                "LastWriteTimestamp": "2024-01-15 10:33:00",
                "ValueType": "(plugin)",
                "ValueName": "AppCompatCache",
                "PluginDetailFile": str(plugin_file_b),
                "KeyPath": "HKCU\\B2",
            },
        ]

        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 4

        details_0 = json.loads(records[0]["details"])
        details_1 = json.loads(records[1]["details"])
        details_2 = json.loads(records[2]["details"])
        details_3 = json.loads(records[3]["details"])

        assert details_0["ProgramName"] == "A-1"
        assert details_1["ProgramName"] == "B-1"
        assert details_2["ProgramName"] == "A-2"
        assert details_3["ProgramName"] == "B-2"

        assert details_0.get("BatchKeyPath") is None
        assert details_1.get("BatchKeyPath") is None
        assert details_2.get("BatchKeyPath") is None
        assert details_3.get("BatchKeyPath") is None


# --- recmd.maps category translation tests ---


class TestCategoryTranslation:
    def test_matched_category_is_translated(self, recmd_runner, mock_context):
        mock_context.runner_config = _recmd_config(maps=[{"name": "Program Execution", "category": "execution"}])
        events = [{"LastWriteTimestamp": "2024-01-15 10:30:00", "Category": "Program Execution"}]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 1
        assert records[0]["category"] == "execution"

    def test_unmatched_category_stored_as_unknown_sentinel(self, recmd_runner, mock_context):
        mock_context.runner_config = _recmd_config(maps=[{"name": "Program Execution", "category": "execution"}])
        mock_context.warnings = []
        events = [{"LastWriteTimestamp": "2024-01-15 10:30:00", "Category": "Something Else"}]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 1
        assert records[0]["category"] == "unknown"
        assert any(
            "W_RECMD_UNKNOWN_CATEGORY" in warning and "name=Something Else" in warning and "count=1" in warning for warning in mock_context.warnings
        )

    def test_unmatched_category_warning_aggregates_count_per_name(self, recmd_runner, mock_context):
        mock_context.runner_config = _recmd_config(maps=[{"name": "Program Execution", "category": "execution"}])
        mock_context.warnings = []
        events = [
            {"LastWriteTimestamp": "2024-01-15 10:30:00", "Category": "Something Else"},
            {"LastWriteTimestamp": "2024-01-15 10:31:00", "Category": "Something Else"},
        ]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 2
        assert all(record["category"] == "unknown" for record in records)
        unknown_warnings = [warning for warning in mock_context.warnings if "W_RECMD_UNKNOWN_CATEGORY" in warning]
        assert len(unknown_warnings) == 1
        assert "name=Something Else" in unknown_warnings[0]
        assert "count=2" in unknown_warnings[0]

    def test_no_runner_config_preserves_raw_passthrough(self, recmd_runner, mock_context):
        # No runner_config wired (matches pre-existing behavior, e.g. tests/tasks
        # constructed without scheduler-side config injection).
        events = [{"LastWriteTimestamp": "2024-01-15 10:30:00", "Category": "Program Execution"}]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 1
        assert records[0]["category"] == "Program Execution"


# --- recmd.include_categories filtering tests ---


class TestIncludeCategoriesFiltering:
    def test_included_category_is_kept(self, recmd_runner, mock_context):
        mock_context.runner_config = _recmd_config(
            maps=[{"name": "Program Execution", "category": "execution"}],
            include_categories=["execution"],
        )
        events = [{"LastWriteTimestamp": "2024-01-15 10:30:00", "Category": "Program Execution"}]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 1
        assert records[0]["category"] == "execution"

    def test_excluded_category_is_dropped_silently(self, recmd_runner, mock_context):
        mock_context.runner_config = _recmd_config(
            maps=[
                {"name": "Program Execution", "category": "execution"},
                {"name": "Autoruns", "category": "persistence"},
            ],
            include_categories=["execution"],
        )
        mock_context.warnings = []
        events = [
            {"LastWriteTimestamp": "2024-01-15 10:30:00", "Category": "Program Execution"},
            {"LastWriteTimestamp": "2024-01-15 10:31:00", "Category": "Autoruns"},
        ]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 1
        assert records[0]["category"] == "execution"
        # Exclusion is silent: no warning recorded for the filtered-out record.
        assert mock_context.warnings == []

    def test_unknown_category_is_kept_even_when_not_in_include_categories(self, recmd_runner, mock_context):
        mock_context.runner_config = _recmd_config(
            maps=[{"name": "Program Execution", "category": "execution"}],
            include_categories=["execution"],
        )
        mock_context.warnings = []
        events = [{"LastWriteTimestamp": "2024-01-15 10:30:00", "Category": "Something Unmapped"}]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 1
        assert records[0]["category"] == "unknown"

    def test_no_include_categories_keeps_all_records(self, recmd_runner, mock_context):
        mock_context.runner_config = _recmd_config(maps=[{"name": "Program Execution", "category": "execution"}])
        events = [
            {"LastWriteTimestamp": "2024-01-15 10:30:00", "Category": "Program Execution"},
            {"LastWriteTimestamp": "2024-01-15 10:31:00", "Category": "Autoruns"},
        ]
        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 2


@pytest.fixture
def mock_popen(monkeypatch):
    mock = MagicMock()
    patch_subprocess(monkeypatch, tool_exec, "Popen", mock)
    return mock


# --- Command arguments test ---


class TestCommandArguments:
    def test_recmd_command_arguments(self, mock_popen, tmp_path):
        recmd_path = tmp_path / "recmd" / "RECmd.exe"
        recmd_path.parent.mkdir(parents=True, exist_ok=True)
        recmd_path.touch()

        batch_file = recmd_path.parent / "BatchExamples" / "DFIRBatch.reb"
        batch_file.parent.mkdir(parents=True, exist_ok=True)
        batch_file.touch()

        registry_dir = tmp_path / "registry"
        registry_dir.mkdir(parents=True, exist_ok=True)

        output_dir = tmp_path / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "DFIRBatch.json").touch()

        # Capture expected argument values immediately after Path creation
        # so comparisons use identical string values passed to subprocess
        exp_registry_dir = str(registry_dir)
        exp_json_dir = str(output_dir)

        mock_popen.return_value = FakeProcess([], (0, "", ""))

        run_recmd_on_registry_input(
            recmd_path=recmd_path,
            registry_input=registry_dir,
            output_dir=output_dir,
        )

        args = mock_popen.call_args
        command = args[0][0]

        assert any("DFIRBatch.reb" in str(arg) for arg in command)
        assert "-d" in command
        assert "--json" in command
        assert "--mp" not in command
        assert command[command.index("--dt") + 1] == "yyyy-MM-dd HH':'mm':'ss.fffffffK"
        # --debug logs which hives were parsed; --dedupe would drop a copy's rows
        # (docs/design/08「RECmdが解析しなかったハイブ」).
        assert "--debug" in command
        assert "--dedupe" not in command

        expected_index = command.index("-d")
        assert command[expected_index + 1] == exp_registry_dir

        json_index = command.index("--json")
        assert command[json_index + 1] == exp_json_dir
        # The output file is named after the batch, so a multi-batch run keeps each
        # batch's rows separately reviewable.
        jsonf_index = command.index("--jsonf")
        assert command[jsonf_index + 1] == "DFIRBatch.json"

    def test_recmd_command_uses_configured_batch_filename(self, mock_popen, tmp_path):
        recmd_path = tmp_path / "recmd" / "RECmd.exe"
        recmd_path.parent.mkdir(parents=True, exist_ok=True)
        recmd_path.touch()

        batch_file = recmd_path.parent / "BatchExamples" / "CustomBatch.reb"
        batch_file.parent.mkdir(parents=True, exist_ok=True)
        batch_file.touch()

        registry_dir = tmp_path / "registry"
        registry_dir.mkdir(parents=True, exist_ok=True)

        output_dir = tmp_path / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "CustomBatch.json").touch()

        mock_popen.return_value = FakeProcess([], (0, "", ""))

        run_recmd_on_registry_input(
            recmd_path=recmd_path,
            registry_input=registry_dir,
            output_dir=output_dir,
            batch_filenames=["CustomBatch.reb"],
        )

        command = mock_popen.call_args[0][0]
        bn_index = command.index("--bn")
        assert command[bn_index + 1] == str(batch_file)

    def test_recmd_command_batch_not_found_uses_configured_name_in_error(self, mock_popen, tmp_path):
        recmd_path = tmp_path / "recmd" / "RECmd.exe"
        recmd_path.parent.mkdir(parents=True, exist_ok=True)
        recmd_path.touch()
        # Deliberately do not create BatchExamples/CustomBatch.reb

        registry_dir = tmp_path / "registry"
        registry_dir.mkdir(parents=True, exist_ok=True)

        output_dir = tmp_path / "output"
        output_dir.mkdir(parents=True, exist_ok=True)

        with pytest.raises(FileNotFoundError, match="E_BATCH_NOT_FOUND: CustomBatch.reb"):
            run_recmd_on_registry_input(
                recmd_path=recmd_path,
                registry_input=registry_dir,
                output_dir=output_dir,
                batch_filenames=["CustomBatch.reb"],
                batch_dir=tmp_path / "no-repo-batches",
            )


# --- Tool error handling tests ---


class TestErrorHandling:
    def test_tool_not_found_raises_file_not_found(self, mock_popen, tmp_path):
        missing_recmd = tmp_path / "missing" / "RECmd.exe"
        registry_dir = tmp_path / "registry"
        registry_dir.mkdir(parents=True, exist_ok=True)
        output_dir = tmp_path / "output"
        output_dir.mkdir(parents=True, exist_ok=True)

        with pytest.raises(FileNotFoundError, match="E_TOOL_NOT_FOUND"):
            run_recmd_on_registry_input(recmd_path=missing_recmd, registry_input=registry_dir, output_dir=output_dir)

    def test_tool_exec_failure_raises_runtime_error(self, mock_popen, tmp_path):
        recmd_path = tmp_path / "recmd" / "RECmd.exe"
        recmd_path.parent.mkdir(parents=True, exist_ok=True)
        recmd_path.touch()

        batch_file = recmd_path.parent / "BatchExamples" / "DFIRBatch.reb"
        batch_file.parent.mkdir(parents=True, exist_ok=True)
        batch_file.touch()

        registry_dir = tmp_path / "registry"
        registry_dir.mkdir(parents=True, exist_ok=True)

        output_dir = tmp_path / "output"
        output_dir.mkdir(parents=True, exist_ok=True)

        # Exit code 1 is a partial result (EZX-004 keeps every other code a failure).
        mock_popen.return_value = FakeProcess([], (2, None, b"Access denied"))

        with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
            run_recmd_on_registry_input(recmd_path=recmd_path, registry_input=registry_dir, output_dir=output_dir)

    def test_batch_that_matched_nothing_is_reported_not_raised(self, monkeypatch, tmp_path):
        """RECmd exits 0 and writes no file at all when a batch matches no key.

        Measured against RECmd 3.0 on the sample hives. A narrowly scoped batch
        finding nothing is a normal outcome, so the decision of whether that fails
        the task belongs to the caller, which can see the other batches.
        """
        recmd_path = tmp_path / "recmd" / "RECmd.exe"
        recmd_path.parent.mkdir(parents=True, exist_ok=True)
        recmd_path.touch()

        batch_file = recmd_path.parent / "BatchExamples" / "DFIRBatch.reb"
        batch_file.parent.mkdir(parents=True, exist_ok=True)
        batch_file.touch()

        registry_dir = tmp_path / "registry"
        registry_dir.mkdir(parents=True, exist_ok=True)

        output_dir = tmp_path / "output"
        # Do NOT create the output file: RECmd writes none when nothing matched.

        def _recmd(_command: list[str], stdout: IO[bytes]) -> tuple[int, None, bytes]:
            stdout.write(b"[2026-09-26 05:54:44.0700128 INF] Found 0 key/value pairs across 1 file\n")
            return 0, None, b""

        patch_tool_launch(monkeypatch, _recmd)

        runs = run_recmd_on_registry_input(recmd_path=recmd_path, registry_input=registry_dir, output_dir=output_dir)

        assert [run.batch for run in runs] == ["DFIRBatch.reb"]
        assert runs[0].output_path is None
        assert runs[0].log_path == output_dir / "DFIRBatch.log"
        assert "Found 0 key/value pairs" in runs[0].log_path.read_text(encoding="utf-8")

    def test_a_failed_run_names_its_log_and_quotes_its_errors(self, monkeypatch, tmp_path):
        """RECmd reports its errors on stdout, which is streamed to the log, not stderr.

        A failed task lists no raw output, so the failure itself has to lead to the log.
        """
        recmd_path = tmp_path / "recmd" / "RECmd.exe"
        recmd_path.parent.mkdir(parents=True, exist_ok=True)
        recmd_path.touch()
        batch_file = recmd_path.parent / "BatchExamples" / "DFIRBatch.reb"
        batch_file.parent.mkdir(parents=True, exist_ok=True)
        batch_file.touch()
        registry_dir = tmp_path / "registry"
        registry_dir.mkdir()
        output_dir = tmp_path / "output"

        def _recmd(_command: list[str], stdout: IO[bytes]) -> tuple[int, None, bytes]:
            stdout.write(b"[2026-09-26 05:54:44.0700128 INF] Total hives found: 1\n")
            stdout.write(b"[2026-09-26 05:54:44.0700128 ERR] There was an error: input unreadable\n")
            stdout.write(b"   at RECmd.Program.DoWork()\n")
            return 2, None, b""

        patch_tool_launch(monkeypatch, _recmd)

        with pytest.raises(RuntimeError) as failure:
            run_recmd_on_registry_input(recmd_path=recmd_path, registry_input=registry_dir, output_dir=output_dir)

        assert str(failure.value) == (
            f"E_TOOL_EXEC_FAILED: recmd exited with code 2: unknown error; "
            f"RECmd log: {output_dir / 'DFIRBatch.log'} (There was an error: input unreadable)"
        )


# --- Single hive input tests ---


class TestSingleHiveInput:
    """registry_hive is a registry_entries input alongside registry_dir (design ch.8)."""

    def test_single_hive_is_passed_with_dash_f(self, mock_popen, tmp_path):
        recmd_path = tmp_path / "recmd" / "RECmd.exe"
        recmd_path.parent.mkdir(parents=True, exist_ok=True)
        recmd_path.touch()

        batch_file = recmd_path.parent / "BatchExamples" / "DFIRBatch.reb"
        batch_file.parent.mkdir(parents=True, exist_ok=True)
        batch_file.touch()

        hive = tmp_path / "SYSTEM"
        hive.write_bytes(b"regf")

        output_dir = tmp_path / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "DFIRBatch.json").touch()

        mock_popen.return_value = FakeProcess([], (0, "", ""))

        run_recmd_on_registry_input(recmd_path=recmd_path, registry_input=hive, output_dir=output_dir)

        command = mock_popen.call_args[0][0]
        assert "-f" in command
        assert "-d" not in command
        assert command[command.index("-f") + 1] == str(hive)

    def test_missing_input_raises_input_not_found(self, mock_popen, tmp_path):
        recmd_path = tmp_path / "recmd" / "RECmd.exe"
        recmd_path.parent.mkdir(parents=True, exist_ok=True)
        recmd_path.touch()

        output_dir = tmp_path / "output"
        output_dir.mkdir(parents=True, exist_ok=True)

        with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
            run_recmd_on_registry_input(
                recmd_path=recmd_path,
                registry_input=tmp_path / "absent" / "SYSTEM",
                output_dir=output_dir,
            )

    def test_registry_hive_passes_the_artifact_type_gate(self, recmd_runner, tmp_path):
        """A registry_hive context must reach _run rather than be rejected up front.

        Before RECmdRunner declared the type, this combination produced a task that
        could only fail, even though config.yaml lists registry_hive as an input of
        registry_entries.
        """
        ctx = MagicMock(spec=RunContext)
        ctx.artifact_type = ArtifactType.REGISTRY_HIVE
        ctx.capability = "registry_entries"

        # The tool path is absent, so execution stops at require_tool -- which is
        # already past the supported_artifact_types check that used to reject this.
        with pytest.raises(FileNotFoundError, match="E_TOOL_NOT_FOUND"):
            recmd_runner.run(context=ctx, tool_path=tmp_path / "missing.exe", artifact_path=tmp_path)


# --- Dispatch table registration test ---


class TestDispatchTableRegistration:
    def test_recmd_runner_in_dispatch_table(self):
        from atoami.runners.catalog import RUNNER_DISPATCH_TABLE

        dispatcher_key = "atoami.runners.registry.recmd.RECmdRunner"
        assert dispatcher_key in RUNNER_DISPATCH_TABLE, f"Expected {dispatcher_key} in RUNNER_DISPATCH_TABLE"

        spec = RUNNER_DISPATCH_TABLE[dispatcher_key]
        assert spec.required_tool_key == "recmd"
        assert "recmd" in spec.missing_tool_error.lower() or "REC CMD" in spec.missing_tool_error.upper() or "RECmd" in spec.missing_tool_error
        assert "raw/recmd" in spec.raw_output_paths

    def test_get_required_tools_for_recmd(self):
        from atoami.core.scheduler import (
            get_required_tools_for_runners,
        )

        runner_set = {"atoami.runners.registry.recmd.RECmdRunner"}
        required = get_required_tools_for_runners(runner_set)

        assert "recmd" in required


# --- run method routing tests ---


class TestRunMethodRouting:
    def test_unsupported_artifact_type_raises_value_error(self, recmd_runner, mock_context):
        from atoami.runners.base import RunContext as BaseRunContext

        # Create a proper RunContext with PREFETCH_DIR artifact type
        ctx = MagicMock(spec=BaseRunContext)
        ctx.artifact_type = ArtifactType.PREFETCH_DIR
        ctx.capability = "registry_entries"

        with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
            recmd_runner.run(context=ctx, tool_path=Path("/fake"), artifact_path=Path("/fake"))

    @patch("atoami.runners.registry.recmd.run_recmd_on_registry_input")
    def test_a_directory_of_unreadable_hives_fails_before_recmd_runs(self, mock_run, recmd_runner, mock_context, tmp_path):
        """RECmd aborts every dirty hive whose logs are absent, and still exits 0.

        The batches would then all come back empty and the task would fail as
        E_TOOL_OUTPUT_MISSING, naming the tool rather than the missing logs (14章).
        """
        mock_context.warnings = []
        registry_dir = tmp_path / "registry_dir"
        registry_dir.mkdir()
        for name in ("SYSTEM", "SOFTWARE"):
            (registry_dir / name).write_bytes(b"regf" + struct.pack("<II", 42, 41) + bytes(500))

        with pytest.raises(ValueError, match="E_INPUT_DIRTY_HIVE_NO_LOGS"):
            recmd_runner.run_from_registry_input(context=mock_context, recmd_path=tmp_path / "RECmd.exe", registry_input=registry_dir)

        mock_run.assert_not_called()
        assert len(mock_context.warnings) == 2


# --- UTC timestamp normalization tests ---


class TestUtcNormalization:
    def test_datetime_with_timezone_preserved(self, recmd_runner, mock_context):
        event = {"LastWriteTimestamp": "2024-01-15 10:30:00+00:00"}
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        assert _times(result)[0][1].endswith("Z")

    def test_datetime_without_tz_converted_to_utc(self, recmd_runner, mock_context):
        event = {"LastWriteTimestamp": "2024-01-15 10:30:00"}
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        assert ".000000Z" in _times(result)[0][1]

    def test_subsecond_precision_preserved(self, recmd_runner, mock_context):
        event = {"LastWriteTimestamp": "2024-01-15 10:30:00.123456"}
        result = recmd_runner._build_entry(event, mock_context)
        assert result is not None
        assert ".123456Z" in _times(result)[0][1]


# --- SQLite normalized storage tests ---


class TestSqliteStorage:
    def test_the_pattern_b_tables_are_the_declared_ones(self, recmd_runner, tmp_path):
        from atoami.runners.schema import CHILD_TABLE_SPECS

        spec = CHILD_TABLE_SPECS["registry_entries"]
        conn = sqlite3.connect(str(tmp_path / "normalized.sqlite"))
        try:
            recmd_runner._ensure_tables(conn, spec)  # noqa: SLF001
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            parent_columns = {row[1] for row in conn.execute("PRAGMA table_info(registry_items)")}
            child_columns = {row[1] for row in conn.execute("PRAGMA table_info(records)")}
        finally:
            conn.close()

        assert {"registry_items", "records"} <= tables
        assert {"hive_path", "batch", "row_index", "category", "key_path", "details"} <= parent_columns
        assert "timestamp" not in parent_columns
        assert {"registry_item_id", "timestamp", "timestamp_unix_ms", "time_kind"} <= child_columns


# --- Duplicate removal tests ---


class TestDuplicateRemoval:
    def _make_record(
        self,
        recmd_runner,
        hive_path: str,
        key_path: str,
        value_name: str,
        timestamp: str = "2024-01-15T10:30:00.000000Z",
        comment: str | None = None,
        details: str = "{}",
    ) -> dict[str, Any]:
        return {
            "_host_id": "host-01",
            "_artifact_id": "art-001",
            "_source": recmd_runner.source_name,
            "events": [(None, timestamp, "key_last_write_timestamp")],
            "hive_path": hive_path,
            "key_path": key_path,
            "value_name": value_name,
            "action": None,
            "comment": comment,
            "details": details,
            "hive_type": "",
            "category": "TestCategory",
            "sub_category": "SubTest",
            "_partition": "2024-01-15",
        }

    def test_duplicate_records_merged_by_unique_keys(self, recmd_runner, mock_context, tmp_path):
        db_path = tmp_path / "normalized.sqlite"

        first_record = self._make_record(
            recmd_runner,
            "HKLM\\SOFTWARE\\Test",
            "TestKey",
            "Val1",
            comment="first comment",
            details='{"val": 1}',
        )
        second_record = self._make_record(
            recmd_runner,
            "HKLM\\SOFTWARE\\Test",
            "TestKey",
            "Val1",
            comment="duplicate comment",
            details='{"val": 2}',
        )

        merged = _merge(recmd_runner, db_path, [first_record])
        assert len(merged) == 1
        # Second merge replaces the duplicate (INSERT OR REPLACE)
        merged = _merge(recmd_runner, db_path, [second_record])
        assert len(merged) == 1
        assert merged[0]["comment"] == "duplicate comment"

    def test_rows_from_different_batch_maps_are_kept(self, recmd_runner, tmp_path):
        """One registry value matched by two DFIRBatch maps stays two rows.

        RECmd emits one row per map hit, so the rows share hive/key/value/timestamp and
        differ only in the map they came from (docs/design/10-normalized-schema.md).
        """
        db_path = tmp_path / "normalized.sqlite"
        context = RunContext(
            host_id="host-01",
            artifact_id="art-001",
            artifact_type=ArtifactType.REGISTRY_DIR,
            capability="registry_entries",
            output_dir=tmp_path,
        )

        webcam = self._make_record(
            recmd_runner,
            "C:\\hives\\SOFTWARE",
            "ROOT\\...\\ConsentStore\\webcam\\NonPackaged\\svchost.exe",
            "LastUsedTimeStart",
            comment="Displays the timestamp of when a webcam started being used",
        )
        webcam["category"], webcam["sub_category"] = "Devices", "Webcam"
        consent = {**webcam, "category": "User Activity", "sub_category": "ConsentStore (Global)"}

        merged = _merge(recmd_runner, db_path, [webcam, consent], context)

        assert {str(record["sub_category"]) for record in merged} == {"Webcam", "ConsentStore (Global)"}
        assert context.warnings == []

    def test_a_null_batch_is_not_reported_as_duplicate(self, recmd_runner, tmp_path):
        """A repeated key holding NULL is kept by SQLite, so it must not warn.

        ``batch`` is NULL on a row whose batch is unknown and SQLite treats
        NULLs in a UNIQUE index as distinct, so no row is replaced
        (docs/design/08-runner-contract.md).
        """
        db_path = tmp_path / "normalized.sqlite"
        context = RunContext(
            host_id="host-01",
            artifact_id="art-001",
            artifact_type=ArtifactType.REGISTRY_DIR,
            capability="registry_entries",
            output_dir=tmp_path,
        )
        record = self._make_record(recmd_runner, "C:\\hives\\SOFTWARE", "TestKey", "Val1")

        merged = _merge(recmd_runner, db_path, [record, dict(record)], context)

        assert len(merged) == 2
        assert context.warnings == []

    def test_different_value_names_are_not_deduplicated(self, recmd_runner, mock_context, tmp_path):
        db_path = tmp_path / "normalized.sqlite"

        first_record = self._make_record(
            recmd_runner,
            "HKLM\\SOFTWARE\\Test",
            "TestKey",
            "Val1",
        )
        second_record = self._make_record(
            recmd_runner,
            "HKLM\\SOFTWARE\\Test",
            "TestKey",
            "Val2",
        )

        merged = _merge(recmd_runner, db_path, [first_record, second_record])
        assert len(merged) == 2

    def test_no_duplicates_preserves_order(self, recmd_runner, mock_context, tmp_path):
        db_path = tmp_path / "normalized.sqlite"

        records = [
            self._make_record(
                recmd_runner,
                f"HKLM\\SOFTWARE\\Test{hour}",
                "TestKey",
                "Val1",
                timestamp=f"2024-01-15T{hour:02d}:30:00.000000Z",
            )
            for hour in range(3)
        ]

        merged = _merge(recmd_runner, db_path, records)
        assert len(merged) == 3
        assert merged[0]["hive_path"] == "HKLM\\SOFTWARE\\Test0"
        assert merged[1]["hive_path"] == "HKLM\\SOFTWARE\\Test1"
        assert merged[2]["hive_path"] == "HKLM\\SOFTWARE\\Test2"


# --- JSON export compatibility test ---


class TestJsonExport:
    def _make_record(self, recmd_runner, hive_path, key_path, value_name):
        return {
            "_host_id": "host-01",
            "_artifact_id": "art-001",
            "_source": recmd_runner.source_name,
            "events": [(None, "2024-01-15T10:30:00.000000Z", "key_last_write_timestamp")],
            "hive_path": hive_path,
            "key_path": key_path,
            "value_name": value_name,
            "action": None,
            "comment": None,
            "details": "{}",
            "hive_type": "",
            "category": "TestCategory",
            "sub_category": "SubTest",
            "_partition": "2024-01-15",
        }

    def test_json_export_saves_sorted_records(self, recmd_runner, mock_context, tmp_path):
        db_path = tmp_path / "normalized.sqlite"
        json_path = tmp_path / "json_export.json"

        record = self._make_record(
            recmd_runner,
            "HKLM\\SOFTWARE\\Test",
            "TestKey",
            "Val1",
        )

        _merge(recmd_runner, db_path, [record])
        recmd_runner.export_db_to_json(db_path, json_path)

        exported = json.loads(json_path.read_text(encoding="utf-8"))
        assert isinstance(exported, list)
        assert len(exported) == 1
        assert exported[0]["hive_path"] == "HKLM\\SOFTWARE\\Test"


# --- row_index tests ---


class TestRowIndex:
    def test_row_index_counts_the_rows_of_a_hive_from_zero(self, recmd_runner, mock_context, tmp_path):
        """Rows of one hive and batch are numbered from 0 in output order; each plugin row takes the next line of its plugin file."""
        plugin_file = tmp_path / "network_adapter.json"
        plugin_entries = [
            {"DeviceInstanceid": "PCI\\VEN_1234&DEV_0001", "DriverDesc": "Adapter One"},
            {"DeviceInstanceid": "PCI\\VEN_1234&DEV_0002", "DriverDesc": "Adapter Two"},
            {"DeviceInstanceid": "PCI\\VEN_1234&DEV_0003", "DriverDesc": "Adapter Three"},
        ]
        plugin_file.write_text(
            "\n".join(json.dumps(entry, ensure_ascii=False) for entry in plugin_entries),
            encoding="utf-8",
        )

        events = [
            {
                "LastWriteTimestamp": "2024-01-15 10:30:00",
                "ValueType": "(plugin)",
                "PluginDetailFile": str(plugin_file),
                "HivePath": "C:\\Windows\\System32\\config\\SOFTWARE",
                "HiveType": "HKLM_SOFTWARE",
                "KeyPath": "HKLM\\SYSTEM\\CurrentControlSet\\Enum\\PCI",
                "ValueName": "Network Adapters",
            },
            {
                "LastWriteTimestamp": "2024-01-15 10:30:00",
                "ValueType": "(plugin)",
                "PluginDetailFile": str(plugin_file),
                "HivePath": "C:\\Windows\\System32\\config\\SOFTWARE",
                "HiveType": "HKLM_SOFTWARE",
                "KeyPath": "HKLM\\SYSTEM\\CurrentControlSet\\Enum\\PCI",
                "ValueName": "Network Adapters",
            },
            {
                "LastWriteTimestamp": "2024-01-15 10:30:00",
                "ValueType": "(plugin)",
                "PluginDetailFile": str(plugin_file),
                "HivePath": "C:\\Windows\\System32\\config\\SOFTWARE",
                "HiveType": "HKLM_SOFTWARE",
                "KeyPath": "HKLM\\SYSTEM\\CurrentControlSet\\Enum\\PCI",
                "ValueName": "Network Adapters",
            },
        ]

        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == 3

        indices = [record["row_index"] for record in records]
        assert indices == [0, 1, 2], f"Expected [0, 1, 2], got {indices}"

        # Verify different details match each index
        details_0 = json.loads(records[0]["details"])
        details_1 = json.loads(records[1]["details"])
        details_2 = json.loads(records[2]["details"])
        assert details_0["DeviceInstanceid"] == "PCI\\VEN_1234&DEV_0001"
        assert details_1["DeviceInstanceid"] == "PCI\\VEN_1234&DEV_0002"
        assert details_2["DeviceInstanceid"] == "PCI\\VEN_1234&DEV_0003"

    def test_row_index_does_not_depend_on_the_order_hives_were_processed(self, recmd_runner, mock_context, tmp_path):
        """RECmd enumerates hives in parallel, so a plugin fed by two hives gets their lines
        in either order; each row keeps the same row_index either way (ADR-0035, ADR-0138).
        """
        software = "C:\\Windows\\System32\\config\\SOFTWARE"
        ntuser = "C:\\Users\\john\\NTUSER.DAT"
        lines = {
            software: [{"DisplayName": "Program A"}, {"DisplayName": "Program B"}],
            ntuser: [{"DisplayName": "Per-user C"}],
        }

        def build(order: list[str], name: str) -> dict[tuple[str, str], int]:
            plugin_file = tmp_path / f"{name}_UnInstall.json"
            events, plugin_lines = [], []
            for hive in order:
                for line in lines[hive]:
                    plugin_lines.append(json.dumps(line))
                    events.append(
                        {
                            "LastWriteTimestamp": "2024-01-15 10:30:00",
                            "ValueType": "(plugin)",
                            "PluginDetailFile": str(plugin_file),
                            "HivePath": hive,
                            "KeyPath": "ROOT\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
                            "ValueName": "(default)",
                            "Description": "Add/Remove Programs Entries",
                        },
                    )
            plugin_file.write_text("\n".join(plugin_lines), encoding="utf-8")
            records = _build_records(recmd_runner, events, mock_context)
            return {(record["hive_path"], json.loads(record["details"])["DisplayName"]): record["row_index"] for record in records}

        software_first = build([software, ntuser], "run1")
        ntuser_first = build([ntuser, software], "run2")

        assert (
            software_first
            == ntuser_first
            == {
                (software, "Program A"): 0,
                (software, "Program B"): 1,
                (ntuser, "Per-user C"): 0,
            }
        )

    def test_a_row_without_a_plugin_file_takes_its_value_data_and_its_place(self, recmd_runner, mock_context):
        """A row that is not a plugin row has its ValueData as details and a row_index like any other."""
        event = {
            "LastWriteTimestamp": "2024-01-15 10:30:00",
            "HivePath": "C:\\Windows\\System32\\config\\SOFTWARE",
            "HiveType": "HKLM_SOFTWARE",
            "KeyPath": "HKLM\\SOFTWARE\\Test",
            "ValueName": "TestVal",
            "ValueData": "some_value",
        }
        [record] = _build_records(recmd_runner, [event], mock_context)
        assert record["row_index"] == 0
        assert json.loads(record["details"])["ValueData"] == "some_value"
        assert "plugin_detail_index" not in record

    def test_row_index_tells_many_plugin_rows_of_one_time_apart(self, recmd_runner, mock_context, tmp_path):
        """Simulate 20+ Network Adapters with identical timestamps but distinct indices.

        This is the core bug scenario: ~20 plugin events share all UNIQUE constraint
        columns except their place, and each must be stored as a separate row.
        """
        plugin_file = tmp_path / "network_adapters.jsonl"
        num_adapters = 25
        plugin_entries = [{"DeviceInstanceid": f"PCI\\VEN_1234&DEV_{i:04X}", "DriverDesc": f"Adapter {i}"} for i in range(num_adapters)]
        plugin_file.write_text(
            "\n".join(json.dumps(entry, ensure_ascii=False) for entry in plugin_entries),
            encoding="utf-8",
        )

        events = []
        for idx in range(num_adapters):
            events.append(
                {
                    "LastWriteTimestamp": "2024-01-15 10:30:00",
                    "ValueType": "(plugin)",
                    "PluginDetailFile": str(plugin_file),
                    "HivePath": "C:\\Windows\\System32\\config\\SOFTWARE",
                    "HiveType": "HKLM_SOFTWARE",
                    "KeyPath": "HKLM\\SYSTEM\\CurrentControlSet\\Enum\\PCI",
                    "ValueName": "Network Adapters",
                },
            )

        records = _build_records(recmd_runner, events, mock_context)
        assert len(records) == num_adapters

        # All indices should be distinct 0..num_adapters-1
        indices = sorted(record["row_index"] for record in records)
        expected_indices = list(range(num_adapters))
        assert indices == expected_indices, f"Expected {expected_indices}, got {indices}"

        # All DeviceInstanceids should be unique and sequential
        device_ids = [json.loads(r["details"])["DeviceInstanceid"] for r in records]
        expected_ids = [f"PCI\\VEN_1234&DEV_{i:04X}" for i in range(num_adapters)]
        assert device_ids == expected_ids


# --- transaction logs spelled otherwise than the hive (Linux) ---


def _hive_section(hive: Path, *messages: tuple[str, str]) -> list[str]:
    """The lines RECmd logs for one hive under --debug."""
    return [_line("INF", f"Processing hive {hive}"), *(_line(level, message) for level, message in messages)]


def _run_over_ntuser_with_lower_case_log(tmp_path, monkeypatch, *hive_messages: tuple[str, str]):
    """Run the runner over a dirty NTUSER.DAT whose log Windows spelled in lower case.

    RECmd is replaced by a fake that writes one row and a log holding ``hive_messages``
    for the hive it was handed, and notes the input it was handed.
    """
    registry_dir = tmp_path / "registry_dir"
    (registry_dir / "users").mkdir(parents=True)
    ntuser = registry_dir / "users" / "NTUSER.DAT"
    ntuser.write_bytes(b"regf" + struct.pack("<II", 42, 41) + bytes(500))
    (registry_dir / "users" / "ntuser.dat.LOG1").write_bytes(b"regf")
    seen = {}

    def _fake_recmd(*, recmd_path, registry_input, output_dir, batch_filenames):
        del recmd_path, batch_filenames
        seen["input"] = registry_input
        output_dir.mkdir(parents=True, exist_ok=True)
        output = output_dir / "DFIRBatch.json"
        event = {
            "HivePath": str(registry_input / "users" / "NTUSER.DAT"),
            "HiveType": "NtUser",
            "Category": "User Activity",
            "Description": "RecentDocs",
            "KeyPath": "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\RecentDocs",
            "ValueName": "MRUListEx",
            "ValueType": "RegBinary",
            "ValueData": "00",
            "LastWriteTimestamp": "2026-06-25 06:41:44.3845289",
        }
        output.write_text(json.dumps(event), encoding="utf-8")
        # RECmd logs the hive it was handed, which is the artifact's own path.
        log = _log(output_dir / "DFIRBatch.log", *_hive_section(registry_input / "users" / "NTUSER.DAT", *hive_messages))
        return [BatchRun(batch="DFIRBatch.reb", output_path=output, log_path=log)]

    monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_recmd)
    context = RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        capability="registry_entries",
        output_dir=tmp_path / "output",
        export_normalized_json=False,
    )

    db_path = RECmdRunner().run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.dll", registry_input=registry_dir)
    return registry_dir, seen, context, db_path


def test_recmd_is_handed_the_directory_itself_and_the_rows_name_the_hive_where_it_is(tmp_path, monkeypatch):
    """Windows writes NTUSER.DAT's logs as ntuser.dat.LOG1, which the 2026.10 RECmd finds in any case.

    A directory is handed over as it is, with no link or temporary directory (ADR-0107), so the
    log and the rows both name the hive where the artifact holds it, and the hive is not
    reported as never read (docs/design/08-runner-contract.md「トランザクションログの名前」).
    """
    registry_dir, seen, context, db_path = _run_over_ntuser_with_lower_case_log(tmp_path, monkeypatch, ("DBG", "Hive processing complete!"))

    ntuser = registry_dir / "users" / "NTUSER.DAT"
    assert seen["input"] == registry_dir
    assert context.warnings == []
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT hive_path FROM registry_items").fetchall() == [(ntuser.relative_to(registry_dir).as_posix(),)]


def test_a_plugin_detail_file_missing_where_recmd_reported_it_is_not_looked_for_beside_the_batch_output(tmp_path, monkeypatch):
    """Through the Runner: ``PluginDetailFile`` carries the timestamp directory, so a file of the same name in the raw directory is another file.

    The path RECmd reported does not exist from the directory the Runner works in; a file with its bare name lies beside the batch output. The
    row takes ``ValueData`` (the file it was given is not there), never the content of the file that only shares the name.
    """
    registry_dir = tmp_path / "registry"
    (registry_dir / "users").mkdir(parents=True)
    (registry_dir / "users" / "NTUSER.DAT").write_bytes(b"regf")
    monkeypatch.chdir(tmp_path)

    def _fake_recmd(*, recmd_path, registry_input, output_dir, batch_filenames):
        del recmd_path, batch_filenames
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "DFIRBatch_MountedDevices.json").write_text(json.dumps({"DeviceData": "the wrong file"}) + "\n", encoding="utf-8")
        output = output_dir / "DFIRBatch.json"
        event = {
            "HivePath": str(registry_input / "users" / "NTUSER.DAT"),
            "HiveType": "NtUser",
            "Category": "Devices",
            "Description": "MountedDevices",
            "KeyPath": "MountedDevices",
            "ValueName": "Multiple",
            "ValueType": "(plugin)",
            "ValueData": "from ValueData",
            "PluginDetailFile": "not-where-recmd-ran/20260101000000/DFIRBatch_MountedDevices.json",
            "LastWriteTimestamp": "2026-06-25 06:41:44.3845289",
        }
        output.write_text(json.dumps(event), encoding="utf-8")
        log = _log(output_dir / "DFIRBatch.log", *_hive_section(registry_input / "users" / "NTUSER.DAT", ("DBG", "Hive processing complete!")))
        return [BatchRun(batch="DFIRBatch.reb", output_path=output, log_path=log)]

    monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_recmd)
    context = RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        capability="registry_entries",
        output_dir=tmp_path / "output",
        export_normalized_json=False,
    )

    db_path = RECmdRunner().run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.dll", registry_input=registry_dir)

    with sqlite3.connect(db_path) as conn:
        (details,) = conn.execute("SELECT details FROM registry_items").fetchone()
    assert json.loads(details)["ValueData"] == "from ValueData"
    assert "DeviceData" not in json.loads(details)


def test_a_candidate_that_is_not_a_hive_still_reaches_recmd(tmp_path, monkeypatch):
    """A file named like a hive that is not one has no hive signature, yet RECmd examines it.

    The directory is handed over whole, so its diagnostic is reported under the artifact's own path.
    """
    registry_dir = tmp_path / "registry_dir"
    (registry_dir / "users").mkdir(parents=True)
    (registry_dir / "users" / "NTUSER.DAT").write_bytes(b"regf" + struct.pack("<II", 42, 41) + bytes(500))
    (registry_dir / "users" / "ntuser.dat.LOG1").write_bytes(b"regf")
    (registry_dir / "SOFTWARE").write_bytes(b"not a hive")
    not_a_hive = "Data in byte array is not a Registry hive (bad signature)"

    def _fake_recmd(*, recmd_path, registry_input, output_dir, batch_filenames):
        """Examine what RECmd would: the files its name patterns match, logs excluded."""
        del recmd_path, batch_filenames
        output_dir.mkdir(parents=True, exist_ok=True)
        lines = []
        for candidate in sorted(registry_input.rglob("*")):
            if candidate.name.upper() in {"NTUSER.DAT", "SOFTWARE"}:
                verdict = ("ERR", not_a_hive) if candidate.name == "SOFTWARE" else ("DBG", "Hive processing complete!")
                lines += _hive_section(candidate, verdict)
        output = output_dir / "DFIRBatch.json"
        output.write_text(
            json.dumps(
                {
                    "HivePath": str(registry_input / "users" / "NTUSER.DAT"),
                    "KeyPath": "ROOT\\Select",
                    "ValueName": "Current",
                    "LastWriteTimestamp": "2026-06-25 06:41:44.3845289",
                }
            ),
            encoding="utf-8",
        )
        return [BatchRun(batch="DFIRBatch.reb", output_path=output, log_path=_log(output_dir / "DFIRBatch.log", *lines))]

    monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_recmd)
    context = RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        capability="registry_entries",
        output_dir=tmp_path / "output",
        export_normalized_json=False,
    )

    RECmdRunner().run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.dll", registry_input=registry_dir)

    assert context.warnings == [
        (
            "W_RECMD_HIVE_SKIPPED: capability=registry_entries source=atoami.runners.registry.recmd.RECmdRunner "
            f"name=SOFTWARE reason=not_a_hive detail={not_a_hive}"
        ),
    ]


def test_a_hive_recmd_did_not_parse_is_reported_under_its_own_name(tmp_path, monkeypatch):
    """The skip names the hive as the artifact holds it."""
    error = "There was an error: Root nk record not found!"

    _, _, context, _ = _run_over_ntuser_with_lower_case_log(tmp_path, monkeypatch, ("ERR", error))

    assert context.warnings == [
        (
            "W_RECMD_HIVE_SKIPPED: capability=registry_entries source=atoami.runners.registry.recmd.RECmdRunner "
            f"name=users/NTUSER.DAT reason=error detail={error}"
        ),
    ]


# --- batch: the batch each row came out of ---


def test_each_row_names_the_batch_it_came_out_of(tmp_path, monkeypatch):
    """The batch column holds the batch of each row, wmi-persistence.reb's rows included, and details no longer has map_source (REG-005).

    Each batch is a separate RECmd run writing its own file, so the file a row is read
    from says which batch produced it (docs/design/10-normalized-schema.md「registry_entries」).
    """
    registry_dir = tmp_path / "registry_dir"
    registry_dir.mkdir()
    (registry_dir / "SOFTWARE").write_bytes(b"regf" + struct.pack("<II", 7, 7) + bytes(500))
    rows_by_batch = {
        "DFIRBatch.reb": {"Category": "Program Execution", "Description": "AppCompatCache", "KeyPath": "ROOT\\Select", "ValueName": "Current"},
        "wmi-persistence.reb": {
            "Category": "WMI",
            "Description": "Autorecover MOFs",
            "KeyPath": "ROOT\\Microsoft\\Wbem\\CIMOM",
            "ValueName": "Autorecover MOFs",
        },
    }

    def _fake_recmd(*, recmd_path, registry_input, output_dir, batch_filenames):
        del recmd_path
        output_dir.mkdir(parents=True, exist_ok=True)
        runs = []
        for batch in batch_filenames:
            output = output_dir / f"{Path(batch).stem}.json"
            event = {
                "HivePath": str(registry_input / "SOFTWARE"),
                "HiveType": "Software",
                "ValueType": "RegSz",
                "ValueData": "x",
                "LastWriteTimestamp": "2026-06-25 06:58:28.3420590",
                **rows_by_batch[batch],
            }
            output.write_text(json.dumps(event), encoding="utf-8")
            log = _log(output_dir / f"{Path(batch).stem}.log", *_hive_section(registry_input / "SOFTWARE", ("DBG", "Hive processing complete!")))
            runs.append(BatchRun(batch=batch, output_path=output, log_path=log))
        return runs

    monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_recmd)
    context = RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        capability="registry_entries",
        output_dir=tmp_path / "output",
        export_normalized_json=False,
        runner_config=_recmd_config(batches=["DFIRBatch.reb", "wmi-persistence.reb"]),
    )

    db_path = RECmdRunner().run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.exe", registry_input=registry_dir)

    with sqlite3.connect(db_path) as conn:
        stored = dict(conn.execute("SELECT sub_category, batch FROM registry_items"))
        assert not any("map_source" in details for (details,) in conn.execute("SELECT details FROM registry_items"))
    assert stored == {"AppCompatCache": "DFIRBatch.reb", "Autorecover MOFs": "wmi-persistence.reb"}


# --- Hives RECmd did not parse (docs/design/08「RECmdが解析しなかったハイブ」) ---


_STAMP = "2026-09-26 05:54:44.0700128"


def _line(level: str, message: str, stamp: str = _STAMP) -> str:
    return f"[{stamp} {level}] {message}"


def _log(path: Path, *lines: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(["RECmd version 2026.5.0", "", *lines, ""]), encoding="utf-8")
    return path


_KNOWN_HIVES = ("C:\\cases\\reg\\SYSTEM", "C:\\証拠\\SYSTEM", "/r/SYSTEM", "/r/SAM", "/r/DEFAULT", "/r/SOFTWARE")


def _read_log(log: Path, *, hives: tuple[str, ...] = _KNOWN_HIVES, directories: tuple[str, ...] = ("/r",)):
    return read_recmd_log(log, hives=hives, directories=directories)


def _hive(path: Path, *, dirty: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    primary, secondary = (42, 41) if dirty else (5, 5)
    path.write_bytes(b"regf" + struct.pack("<II", primary, secondary) + bytes(500))
    return path


class TestRecmdLog:
    def test_a_hive_with_its_completion_line_was_parsed(self, tmp_path):
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", "Processing hive C:\\cases\\reg\\SYSTEM"),
            _line("DBG", "Hive processing complete!"),
            _line("INF", "Found key ControlSet001\\Services!"),
            _line("WRN", "Plugin ETW error. Errors: Object reference not set to an instance of an object."),
        )

        assert _read_log(log) == ({"C:\\cases\\reg\\SYSTEM": None}, [])

    def test_the_timestamp_is_not_read(self, tmp_path):
        """Its format follows the culture, so a date in any shape still frames the line."""
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", "Processing hive /r/SYSTEM", stamp="26.09.2026 5.54.44,070"),
            _line("DBG", "Hive processing complete!", stamp="2569/9/26 5:54:44"),
        )

        assert _read_log(log) == ({"/r/SYSTEM": None}, [])

    def test_only_levelled_lines_count(self, tmp_path):
        """Stack traces and banners carry no level, so they cannot vouch for a hive."""
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", "Processing hive /r/SAM"),
            "Hive processing complete!",
            "   at Registry.RegistryHive.ParseHive() in /_/Registry/RegistryHive.cs:line 997",
        )

        assert _read_log(log) == ({"/r/SAM": HiveSkip("not_parsed")}, [])

    @pytest.mark.parametrize(
        ("level", "message", "reason"),
        [
            ("FTL", "Could not access /r/SYSTEM because it is in use", "in_use"),
            ("ERR", "Data in byte array is not a Registry hive (bad signature)", "not_a_hive"),
            (
                "WRN",
                "Registry hive is dirty and no transaction logs were found in the same directory! LOGs should have same base name as the hive. Aborting!!",
                "dirty_no_logs",
            ),
            ("WRN", "/r/SYSTEM does not exist. Skipping", "missing"),
            ("ERR", "There was an error: Access to the path '/r/SYSTEM' is denied.", "error"),
        ],
    )
    def test_the_reason_comes_from_the_hives_own_section(self, tmp_path, level, message, reason):
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", "Processing hive /r/SYSTEM"),
            _line(level, message),
            _line("INF", "Processing hive /r/SAM"),
            _line("DBG", "Hive processing complete!"),
        )

        assert _read_log(log) == ({"/r/SYSTEM": HiveSkip(reason, message), "/r/SAM": None}, [])

    def test_the_most_specific_message_decides(self, tmp_path):
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", "Processing hive /r/DEFAULT"),
            _line("WRN", "Unable to find root key based on flag HiveEntryRootKey. Looking for root key via Header.RootCellOffset value..."),
            _line("ERR", "There was an error: Root nk record not found!"),
        )

        assert _read_log(log)[0] == {"/r/DEFAULT": HiveSkip("error", "There was an error: Root nk record not found!")}

    def test_an_error_after_parsing_still_counts(self, tmp_path):
        """The batch can fail after the hive parsed; its rows are then incomplete."""
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", "Processing hive /r/SOFTWARE"),
            _line("DBG", "Hive processing complete!"),
            _line("ERR", "There was an error: Index was outside the bounds of the array."),
        )

        assert _read_log(log)[0] == {"/r/SOFTWARE": HiveSkip("error", "There was an error: Index was outside the bounds of the array.")}

    def test_a_directory_recmd_could_not_list_is_reported_on_its_own(self, tmp_path):
        log = _log(tmp_path / "DFIRBatch.log", _line("FTL", "Could not access all files in /r"))

        assert _read_log(log) == ({}, [("/r", "Could not access all files in /r")])


class TestRecmdLogReadsKnownPathsOnly:
    """KPL-001: a ``Processing hive`` or directory line counts only where it names a path the server gave RECmd (ADR-0242)."""

    def test_a_forged_unknown_hive_line_does_not_move_the_real_hives_lines(self, tmp_path):
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", "Processing hive /r/SYSTEM"),
            _line("WRN", "name\n" + _line("INF", "Processing hive /elsewhere/FORGED")),
            _line("DBG", "Hive processing complete!"),
        )

        assert _read_log(log)[0] == {"/r/SYSTEM": None}  # before ADR-0242 the forged line split the section: "/elsewhere/FORGED" was a hive

    @pytest.mark.skipif(os.name == "nt", reason="a Windows path holds no line break")
    def test_a_hive_path_with_a_line_break_and_its_prefix_are_both_matched(self, tmp_path):
        long_path = "/r/SAM\nSOFTWARE"
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", f"Processing hive {long_path}"),
            _line("DBG", "Hive processing complete!"),
            _line("INF", "Processing hive /r/SAM"),
            _line("ERR", "There was an error: Root nk record not found!"),
        )

        assert _read_log(log, hives=("/r/SAM", long_path))[0] == {
            long_path: None,
            "/r/SAM": HiveSkip("error", "There was an error: Root nk record not found!"),
        }

    def test_a_forged_section_cannot_hide_a_hive_whose_real_section_failed(self, tmp_path):
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("INF", "Processing hive /r/SAM"),
            _line("ERR", "There was an error: Root nk record not found!"),
            _line("INF", "Processing hive /r/SYSTEM"),
            _line("WRN", "name\n" + _line("INF", "Processing hive /r/SAM") + "\n" + _line("DBG", "Hive processing complete!")),
            _line("DBG", "Hive processing complete!"),
        )

        assert _read_log(log)[0]["/r/SAM"] == HiveSkip("error", "There was an error: Root nk record not found!")

    def test_the_input_directory_itself_and_only_known_directories_count(self, tmp_path):
        log = _log(
            tmp_path / "DFIRBatch.log",
            _line("FTL", "Could not access all files in /r"),
            _line("FTL", "Could not access all files in /elsewhere"),
            _line("WRN", "Unable to read folder /r/sub: Access denied"),
            _line("WRN", "Unable to read folder /elsewhere: Access denied"),
        )

        assert _read_log(log, directories=("/r", "/r/sub"))[1] == [
            ("/r", "Could not access all files in /r"),
            ("/r/sub", "Unable to read folder /r/sub: Access denied"),
        ]


class TestSingleHiveIsItsWholeInput:
    """A registry_hive is one hive and nothing else (ADR-0043, F-0055): the logs beside it are not its logs."""

    @staticmethod
    def _hive(path: Path, *, dirty: bool) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"regf" + struct.pack("<II", 42, 41 if dirty else 42) + bytes(500))
        return path

    @staticmethod
    def _context(tmp_path: Path) -> RunContext:
        return RunContext(
            host_id="host-01",
            artifact_id="art-001",
            artifact_type=ArtifactType.REGISTRY_HIVE,
            capability="registry_entries",
            output_dir=tmp_path / "out",
            runner_config=_recmd_config(batches=["B.reb"]),
        )

    def test_recmd_is_given_the_hive_alone_not_the_logs_beside_it(self, recmd_runner, tmp_path, monkeypatch):
        hive = self._hive(tmp_path / "evidence" / "SYSTEM", dirty=False)
        (tmp_path / "evidence" / "SYSTEM.LOG1").write_bytes(b"regf")
        seen: list[list[str]] = []

        def fake_recmd(*, registry_input: Path, output_dir: Path, **_kwargs: object) -> list[BatchRun]:
            seen.append(sorted(entry.name for entry in registry_input.parent.iterdir()))
            log_path = _log(output_dir / "B.log", _line("INF", f"Processing hive {registry_input}"), _line("DBG", "Hive processing complete!"))
            output_path = output_dir / "B.json"
            output_path.write_text(
                json.dumps(
                    {"HivePath": str(registry_input), "KeyPath": "ROOT\\Select", "ValueName": "Current", "LastWriteTimestamp": "2024-01-15 10:30:00"}
                )
                + "\n",
                encoding="utf-8",
            )
            return [BatchRun(batch="B.reb", output_path=output_path, log_path=log_path)]

        monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", fake_recmd)
        context = self._context(tmp_path)
        recmd_runner.run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.exe", registry_input=hive)

        assert seen == [["SYSTEM"]]
        assert context.warnings == []

    def test_a_single_hive_goes_through_a_temporary_directory_but_rows_and_skips_name_the_original(self, recmd_runner, tmp_path, monkeypatch):
        """RECmd's log and output name the temporary path; hive_path and the skip warning name the hive in the artifact (ADR-0043, ADR-0107)."""
        hive = self._hive(tmp_path / "evidence" / "SYSTEM", dirty=False)
        handed: list[Path] = []

        def fake_recmd(*, registry_input: Path, output_dir: Path, **_kwargs: object) -> list[BatchRun]:
            handed.append(registry_input)
            log_path = _log(
                output_dir / "B.log", _line("INF", f"Processing hive {registry_input}"), _line("ERR", "There was an error: Root nk record not found!")
            )
            output_path = output_dir / "B.json"
            output_path.write_text(
                json.dumps(
                    {"HivePath": str(registry_input), "KeyPath": "ROOT\\Select", "ValueName": "Current", "LastWriteTimestamp": "2024-01-15 10:30:00"}
                )
                + "\n",
                encoding="utf-8",
            )
            return [BatchRun(batch="B.reb", output_path=output_path, log_path=log_path)]

        monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", fake_recmd)
        context = self._context(tmp_path)
        db_path = recmd_runner.run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.exe", registry_input=hive)

        assert handed[0] != hive
        assert not handed[0].exists()  # the temporary directory went with the run
        assert context.warnings == [
            (
                "W_RECMD_HIVE_SKIPPED: capability=registry_entries source=atoami.runners.registry.recmd.RECmdRunner "
                "name=SYSTEM reason=error detail=There was an error: Root nk record not found!"
            ),
        ]
        with sqlite3.connect(db_path) as conn:
            assert conn.execute("SELECT hive_path FROM registry_items").fetchall() == [(hive.name,)]

    def test_a_dirty_hive_is_not_replayed_from_a_log_that_only_sits_beside_it(self, recmd_runner, tmp_path):
        hive = self._hive(tmp_path / "evidence" / "SYSTEM", dirty=True)
        (tmp_path / "evidence" / "SYSTEM.LOG1").write_bytes(b"regf")

        with pytest.raises(ValueError, match="E_INPUT_DIRTY_HIVE_NO_LOGS") as caught:
            recmd_runner.run_from_registry_input(context=self._context(tmp_path), recmd_path=tmp_path / "RECmd.exe", registry_input=hive)

        assert "register a directory artifact (registry_dir) holding the hive and its .LOG1/.LOG2" in str(caught.value)


class TestHiveSkippedWarning:
    def _run(self, recmd_runner, tmp_path, monkeypatch, registry_dir, logs):
        """Run the runner over ``registry_dir`` with RECmd replaced by canned per-batch logs."""
        context = RunContext(
            host_id="host-01",
            artifact_id="art-001",
            artifact_type=ArtifactType.REGISTRY_DIR,
            capability="registry_entries",
            output_dir=tmp_path / "out",
            runner_config=_recmd_config(batches=list(logs)),
        )

        def _fake_recmd(*, recmd_path: Path, registry_input: Path, output_dir: Path, batch_filenames: list[str], **_kwargs: object) -> list[BatchRun]:
            _ = (recmd_path, registry_input)
            runs = []
            for batch in batch_filenames:
                log_path = _log(output_dir / f"{Path(batch).stem}.log", *logs[batch])
                output_path = output_dir / f"{Path(batch).stem}.json"
                event = {
                    "HivePath": str(registry_dir / "SYSTEM"),
                    "KeyPath": "ROOT\\Select",
                    "ValueName": "Current",
                    "LastWriteTimestamp": "2024-01-15 10:30:00",
                }
                output_path.write_text(json.dumps(event) + "\n", encoding="utf-8")
                runs.append(BatchRun(batch=batch, output_path=output_path, log_path=log_path))
            return runs

        monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_recmd)
        recmd_runner.run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.exe", registry_input=registry_dir)
        return context.warnings

    def test_a_relative_input_is_matched_with_the_absolute_paths_recmd_logs(self, recmd_runner, tmp_path, monkeypatch):
        """RECmd logs a hive by its full path however it was named, so a relative case directory must not report every hive as not found."""
        registry_dir = tmp_path / "cases" / "registry"
        for name in ("SOFTWARE", "SYSTEM"):
            _hive(registry_dir / name)
        (tmp_path / "BatchExamples").mkdir()
        (tmp_path / "BatchExamples" / "DFIRBatch.reb").write_text("", encoding="utf-8")
        recmd = tmp_path / "RECmd.exe"
        recmd.write_bytes(b"")
        monkeypatch.chdir(tmp_path)

        def _fake_recmd(command: list[str], *, log_path: Path) -> int:
            # As RECmd does: the input it was given, made absolute.
            given = Path(os.path.abspath(command[command.index("-d") + 1]))  # noqa: PTH100 -- lexical, as .NET's GetFullPath
            (Path(command[command.index("--json") + 1]) / command[command.index("--jsonf") + 1]).write_text("", encoding="utf-8")
            _log(
                log_path,
                *_hive_section(given / "SOFTWARE", ("DBG", "Hive processing complete!")),
                *_hive_section(given / "SYSTEM", ("WRN", "Data in byte array is not a Registry hive")),
            )
            return 0

        monkeypatch.setattr("atoami.runners.registry.recmd._run_recmd", _fake_recmd)
        context = RunContext(
            host_id="host-01",
            artifact_id="art-001",
            artifact_type=ArtifactType.REGISTRY_DIR,
            capability="registry_entries",
            output_dir=tmp_path / "out",
        )

        recmd_runner.run_from_registry_input(context=context, recmd_path=recmd, registry_input=Path("cases") / "registry")

        skipped = [warning for warning in context.warnings if warning.startswith("W_RECMD_HIVE_SKIPPED")]
        assert len(skipped) == 1
        assert "name=SYSTEM reason=not_a_hive" in skipped[0]

    @pytest.mark.skipif(sys.platform == "win32", reason="making a symbolic link needs a privilege on Windows")
    @pytest.mark.parametrize("single_hive", [False, True])
    def test_a_parent_step_after_a_link_still_names_the_checked_input(self, recmd_runner, tmp_path, monkeypatch, single_hive):
        """``link/../x`` is beside the link's target, not beside the link: RECmd must be given what was checked."""
        registry_dir = tmp_path / "elsewhere" / "registry"
        _hive(registry_dir / "SOFTWARE")
        (tmp_path / "elsewhere" / "below").mkdir()
        (tmp_path / "cases").mkdir()
        (tmp_path / "cases" / "link").symlink_to(tmp_path / "elsewhere" / "below")
        (tmp_path / "BatchExamples").mkdir()
        (tmp_path / "BatchExamples" / "DFIRBatch.reb").write_text("", encoding="utf-8")
        recmd = tmp_path / "RECmd.exe"
        recmd.write_bytes(b"")
        monkeypatch.chdir(tmp_path)
        read: list[bytes] = []

        def _fake_recmd(command: list[str], *, log_path: Path) -> int:
            switch = "-f" if single_hive else "-d"
            # As RECmd does: the input it was given, made absolute lexically.
            given = Path(os.path.abspath(command[command.index(switch) + 1]))  # noqa: PTH100
            hive = given if single_hive else given / "SOFTWARE"
            read.append(hive.read_bytes())
            (Path(command[command.index("--json") + 1]) / command[command.index("--jsonf") + 1]).write_text("", encoding="utf-8")
            _log(log_path, *_hive_section(hive, ("DBG", "Hive processing complete!")))
            return 0

        monkeypatch.setattr("atoami.runners.registry.recmd._run_recmd", _fake_recmd)
        context = RunContext(
            host_id="host-01",
            artifact_id="art-001",
            artifact_type=ArtifactType.REGISTRY_HIVE if single_hive else ArtifactType.REGISTRY_DIR,
            capability="registry_entries",
            output_dir=tmp_path / "out",
        )
        checked = Path("cases") / "link" / ".." / "registry"

        recmd_runner.run_from_registry_input(context=context, recmd_path=recmd, registry_input=checked / "SOFTWARE" if single_hive else checked)

        assert read == [(registry_dir / "SOFTWARE").read_bytes()]
        assert not [warning for warning in context.warnings if warning.startswith("W_RECMD_HIVE_SKIPPED")]

    def test_each_unparsed_hive_is_one_warning_in_path_order(self, recmd_runner, tmp_path, monkeypatch):
        registry_dir = tmp_path / "registry_dir"
        for name in ("SYSTEM", "SOFTWARE", "users/UsrClass.dat", "hive_copy.dat"):
            _hive(registry_dir / name)
        # A transaction log carries the hive signature too; RECmd never reads one as a hive.
        _hive(registry_dir / "users" / "NTUSER.DAT.LOG")
        _hive(registry_dir / "users" / "NTUSER.DAT", dirty=True)
        (registry_dir / "locked").mkdir()

        def hive(name: str) -> str:
            return str(registry_dir / name)

        # Sections arrive in RECmd's processing order, which changes from run to run.
        dfir = [
            _line("INF", f"Processing hive {hive('users/UsrClass.dat')}"),
            _line("INF", f"Processing hive {hive('SOFTWARE')}"),
            _line("ERR", "There was an error: Root nk record not found!"),
            _line("INF", f"Processing hive {hive('users/NTUSER.DAT')}"),
            _line("WRN", "Registry hive is dirty and no transaction logs were found in the same directory! Aborting!!"),
            _line("INF", f"Processing hive {hive('SYSTEM')}"),
            _line("DBG", "Hive processing complete!"),
        ]
        wmi = [
            _line("INF", f"Processing hive {hive('SOFTWARE')}"),
            _line("FTL", f"Could not access {hive('SOFTWARE')} because it is in use"),
            _line("INF", f"Processing hive {hive('SYSTEM')}"),
            _line("DBG", "Hive processing complete!"),
            _line("FTL", f"Could not access all files in {hive('locked')}"),
        ]

        warnings = self._run(recmd_runner, tmp_path, monkeypatch, registry_dir, {"DFIRBatch.reb": dfir, "wmi-persistence.reb": wmi})

        prefix = "W_RECMD_HIVE_SKIPPED: capability=registry_entries source=atoami.runners.registry.recmd.RECmdRunner"
        assert [warning for warning in warnings if warning.startswith("W_RECMD_HIVE_SKIPPED")] == [
            # The first batch that could not parse a hive gives the reason.
            f"{prefix} name=SOFTWARE reason=error detail=There was an error: Root nk record not found!",
            # No batch log ever named it: RECmd does not look for that file name.
            f"{prefix} name=hive_copy.dat reason=not_found",
            f"{prefix} name=locked reason=inaccessible detail=Could not access all files in {hive('locked')}",
            # Started, but no message and no completion line.
            f"{prefix} name=users/UsrClass.dat reason=not_parsed",
        ]
        # The header pre-check already reported NTUSER.DAT; RECmd's own abort is not a second warning.
        assert "W_REGISTRY_DIRTY_HIVE_NO_LOGS: users/NTUSER.DAT is dirty and has no .LOG1/.LOG2 beside it" in warnings

    def test_a_dirty_hive_the_pre_check_missed_is_reported(self, recmd_runner, tmp_path, monkeypatch):
        """RECmd aborting a hive the pre-check counted logs for is reported, since the two disagreed."""
        registry_dir = tmp_path / "registry_dir"
        _hive(registry_dir / "SYSTEM")
        _hive(registry_dir / "users" / "NTUSER.DAT", dirty=True)
        _hive(registry_dir / "users" / "ntuser.dat.LOG1")
        abort = "Registry hive is dirty and no transaction logs were found in the same directory! Aborting!!"
        dfir = [
            _line("INF", f"Processing hive {registry_dir / 'users' / 'NTUSER.DAT'}"),
            _line("WRN", abort),
            _line("INF", f"Processing hive {registry_dir / 'SYSTEM'}"),
            _line("DBG", "Hive processing complete!"),
        ]

        warnings = self._run(recmd_runner, tmp_path, monkeypatch, registry_dir, {"DFIRBatch.reb": dfir})

        assert [warning for warning in warnings if "W_RECMD_HIVE_SKIPPED" in warning or "DIRTY" in warning] == [
            (
                "W_RECMD_HIVE_SKIPPED: capability=registry_entries source=atoami.runners.registry.recmd.RECmdRunner "
                f"name=users/NTUSER.DAT reason=dirty_no_logs detail={abort}"
            ),
        ]

    def test_a_clean_run_records_nothing(self, recmd_runner, tmp_path, monkeypatch):
        registry_dir = tmp_path / "registry_dir"
        _hive(registry_dir / "SYSTEM")
        dfir = [
            _line("INF", f"Processing hive {registry_dir / 'SYSTEM'}"),
            _line("DBG", "Hive processing complete!"),
            _line("WRN", f"Dropping {registry_dir / 'SYSTEM.LOG1'} because the log's header.PrimarySequenceNumber is less than the hive's"),
        ]

        assert self._run(recmd_runner, tmp_path, monkeypatch, registry_dir, {"DFIRBatch.reb": dfir}) == []

    def test_a_run_with_no_output_names_the_hives_it_could_not_parse(self, recmd_runner, tmp_path, monkeypatch):
        """A failed task keeps no warnings, so the error has to carry them."""
        registry_dir = tmp_path / "registry_dir"
        _hive(registry_dir / "SYSTEM")
        context = RunContext(
            host_id="host-01",
            artifact_id="art-001",
            artifact_type=ArtifactType.REGISTRY_DIR,
            capability="registry_entries",
            output_dir=tmp_path / "out",
        )

        def _fake_recmd(*, output_dir: Path, batch_filenames: list[str], **_kwargs: object) -> list[BatchRun]:
            log_path = _log(
                output_dir / "DFIRBatch.log",
                _line("INF", f"Processing hive {registry_dir / 'SYSTEM'}"),
                _line("ERR", "Data in byte array is not a Registry hive (bad signature)"),
            )
            return [BatchRun(batch=batch_filenames[0], output_path=None, log_path=log_path)]

        monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_recmd)

        with pytest.raises(FileNotFoundError, match=r"^E_TOOL_OUTPUT_MISSING: .*hives not parsed: SYSTEM: not_a_hive; RECmd logs: .*DFIRBatch\.log"):
            recmd_runner.run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.exe", registry_input=registry_dir)


def test_recmd_output_in_the_console_code_page_still_names_its_hives(tmp_path, monkeypatch):
    """.NET writes redirected output in the console's code page on Windows, not UTF-8.

    Windows falls back to its OEM code page; cp932 stands in for it here.
    """
    monkeypatch.setattr("atoami.runners.registry.recmd._CONSOLE_FALLBACK_ENCODING", "cp932")
    log = tmp_path / "DFIRBatch.log"
    log.write_bytes(
        "\n".join([_line("INF", "Processing hive C:\\証拠\\SYSTEM"), _line("DBG", "Hive processing complete!")]).encode("cp932"),
    )

    assert _read_log(log) == ({"C:\\証拠\\SYSTEM": None}, [])


def test_current_rules_digest_hashes_resolved_batch_files_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The digest follows resolve_batch_file's own precedence and covers every configured batch (ADR-0130)."""
    from atoami.config import DEFAULT_RECMD_BATCH_DIR
    from atoami.runners.registry.recmd import resolve_batch_file

    monkeypatch.chdir(tmp_path)
    tool_path = tmp_path / "RECmd.exe"
    batch_dir = tmp_path / DEFAULT_RECMD_BATCH_DIR
    batch_dir.mkdir(parents=True)
    examples_dir = tool_path.parent / "BatchExamples"
    examples_dir.mkdir()
    (batch_dir / "custom.reb").write_text("custom keys", encoding="utf-8")
    (examples_dir / "DFIRBatch.reb").write_text("dfir keys", encoding="utf-8")

    import hashlib

    expected = hashlib.sha256()
    for name in ("custom.reb", "DFIRBatch.reb"):
        resolved = resolve_batch_file(name, recmd_path=tool_path, batch_dir=batch_dir)
        expected.update(resolved.name.encode("utf-8"))
        expected.update(b"\x00")
        expected.update(resolved.read_bytes())

    config = _recmd_config(batches=["custom.reb", "DFIRBatch.reb"])
    assert RECmdRunner.current_rules_digest(tool_path=tool_path, runner_config=config) == expected.hexdigest()


def test_current_rules_digest_changes_with_batch_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Editing a repository batch file's content changes the digest (ADR-0130)."""
    from atoami.config import DEFAULT_RECMD_BATCH_DIR

    monkeypatch.chdir(tmp_path)
    tool_path = tmp_path / "RECmd.exe"
    batch_dir = tmp_path / DEFAULT_RECMD_BATCH_DIR
    batch_dir.mkdir(parents=True)
    batch_path = batch_dir / "DFIRBatch.reb"
    batch_path.write_text("version 1", encoding="utf-8")

    config = _recmd_config()
    before = RECmdRunner.current_rules_digest(tool_path=tool_path, runner_config=config)
    batch_path.write_text("version 2", encoding="utf-8")
    after = RECmdRunner.current_rules_digest(tool_path=tool_path, runner_config=config)

    assert before != after


def test_current_rules_digest_defaults_to_the_default_batch_without_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No ``runner_config`` means the default batch list, same as the run itself (ADR-0130)."""
    from atoami.config import DEFAULT_RECMD_BATCH, DEFAULT_RECMD_BATCH_DIR

    monkeypatch.chdir(tmp_path)
    tool_path = tmp_path / "RECmd.exe"
    batch_dir = tmp_path / DEFAULT_RECMD_BATCH_DIR
    batch_dir.mkdir(parents=True)
    (batch_dir / DEFAULT_RECMD_BATCH).write_text("default batch", encoding="utf-8")

    without_config = RECmdRunner.current_rules_digest(tool_path=tool_path, runner_config=None)
    with_explicit_default = RECmdRunner.current_rules_digest(tool_path=tool_path, runner_config=_recmd_config())

    assert without_config == with_explicit_default
    assert without_config is not None


def test_current_rules_digest_is_none_when_a_batch_cannot_be_resolved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One unresolved batch name means the whole value is undeterminable (ADR-0130)."""
    monkeypatch.chdir(tmp_path)
    tool_path = tmp_path / "RECmd.exe"
    config = _recmd_config(batches=["missing.reb"])

    assert RECmdRunner.current_rules_digest(tool_path=tool_path, runner_config=config) is None
