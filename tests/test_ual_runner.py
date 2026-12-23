# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""UalRunner, UalChildTableRunner and the UAL capabilities (UAL-001 to UAL-010; docs/design/14-quality-and-ops.md 14.17).

``tests/fixtures/ual/vm/`` holds the databases of a Windows Server 2025 evaluation VM (see the README there);
``tests/fixtures/ual/generate.py`` makes the others with the Windows ESE engine. Nothing comes from a real host. The
expected values are written out from the values those sources set.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from atoami.config import load_runtime_config
from atoami.core.failure import classify_runner_failure
from atoami.mcp.query_profile import SOURCE_COVERAGE, capability_fields, query_profile
from atoami.mcp.record_sql import column_expr
from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.schema import CAPABILITY_COLUMNS, CAPABILITY_UNIQUE_COLUMNS, CHILD_TABLE_SPECS, PATTERN_B_CAPABILITIES
from atoami.runners.ual.ual import UalChildTableRunner, UalRunner
from atoami.vocabulary import ArtifactType, Capability

FIXTURES = Path(__file__).parent / "fixtures" / "ual"
DESIGN_CHAPTER = Path("docs/design/10-normalized-schema.md")
CLIENT_RUNNER = "atoami.runners.ual.ual.UalChildTableRunner"
UAL_RUNNER = "atoami.runners.ual.ual.UalRunner"
PATTERN_A = ("ual_dns", "ual_chained_databases")
PATTERN_B = ("ual_client_access", "ual_role_access", "ual_virtual_machines", "ual_system_identity")
ALL = ("ual_client_access", "ual_role_access", "ual_dns", "ual_virtual_machines", "ual_system_identity", "ual_chained_databases")
VM_FILES = ("Current.mdb", "SystemIdentity.mdb", "{7114ABB0-16F8-4998-B182-F67B47E968C2}.mdb")
FILE_SERVER = "10a9226f-50ee-49d8-a393-9a501d47ce04"
UNKNOWN_ROLE = "99999999-0000-0000-0000-000000000001"


def _write(directory: Path, name: str, fixture: str) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(lzma.decompress((FIXTURES / fixture).read_bytes()))
    return path


def _days(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``day`` children of ``ual_client_access``: the daily access counts."""
    return [row for row in rows if row["time_kind"] == "day"]


def _vm(tmp_path: Path) -> Path:
    directory = tmp_path / "Sum"
    for name in VM_FILES:
        _write(directory, name, f"vm/{name}.xz")
    return directory


def _synthetic(tmp_path: Path, *, identity: bool = True, year: str = "Year.mdb.xz") -> Path:
    directory = tmp_path / "Sum"
    _write(directory, "Year.mdb", year)
    if identity:
        _write(directory, "SystemIdentity.mdb", "SystemIdentity.mdb.xz")
    return directory


def _context(tmp_path: Path, capability: str) -> RunContext:
    return RunContext(host_id="host-1", artifact_id="ual-001", artifact_type=ArtifactType.UAL_DIR, capability=capability, output_dir=tmp_path / "out")


def _runner(capability: str) -> UalRunner | UalChildTableRunner:
    return UalChildTableRunner() if capability in CHILD_TABLE_SPECS else UalRunner()


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]], Path]:
    context = _context(tmp_path, capability)
    runner = _runner(capability)
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    rows = json.loads(json_path.read_text(encoding="utf-8"))
    # The export also holds a row with no time as one row without a ``time_kind``; these tests read the times, so they leave it out.
    return context, [row for row in rows if capability not in CHILD_TABLE_SPECS or row["time_kind"] is not None], db_path


def _parents(db_path: Path, table: str = "ual_clients") -> list[dict[str, Any]]:
    """Every row of a parent table, with or without children, in the order they were read."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY source_file, row_index")]  # noqa: S608 -- a table of this test
    finally:
        connection.close()


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


def _warning(context: RunContext, code: str) -> str:
    [warning] = [w for w in context.warnings if w.startswith(code)]
    return warning


# ----------------------------------------------------------------------
# UAL-001: the VM databases
# ----------------------------------------------------------------------


def test_the_days_of_the_vm_accesses_are_the_utc_days(tmp_path: Path) -> None:
    _, all_rows, _ = _run(tmp_path, _vm(tmp_path), "ual_client_access")
    rows = _days(all_rows)

    assert sorted((row["source_file"], row["timestamp"], row["accesses"]) for row in rows) == [
        ("Current.mdb", "2027-01-01T00:00:00.000000Z", 1),
        ("{7114ABB0-16F8-4998-B182-F67B47E968C2}.mdb", "2026-10-19T00:00:00.000000Z", 1),
        ("{7114ABB0-16F8-4998-B182-F67B47E968C2}.mdb", "2026-10-20T00:00:00.000000Z", 1),
        ("{7114ABB0-16F8-4998-B182-F67B47E968C2}.mdb", "2026-10-20T00:00:00.000000Z", 1),
        ("{7114ABB0-16F8-4998-B182-F67B47E968C2}.mdb", "2026-12-31T00:00:00.000000Z", 1),
    ]
    assert {row["action"] for row in rows} == {"ACCESS"}
    assert {(row["role_guid"], row["role_name"]) for row in rows} == {(FILE_SERVER, "File Server")}
    by_user = {(row["authenticated_user_name"], row["timestamp"][:10]) for row in rows}
    assert ("ualvm\\u0830", "2026-10-19") in by_user  # 08:30 JST on 10-20 is 23:30 UTC on 10-19
    assert ("ualvm\\u0930", "2026-10-20") in by_user  # 09:30 JST is 00:30 UTC on 10-20
    assert ("ualvm\\u2330", "2026-10-20") in by_user  # 00:30 JST on 10-21 is 15:30 UTC on 10-20
    assert ("ualvm\\u0830", "2026-12-31") in by_user  # 08:30 JST on 2027-01-01 is 23:30 UTC on 2026-12-31
    assert ("ualvm\\u0930", "2027-01-01") in by_user  # 09:30 JST is 00:30 UTC: the new year


def test_the_first_and_last_access_of_a_client_are_children_with_no_count(tmp_path: Path) -> None:
    _, rows, _ = _run(tmp_path, _vm(tmp_path), "ual_client_access")

    times = [row for row in rows if row["time_kind"] != "day"]
    assert {row["time_kind"] for row in times} == {"insert_date", "last_access"}
    assert {row["accesses"] for row in times} == {None}
    assert {row["action"] for row in times} == {"ACCESS"}
    assert ("Current.mdb", "insert_date", "2027-01-01T00:30:01.384537Z") in {
        (row["source_file"], row["time_kind"], row["timestamp"]) for row in times
    }
    assert all(row["accesses"] >= 1 for row in _days(rows))


def test_the_timestamp_unix_ms_is_the_same_instant(tmp_path: Path) -> None:
    _, rows, _ = _run(tmp_path, _vm(tmp_path), "ual_client_access")

    first = next(row for row in _days(rows) if row["timestamp"].startswith("2026-10-19"))
    assert first["timestamp_unix_ms"] == 1_792_368_000_000


def test_the_chained_databases_name_both_years_with_no_warning(tmp_path: Path) -> None:
    context, rows, _ = _run(tmp_path, _vm(tmp_path), "ual_chained_databases")

    assert [(row["year"], row["file_name"]) for row in rows] == [
        (2026, "{7114ABB0-16F8-4998-B182-F67B47E968C2}.mdb"),
        (2027, "{40ECE8B3-4B60-4C61-B651-2C7BD5A32317}.mdb"),
    ]
    assert context.warnings == []


def test_the_vm_systems_identity_and_role_access(tmp_path: Path) -> None:
    _, identity, _ = _run(tmp_path, _vm(tmp_path), "ual_system_identity")
    _, roles, _ = _run(tmp_path, _vm(tmp_path), "ual_role_access")

    assert {row["time_kind"]: row["timestamp"] for row in identity} == {
        "creation_time": "2026-10-17T16:29:18.901000Z",
        "os_last_boot_up_time": "2026-10-17T16:26:56.499641Z",
    }
    assert {(row["system_dns_host_name"], row["os_build_number"], row["os_current_time_zone"]) for row in identity} == {("UALVM", 26100, 540)}
    assert {(role["role_name"], role["time_kind"]) for role in roles} == {("File Server", "first_seen"), ("File Server", "last_seen")}
    assert next(role["timestamp"] for role in roles if role["time_kind"] == "last_seen") == "2027-01-01T00:30:01.384537Z"


# ----------------------------------------------------------------------
# UAL-002: days and years
# ----------------------------------------------------------------------


def _children(rows: list[dict[str, Any]]) -> list[tuple[int, str, int]]:
    return sorted((row["row_index"], row["timestamp"][:10], row["accesses"]) for row in _days(rows))


def test_a_day_is_placed_in_the_utc_year_of_last_access_or_insert_date(tmp_path: Path) -> None:
    _, rows, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_client_access")

    assert _children(rows) == [
        (0, "2026-03-01", 2),  # Day60 of 2026
        (0, "2026-03-05", 3),  # Day64
        (1, "2028-12-30", 1),  # 2028 is a leap year: Day365 and Day366 are both days
        (1, "2028-12-31", 4),
        (2, "2027-12-31", 2),  # Day365 of 2027
        (3, "2026-07-01", 1),  # no LastAccess: the year comes from InsertDate; Day182
    ]
    years = [parent["year"] for parent in _parents(db_path)]
    assert years == [2026, 2028, 2027, 2026, None, 2026]


def test_a_day_that_fits_no_year_is_kept_in_details_with_a_warning(tmp_path: Path) -> None:
    context, _, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_client_access")

    details = [json.loads(parent["details"]) for parent in _parents(db_path)]
    assert details[2]["unplaced_days"] == {"Day366": 7}  # 2027 has no 366th day
    assert details[4]["unplaced_days"] == {"Day12": 3, "Day100": 1}  # no year at all
    assert "unplaced_days" not in details[1]  # 2028 is a leap year
    warning = _warning(context, "W_UAL_DAY_UNPLACED")
    assert "count=3 first=Year.mdb" in warning


def test_a_row_whose_days_are_all_zero_keeps_its_other_times_and_a_row_without_any_is_a_parent_only(tmp_path: Path) -> None:
    context, rows, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_client_access")

    assert len(_parents(db_path)) == 6
    assert 5 not in {row["row_index"] for row in _days(rows)}
    assert {row["time_kind"] for row in rows if row["row_index"] == 5} == {"insert_date", "last_access"}  # no Day, but InsertDate and LastAccess
    assert 4 not in {row["row_index"] for row in rows}  # no Day that fits, no InsertDate, no LastAccess
    assert _parents(db_path)[5]["total_accesses"] == 0


# ----------------------------------------------------------------------
# UAL-003: value conversion
# ----------------------------------------------------------------------


def test_time_zone_boot_time_and_filetime_conversions(tmp_path: Path) -> None:
    context, rows, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_system_identity")

    boots = {row["row_index"]: row for row in rows if row["time_kind"] == "os_last_boot_up_time"}
    assert {index: row["timestamp"] for index, row in boots.items()} == {
        0: "2026-10-17T16:26:56.499641Z",
        1: "2021-06-05T11:47:08.644043Z",  # 65116 is -420; the boot time is 04:47:08 at UTC-7
        2: "2025-01-01T00:00:00.000000Z",
    }  # the other rows' boot time is not a WMI date-time: no child
    assert boots[2]["timestamp_unix_ms"] == 1_735_689_600_000
    assert {row["row_index"]: row["os_current_time_zone"] for row in rows} == {0: 540, 1: -420, 2: 0, 3: -32768}  # 32768 is the first negative value
    creations = {row["row_index"] for row in rows if row["time_kind"] == "creation_time"}
    assert creations == {0, 2, 3}  # row 1 has a FILETIME of 0: no child
    parents = [json.loads(parent["details"]) for parent in _parents(db_path, "ual_system_identities")]
    assert [item["raw_os_last_boot_up_time"] for item in parents] == [
        "20261018012656.499641+540",
        "20210605044708.644043-420",
        "20250101000000.000000+000",
        "not a time",
        "not a time",
    ]
    assert boots[0]["os_daylight_in_effect"] == 1
    assert boots[0]["maximum_memory"] == 17_179_869_184
    assert _codes(context) == []  # row 4 has neither time, and is a parent only


def test_every_declared_column_of_the_identity_table_is_a_column(tmp_path: Path) -> None:
    _, rows, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_system_identity")

    assert set(rows[0]) >= {
        "time_kind",
        "physical_processor_count",
        "logical_processors_per_physical_processor",
        "os_suite_mask",
        "system_smbiosuuid",
        "system_dns_host_name",
        "os_country_code",
    }
    assert not {"creation_time", "os_last_boot_up_time", "os_last_boot_up_time_unix_ms"} & set(_parents(db_path, "ual_system_identities")[0])
    assert (rows[0]["system_manufacturer"], rows[0]["os_serial_number"], rows[0]["system_domain_name"]) == (
        "Example Corp",
        "00000-00000-00000-AAAAA",
        "example.test",
    )


def test_guids_are_lower_case_text_without_braces(tmp_path: Path) -> None:
    _, rows, _ = _run(tmp_path, _synthetic(tmp_path), "ual_virtual_machines")

    row = next(row for row in rows if row["row_index"] == 0)
    assert (row["vm_guid"], row["bios_guid"]) == ("11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222")
    assert row["serial_number"] == "1234-5678"
    assert {(child["time_kind"], child["timestamp"], child["action"]) for child in rows if child["row_index"] == 0} == {
        ("creation_time", "2026-08-01T00:00:00.000000Z", "CREATE"),
        ("last_seen_active", "2026-09-01T00:00:00.000000Z", None),
    }


# ----------------------------------------------------------------------
# UAL-004: addresses
# ----------------------------------------------------------------------


def test_a_client_address_is_text_of_its_length_and_an_unusual_length_is_hex(tmp_path: Path) -> None:
    _, _, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_client_access")

    parents = _parents(db_path)
    assert [parent["address"] for parent in parents] == [
        "10.0.0.10",  # 4 bytes
        "::1",  # 16 bytes
        "10.1.1.1",  # ::ffff:10.1.1.1 loses its mapping
        "0102030405",  # 5 bytes: hex
        None,  # no value
        "2001:db8::1",
    ]
    details = [json.loads(parent["details"]) for parent in parents]
    assert details[2]["raw_address"] == "00000000000000000000ffff0a010101"
    assert all("raw_address" not in item for index, item in enumerate(details) if index != 2)


def test_the_dns_address_gets_the_same_spelling_rule(tmp_path: Path) -> None:
    _, rows, _ = _run(tmp_path, _synthetic(tmp_path), "ual_dns")

    assert [(row["address"], row["host_name"]) for row in rows] == [
        ("10.0.0.2", "dc1.example.test"),
        ("10.1.1.1", "mapped.example.test"),
        ("::1", "localhost"),
        ("not-an-address", "odd.example.test"),
    ]
    # Only the address whose spelling changed keeps the original text.
    assert [row["details"] for row in rows] == [None, {"raw_address": "::ffff:10.1.1.1"}, None, None]


# ----------------------------------------------------------------------
# UAL-005: role names
# ----------------------------------------------------------------------


def test_a_role_guid_the_role_table_lacks_keeps_the_guid_and_warns_once_per_capability(tmp_path: Path) -> None:
    context, _, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_role_access")

    assert [(row["role_guid"], row["role_name"], row["product_name"]) for row in _parents(db_path, "ual_roles")] == [
        (FILE_SERVER, "File Server", "Windows Server"),
        (UNKNOWN_ROLE, None, None),
        (FILE_SERVER, "File Server", "Windows Server"),
        (FILE_SERVER, "File Server", "Windows Server"),
    ]
    assert "count=1 first=Year.mdb" in _warning(context, "W_UAL_ROLE_UNRESOLVED")


def test_without_the_identity_database_no_role_is_named(tmp_path: Path) -> None:
    context, _, db_path = _run(tmp_path, _synthetic(tmp_path, identity=False), "ual_client_access")

    parents = _parents(db_path)
    assert {parent["role_name"] for parent in parents} == {None}
    assert parents[0]["role_guid"] == FILE_SERVER
    assert "count=6 first=Year.mdb" in _warning(context, "W_UAL_ROLE_UNRESOLVED")


def test_the_first_identity_database_in_path_order_names_a_role(tmp_path: Path) -> None:
    directory = tmp_path / "Sum"
    _write(directory, "Year.mdb", "Year.mdb.xz")
    _write(directory, "a/SystemIdentity.mdb", "SystemIdentity.alt.mdb.xz")
    _write(directory, "b/SystemIdentity.mdb", "SystemIdentity.mdb.xz")

    _, rows, _ = _run(tmp_path, directory, "ual_role_access")

    assert rows[0]["role_name"] == "Alt File Server"


# ----------------------------------------------------------------------
# UAL-006: the tables differ from the chapter
# ----------------------------------------------------------------------


def test_a_column_the_chapter_lacks_is_kept_and_a_missing_column_is_null(tmp_path: Path) -> None:
    context, rows, db_path = _run(tmp_path, _synthetic(tmp_path, identity=False, year="Drift.mdb.xz"), "ual_client_access")

    row = _days(rows)[0]
    assert {child["time_kind"] for child in rows} == {"day", "insert_date"}  # the table has no LastAccess column
    assert (row["timestamp"], row["accesses"], row["address"]) == ("2026-03-01T00:00:00.000000Z", 2, "10.0.0.1")
    assert row["client_name"] is None  # a column the table lacks
    assert row["total_accesses"] is None  # a Long where the chapter says UnsignedLong: kept in details instead
    assert row["year"] == 2026  # LastAccess is absent, so InsertDate decides
    assert row["details"]["undeclared_columns"] == {"ExtraText": "extra", "TotalAccesses": 2}
    assert _codes(context).count("W_UAL_UNDECLARED_COLUMN") == 2
    assert "table=CLIENTS column=ExtraText count=1 first=Year.mdb" in " ".join(context.warnings)
    assert len(_parents(db_path)) == 1


def test_a_table_the_chapter_lacks_is_only_warned_about(tmp_path: Path) -> None:
    context, rows, _ = _run(tmp_path, _synthetic(tmp_path, identity=False, year="Drift.mdb.xz"), "ual_dns")

    assert [(row["address"], row["host_name"]) for row in rows] == [("10.0.0.2", None)]  # DNS lacks HostName
    assert "W_UAL_UNDECLARED_TABLE" in _codes(context)
    assert "table=MORE_THINGS" in _warning(context, "W_UAL_UNDECLARED_TABLE")
    assert "table=DNS" not in " ".join(context.warnings)  # DNS is declared; its missing column is just null


# ----------------------------------------------------------------------
# UAL-007: input
# ----------------------------------------------------------------------


def test_a_file_is_read_whatever_it_is_called(tmp_path: Path) -> None:
    path = _write(tmp_path / "x", "anything.bin", "Year.mdb.xz")

    _, rows, _ = _run(tmp_path, path, "ual_dns")

    assert [row["source_file"] for row in rows] == ["anything.bin"] * 4


def test_a_directory_is_searched_for_mdb_files_whatever_their_case(tmp_path: Path) -> None:
    directory = tmp_path / "Sum"
    _write(directory, "deeper/Year.MDB", "Year.mdb.xz")
    (directory / "Svc.log").write_bytes(b"a log, not a database")

    _, rows, _ = _run(tmp_path, directory, "ual_virtual_machines")

    assert {row["source_file"] for row in rows} == {"deeper/Year.MDB"}


def test_a_directory_without_an_mdb_file_is_input_not_found(tmp_path: Path) -> None:
    directory = tmp_path / "Sum"
    directory.mkdir()
    (directory / "Svc.log").write_bytes(b"x")

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        UalRunner().run(context=_context(tmp_path, "ual_dns"), tool_path=None, artifact_path=directory)


def test_a_file_that_is_not_an_ese_database_fails_without_retry(tmp_path: Path) -> None:
    directory = tmp_path / "Sum"
    directory.mkdir()
    (directory / "Current.mdb").write_bytes(b"hello world" * 1000)

    with pytest.raises(RuntimeError, match="E_PARSE_UAL_DATABASE_INVALID") as raised:
        UalChildTableRunner().run(context=_context(tmp_path, "ual_client_access"), tool_path=None, artifact_path=directory)

    assert classify_runner_failure(str(raised.value)) == ("E_PARSE_UAL_DATABASE_INVALID", False)


def test_an_ese_database_without_the_ual_tables_is_skipped_with_a_warning(tmp_path: Path) -> None:
    directory = tmp_path / "Sum"
    _write(directory, "Year.mdb", "Year.mdb.xz")
    other = directory / "Other.mdb"
    other.write_bytes(lzma.decompress((Path(__file__).parent / "fixtures" / "srum" / "SRUDB.dat.xz").read_bytes()))

    context, rows, _ = _run(tmp_path, directory, "ual_virtual_machines")

    assert {row["source_file"] for row in rows} == {"Year.mdb"}
    warning = _warning(context, "W_UAL_DATABASE_UNREADABLE")
    assert "neither CLIENTS nor SYSTEM_IDENTITY" in warning
    assert "first=Other.mdb" in warning


def test_a_file_that_cannot_be_opened_is_skipped_when_another_can(tmp_path: Path) -> None:
    directory = tmp_path / "Sum"
    _write(directory, "good/Year.mdb", "Year.mdb.xz")
    (directory / "bad").mkdir()
    (directory / "bad" / "Broken.mdb").write_bytes(b"")

    context, rows, _ = _run(tmp_path, directory, "ual_virtual_machines")

    assert {row["source_file"] for row in rows} == {"good/Year.mdb"}
    assert "first=bad/Broken.mdb" in _warning(context, "W_UAL_DATABASE_UNREADABLE")


def test_a_table_that_breaks_while_it_is_read_keeps_the_rows_before_the_break(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dissect.database.ese.record import Record  # noqa: PLC0415 -- only this test patches it

    real = Record.get
    seen = {"calls": 0}

    def get(self: Record, name: str, raw: bool = False) -> Any:  # noqa: ANN401, FBT001, FBT002 -- mirrors dissect's signature
        if self._table.name == "DNS" and name == "HostName" and not raw:  # noqa: SLF001
            seen["calls"] += 1
            if seen["calls"] == 3:
                msg = "lost value"
                raise EOFError(msg)
        return real(self, name, raw)

    monkeypatch.setattr(Record, "get", get)

    context, rows, _ = _run(tmp_path, _synthetic(tmp_path), "ual_dns")

    assert [row["address"] for row in rows] == ["10.0.0.2", "10.1.1.1"]
    assert "table=DNS stopped being readable" in _warning(context, "W_UAL_TABLE_UNREADABLE")


def test_another_artifact_type_is_rejected(tmp_path: Path) -> None:
    context = RunContext(host_id="h", artifact_id="a", artifact_type=ArtifactType.SRUM_DIR, capability="ual_dns", output_dir=tmp_path / "out")

    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        UalRunner().run(context=context, tool_path=None, artifact_path=tmp_path)


# ----------------------------------------------------------------------
# UAL-008: a database that was not shut down cleanly
# ----------------------------------------------------------------------


def test_a_clean_database_gives_no_dirty_warning(tmp_path: Path) -> None:
    context, _, _ = _run(tmp_path, _synthetic(tmp_path), "ual_dns")

    assert "W_ESE_DATABASE_DIRTY" not in _codes(context)


def test_a_dirty_database_is_read_as_it_is_with_a_warning_and_is_not_written(tmp_path: Path) -> None:
    directory = _synthetic(tmp_path, year="Year.dirty.mdb.xz")
    before = hashlib.sha256((directory / "Year.mdb").read_bytes()).hexdigest()

    context, rows, _ = _run(tmp_path, directory, "ual_dns")

    assert len(rows) == 4
    warning = _warning(context, "W_ESE_DATABASE_DIRTY")
    assert f"capability=ual_dns source={UAL_RUNNER}" in warning
    assert "count=1 first=Year.mdb" in warning
    assert "W_UAL_UNDECLARED_TABLE" not in _codes(context)  # the table added last is only in the logs, which are not applied
    assert hashlib.sha256((directory / "Year.mdb").read_bytes()).hexdigest() == before


def test_the_dirty_warning_names_only_the_databases_a_capability_reads(tmp_path: Path) -> None:
    directory = _synthetic(tmp_path, year="Year.dirty.mdb.xz")

    identity_context, _, _ = _run(tmp_path, directory, "ual_system_identity")
    role_context, _, _ = _run(tmp_path, directory, "ual_role_access")

    assert "W_ESE_DATABASE_DIRTY" not in _codes(identity_context)  # it reads SystemIdentity.mdb only
    assert "W_ESE_DATABASE_DIRTY" in _codes(role_context)


def _shared(tmp_path: Path, *, logs: bool = True) -> Path:
    """``Year.mdb`` and ``SystemIdentity.mdb`` left unclosed by one instance, so one series of logs holds the rows of both."""
    directory = tmp_path / "Sum"
    for name in ("Year.mdb", "SystemIdentity.mdb"):
        _write(directory, name, f"shared/{name}.xz")
    if logs:
        _write(directory, "Svc.log", "shared/Svc.log.xz")
    return directory


def _digest(directory: Path) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(directory.iterdir())}


def test_both_databases_of_one_series_of_logs_get_their_own_records_applied(tmp_path: Path) -> None:
    directory = _shared(tmp_path)
    before = _digest(directory)

    dns_context, dns, _ = _run(tmp_path, directory, "ual_dns")
    role_context, roles, _ = _run(tmp_path, directory, "ual_role_access")

    assert len(dns) == 5
    assert "logged.example.test" in {row["host_name"] for row in dns}
    assert "open.example.test" not in {row["host_name"] for row in dns}  # its transaction never committed
    assert "Logged Role" in {row["role_name"] for row in roles}  # the access is in Year.mdb's log records, the name in SystemIdentity.mdb's
    for context in (dns_context, role_context):
        assert "W_ESE_DATABASE_DIRTY" not in _codes(context)
        assert "W_ESE_LOGS_UNUSED" not in _codes(context)
    assert _digest(directory) == before
    assert not list((tmp_path / "out").glob("*/replay-*"))
    assert len(list((tmp_path / "out" / "_ese").glob("*/replay.json"))) == 2  # one record per database, shared by both capabilities


def test_without_the_logs_the_dirty_databases_are_read_as_they_are_with_the_reason(tmp_path: Path) -> None:
    directory = _shared(tmp_path, logs=False)

    context, dns, _ = _run(tmp_path, directory, "ual_dns")

    assert len(dns) == 4
    warning = _warning(context, "W_ESE_DATABASE_DIRTY")
    assert "no transaction log of the database's signature lies beside it" in warning
    assert "count=1 first=Year.mdb" in warning


# ----------------------------------------------------------------------
# UAL-009 and the registration
# ----------------------------------------------------------------------


def test_the_accesses_column_reaches_the_query_side(tmp_path: Path) -> None:
    _, rows, _ = _run(tmp_path, _vm(tmp_path), "ual_client_access")

    assert set(PATTERN_B) == PATTERN_B_CAPABILITIES & set(ALL)
    assert {"accesses", "time_kind", "timestamp", "address", "role_name"} <= set(capability_fields("ual_client_access"))
    assert column_expr("ual_client_access", "accesses") == 'r."accesses"'
    assert column_expr("ual_client_access", "time_kind") == 'r."time_kind"'
    assert column_expr("ual_client_access", "address") == 'p."address"'
    assert all(isinstance(row["accesses"], int) for row in _days(rows))
    assert query_profile("ual_client_access").field_types["accesses"] == "integer"
    assert query_profile("ual_client_access").time_field == ("timestamp", "timestamp_unix_ms")
    for name in PATTERN_B:
        assert query_profile(name).time_field == ("timestamp", "timestamp_unix_ms")


def test_the_enum_holds_the_six_capabilities_in_the_chapters_order() -> None:
    members = [member.value for member in Capability if member.value.startswith("ual_")]

    assert members == list(ALL)
    assert ArtifactType.UAL_DIR == "ual_dir"


def test_config_runs_every_capability_with_its_runner() -> None:
    config = load_runtime_config(Path("config/config.yaml"))

    for name in ALL:
        entry = config.capabilities[Capability(name)]
        assert entry.artifact_types == [ArtifactType.UAL_DIR]
        assert [runner.class_name for runner in entry.runners] == [CLIENT_RUNNER if name in PATTERN_B else UAL_RUNNER]
        assert SOURCE_COVERAGE[(name, entry.runners[0].class_name)] == "full"


def test_the_runners_are_dispatched_without_a_tool_or_raw_output() -> None:
    for name in (CLIENT_RUNNER, UAL_RUNNER):
        assert RUNNER_DISPATCH_TABLE[name].required_tool_key is None
        assert RUNNER_DISPATCH_TABLE[name].raw_output_paths == ()
    assert UalRunner.supported_artifact_types == (ArtifactType.UAL_DIR,)
    assert issubclass(UalChildTableRunner, ChildTableRunner)
    assert not issubclass(UalRunner, ChildTableRunner)


def test_the_capabilities_have_the_unique_key_of_the_chapter() -> None:
    key = ("_host_id", "_artifact_id", "_source", "source_file", "row_index")
    for name in PATTERN_A:
        assert CAPABILITY_UNIQUE_COLUMNS[name] == key
    for name in PATTERN_B:
        [index] = CHILD_TABLE_SPECS[name].unique_indexes
        assert index.columns == key
        assert name not in CAPABILITY_COLUMNS


# --- the chapter's column tables --------------------------------------------------------


def _chapter_columns(heading: str) -> set[str]:
    """The identifiers in the first cell of the table under ``heading`` in 10.9."""
    chapter = DESIGN_CHAPTER.read_text(encoding="utf-8")
    section = chapter[chapter.index(heading, chapter.index("## 10.9 UAL系")) :]
    columns: set[str] = set()
    started = False
    for line in section.splitlines()[1:]:
        if line.startswith("|"):
            started = True
            if not set(line) <= set("|- :"):
                columns |= set(re.findall(r"`(\w+)`", line.split("|")[1]))
        elif started:
            break
    columns.discard("カラム名")
    return columns


@pytest.mark.parametrize(
    ("capability", "heading"),
    [
        ("ual_dns", "### ual_dns"),
        ("ual_chained_databases", "### ual_chained_databases"),
    ],
)
def test_the_columns_of_a_pattern_a_capability_are_the_chapters(capability: str, heading: str) -> None:
    assert set(CAPABILITY_COLUMNS[capability]) - {"_partition"} == _chapter_columns(heading)


def test_the_parent_and_child_columns_are_the_chapters() -> None:
    parents = _chapter_columns("#### ual_clients table") - {"id", "_host_id", "_artifact_id", "_source"}
    children = _chapter_columns("#### records table") - {"id", "ual_client_id"}

    assert set(CHILD_TABLE_SPECS["ual_client_access"].parent_columns) == parents
    assert set(CHILD_TABLE_SPECS["ual_client_access"].child_columns) == children


@pytest.mark.parametrize(
    ("capability", "heading"), [("ual_role_access", "### ual_role_access"), ("ual_virtual_machines", "### ual_virtual_machines")]
)
def test_the_parent_columns_of_a_pattern_b_capability_are_the_chapters(capability: str, heading: str) -> None:
    spec = CHILD_TABLE_SPECS[capability]
    parent = _chapter_columns(heading) - {f"ual_{name}" for name in ("roles", "virtual_machines")}

    assert set(spec.parent_columns) == parent
    assert tuple(spec.record_columns) == ("time_kind",)
    assert not {"first_seen", "last_seen", "creation_time", "last_seen_active"} & set(spec.parent_columns)


def test_the_parent_of_the_system_identity_holds_the_22_columns_without_its_two_times() -> None:
    spec = CHILD_TABLE_SPECS["ual_system_identity"]

    assert spec.parent_table == "ual_system_identities"
    assert len(spec.parent_columns) == 22 + 4  # the 22 columns, _partition, source_file, row_index and details
    assert not {"creation_time", "os_last_boot_up_time"} & set(spec.parent_columns)


# ----------------------------------------------------------------------
# UAL-010: rows with two or more times
# ----------------------------------------------------------------------


def _kinds(rows: list[dict[str, Any]]) -> dict[int, set[str]]:
    kinds: dict[int, set[str]] = {}
    for row in rows:
        kinds.setdefault(row["row_index"], set()).add(row["time_kind"])
    return kinds


def test_the_times_of_a_role_row_are_children_and_a_missing_time_is_not(tmp_path: Path) -> None:
    context, rows, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_role_access")

    assert _kinds(rows) == {0: {"first_seen", "last_seen"}, 1: {"first_seen", "last_seen"}, 2: {"first_seen"}}  # row 3 has neither
    assert {row["action"] for row in rows} == {"ACCESS"}
    assert len(_parents(db_path, "ual_roles")) == 4


def test_a_virtual_machines_creation_is_create_and_its_last_activity_has_no_action(tmp_path: Path) -> None:
    context, rows, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_virtual_machines")

    assert _kinds(rows) == {0: {"creation_time", "last_seen_active"}, 1: {"last_seen_active"}}  # row 2 has neither
    assert {(row["time_kind"], row["action"]) for row in rows} == {("creation_time", "CREATE"), ("last_seen_active", None)}
    assert len(_parents(db_path, "ual_virtual_machines")) == 3


def test_a_boot_time_of_another_shape_is_not_a_child_and_stays_in_details(tmp_path: Path) -> None:
    _, rows, db_path = _run(tmp_path, _synthetic(tmp_path), "ual_system_identity")

    assert _kinds(rows) == {
        0: {"creation_time", "os_last_boot_up_time"},
        1: {"os_last_boot_up_time"},
        2: {"creation_time", "os_last_boot_up_time"},
        3: {"creation_time"},
    }
    assert 4 not in _kinds(rows)
    assert json.loads(_parents(db_path, "ual_system_identities")[3]["details"])["raw_os_last_boot_up_time"] == "not a time"
    assert {row["action"] for row in rows} == {None}


def test_the_ual_runners_are_at_the_runner_version_that_follows_the_ese_replay_fixes() -> None:
    """A completion recorded before the ESE replay fixes of CA-004 (spare sectors, log geometry, page loops, header checks) is stale."""
    assert UalRunner.runner_version == UalChildTableRunner.runner_version == 5  # noqa: PLR2004
