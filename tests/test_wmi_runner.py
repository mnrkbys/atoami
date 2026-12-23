# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Tests for the ``wmi_subscriptions`` capability (DissectCimRunner).

The runner is driven through ``BaseRunner.run`` with the CIM parser replaced by
synthetic namespace scans.  ``_cim_reader`` hands the runner plain dictionaries by
design, so the whole normalization path -- raw JSONL, records, warnings, the
normalized.sqlite schema -- is exercisable without a real CIM repository
(docs/design/08-runner-contract.md).
"""

from __future__ import annotations

import json
import sqlite3
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from dissect.cim.exceptions import Error as CimError

from atoami.core.failure import classify_runner_failure
from atoami.runners.base import CAPABILITY_COLUMNS, CAPABILITY_UNIQUE_COLUMNS, COMMON_COLUMNS, JSON_COLUMNS, RunContext
from atoami.runners.wmi import _cim_reader as wmi_reader
from atoami.runners.wmi._cim_reader import (
    DEFAULT_KEY_TEXT,
    E_INVALID_DATABASE,
    KEY_STATUS_ABSENT,
    KEY_STATUS_RESOLVED,
    KEY_STATUS_UNRESOLVED,
    UNRESOLVED_KEY_PREFIX,
    W_INSTANCE_KEY_UNRESOLVED,
    W_NAMESPACE_PARSE_FAILED,
    NamespaceScan,
    format_sid,
    resolve_repository_files,
)
from atoami.runners.wmi.dissect_cim import (
    RAW_FILENAME,
    RAW_TOOL_NAME,
    W_BINDING_UNRESOLVED,
    DissectCimRunner,
    parse_object_reference,
)
from atoami.vocabulary import ArtifactType

CAPABILITY = "wmi_subscriptions"
SUBSCRIPTION_NS = "root\\subscription"

# SID S-1-5-18 (LocalSystem), in the on-disk byte layout WMI stores CreatorSID in.
LOCAL_SYSTEM_SID_BYTES = [1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0]


def make_context(tmp_path: Path, **overrides: object) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="wmi_repository_dir-001",
        artifact_type=ArtifactType.WMI_REPOSITORY_DIR,
        capability=CAPABILITY,
        output_dir=tmp_path / "out",
        export_normalized_json=False,
        **overrides,
    )


def instance(
    *,
    class_name: str,
    key: str,
    properties: dict,
    namespace: str = SUBSCRIPTION_NS,
    key_status: str = KEY_STATUS_RESOLVED,
    ts1_raw: int = 130_000_000_000_000_000,
    ts2_raw: int = 130_000_000_000_000_001,
) -> dict:
    """One neutral instance dictionary, shaped exactly as ``_cim_reader`` emits it."""
    return {
        "namespace": namespace,
        "class_name": class_name,
        "instance_key": key,
        "key_status": key_status,
        "instance_key_properties": dict(part.split("=", 1) for part in key.split(";")) if "=" in key else {},
        "ts1": "2013-01-08T20:26:40+00:00",
        "ts2": "2013-01-08T20:26:40.000000+00:00",
        "ts1_raw": ts1_raw,
        "ts2_raw": ts2_raw,
        "properties": properties,
    }


def binding(*, filter_ref: str, consumer_ref: str, key: str = "Consumer=X;Filter=Y", **overrides: object) -> dict:
    return instance(
        class_name="__FilterToConsumerBinding",
        key=key,
        properties={"Filter": filter_ref, "Consumer": consumer_ref, "CreatorSID": LOCAL_SYSTEM_SID_BYTES, **overrides},
    )


def event_filter(*, name: str, query: str = "SELECT * FROM __InstanceCreationEvent", **overrides: object) -> dict:
    return instance(
        class_name="__EventFilter",
        key=f"Name={name}",
        properties={
            "Name": name,
            "Query": query,
            "QueryLanguage": "WQL",
            "EventNamespace": "root\\cimv2",
            "CreatorSID": LOCAL_SYSTEM_SID_BYTES,
            **overrides,
        },
    )


def command_line_consumer(*, name: str, template: str = "cmd.exe /c calc.exe", **overrides: object) -> dict:
    return instance(
        class_name="CommandLineEventConsumer",
        key=f"Name={name}",
        properties={
            "Name": name,
            "CommandLineTemplate": template,
            "ExecutablePath": "C:\\Windows\\System32\\cmd.exe",
            "WorkingDirectory": "C:\\",
            "CreatorSID": LOCAL_SYSTEM_SID_BYTES,
            **overrides,
        },
    )


def script_consumer(*, name: str, script: str = 'WScript.Echo "hi"', **overrides: object) -> dict:
    return instance(
        class_name="ActiveScriptEventConsumer",
        key=f"Name={name}",
        properties={
            "Name": name,
            "ScriptText": script,
            "ScriptingEngine": "VBScript",
            "CreatorSID": LOCAL_SYSTEM_SID_BYTES,
            **overrides,
        },
    )


def unresolved_filter(*, digest: str, query: str) -> dict:
    """A filter the reader could not read a key from, as it leaves the reader.

    ``Name`` is absent because reading the key properties is what failed.
    """
    return instance(
        class_name="__EventFilter",
        key=f"{UNRESOLVED_KEY_PREFIX}{digest}",
        key_status=KEY_STATUS_UNRESOLVED,
        properties={"Query": query, "QueryLanguage": "WQL", "CreatorSID": LOCAL_SYSTEM_SID_BYTES},
    )


def run_runner(tmp_path: Path, scans: list[NamespaceScan], monkeypatch: pytest.MonkeyPatch) -> tuple[RunContext, Path]:
    """Run the capability end to end with the CIM parser replaced by ``scans``."""
    repository_dir = tmp_path / "Repository"
    repository_dir.mkdir(parents=True, exist_ok=True)

    # Patched inside the reader, not the runner: the walk and its warning rules live
    # there and are shared with ccm_recently_used_apps.
    monkeypatch.setattr(wmi_reader, "resolve_repository_files", lambda path: path)
    monkeypatch.setattr(wmi_reader, "iter_namespace_scans", lambda _files, **_kwargs: iter(scans))

    context = make_context(tmp_path)
    db_path = DissectCimRunner().run(context=context, tool_path=Path(), artifact_path=repository_dir)
    return context, db_path


def read_records(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY id")]
    finally:
        conn.close()


def by_type(records: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for record in records:
        grouped.setdefault(record["record_type"], []).append(record)
    return grouped


# --- normalization (§6.1) --------------------------------------------------


class TestSubscriptionNormalization:
    def test_complete_subscription_produces_three_bound_records(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(filter_ref='__EventFilter.Name="Evil"', consumer_ref='CommandLineEventConsumer.Name="Payload"'),
                    event_filter(name="Evil"),
                    command_line_consumer(name="Payload"),
                ),
            ),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        records = read_records(db_path)

        assert len(records) == 3
        assert {record["record_type"] for record in records} == {"binding", "filter", "consumer"}
        assert all(record["is_bound"] == 1 for record in records)
        assert not [warning for warning in context.warnings if W_BINDING_UNRESOLVED in warning]

    def test_binding_row_carries_both_resolved_names(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(filter_ref='__EventFilter.Name="Evil"', consumer_ref='CommandLineEventConsumer.Name="Payload"'),
                    event_filter(name="Evil"),
                    command_line_consumer(name="Payload"),
                ),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = by_type(read_records(db_path))["binding"][0]

        assert row["filter_name"] == "Evil"
        assert row["consumer_name"] == "Payload"
        # The binding itself carries neither payload column; those belong to the
        # consumer row it points at.
        assert row["command_line_template"] is None
        assert row["script_text"] is None

    def test_filter_without_its_consumer_is_unbound_and_warned(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(filter_ref='__EventFilter.Name="Evil"', consumer_ref='CommandLineEventConsumer.Name="Gone"'),
                    event_filter(name="Evil"),
                ),
            ),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        grouped = by_type(read_records(db_path))

        assert grouped["filter"][0]["is_bound"] == 0
        assert [warning for warning in context.warnings if warning.startswith(W_BINDING_UNRESOLVED)]

    def test_consumer_without_its_filter_is_unbound_and_warned(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(filter_ref='__EventFilter.Name="Gone"', consumer_ref='ActiveScriptEventConsumer.Name="Payload"'),
                    script_consumer(name="Payload"),
                ),
            ),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        grouped = by_type(read_records(db_path))

        assert grouped["consumer"][0]["is_bound"] == 0
        assert [warning for warning in context.warnings if warning.startswith(W_BINDING_UNRESOLVED)]

    def test_orphan_filter_and_consumer_are_still_emitted(self, tmp_path, monkeypatch):
        """A subscription half left behind by a failed create or a partial delete.

        Emitting only bindings would drop it entirely, which is the residue the
        capability exists to surface.
        """
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(event_filter(name="Orphan"), script_consumer(name="Stray")),
            ),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        records = read_records(db_path)

        assert len(records) == 2
        assert all(record["is_bound"] == 0 for record in records)
        # No binding exists, so nothing is dangling and nothing should be warned about.
        assert not [warning for warning in context.warnings if W_BINDING_UNRESOLVED in warning]

    @pytest.mark.parametrize(
        "reference",
        [
            '__EventFilter.Name="Evil"',
            '\\\\.\\root\\subscription:__EventFilter.Name="Evil"',
            '//./root/subscription:__EventFilter.Name="Evil"',
        ],
    )
    def test_both_reference_forms_resolve_to_the_same_filter(self, tmp_path, monkeypatch, reference):
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(filter_ref=reference, consumer_ref='CommandLineEventConsumer.Name="Payload"'),
                    event_filter(name="Evil"),
                    command_line_consumer(name="Payload"),
                ),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        grouped = by_type(read_records(db_path))

        assert grouped["binding"][0]["filter_name"] == "Evil"
        assert grouped["filter"][0]["is_bound"] == 1

    def test_escaped_quote_in_name_resolves(self, tmp_path, monkeypatch):
        name = 'Ev"il'
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(
                        filter_ref='__EventFilter.Name="Ev\\"il"',
                        consumer_ref='CommandLineEventConsumer.Name="Payload"',
                    ),
                    event_filter(name=name),
                    command_line_consumer(name="Payload"),
                ),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        grouped = by_type(read_records(db_path))

        assert grouped["binding"][0]["filter_name"] == name
        assert grouped["filter"][0]["is_bound"] == 1

    def test_consumer_payload_columns_stay_separate(self, tmp_path, monkeypatch):
        """``script_text`` and ``command_line_template`` are different execution
        mechanisms, so neither consumer kind fills the other's column."""
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(script_consumer(name="Script"), command_line_consumer(name="Command")),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        rows = {record["consumer_name"]: record for record in read_records(db_path)}

        assert rows["Script"]["script_text"] == 'WScript.Echo "hi"'
        assert rows["Script"]["command_line_template"] is None
        assert rows["Command"]["command_line_template"] == "cmd.exe /c calc.exe"
        assert rows["Command"]["script_text"] is None

    def test_raw_timestamps_are_preserved_in_details(self, tmp_path, monkeypatch):
        """ts1/ts2 have no documented meaning, so both raw values must survive."""
        scans = [NamespaceScan(namespace=SUBSCRIPTION_NS, instances=(event_filter(name="Evil"),))]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]
        details = json.loads(row["details"])

        assert details["ts1_raw"] == 130_000_000_000_000_000
        assert details["ts2_raw"] == 130_000_000_000_000_001
        assert details["ts2"] == "2013-01-08T20:26:40.000000Z"
        assert row["timestamp"] == "2013-01-08T20:26:40.000000Z"

    def test_unwritten_timestamp_is_null(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(instance(class_name="__EventFilter", key="Name=Evil", properties={"Name": "Evil"}, ts1_raw=0),),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]

        assert row["timestamp"] is None
        assert row["timestamp_unix_ms"] is None

    def test_action_is_null_on_every_record(self, tmp_path, monkeypatch):
        """A subscription is standing state, not a timeline event."""
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(filter_ref='__EventFilter.Name="Evil"', consumer_ref='ActiveScriptEventConsumer.Name="Payload"'),
                    event_filter(name="Evil"),
                    script_consumer(name="Payload"),
                ),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert all(record["action"] is None for record in read_records(db_path))

    def test_creator_sid_is_resolved_and_unpromoted_properties_go_to_details(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=SUBSCRIPTION_NS, instances=(event_filter(name="Evil"),))]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]
        details = json.loads(row["details"])

        assert row["creator_sid"] == "S-1-5-18"
        assert row["filter_query"] == "SELECT * FROM __InstanceCreationEvent"
        assert details["QueryLanguage"] == "WQL"
        assert details["EventNamespace"] == "root\\cimv2"
        # Promoted properties are not repeated in details.
        assert "Query" not in details
        assert "CreatorSID" not in details

    def test_binding_onto_an_unmodelled_consumer_class_leaves_the_filter_bound(self, tmp_path, monkeypatch):
        """Observed on the reference Windows 10 image: the stock ``SCM Event Log
        Filter`` is bound through ``NTEventLogEventConsumer``, a class this capability
        does not extract.  Reporting it as an unbound leftover -- or warning about it --
        would fire on essentially every host (docs/design/14-quality-and-ops.md 14.2).
        """
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(
                        filter_ref='__EventFilter.Name="SCM Event Log Filter"',
                        consumer_ref='NTEventLogEventConsumer.Name="SCM Event Log Consumer"',
                    ),
                    event_filter(name="SCM Event Log Filter"),
                ),
            ),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        grouped = by_type(read_records(db_path))

        assert grouped["filter"][0]["is_bound"] == 1
        assert not context.warnings

    def test_consumer_missing_its_optional_properties_normalizes(self, tmp_path, monkeypatch):
        """Real instances leave optional properties unset, so they never reach the
        normalizer at all; the columns they would fill must simply stay null."""
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    instance(
                        class_name="CommandLineEventConsumer",
                        key="Name=Bare",
                        properties={"Name": "Bare", "CommandLineTemplate": "calc.exe"},
                    ),
                ),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        row = read_records(db_path)[0]

        assert row["command_line_template"] == "calc.exe"
        assert row["script_text"] is None
        assert row["creator_sid"] is None

    def test_binding_keeps_its_raw_object_paths_in_details(self, tmp_path, monkeypatch):
        """The parsed name drops the namespace the reference points into."""
        reference = '\\\\.\\root\\subscription:__EventFilter.Name="Evil"'
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(binding(filter_ref=reference, consumer_ref='CommandLineEventConsumer.Name="Payload"'),),
            ),
        ]

        _, db_path = run_runner(tmp_path, scans, monkeypatch)
        details = json.loads(by_type(read_records(db_path))["binding"][0]["details"])

        assert details["Filter"] == reference


# --- partial failure (§3.5) ------------------------------------------------


class TestNamespaceFailureHandling:
    def test_one_failed_namespace_does_not_lose_the_others(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(namespace="root\\broken", error="UnmappedPageError: page 42 is unmapped"),
            NamespaceScan(namespace=SUBSCRIPTION_NS, instances=(event_filter(name="Evil"),)),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        records = read_records(db_path)

        assert len(records) == 1
        warnings = [warning for warning in context.warnings if warning.startswith(W_NAMESPACE_PARSE_FAILED)]
        assert len(warnings) == 1
        assert "root\\broken" in warnings[0]
        assert "UnmappedPageError" in warnings[0]

    def test_all_namespaces_failing_fails_the_task(self, tmp_path, monkeypatch):
        """Nothing could be read, so zero records would be indistinguishable from
        "this host had no WMI persistence"."""
        scans = [
            NamespaceScan(namespace="root", error="UnmappedPageError: bad page"),
            NamespaceScan(namespace=SUBSCRIPTION_NS, error="Error: broken"),
        ]

        with pytest.raises(RuntimeError, match=E_INVALID_DATABASE):
            run_runner(tmp_path, scans, monkeypatch)

    def test_unreadable_repository_is_classified_as_not_retryable(self, tmp_path, monkeypatch):
        """The bytes are the evidence, so a re-run reads the same broken repository.

        PARSE defaults to retryable, which is why this needs its own code
        (docs/design/14-quality-and-ops.md 14.2「既定retryableの例外」).
        """
        scans = [NamespaceScan(namespace="root", error="InvalidDatabaseError: corrupt")]

        with pytest.raises(RuntimeError) as raised:
            run_runner(tmp_path, scans, monkeypatch)

        assert classify_runner_failure(str(raised.value)) == (E_INVALID_DATABASE, False)

    def test_repository_with_no_subscriptions_completes_with_zero_records(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace="root"), NamespaceScan(namespace="root\\cimv2")]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert read_records(db_path) == []
        assert not context.warnings

    def test_undecodable_keys_stay_separate_rows_and_are_counted(self, tmp_path, monkeypatch):
        """Two filters whose keys could not be read must not merge into one row.

        ``instance_key`` is part of the unique key, so the shared ``default``
        spelling made the second row update the first: one subscription vanished
        from a store that still looked complete (GPT-5.6 H-01, ADR-0020).
        """
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    unresolved_filter(digest="a" * 64, query="SELECT * FROM FirstEvent"),
                    unresolved_filter(digest="b" * 64, query="SELECT * FROM SecondEvent"),
                ),
            ),
        ]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)
        records = read_records(db_path)

        assert {record["filter_query"] for record in records} == {"SELECT * FROM FirstEvent", "SELECT * FROM SecondEvent"}
        assert {record["key_status"] for record in records} == {KEY_STATUS_UNRESOLVED}
        warnings = [warning for warning in context.warnings if warning.startswith(W_INSTANCE_KEY_UNRESOLVED)]
        assert len(warnings) == 1
        assert "2 of 2 instances" in warnings[0]

    def test_a_readable_repository_is_not_warned_about(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=SUBSCRIPTION_NS, instances=(event_filter(name="Evil"),))]

        context, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert read_records(db_path)[0]["key_status"] == KEY_STATUS_RESOLVED
        assert not [warning for warning in context.warnings if warning.startswith(W_INSTANCE_KEY_UNRESOLVED)]


# --- raw output (§3.1) -----------------------------------------------------


class TestRawOutput:
    def test_raw_jsonl_holds_every_property_of_every_instance(self, tmp_path, monkeypatch):
        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(event_filter(name="Evil"), command_line_consumer(name="Payload")),
            ),
        ]

        context, _ = run_runner(tmp_path, scans, monkeypatch)
        raw_path = context.output_dir / CAPABILITY / "raw" / RAW_TOOL_NAME / RAW_FILENAME
        lines = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines()]

        assert len(lines) == 2
        assert {line["class_name"] for line in lines} == {"__EventFilter", "CommandLineEventConsumer"}
        # CreatorSID is promoted to a column and dropped from details, so raw is the
        # only place its byte form survives.
        assert lines[0]["properties"]["CreatorSID"] == LOCAL_SYSTEM_SID_BYTES
        assert lines[0]["ts1_raw"] == 130_000_000_000_000_000

    def test_raw_is_written_even_when_nothing_is_found(self, tmp_path, monkeypatch):
        context, _ = run_runner(tmp_path, [NamespaceScan(namespace="root")], monkeypatch)
        raw_path = context.output_dir / CAPABILITY / "raw" / RAW_TOOL_NAME / RAW_FILENAME

        assert raw_path.exists()
        assert raw_path.read_text(encoding="utf-8") == ""


# --- object path parsing ---------------------------------------------------


class TestObjectReferenceParsing:
    @pytest.mark.parametrize(
        ("reference", "expected"),
        [
            ('__EventFilter.Name="Evil"', ("__EventFilter", "Evil")),
            ("__EventFilter.Name='Evil'", ("__EventFilter", "Evil")),
            ('\\\\.\\root\\subscription:__EventFilter.Name="Evil"', ("__EventFilter", "Evil")),
            ('CommandLineEventConsumer.Name="A B"', ("CommandLineEventConsumer", "A B")),
            ('__EventFilter.Name="Ev\\"il"', ("__EventFilter", 'Ev"il')),
            # A backslash that is not an escape must survive: paths appear in names.
            ('__EventFilter.Name="C:\\Windows"', ("__EventFilter", "C:\\Windows")),
        ],
    )
    def test_supported_forms(self, reference, expected):
        assert parse_object_reference(reference) == expected

    @pytest.mark.parametrize("reference", ["", "__EventFilter", None, 42])
    def test_unparseable_values_return_none(self, reference):
        assert parse_object_reference(reference) is None


class TestSidFormatting:
    def test_byte_array_becomes_sid_text(self):
        assert format_sid(LOCAL_SYSTEM_SID_BYTES) == "S-1-5-18"

    @pytest.mark.parametrize("value", [None, "not-a-sid", [], 42])
    def test_undecodable_values_are_not_observed(self, value):
        assert format_sid(value) is None


# --- member file resolution (§6.2) -----------------------------------------


def write_repository(directory: Path, names: list[str]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).write_bytes(b"")
    return directory


class TestRepositoryFileResolution:
    @pytest.mark.parametrize(
        "names",
        [
            ["INDEX.BTR", "OBJECTS.DATA", "MAPPING1.MAP", "MAPPING2.MAP", "MAPPING3.MAP"],
            ["index.btr", "objects.data", "mapping1.map", "mapping2.map", "mapping3.map"],
            ["Index.Btr", "Objects.Data", "Mapping1.Map", "Mapping2.Map", "Mapping3.Map"],
        ],
    )
    def test_filename_case_does_not_matter(self, tmp_path, names):
        """``CIM.from_directory()`` hardcodes upper case and cannot open the others."""
        files = resolve_repository_files(write_repository(tmp_path / "Repository", names))

        assert files.index.name.lower() == "index.btr"
        assert files.objects.name.lower() == "objects.data"
        assert len(files.mappings) == 3

    def test_two_mapping_files_are_accepted(self, tmp_path):
        """XP-era repositories ship MAPPING1/2 plus MAPPING.VER, never three."""
        files = resolve_repository_files(
            write_repository(tmp_path / "Repository", ["INDEX.BTR", "OBJECTS.DATA", "MAPPING1.MAP", "MAPPING2.MAP", "MAPPING.VER"]),
        )

        assert [path.name for path in files.mappings] == ["MAPPING1.MAP", "MAPPING2.MAP"]

    def test_mappings_are_ordered_numerically(self, tmp_path):
        files = resolve_repository_files(
            write_repository(
                tmp_path / "Repository",
                ["INDEX.BTR", "OBJECTS.DATA", "MAPPING10.MAP", "MAPPING2.MAP", "MAPPING1.MAP"],
            ),
        )

        assert [path.name for path in files.mappings] == ["MAPPING1.MAP", "MAPPING2.MAP", "MAPPING10.MAP"]

    @pytest.mark.parametrize(
        "names",
        [
            ["INDEX.BTR", "MAPPING1.MAP"],
            ["OBJECTS.DATA", "MAPPING1.MAP"],
            ["INDEX.BTR", "OBJECTS.DATA"],
        ],
    )
    def test_every_member_file_is_mandatory(self, tmp_path, names):
        """Unlike ntfs_metadata_dir, no member is optional: the index resolves through
        the current mapping into the object store, so a missing one ends the parse."""
        with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
            resolve_repository_files(write_repository(tmp_path / "Repository", names))

    def test_missing_directory_is_input_not_found(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
            resolve_repository_files(tmp_path / "absent")

    def test_unopenable_repository_is_an_invalid_database(self, tmp_path):
        """Drives the real parser: every member file is present but not a CIM database."""
        repository = write_repository(
            tmp_path / "Repository",
            ["INDEX.BTR", "OBJECTS.DATA", "MAPPING1.MAP", "MAPPING2.MAP", "MAPPING3.MAP"],
        )
        for name in ("MAPPING1.MAP", "MAPPING2.MAP", "MAPPING3.MAP"):
            (repository / name).write_bytes(struct.pack("<I", 0) * 16)

        with pytest.raises(RuntimeError, match=E_INVALID_DATABASE):
            DissectCimRunner().run(context=make_context(tmp_path), tool_path=Path(), artifact_path=repository)


class FakeInstance:
    """The parts of ``dissect.cim.Instance`` the neutral conversion reads.

    ``key`` may be given an exception to raise instead of a value, which is how a CIM
    repository whose key properties cannot be decoded reaches the adapter.
    """

    def __init__(self, *, key: dict | Exception, payload: bytes) -> None:
        self._key = key
        self.properties: dict = {}
        self.class_instance = SimpleNamespace(
            ts1=None,
            ts2=None,
            header=SimpleNamespace(ts1=0, ts2=0, remaining_data=payload),
        )

    @property
    def key(self) -> dict:
        if isinstance(self._key, Exception):
            raise self._key
        return self._key


def to_neutral(*, key: dict | Exception, payload: bytes) -> dict:
    """Convert one fake instance the way the reader converts a parsed one."""
    return wmi_reader._to_neutral(
        namespace=SimpleNamespace(name=SUBSCRIPTION_NS),
        class_=SimpleNamespace(name="__EventFilter"),
        instance=FakeInstance(key=key, payload=payload),
    )


class TestPropertyExtraction:
    """``_cim_reader``'s contract: what it puts in the neutral dictionary.

    Covered here rather than through the runner because the behaviour is a property of
    the parser adapter, and the bug it guards against was only reachable with a real
    repository (see ``TestRealRepository``).
    """

    def test_uninitialized_properties_are_omitted_not_raised(self):
        """``ClassInstanceProperty.value`` raises for a property the instance never set.

        Real ``root\\subscription`` instances have several, so letting that propagate
        cost the entire namespace and produced zero records on the reference image.
        """

        class FakeProperty:
            def __init__(self, value, *, initialized) -> None:
                self._value = value
                self.is_initialized = initialized

            @property
            def value(self):
                if not self.is_initialized:
                    msg = "Property is not initialized"
                    raise ValueError(msg)
                return self._value

        properties = {
            "Name": FakeProperty("Evil", initialized=True),
            "ScriptFileName": FakeProperty(None, initialized=False),
        }

        extracted = wmi_reader._properties(SimpleNamespace(properties=properties))

        assert extracted == {"Name": "Evil"}

    def test_a_readable_key_is_spelled_from_its_properties(self):
        neutral = to_neutral(key={"Name": "Evil"}, payload=b"\x01")

        assert neutral["instance_key"] == "Name=Evil"
        assert neutral["key_status"] == KEY_STATUS_RESOLVED

    def test_a_class_without_key_properties_keeps_the_default_spelling(self):
        """``default`` is what other WMI tooling prints, and it is not a failure."""
        neutral = to_neutral(key={}, payload=b"\x01")

        assert neutral["instance_key"] == DEFAULT_KEY_TEXT
        assert neutral["key_status"] == KEY_STATUS_ABSENT

    def test_two_undecodable_keys_get_two_identities(self):
        """Degrading both to ``default`` made them one row in the normalized store.

        The unique key holds ``instance_key``, so a constant fallback merges every
        instance that reaches it (GPT-5.6 H-01, ADR-0020).
        """
        first = to_neutral(key=ValueError("bad key"), payload=b"first instance")
        second = to_neutral(key=ValueError("bad key"), payload=b"second instance")

        assert first["key_status"] == second["key_status"] == KEY_STATUS_UNRESOLVED
        assert first["instance_key"].startswith(UNRESOLVED_KEY_PREFIX)
        assert first["instance_key"] != second["instance_key"]
        assert DEFAULT_KEY_TEXT not in {first["instance_key"], second["instance_key"]}

    def test_a_provisional_identity_is_the_same_on_every_run(self):
        """It digests stored bytes, so a re-run updates the row instead of adding one."""
        payload = b"the same instance, read twice"

        first = to_neutral(key=CimError("bad key"), payload=payload)
        second = to_neutral(key=CimError("bad key"), payload=payload)

        assert first["instance_key"] == second["instance_key"]


# --- capability wiring -----------------------------------------------------


class TestCapabilityWiring:
    def test_unsupported_artifact_type_is_rejected(self, tmp_path):
        context = make_context(tmp_path)
        context.artifact_type = ArtifactType.EVTX_DIR

        with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
            DissectCimRunner().run(context=context, tool_path=Path(), artifact_path=tmp_path)

    def test_runner_is_dispatchable_without_an_external_tool(self):
        from atoami.runners.catalog import RUNNER_DISPATCH_TABLE

        spec = RUNNER_DISPATCH_TABLE["atoami.runners.wmi.dissect_cim.DissectCimRunner"]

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

        scans = [
            NamespaceScan(
                namespace=SUBSCRIPTION_NS,
                instances=(
                    binding(filter_ref='__EventFilter.Name="Evil"', consumer_ref='CommandLineEventConsumer.Name="Payload"'),
                    event_filter(name="Evil"),
                    command_line_consumer(name="Payload"),
                ),
            ),
        ]
        _, db_path = run_runner(tmp_path, scans, monkeypatch)

        # A NULL in the unique key would make SQLite treat repeated rows as distinct
        # and silently disable the duplicate assertion (docs/design/08).
        for record in read_records(db_path):
            for column in CAPABILITY_UNIQUE_COLUMNS[CAPABILITY]:
                assert record[column] is not None

    def test_rerun_replaces_this_source_rather_than_accumulating(self, tmp_path, monkeypatch):
        scans = [NamespaceScan(namespace=SUBSCRIPTION_NS, instances=(event_filter(name="Evil"),))]

        run_runner(tmp_path, scans, monkeypatch)
        _, db_path = run_runner(tmp_path, scans, monkeypatch)

        assert len(read_records(db_path)) == 1


# --- integration against a real repository (§6.3) --------------------------

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "wmi_repository"


@pytest.mark.skipif(
    not (FIXTURE_DIR / "OBJECTS.DATA").exists(),
    reason="no real CIM repository fixture in tests/fixtures/wmi_repository (TODO: acquire one)",
)
class TestRealRepository:
    """Runs the unmocked parser over a real repository when a fixture is present.

    The fixture is deliberately not synthesized: a hand-built OBJECTS.DATA would only
    prove the parser reads what this test wrote, not that it reads what Windows writes.
    """

    def test_real_repository_parses(self, tmp_path):
        context = make_context(tmp_path)
        db_path = DissectCimRunner().run(context=context, tool_path=Path(), artifact_path=FIXTURE_DIR)
        records = read_records(db_path)

        assert all(record["record_type"] in {"binding", "filter", "consumer"} for record in records)
        assert (context.output_dir / CAPABILITY / "raw" / RAW_TOOL_NAME / RAW_FILENAME).exists()
