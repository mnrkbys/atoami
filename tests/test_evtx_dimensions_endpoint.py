# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The source and destination columns of ``event_timeline``, against docs/design/10 10.2 (14.95, EPH-001 to EPH-011)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.capabilities import CAPABILITY_SPECS
from atoami.runners.evtx.dimensions import extract_dimensions
from atoami.runners.evtx.evtx_dump import EvtxDumpRunner
from atoami.runners.evtx.hayabusa import HayabusaRunner
from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_store

if TYPE_CHECKING:
    from pathlib import Path

WMI = "Microsoft-Windows-WMI-Activity/Operational"
CORE = "Microsoft-Windows-RemoteDesktopServices-RdpCoreTS/Operational"
CLIENT = "Microsoft-Windows-TerminalServices-RDPClient/Operational"
ENDPOINTS = ("src_ip", "src_host", "dst_ip", "dst_host", "target_resource")


def _ends(channel: str, event_id: int, section: str = "EventData", **fields: Any) -> dict[str, str]:  # noqa: ANN401 -- raw field values
    """The non-null endpoint columns of one event."""
    found = extract_dimensions(channel=channel, event_id=event_id, details={section: fields})
    return {name: value for name in ENDPOINTS if (value := found[name]) is not None}


@pytest.mark.parametrize(
    ("event_id", "field"),
    [(4624, "WorkstationName"), (4625, "WorkstationName"), (4776, "Workstation"), (4797, "Workstation"), (4778, "ClientName"), (4779, "ClientName")],
)
def test_eph_001_the_source_host_of_each_event(event_id: int, field: str) -> None:
    assert _ends("Security", event_id, **{field: "kali"}) == {"src_host": "kali"}


@pytest.mark.parametrize(("raw", "stored"), [("-", None), ("", None), ("  h  ", "h"), ("DOMAIN\\host", "DOMAIN\\host")])
def test_eph_002_a_host_name_is_kept_as_written(raw: str, stored: str | None) -> None:
    assert _ends("Security", 4625, WorkstationName=raw).get("src_host") == stored


def test_eph_003_an_event_not_in_the_table_has_no_endpoint() -> None:
    assert _ends("Security", 4672, Workstation="kali", IpAddress="192.0.2.1") == {}


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("192.0.2.1:39550", "192.0.2.1"),
        ("[192.0.2.1]:63121", "192.0.2.1"),
        ("[2001:db8::1]:5", "2001:db8::1"),
        ("[::ffff:192.0.2.1]:5", "192.0.2.1"),
        ("2001:db8::1", "2001:db8::1"),
        ("192.0.2.1:bad", "192.0.2.1:bad"),
        ("192.0.2.1:70000", "192.0.2.1:70000"),
        ("[host]:5", "[host]:5"),
        ("192.0.2.1:" + "9" * 5000, "192.0.2.1:" + "9" * 5000),
    ],
)
def test_eph_004_only_a_real_port_is_removed(raw: str, stored: str) -> None:
    assert _ends(CORE, 131, ClientIP=raw) == {"src_ip": stored}


def test_eph_005_the_address_of_event_139() -> None:
    assert _ends(CORE, 139, IPString="192.0.2.1") == {"src_ip": "192.0.2.1"}


@pytest.mark.parametrize("name", ["localhost", "LOCALHOST"])
def test_eph_008_4648_on_localhost_names_the_origin(name: str) -> None:
    assert _ends("Security", 4648, TargetServerName=name, IpAddress="192.0.2.1") == {"src_ip": "192.0.2.1", "dst_host": name}


def test_eph_008_4648_to_another_host_names_the_destination() -> None:
    found = _ends("Security", 4648, TargetServerName="dc.example", TargetInfo="cifs/dc.example", IpAddress="::ffff:192.0.2.1", IpPort="445")
    assert found == {"dst_ip": "192.0.2.1", "dst_host": "dc.example"}


@pytest.mark.parametrize("name", [None, "", "-"])
def test_eph_008_4648_without_a_target_name_takes_neither_address(name: str | None) -> None:
    assert _ends("Security", 4648, TargetServerName=name, IpAddress="192.0.2.1") == {}


def test_eph_009_the_rdp_client_events() -> None:
    assert _ends(CLIENT, 1024, Name="Server Name", Value="PC-1") == {"dst_host": "PC-1"}
    assert _ends(CLIENT, 1024, Name="Server Name", Value="192.0.2.1") == {"dst_ip": "192.0.2.1"}
    assert _ends(CLIENT, 1102, Name="ServerAddress", Value="192.0.2.1") == {"dst_ip": "192.0.2.1"}
    assert _ends(CLIENT, 1024, Name="Other", Value="PC-1") == {}


@pytest.mark.parametrize("event_id", [5858, 5860])
def test_eph_010_the_wmi_client_is_a_source_host(event_id: int) -> None:
    assert _ends(WMI, event_id, "UserData", ClientMachine="PC-1") == {"src_host": "PC-1"}


def test_eph_011_a_service_and_a_share_stay_the_target_resource() -> None:
    assert _ends("Security", 4769, ServiceName="DC$") == {"target_resource": "DC$"}
    assert _ends("Security", 5140, ShareName="\\\\*\\IPC$") == {"target_resource": "\\\\*\\IPC$"}


def test_eph_014_a_rebuild_by_the_other_runner_keeps_the_old_rows_without_the_new_values(tmp_path: Path) -> None:
    """The accepted window of ADR-0267: the columns exist, the old rows have null there, and ``details`` keeps the raw value."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    details = '{"EventData": {"TargetServerName": "FS01"}}'
    store = write_store(case_dir, "DC01", "evtx-001", "event_timeline", [{"event_id": 4648, "details": details}], source="old.EvtxDumpRunner")
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("ALTER TABLE records RENAME COLUMN target_resource TO target_server")
        for column in ("src_host", "dst_ip", "dst_host"):
            conn.execute(f"ALTER TABLE records DROP COLUMN {column}")
        conn.execute("UPDATE records SET target_server = 'FS01'")
        HayabusaRunner._ensure_records_table(conn.cursor(), "event_timeline")  # noqa: SLF001 -- the rebuild every merge does first
        row = conn.execute("SELECT src_host, dst_ip, dst_host, target_resource, details FROM records").fetchone()

    assert row == (None, None, None, None, details)


def test_eph_006_a_run_of_the_previous_version_is_stale() -> None:
    assert EvtxDumpRunner.runner_version > 5


def test_eph_007_the_new_columns_are_summarizable() -> None:
    spec = CAPABILITY_SPECS["event_timeline"]
    assert {"src_host", "dst_ip", "dst_host"} <= set(spec.summarizable_fields)


@pytest.mark.parametrize("event_id", [5156, 5157])
@pytest.mark.parametrize("direction", ["%%14592", "%%14593"])
def test_eph_013_the_filtering_platform_fields_are_not_swapped(event_id: int, direction: str) -> None:
    found = _ends("Security", event_id, Direction=direction, SourceAddress="192.0.2.1", DestAddress="192.0.2.2", DestPort="445")
    assert found == {"src_ip": "192.0.2.1", "dst_ip": "192.0.2.2"}


@pytest.mark.parametrize("analysed", ["before", "after"])
def test_eph_012_the_old_name_is_unknown_and_the_new_one_needs_reanalysis(tmp_path: Path, analysed: str) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    source = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
    row = {"timestamp": "2026-01-01T00:00:00Z", "timestamp_unix_ms": 1767225600000, "channel": "Security", "event_id": 5140, "record_id": 1}
    store = write_store(case_dir, "DC01", "evtx-001", "event_timeline", [{**row, "source_file": "Security.evtx"}], source=source)
    if analysed == "before":
        with closing(sqlite3.connect(store)) as conn:
            conn.execute("ALTER TABLE records DROP COLUMN target_resource")
            conn.commit()
    context = make_context(cases)
    query = {"case_id": "IR-1", "capability": "event_timeline", "source": source}

    for arguments in ({"fields": ["target_server"]}, {"where": {"target_server": {"eq": "x"}}}):
        assert error(context, "query_records", {**query, **arguments})["error_code"] == "E_QUERY_FIELD_UNKNOWN"
    named = {**query, "fields": ["target_resource"]}
    if analysed == "before":
        assert error(context, "query_records", named)["error_code"] == "E_QUERY_STORE_OUTDATED"
    else:
        assert len(ok(context, "query_records", named)["items"]) == 1
