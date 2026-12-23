# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.evtx.evtx_dump import EvtxDumpRunner, run_evtx_dump_on_file
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch


def _read_records_from_db(path: Path) -> list[dict[str, object]]:
    json_path = path.parent / "_test_readback.json"
    BaseRunner.export_db_to_json(db_path=path, json_path=json_path)
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    finally:
        if json_path.exists():
            json_path.unlink()


TS_REMOTE_CONNECTION = "Microsoft-Windows-TerminalServices-RemoteConnectionManager/Operational"
TS_LOCAL_SESSION = "Microsoft-Windows-TerminalServices-LocalSessionManager/Operational"
WMI_ACTIVITY = "Microsoft-Windows-WMI-Activity/Operational"


def _event(
    *,
    channel: str,
    event_id: int,
    second: int,
    record_id: int | None = None,
    event_data: dict[str, object] | None = None,
    user_data: dict[str, object] | None = None,
) -> str:
    """Build one evtx_dump JSONL line.

    ``record_id`` is what separates rows in the store; ``second`` only spreads the
    events out in time (docs/design/10-normalized-schema.md).
    """
    system: dict[str, object] = {
        "TimeCreated": {"#attributes": {"SystemTime": f"2026-03-31T23:13:{second:02d}.893666Z"}},
        "Level": 4,
        "Channel": channel,
        "EventID": event_id,
        "Computer": "host-1",
    }
    if record_id is not None:
        system["EventRecordID"] = record_id
    body: dict[str, object] = {"System": system}
    if event_data is not None:
        body["EventData"] = event_data
    if user_data is not None:
        body["UserData"] = user_data
    return json.dumps({"Event": body}, ensure_ascii=False)


def _run_timeline_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[str]) -> list[dict[str, object]]:
    """Run as event_timeline and return the normalized records in store order."""
    context, normalized_path = _run_timeline_capability(tmp_path, monkeypatch, events)
    _ = context
    return _read_records_from_db(normalized_path)


def _run_timeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[str]) -> dict[int, dict[str, object]]:
    """Run as event_timeline and return the normalized records keyed by event_id."""
    return {int(record["event_id"]): record for record in _run_timeline_records(tmp_path, monkeypatch, events)}


def _run_timeline_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
) -> tuple[RunContext, Path]:
    """Run the event_timeline capability and return the context and normalized.sqlite."""
    evtx_dump_path = tmp_path / "evtx_dump.exe"
    evtx_dump_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(events) + "\n", encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )
    runner = EvtxDumpRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, evtx_dump_path=evtx_dump_path, evtx_dir=evtx_dir)
    return context, normalized_path


def test_evtx_dump_runner_keeps_records_sharing_a_timestamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Distinct records written in the same 100ns tick stay distinct rows.

    Windows regularly writes several records at one instant (a 4624/4672 pair,
    consecutive 4648s, PnP events for sibling devices).  Only record_id separates
    them, so a key built from timestamp/event_id/computer would collapse them
    (docs/design/10-normalized-schema.md).
    """
    events = [
        _event(channel="Security", event_id=4648, second=14, record_id=8658447, event_data={"TargetUserName": "UMFD-0"}),
        _event(channel="Security", event_id=4648, second=14, record_id=8658448, event_data={"TargetUserName": "UMFD-1"}),
    ]
    context, normalized_path = _run_timeline_capability(tmp_path, monkeypatch, events)

    records = _read_records_from_db(normalized_path)
    assert [record["record_id"] for record in records] == [8658447, 8658448]
    assert {record["timestamp"] for record in records} == {"2026-03-31T23:13:14.893666Z"}
    assert context.warnings == []


def test_evtx_dump_runner_does_not_warn_on_its_null_rule_title(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """evtx_dump rows carry no rule_title, so the UNIQUE key never fires for them.

    SQLite treats NULLs in a UNIQUE index as distinct, so both rows are kept and
    nothing is lost — and a warning that claims otherwise would be false
    (docs/design/08-runner-contract.md).
    """
    event = _event(channel="Security", event_id=4624, second=14, record_id=8658447)
    context, normalized_path = _run_timeline_capability(tmp_path, monkeypatch, [event, event])

    records = _read_records_from_db(normalized_path)
    assert len(records) == 2
    assert all(record["rule_title"] is None for record in records)
    assert context.warnings == []


def test_run_evtx_dump_on_file_executes_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evtx_dump_path = tmp_path / "evtx_dump.exe"
    evtx_dump_path.write_text("", encoding="utf-8")
    evtx_file = tmp_path / "Security.evtx"
    evtx_file.write_text("dummy", encoding="utf-8")
    output_path = tmp_path / "out" / "security.jsonl"

    def _fake_evtx_dump(command: list[str], stdout: object) -> tuple[int, str, str]:
        assert stdout == subprocess.PIPE
        assert command[0] == str(evtx_dump_path)
        assert command[1] == str(evtx_file)
        assert command[2:] == ["-o", "jsonl", "-f", str(output_path)]
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:13:04.893666Z"}},"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"}}}\n',
            encoding="utf-8",
        )
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake_evtx_dump)

    run_evtx_dump_on_file(evtx_dump_path=evtx_dump_path, evtx_file=evtx_file, output_path=output_path)
    assert output_path.exists()


def test_evtx_dump_runner_timeline_normalization_from_multiple_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evtx_dump_path = tmp_path / "evtx_dump.exe"
    evtx_dump_path.write_text("", encoding="utf-8")

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    nested = evtx_dir / "nested"
    nested.mkdir(parents=True)
    (nested / "System.evtx").write_text("dummy", encoding="utf-8")

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        timestamp = "2026-03-31T23:13:04.893666Z" if evtx_file.name == "Security.evtx" else "2026-03-31T23:14:04.893666Z"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            f'{{"Event":{{"System":{{"TimeCreated":{{"#attributes":{{"SystemTime":"{timestamp}"}}}},"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"}},"EventData":{{"TargetUserName":"alice"}}}}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = EvtxDumpRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, evtx_dump_path=evtx_dump_path, evtx_dir=evtx_dir)

    assert normalized_path.exists()
    records = _read_records_from_db(normalized_path)
    assert len(records) == 2
    assert records[0]["_source"] == "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
    # evtx_dump runs no detection rules, so rule_title is always null (design 10.2)
    assert records[0]["rule_title"] is None
    # No rule is evaluated, so there is no level or rule ID either (ADR-0137), and the file is named relative to the artifact.
    assert records[0]["level"] is None
    assert records[0]["rule_id"] is None
    assert {record["source_file"] for record in records} == {"Security.evtx", "nested/System.evtx"}
    # details carries raw_event_level and EventData
    import json as _json

    details = _json.loads(records[0]["details"]) if isinstance(records[0].get("details"), str) else records[0].get("details") or {}
    assert details.get("raw_event_level") == "4 (Information)"
    assert details.get("EventData", {}).get("TargetUserName") == "alice"


def test_evtx_dump_runner_expands_percent_codes_in_event_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evtx_dump_path = tmp_path / "evtx_dump.exe"
    evtx_dump_path.write_text("", encoding="utf-8")

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:13:04.893666Z"}},'
            '"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"},'
            '"EventData":{"ImpersonationLevel":"%%1833","ElevatedToken":"%%1842","Unmapped":"%%9999999"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = EvtxDumpRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, evtx_dump_path=evtx_dump_path, evtx_dir=evtx_dir)
    records = _read_records_from_db(normalized_path)

    details = json.loads(records[0]["details"]) if isinstance(records[0].get("details"), str) else records[0].get("details") or {}
    event_data = details.get("EventData", {})
    # Known codes expand to "<text> (%%NNNN)", keeping the original code
    assert event_data.get("ImpersonationLevel") == "Impersonation (%%1833)"
    assert event_data.get("ElevatedToken") == "Yes (%%1842)"
    # Unknown codes are left untouched
    assert event_data.get("Unmapped") == "%%9999999"


def test_evtx_dump_runner_extracts_normalized_dimensions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            _event(
                channel="Security",
                event_id=4624,
                second=1,
                event_data={"SubjectUserName": "DC01$", "TargetUserName": "alice", "IpAddress": "::ffff:10.1.1.50"},
            ),
            _event(
                channel="Security",
                event_id=4648,
                second=2,
                event_data={
                    "SubjectUserName": "alice",
                    "TargetUserName": "admin",
                    "IpAddress": "10.1.1.50",
                    "TargetServerName": "FS01",
                },
            ),
        ],
    )

    logon = records[4624]
    assert logon["subject_user"] == "DC01$"
    assert logon["target_user"] == "alice"
    # IPv4-mapped IPv6 is unwrapped to IPv4
    assert logon["src_ip"] == "10.1.1.50"
    assert logon["target_resource"] is None

    explicit = records[4648]
    assert explicit["subject_user"] == "alice"
    assert explicit["target_user"] == "admin"
    assert explicit["dst_host"] == "FS01"
    assert explicit["target_resource"] is None


def test_evtx_dump_runner_normalizes_dimension_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            # "-" and the empty string are EVTX "no value" sentinels
            _event(
                channel="Security",
                event_id=4625,
                second=1,
                event_data={"SubjectUserName": "", "TargetUserName": "CORP\\bob", "IpAddress": "-"},
            ),
            # A local logon is kept rather than discarded
            _event(
                channel="Security",
                event_id=4771,
                second=2,
                event_data={"TargetUserName": "carol", "IpAddress": "::1"},
            ),
            # Values not parseable as an IP are preserved verbatim
            _event(
                channel="Security",
                event_id=4776,
                second=3,
                event_data={"TargetUserName": "dave", "Workstation": "WKS01"},
            ),
        ],
    )

    failed = records[4625]
    assert failed["subject_user"] is None
    assert failed["target_user"] == "bob"
    assert failed["src_ip"] is None

    assert records[4771]["src_ip"] == "::1"
    assert records[4776]["target_user"] == "dave"


def test_evtx_dump_runner_reads_dimensions_from_user_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            _event(
                channel="Security",
                event_id=1102,
                second=1,
                user_data={"LogFileCleared": {"SubjectUserName": "mallory", "SubjectDomainName": "CORP"}},
            ),
            _event(
                channel=TS_REMOTE_CONNECTION,
                event_id=1149,
                second=2,
                user_data={"EventXML": {"Param1": "alice", "Param2": "CORP", "Param3": "203.0.113.9"}},
            ),
            _event(
                channel=TS_LOCAL_SESSION,
                event_id=25,
                second=3,
                user_data={"EventXML": {"User": "CORP\\alice", "Address": "203.0.113.9"}},
            ),
        ],
    )

    # A log clear records only the actor, so it feeds subject_user
    cleared = records[1102]
    assert cleared["subject_user"] == "mallory"
    assert cleared["target_user"] is None
    # UserData keeps its wrapper element in details
    assert cleared["details"]["UserData"]["LogFileCleared"]["SubjectDomainName"] == "CORP"

    rdp_auth = records[1149]
    assert rdp_auth["target_user"] == "alice"
    assert rdp_auth["src_ip"] == "203.0.113.9"

    reconnect = records[25]
    assert reconnect["target_user"] == "alice"
    assert reconnect["src_ip"] == "203.0.113.9"


def test_evtx_dump_runner_reads_wmi_activity_dimensions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Field names and wrapper elements are taken from a real WMI-Activity log.

    Every event nests its payload under an operation-specific wrapper whose name
    differs per event id, and the upstream spellings are inconsistent (``Processid``,
    ``CONSUMER``); both are reproduced verbatim here.
    """
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            _event(
                channel=WMI_ACTIVITY,
                event_id=5858,
                second=1,
                user_data={
                    "Operation_ClientFailure": {
                        "ClientMachine": "WORKSTATION-7",
                        "User": "CORP\\mallory",
                        "ClientProcessId": 6000,
                        "Operation": "Start IWbemServices::ExecQuery",
                        "ResultCode": "0x80041003",
                    },
                },
            ),
            _event(
                channel=WMI_ACTIVITY,
                event_id=5859,
                second=2,
                # Observed on the reference image: this event records the account as a
                # SID. It carries no backslash, so DOMAIN\user handling leaves it whole.
                user_data={
                    "Operation_EssStarted": {
                        "NamespaceName": "//./root/CIMV2",
                        "Query": "select * from MSFT_SCMEventLogEvent",
                        "User": "S-1-5-32-544",
                        "Processid": 2680,
                    },
                },
            ),
            _event(
                channel=WMI_ACTIVITY,
                event_id=5860,
                second=3,
                user_data={
                    "Operation_TemporaryEssStarted": {
                        "NamespaceName": "ROOT\\SecurityCenter",
                        "User": "NT AUTHORITY\\LOCAL SERVICE",
                        "Processid": 6512,
                        "ClientMachine": "WORKSTATION-7",
                    },
                },
            ),
            _event(
                channel=WMI_ACTIVITY,
                event_id=5861,
                second=4,
                user_data={
                    "Operation_ESStoConsumerBinding": {
                        "Namespace": "//./root/subscription",
                        "ESS": "Evil Filter",
                        "CONSUMER": 'CommandLineEventConsumer="Evil Consumer"',
                    },
                },
            ),
        ],
    )

    # The account that ran the operation is the actor, so it feeds subject_user, and
    # the client host is the "where from" axis even though it is not an address.
    failure = records[5858]
    assert failure["subject_user"] == "mallory"
    assert failure["target_user"] is None
    assert (failure["src_ip"], failure["src_host"]) == (None, "WORKSTATION-7")
    assert failure["target_resource"] is None

    assert records[5859]["subject_user"] == "S-1-5-32-544"
    assert records[5859]["src_host"] is None

    assert records[5860]["subject_user"] == "LOCAL SERVICE"
    assert records[5860]["src_host"] == "WORKSTATION-7"

    # 5861 records neither an account nor a client, so every dimension stays null --
    # but the binding it registered is still preserved in details, which is what makes
    # the event usable alongside wmi_subscriptions (10.7節).
    binding = records[5861]
    assert [binding[column] for column in ("subject_user", "target_user", "src_ip", "target_resource")] == [None] * 4
    payload = binding["details"]["UserData"]["Operation_ESStoConsumerBinding"]
    assert payload["CONSUMER"] == 'CommandLineEventConsumer="Evil Consumer"'
    assert payload["ESS"] == "Evil Filter"


def test_evtx_dump_runner_dimension_mapping_is_channel_scoped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            _event(
                channel="Security",
                event_id=4769,
                second=1,
                event_data={"TargetUserName": "alice", "IpAddress": "10.1.1.50", "ServiceName": "cifs/FS01"},
            ),
            _event(
                channel="System",
                event_id=7045,
                second=2,
                event_data={"ServiceName": "PSEXESVC", "AccountName": "LocalSystem", "ImagePath": "C:\\Windows\\PSEXESVC.exe"},
            ),
        ],
    )

    # ServiceName on Security 4769 is the accessed service
    assert records[4769]["target_resource"] == "cifs/FS01"
    # ServiceName on System 7045 is a Windows service name, a different concept
    service = records[7045]
    assert service["target_resource"] is None
    assert service["target_user"] == "LocalSystem"
    assert service["subject_user"] is None


def test_evtx_dump_runner_group_membership_falls_back_to_member_sid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            _event(
                channel="Security",
                event_id=4732,
                second=1,
                event_data={
                    "SubjectUserName": "admin",
                    "TargetUserName": "Administrators",
                    "MemberName": "-",
                    "MemberSid": "S-1-5-21-1111-2222-3333-1001",
                },
            ),
        ],
    )

    added = records[4732]
    assert added["subject_user"] == "admin"
    # TargetUserName is the group; the member is MemberName, falling back to MemberSid
    assert added["target_user"] == "S-1-5-21-1111-2222-3333-1001"


def test_evtx_dump_runner_leaves_dimensions_null_for_unmapped_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            _event(
                channel="Security",
                event_id=4688,
                second=1,
                event_data={"SubjectUserName": "alice", "NewProcessName": "C:\\Windows\\cmd.exe"},
            ),
        ],
    )

    created = records[4688]
    assert [created["subject_user"], created["target_user"], created["src_ip"], created["target_resource"]] == [None] * 4
    # Raw values stay in details even for events absent from the mapping table
    assert created["details"]["EventData"]["SubjectUserName"] == "alice"


def test_evtx_dump_runner_never_puts_a_username_in_process_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An event carrying a user but no ProcessId leaves process_id null.

    process_id is mapped from ProcessId alone (docs/design/10-normalized-schema.md).
    The username belongs to the normalized dimension columns, and letting it fall
    through to process_id would make that column useless as a group_by axis.
    """
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            _event(
                channel="Security",
                event_id=4624,
                second=1,
                record_id=1,
                event_data={"TargetUserName": "alice", "IpAddress": "10.0.0.5"},
            ),
        ],
    )

    record = records[4624]
    assert record["process_id"] is None
    # The username is not lost: it reaches the canonical dimension column instead.
    assert record["target_user"] == "alice"


def test_evtx_dump_runner_keeps_process_id_when_the_event_carries_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real ProcessId is still mapped through; only the username fallback is gone."""
    records = _run_timeline(
        tmp_path,
        monkeypatch,
        [
            _event(
                channel="Security",
                event_id=4624,
                second=2,
                record_id=2,
                event_data={"TargetUserName": "alice", "ProcessId": "0x1f4"},
            ),
        ],
    )

    assert records[4624]["process_id"] == 500


def test_evtx_dump_runner_skips_vss_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evtx_dump_path = tmp_path / "evtx_dump.exe"
    evtx_dump_path.write_text("", encoding="utf-8")

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    vss_dir = evtx_dir / "vss"
    vss_dir.mkdir(parents=True)
    (vss_dir / "Ignored.evtx").write_text("dummy", encoding="utf-8")

    called_files: list[Path] = []

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, output_path)
        called_files.append(evtx_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Event":{"System":{"TimeCreated":{"#attributes":{"SystemTime":"2026-03-31T23:13:04.893666Z"}},"Level":4,"Channel":"Security","EventID":4624,"Computer":"host-1"}}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = EvtxDumpRunner()
    runner.run_from_evtx_dir(context=context, evtx_dump_path=evtx_dump_path, evtx_dir=evtx_dir)

    assert len(called_files) == 1
    assert called_files[0].name == "Security.evtx"


def test_evtx_dump_runner_accepts_flat_alias_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evtx_dump_path = tmp_path / "evtx_dump.exe"
    evtx_dump_path.write_text("", encoding="utf-8")

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")

    def _fake_evtx_dump_run(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"timestamp":"2026-03-31T23:13:04.893666Z","level":"medium","channel":"Security","event_id":{"value":"900"},"computer":"host-1","rule_title":"Flat Rule","rule_id":"flat-900","user":"bob","extra":1}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake_evtx_dump_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = EvtxDumpRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, evtx_dump_path=evtx_dump_path, evtx_dir=evtx_dir)
    records = _read_records_from_db(normalized_path)

    assert len(records) == 1
    assert records[0]["event_id"] == 900
    # rule_title is always null on the evtx_dump path (design 10.2)
    assert records[0]["rule_title"] is None
    # level is null as well, since evtx_dump runs no detection rules
    assert records[0]["level"] is None
    assert records[0]["rule_id"] is None
    # "user":"bob" must not leak into process_id on the flat path either
    assert records[0]["process_id"] is None


def test_evtx_dump_runner_rejects_disk_image_for_now(tmp_path: Path) -> None:
    evtx_dump_path = tmp_path / "evtx_dump.exe"
    evtx_dump_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    context = RunContext(
        host_id="host-1",
        artifact_id="disk-001",
        artifact_type=ArtifactType.DISK_IMAGE,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = EvtxDumpRunner()
    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        runner.run(context=context, tool_path=evtx_dump_path, artifact_path=evtx_dir)


# --- evtx_dump 0.16 and later: exit 3 = some records or chunks could not be read (ADR-0255) ----------------------------------------------


def _evtx_dump_with_exit(
    monkeypatch: pytest.MonkeyPatch, exits: dict[str, int], stderr: str = "Failed to dump the next record.\nCaused by: bad chunk\n"
) -> None:
    def _fake(command: list[str], _stdout: object) -> tuple[int, str, str]:
        name = Path(command[1]).name
        output = Path(command[command.index("-f") + 1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            _event(channel="Security", event_id=4624, second=1, record_id=int(name[0] == "b") + 1) + "\n",
            encoding="utf-8",
        )
        return exits[name], "", stderr if exits[name] else ""

    patch_tool_launch(monkeypatch, _fake)


def test_exit_3_keeps_the_output_keeps_what_the_tool_said_and_is_reported_for_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = tmp_path / "evtx_dump.exe"
    tool.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "a.evtx").write_text("dummy", encoding="utf-8")
    (evtx_dir / "b.evtx").write_text("dummy", encoding="utf-8")
    _evtx_dump_with_exit(monkeypatch, {"a.evtx": 0, "b.evtx": 3})
    context = RunContext(
        host_id="h", artifact_id="evtx_dir-001", artifact_type=ArtifactType.EVTX_DIR, capability="event_timeline", output_dir=tmp_path / "out"
    )

    db_path = EvtxDumpRunner().run(context=context, tool_path=tool, artifact_path=evtx_dir)

    assert len(_read_records_from_db(db_path)) == 2  # the records of the damaged file are stored with the intact one's
    assert context.warnings == [
        f"W_EVTX_RECORDS_UNREADABLE: capability=event_timeline source={EvtxDumpRunner().source_name} exit_code=3 file=b.evtx",
    ]
    raw = tmp_path / "out" / "event_timeline" / "raw" / "evtx_dump"
    assert "bad chunk" in (raw / "b.jsonl.stderr.txt").read_text(encoding="utf-8")
    assert not (raw / "a.jsonl.stderr.txt").exists()


@pytest.mark.parametrize("code", [1, 2])
def test_any_other_nonzero_exit_still_fails_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    tool = tmp_path / "evtx_dump.exe"
    tool.write_text("", encoding="utf-8")
    evtx_file = tmp_path / "a.evtx"
    evtx_file.write_text("dummy", encoding="utf-8")
    _evtx_dump_with_exit(monkeypatch, {"a.evtx": code})

    with pytest.raises(RuntimeError, match=f"E_TOOL_EXEC_FAILED: evtx_dump exited with code {code}"):
        run_evtx_dump_on_file(evtx_dump_path=tool, evtx_file=evtx_file, output_path=tmp_path / "out" / "a.jsonl")


def test_run_evtx_dump_on_file_says_whether_the_read_was_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = tmp_path / "evtx_dump.exe"
    tool.write_text("", encoding="utf-8")
    for name in ("a.evtx", "b.evtx"):
        (tmp_path / name).write_text("dummy", encoding="utf-8")
    _evtx_dump_with_exit(monkeypatch, {"a.evtx": 0, "b.evtx": 3})

    assert run_evtx_dump_on_file(evtx_dump_path=tool, evtx_file=tmp_path / "a.evtx", output_path=tmp_path / "o" / "a.jsonl") is False
    assert run_evtx_dump_on_file(evtx_dump_path=tool, evtx_file=tmp_path / "b.evtx", output_path=tmp_path / "o" / "b.jsonl") is True
