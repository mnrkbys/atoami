# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Tests for the ``ccm_recently_used_apps`` capability (CcmRecentlyUsedAppsRunner).

The runner is driven through ``BaseRunner.run`` with the CIM parser replaced by synthetic
namespace scans.  ``_cim_reader`` hands the runner plain dictionaries by design, so the
whole normalization path -- raw JSONL, records, warnings, the normalized.sqlite schema --
is exercisable without a real CIM repository (docs/design/08-runner-contract.md).

No SCCM-managed reference image is available to the project, so every input here is
synthetic; the shapes come from the class definition and from the field lists the
established carving tools use (ADR-0011).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from atoami.core.failure import classify_runner_failure
from atoami.runners.base import CAPABILITY_COLUMNS, CAPABILITY_UNIQUE_COLUMNS, COMMON_COLUMNS, JSON_COLUMNS, RunContext
from atoami.runners.wmi import _cim_reader as wmi_reader
from atoami.runners.wmi._cim_reader import (
    E_INVALID_DATABASE,
    KEY_STATUS_RESOLVED,
    KEY_STATUS_UNRESOLVED,
    W_INSTANCE_KEY_UNRESOLVED,
    W_NAMESPACE_PARSE_FAILED,
    NamespaceScan,
)
from atoami.runners.wmi.ccm_rua import (
    RAW_FILENAME,
    RAW_TOOL_NAME,
    RUA_CLASS,
    W_TIMESTAMP_UNPARSED,
    CcmRecentlyUsedAppsRunner,
    join_folder_and_file,
    read_cim_datetime,
)
from atoami.vocabulary import ArtifactType

CAPABILITY = "ccm_recently_used_apps"
RUA_NS = "root\\ccm\\SoftwareMeteringAgent"

#: Marks a property as not present on the instance at all, which is how an optional WMI
#: property is absent -- distinct from one carrying an empty value.
ABSENT = object()


def make_context(tmp_path: Path, *, export_normalized_json: bool = False, **overrides: object) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="wmi_repository_dir-001",
        artifact_type=ArtifactType.WMI_REPOSITORY_DIR,
        capability=CAPABILITY,
        output_dir=tmp_path / "out",
        export_normalized_json=export_normalized_json,
        **overrides,
    )


def rua_instance(
    *,
    namespace: str = RUA_NS,
    class_name: str = RUA_CLASS,
    key: str | None = None,
    key_status: str = KEY_STATUS_RESOLVED,
    ts1_raw: int = 133_000_000_000_000_000,
    ts2_raw: int = 133_000_000_000_000_001,
    **overrides: object,
) -> dict:
    """One neutral instance dictionary, shaped exactly as ``_cim_reader`` emits it."""
    properties: dict = {
        "FolderPath": "C:\\Tools\\",
        "ExplorerFileName": "evil.exe",
        "OriginalFileName": "payload.exe",
        "LastUserName": "CORP\\alice",
        "LastUsedTime": "20260401093015.123456+000",
        "LaunchCount": 3,
        "FileSize": 12345,
        "FileVersion": "1.2.3.4",
        "ProductName": "Evil Suite",
        "ProductVersion": "1.2",
        "CompanyName": "Evil Corp",
        "FileDescription": "Evil tool",
        "ProductCode": "{11111111-2222-3333-4444-555555555555}",
        "ProductLanguage": 1033,
        "msiPublisher": "Evil Corp",
        "SoftwarePropertiesHash": "0123456789ABCDEF",
    }
    properties.update(overrides)
    properties = {name: value for name, value in properties.items() if value is not ABSENT}

    folder = properties.get("FolderPath", "")
    name = properties.get("ExplorerFileName", "")
    instance_key = key if key is not None else f"ExplorerFileName={name};FolderPath={folder}"
    return {
        "namespace": namespace,
        "class_name": class_name,
        "instance_key": instance_key,
        "key_status": key_status,
        "instance_key_properties": {"ExplorerFileName": name, "FolderPath": folder},
        "ts1": "2022-05-12T14:26:40+00:00",
        "ts2": "2022-05-12T14:26:40.000000+00:00",
        "ts1_raw": ts1_raw,
        "ts2_raw": ts2_raw,
        "properties": properties,
    }


def run_runner(
    tmp_path: Path,
    scans: list[NamespaceScan],
    monkeypatch: pytest.MonkeyPatch,
    *,
    export_normalized_json: bool = False,
) -> tuple[RunContext, Path]:
    """Run the capability end to end with the CIM parser replaced by ``scans``."""
    repository_dir = tmp_path / "Repository"
    repository_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(wmi_reader, "resolve_repository_files", lambda path: path)
    monkeypatch.setattr(wmi_reader, "iter_namespace_scans", lambda _files, **_kwargs: iter(scans))

    context = make_context(tmp_path, export_normalized_json=export_normalized_json)
    db_path = CcmRecentlyUsedAppsRunner().run(context=context, tool_path=Path(), artifact_path=repository_dir)
    return context, db_path


def read_records(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY id")]
    finally:
        conn.close()


# --- normalization ---------------------------------------------------------


class TestRecordNormalization:
    def test_one_instance_becomes_one_execution_record(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(),))]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        records = read_records(db_path)

        assert len(records) == 1
        row = records[0]
        # The record documents an execution, which is what separates this capability
        # from wmi_subscriptions' standing state (docs/design/10-normalized-schema.md 10.7).
        assert row["action"] == "EXECUTE"
        assert row["namespace"] == RUA_NS
        assert row["path"] == "C:\\Tools\\evil.exe"
        assert row["folder_path"] == "C:\\Tools\\"
        assert row["file_name"] == "evil.exe"
        assert row["original_file_name"] == "payload.exe"
        assert row["last_user_name"] == "CORP\\alice"
        assert row["launch_count"] == 3
        assert row["size"] == 12345
        assert row["file_version"] == "1.2.3.4"
        assert row["product_name"] == "Evil Suite"
        assert row["product_version"] == "1.2"
        assert row["company_name"] == "Evil Corp"
        assert row["file_description"] == "Evil tool"
        assert not context.warnings

    def test_unset_properties_become_null_not_empty_strings(self, tmp_path, monkeypatch):
        """A property the instance never set is "not observed", not an empty value."""
        instance = rua_instance(
            OriginalFileName=ABSENT,
            LastUserName=ABSENT,
            FileSize=ABSENT,
            LaunchCount=ABSENT,
            ProductName=ABSENT,
        )
        scans = [NamespaceScan(namespace=RUA_NS, instances=(instance,))]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]

        assert row["original_file_name"] is None
        assert row["last_user_name"] is None
        assert row["size"] is None
        assert row["launch_count"] is None
        assert row["product_name"] is None

    def test_details_holds_what_no_column_took(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(),))]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        details = json.loads(read_records(db_path)[0]["details"])

        assert details["ProductCode"] == "{11111111-2222-3333-4444-555555555555}"
        assert details["ProductLanguage"] == 1033
        assert details["msiPublisher"] == "Evil Corp"
        assert details["SoftwarePropertiesHash"] == "0123456789ABCDEF"
        assert details["instance_key_properties"] == {"ExplorerFileName": "evil.exe", "FolderPath": "C:\\Tools\\"}
        # The instance timestamps have no column here -- timestamp comes from
        # LastUsedTime -- so both forms of both stay in details.
        assert details["ts1_raw"] == 133_000_000_000_000_000
        assert details["ts2_raw"] == 133_000_000_000_000_001
        assert details["ts1"] == "2022-05-12T14:26:40.000000Z"
        assert details["ts2"] == "2022-05-12T14:26:40.000000Z"
        # Promoted properties are not repeated.
        for promoted in ("FolderPath", "ExplorerFileName", "LaunchCount", "FileSize", "ProductName"):
            assert promoted not in details

    def test_raw_last_used_time_survives_in_details(self, tmp_path, monkeypatch):
        """The column holds UTC; only the raw value records the offset it came with."""
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(LastUsedTime="20260401093015.123456+540"),))]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]

        assert row["timestamp"] == "2026-04-01T00:30:15.123456Z"
        assert json.loads(row["details"])["LastUsedTime"] == "20260401093015.123456+540"

    def test_instances_of_other_classes_are_not_recorded(self, tmp_path, monkeypatch):
        """The walk asks for one class, but a record is only built for that class."""
        scans = [
            NamespaceScan(
                namespace=RUA_NS,
                instances=(rua_instance(), rua_instance(class_name="__EventFilter", key="Name=Evil")),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert len(read_records(db_path)) == 1

    def test_instances_are_kept_per_namespace(self, tmp_path, monkeypatch):
        """The namespace is stored rather than assumed, so a moved class still lands."""
        scans = [
            NamespaceScan(namespace=RUA_NS, instances=(rua_instance(),)),
            NamespaceScan(namespace="root\\ccm\\Elsewhere", instances=(rua_instance(namespace="root\\ccm\\Elsewhere"),)),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert {row["namespace"] for row in read_records(db_path)} == {RUA_NS, "root\\ccm\\Elsewhere"}


# --- path derivation -------------------------------------------------------


class TestPathDerivation:
    @pytest.mark.parametrize(
        ("folder", "file_name", "expected"),
        [
            ("C:\\Tools\\", "evil.exe", "C:\\Tools\\evil.exe"),
            # Exactly one separator is removed, so a volume root keeps its own.
            ("C:\\", "evil.exe", "C:\\evil.exe"),
            ("C:\\Tools", "evil.exe", "C:\\Tools\\evil.exe"),
            ("\\\\server\\share\\", "evil.exe", "\\\\server\\share\\evil.exe"),
        ],
    )
    def test_folder_and_file_join_into_a_full_path(self, folder, file_name, expected):
        assert join_folder_and_file(folder, file_name) == expected

    @pytest.mark.parametrize(
        ("folder", "file_name"),
        [
            (None, "evil.exe"),
            ("C:\\Tools\\", None),
            ("", "evil.exe"),
            ("C:\\Tools\\", ""),
        ],
    )
    def test_a_missing_half_yields_no_path(self, folder, file_name):
        """Half a path is a value the evidence does not contain."""
        assert join_folder_and_file(folder, file_name) is None

    def test_the_halves_survive_when_the_join_does_not(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(FolderPath=ABSENT),))]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]

        assert row["path"] is None
        assert row["folder_path"] is None
        assert row["file_name"] == "evil.exe"


# --- LastUsedTime ----------------------------------------------------------


class TestTimestampHandling:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("20260401093015.123456+000", "2026-04-01T09:30:15.123456Z"),
            # +540 is UTC+9 in minutes, so the stored instant moves back nine hours.
            ("20260401093015.123456+540", "2026-04-01T00:30:15.123456Z"),
            ("20260401093015.000000-300", "2026-04-01T14:30:15.000000Z"),
            # A half-hour zone is why the offset is minutes rather than hours.
            ("20260401093015.000000+330", "2026-04-01T04:00:15.000000Z"),
        ],
    )
    def test_the_embedded_offset_decides_the_utc_value(self, value, expected):
        resolved = read_cim_datetime(value)

        assert resolved.timestamp == expected
        assert resolved.undecodable is False

    def test_unix_ms_is_derived_from_the_stored_timestamp(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(LastUsedTime="20260401093015.123456+540"),))]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]

        assert row["timestamp"] == "2026-04-01T00:30:15.123456Z"
        assert row["timestamp_unix_ms"] == 1_775_003_415_123

    @pytest.mark.parametrize("value", ["00000000000000.000000+000", ABSENT, None, ""])
    def test_a_value_that_was_never_written_is_not_a_warning(self, value):
        """Like FILETIME 0 in wmi_subscriptions, this is an absence rather than an instant."""
        resolved = read_cim_datetime(None if value is ABSENT else value)

        assert resolved.timestamp is None
        assert resolved.undecodable is False

    @pytest.mark.parametrize(
        "value",
        [
            # CIM datetime fills unknown fields with '*', the offset included.
            "20260401093015.123456+***",
            "20260401093015.123456",
            "not a datetime",
            # Parses as a shape but not as a date.
            "20261301093015.123456+000",
            "20260431093015.123456+000",
        ],
    )
    def test_a_value_that_cannot_be_read_is_flagged(self, value):
        resolved = read_cim_datetime(value)

        assert resolved.timestamp is None
        assert resolved.undecodable is True

    def test_an_unreadable_time_keeps_the_rest_of_the_record(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(LastUsedTime="20260401093015.123456+***"),))]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]

        assert row["timestamp"] is None
        assert row["timestamp_unix_ms"] is None
        assert row["path"] == "C:\\Tools\\evil.exe"
        assert row["launch_count"] == 3
        assert json.loads(row["details"])["LastUsedTime"] == "20260401093015.123456+***"
        assert [warning for warning in context.warnings if warning.startswith(W_TIMESTAMP_UNPARSED)]

    def test_unreadable_times_are_reported_once_with_a_count(self, tmp_path, monkeypatch):
        """One host can hold hundreds of instances, so the warning is aggregated."""
        instances = tuple(rua_instance(ExplorerFileName=f"evil{index}.exe", LastUsedTime="20260401093015.123456+***") for index in range(3))
        scans = [NamespaceScan(namespace=RUA_NS, instances=(*instances, rua_instance()))]

        context, _ = run_runner(tmp_path, scans, monkeypatch)
        warnings = [warning for warning in context.warnings if warning.startswith(W_TIMESTAMP_UNPARSED)]

        assert len(warnings) == 1
        assert "3 of 4" in warnings[0]

    def test_never_written_times_produce_no_warning(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(LastUsedTime="00000000000000.000000+000"),))]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert read_records(db_path)[0]["timestamp"] is None
        assert not context.warnings


# --- partial failure -------------------------------------------------------


class TestNamespaceFailureHandling:
    def test_one_failed_namespace_does_not_lose_the_others(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(namespace="root\\broken", error="UnmappedPageError: page 42 is unmapped"),
            NamespaceScan(namespace=RUA_NS, instances=(rua_instance(),)),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        warnings = [warning for warning in context.warnings if warning.startswith(W_NAMESPACE_PARSE_FAILED)]

        assert len(read_records(db_path)) == 1
        assert len(warnings) == 1
        assert "root\\broken" in warnings[0]

    def test_all_namespaces_failing_fails_the_task_as_not_retryable(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(namespace="root", error="UnmappedPageError: bad page"),
            NamespaceScan(namespace=RUA_NS, error="Error: broken"),
        ]

        with pytest.raises(RuntimeError) as raised:
            run_runner(tmp_path, scans, monkeypatch)

        assert classify_runner_failure(str(raised.value)) == (E_INVALID_DATABASE, False)

    def test_a_host_without_the_sccm_client_completes_with_zero_records(self, tmp_path, monkeypatch):
        """The class exists only where the Configuration Manager client is installed, so
        zero records is the normal outcome and not a warning (10.7節)."""
        scans = [NamespaceScan(namespace="root"), NamespaceScan(namespace="root\\cimv2")]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert read_records(db_path) == []
        assert not context.warnings

    def test_undecodable_keys_stay_separate_rows_and_are_counted(self, tmp_path, monkeypatch):
        """``instance_key`` is part of this table's unique key too, so a shared
        fallback spelling would make the second execution overwrite the first
        (GPT-5.6 H-01, ADR-0020)."""
        scans = [
            NamespaceScan(
                namespace=RUA_NS,
                instances=(
                    rua_instance(key="unresolved:" + "a" * 64, key_status=KEY_STATUS_UNRESOLVED, ExplorerFileName="first.exe"),
                    rua_instance(key="unresolved:" + "b" * 64, key_status=KEY_STATUS_UNRESOLVED, ExplorerFileName="second.exe"),
                ),
            ),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        records = read_records(db_path)

        assert {record["file_name"] for record in records} == {"first.exe", "second.exe"}
        assert {record["key_status"] for record in records} == {KEY_STATUS_UNRESOLVED}
        warnings = [warning for warning in context.warnings if warning.startswith(W_INSTANCE_KEY_UNRESOLVED)]
        assert len(warnings) == 1
        assert "2 of 2 instances" in warnings[0]


# --- raw output ------------------------------------------------------------


class TestRawOutput:
    def test_raw_jsonl_holds_every_property_of_every_instance(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(
                namespace=RUA_NS,
                instances=(rua_instance(), rua_instance(ExplorerFileName="other.exe")),
            ),
        ]

        context, _ = run_runner(tmp_path, scans, monkeypatch)
        raw_path = context.output_dir / CAPABILITY / "raw" / RAW_TOOL_NAME / RAW_FILENAME
        lines = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines()]

        assert len(lines) == 2
        assert {line["properties"]["ExplorerFileName"] for line in lines} == {"evil.exe", "other.exe"}
        # The raw value of LastUsedTime and the instance timestamps are all preserved,
        # so normalized.sqlite can be rebuilt from this file alone.
        assert lines[0]["properties"]["LastUsedTime"] == "20260401093015.123456+000"
        assert lines[0]["ts1_raw"] == 133_000_000_000_000_000

    def test_raw_is_written_even_when_nothing_is_found(self, tmp_path, monkeypatch):
        context, _ = run_runner(tmp_path, [NamespaceScan(namespace="root")], monkeypatch)
        raw_path = context.output_dir / CAPABILITY / "raw" / RAW_TOOL_NAME / RAW_FILENAME

        assert raw_path.exists()
        assert raw_path.read_text(encoding="utf-8") == ""


# --- capability wiring -----------------------------------------------------


class TestCapabilityWiring:
    def test_unsupported_artifact_type_is_rejected(self, tmp_path):
        context = make_context(tmp_path)
        context.artifact_type = ArtifactType.EVTX_DIR

        with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
            CcmRecentlyUsedAppsRunner().run(context=context, tool_path=Path(), artifact_path=tmp_path)

    def test_runner_is_dispatchable_without_an_external_tool(self):
        from atoami.runners.catalog import RUNNER_DISPATCH_TABLE

        spec = RUNNER_DISPATCH_TABLE["atoami.runners.wmi.ccm_rua.CcmRecentlyUsedAppsRunner"]

        assert spec.required_tool_key is None
        assert spec.raw_output_paths == ("raw/dissect_cim",)

    def test_schema_lookups_are_registered(self):
        """A gap here surfaces only at read time, not when config.yaml validates
        (docs/design/08-runner-contract.md「Capability追加時の読み取り側実装ポイント」)."""
        assert CAPABILITY in CAPABILITY_COLUMNS
        assert CAPABILITY in CAPABILITY_UNIQUE_COLUMNS
        assert CAPABILITY in JSON_COLUMNS

    def test_unique_key_columns_all_exist_and_are_never_null(self, tmp_path, monkeypatch):
        columns = {**dict(COMMON_COLUMNS), **dict(CAPABILITY_COLUMNS[CAPABILITY])}
        assert set(CAPABILITY_UNIQUE_COLUMNS[CAPABILITY]).issubset(columns)

        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(), rua_instance(ExplorerFileName="other.exe")))]
        _, db_path = run_runner(tmp_path, scans, monkeypatch)

        # A NULL in the unique key would make SQLite treat repeated rows as distinct
        # and silently disable the duplicate assertion (docs/design/08).
        for record in read_records(db_path):
            for column in CAPABILITY_UNIQUE_COLUMNS[CAPABILITY]:
                assert record[column] is not None

    def test_rerun_replaces_this_source_rather_than_accumulating(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(),))]

        run_runner(tmp_path, scans, monkeypatch)
        _, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert len(read_records(db_path)) == 1

    def test_the_capability_can_be_read_back_through_the_schema_lookups(self, tmp_path, monkeypatch):
        """The compatibility export reads the table without being told the capability.

        It infers one from the column set and decodes ``details`` through
        ``JSON_COLUMNS``, so this is where a gap in either lookup would surface
        (docs/design/08-runner-contract.md).
        """
        scans = [NamespaceScan(namespace=RUA_NS, instances=(rua_instance(),))]

        context, db_path = run_runner(tmp_path, scans, monkeypatch, export_normalized_json=True)
        exported = json.loads((db_path.parent / "normalized.json").read_text(encoding="utf-8"))

        assert context.capability == CAPABILITY
        assert len(exported) == 1
        record = exported[0]
        assert record["path"] == "C:\\Tools\\evil.exe"
        # details comes back as an object, not the stored JSON string.
        assert record["details"]["ProductLanguage"] == 1033
