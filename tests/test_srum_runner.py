# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""SrumRunner, SrumChildTableRunner and the SRUM table catalog (SRM-001 to SRM-009; docs/design/14-quality-and-ops.md 14.16).

The databases of ``tests/fixtures/srum/`` are made up by ``generate.py`` there with the Windows ESE engine; no value
comes from a real host. The expected values below are written out from the values that script sets.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from atoami.config import load_runtime_config
from atoami.core.failure import classify_runner_failure
from atoami.mcp.query_profile import CAPABILITY_DEFAULT_FIELDS, CAPABILITY_SUMMARIZABLE_FIELDS, SOURCE_COVERAGE, query_profile
from atoami.runners.base import RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.ese import check_int64
from atoami.runners.schema import CAPABILITY_COLUMNS, CAPABILITY_UNIQUE_COLUMNS, CHILD_TABLE_SPECS, TIME_INDEX_COLUMNS
from atoami.runners.srum import catalog as srum_catalog
from atoami.runners.srum import srum
from atoami.runners.srum.catalog import CatalogError, load_catalog
from atoami.runners.srum.srum import SrumChildTableRunner, SrumRunner
from atoami.vocabulary import ArtifactType, Capability, srum_capability_names

RUNNER_NAME = "atoami.runners.srum.srum.SrumRunner"
CHILD_RUNNER_NAME = "atoami.runners.srum.srum.SrumChildTableRunner"
FIXTURES = Path(__file__).parent / "fixtures" / "srum"
DESIGN_CHAPTER = Path("docs/design/10-normalized-schema.md")

T1_MS, T2_MS, T3_MS = 1_790_856_000_000, 1_790_929_815_000, 1_791_071_999_000
NETWORK_TABLE = "{973F5D5C-1D90-4944-BE8E-24B94231A174}"
CONNECTIVITY_TABLE = "{DD6636C4-8929-4683-974E-22C046A43763}"
UNKNOWN_TABLE = "{11111111-2222-3333-4444-555555555555}"


def _unpack(tmp_path: Path, name: str = "SRUDB.dat.xz", *, directory: str = "sru", target: str = "SRUDB.dat") -> Path:
    folder = tmp_path / directory
    folder.mkdir(parents=True, exist_ok=True)
    (folder / target).write_bytes(lzma.decompress((FIXTURES / name).read_bytes()))
    return folder


def _context(tmp_path: Path, capability: str, *, host_values: dict[str, Any] | None = None) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="srum-001",
        artifact_type=ArtifactType.SRUM_DIR,
        capability=capability,
        output_dir=tmp_path / "out",
        host_values=host_values or {},
    )


def _runner(capability: str) -> SrumRunner | SrumChildTableRunner:
    return SrumChildTableRunner() if capability in CHILD_TABLE_SPECS else SrumRunner()


def _run(tmp_path: Path, artifact: Path, capability: str, *, host_values: dict[str, Any] | None = None) -> tuple[RunContext, list[dict[str, Any]]]:
    context = _context(tmp_path, capability, host_values=host_values)
    runner = _runner(capability)
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    rows = json.loads(json_path.read_text(encoding="utf-8"))
    # The export also holds a record with no time as one row without a ``time_kind``; these tests read the times, so they leave it out.
    return context, [row for row in rows if capability not in CHILD_TABLE_SPECS or row["time_kind"] is not None]


def _by_kind(rows: list[dict[str, Any]]) -> dict[tuple[int, str], dict[str, Any]]:
    """The child rows of a pattern-B capability by (``auto_inc_id``, ``time_kind``)."""
    return {(row["auto_inc_id"], row["time_kind"]): row for row in rows}


def _filled(row: dict[str, Any]) -> dict[str, Any]:
    """The columns a row holds a value in, without the record bookkeeping."""
    return {key: value for key, value in row.items() if value is not None and not key.startswith("_") and key != "action"}


def _details(row: dict[str, Any]) -> dict[str, Any]:
    """The `details` of an exported row, which the export has already decoded."""
    return row.get("details") or {}


def _warning_codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


# ----------------------------------------------------------------------
# SRM-001: the catalog
# ----------------------------------------------------------------------


def _entry(**changes: Any) -> dict[str, Any]:  # noqa: ANN401 -- a catalog entry is YAML
    entry: dict[str, Any] = {
        "table": "{AAAAAAAA-0000-0000-0000-000000000000}",
        "provider": "Example",
        "capability": "srum_example",
        "columns": {"AutoIncId": "Long", "TimeStamp": "DateTime", "AppId": "Long", "UserId": "Long", "Counter": "LongLong"},
        "default_fields": ["counter"],
    }
    return {**entry, **changes}


def test_the_packaged_catalog_passes_its_own_checks() -> None:
    catalog = load_catalog()

    assert len(catalog.tables) == 10
    assert len(set(catalog.capabilities)) == 10
    assert all(name.startswith("srum_") for name in catalog.capabilities)
    for table in catalog.tables:
        assert [column.source for column in table.columns[:4]] == ["AutoIncId", "TimeStamp", "AppId", "UserId"]
        assert set(table.default_fields) <= {column.name for column in table.columns}
    assert catalog.by_table("{d10ca2fe-6fcf-4f6d-848e-b2e99266fa89}").capability == "srum_app_resource_usage"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"capability": "mem_example"}, "not a capability name"),
        ({"capability": "srum_id_map"}, "not a capability name"),
        ({"columns": {"TimeStamp": "DateTime", "AutoIncId": "Long", "AppId": "Long", "UserId": "Long"}}, "must start with"),
        ({"default_fields": ["missing"]}, "not columns"),
        ({"filetime_columns": ["Counter", "Nothing"]}, "not columns"),
        ({"filetime_columns": ["TimeStamp"]}, "not LongLong"),
        ({"utf16_columns": ["Counter"]}, "not Text or LongText"),
        ({"columns": {"AutoIncId": "Long", "TimeStamp": "DateTime", "AppId": "Long", "UserId": "Long", "Counter": "Nil"}}, "does not convert"),
        (
            {"columns": {"AutoIncId": "Long", "TimeStamp": "DateTime", "AppId": "Long", "UserId": "Long", "InFocusS": "Long", "In Focus S": "Long"}},
            "same name",
        ),
        ({"columns": {"AutoIncId": "Long", "TimeStamp": "DateTime", "AppId": "Long", "UserId": "Long", "Details": "Long"}}, "reserved name"),
        ({"columns": {"AutoIncId": "Long", "TimeStamp": "DateTime", "AppId": "Long", "UserId": "Long", "AppName": "Text"}}, "reserved name"),
    ],
)
def test_a_catalog_entry_that_breaks_a_rule_is_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(CatalogError, match=message):
        srum_catalog._table(_entry(**changes))  # noqa: SLF001 -- the check of one entry


def test_a_filetime_column_converts_to_text_and_a_companion() -> None:
    table = srum_catalog._table(_entry(columns={**_entry()["columns"], "Moment": "LongLong"}, filetime_columns=["Moment"]))  # noqa: SLF001

    moment = next(column for column in table.columns if column.source == "Moment")
    assert (moment.kind, moment.sql_type, moment.unix_ms_name) == ("filetime", "TEXT", "moment_unix_ms")


def test_the_same_table_or_capability_twice_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "catalog.yaml"
    path.write_text(
        "tables:\n"
        + "".join(
            f"  - table: '{table}'\n    provider: P\n    capability: {capability}\n"
            "    columns: {AutoIncId: Long, TimeStamp: DateTime, AppId: Long, UserId: Long}\n"
            for table, capability in (("{A}", "srum_a"), ("{a}", "srum_b"))
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(srum_catalog, "CATALOG_PATH", path)
    load_catalog.cache_clear()
    try:
        with pytest.raises(CatalogError, match="more than once"):
            load_catalog()
    finally:
        monkeypatch.undo()
        load_catalog.cache_clear()


# ----------------------------------------------------------------------
# SRM-002: vocabulary, configuration, the profile
# ----------------------------------------------------------------------


def test_the_capability_enum_holds_the_catalog_then_the_two_fixed_members() -> None:
    members = [member.value for member in Capability if member.value.startswith("srum_")]

    assert members == [*load_catalog().capabilities, "srum_id_map", "srum_other_records"]
    assert members == srum_capability_names()
    assert Capability.SRUM_ID_MAP == "srum_id_map"


def test_config_runs_every_srum_capability_with_the_runner() -> None:
    config = load_runtime_config(Path("config/config.yaml"))

    for name in srum_capability_names():
        entry = config.capabilities[Capability(name)]
        assert entry.artifact_types == [ArtifactType.SRUM_DIR]
        assert [runner.class_name for runner in entry.runners] == [CHILD_RUNNER_NAME if name in CHILD_TABLE_SPECS else RUNNER_NAME]


def test_the_runners_are_dispatched_without_a_tool_or_raw_output() -> None:
    for name, runner in ((RUNNER_NAME, SrumRunner), (CHILD_RUNNER_NAME, SrumChildTableRunner)):
        spec = RUNNER_DISPATCH_TABLE[name]

        assert spec.required_tool_key is None
        assert spec.raw_output_paths == ()
        assert runner.supported_artifact_types == (ArtifactType.SRUM_DIR,)


def test_the_tables_with_filetime_columns_are_the_pattern_b_capabilities() -> None:
    declared = {table.capability for table in load_catalog().tables if table.time_columns}

    assert declared == {"srum_network_connectivity", "srum_app_timeline", "srum_vfu", "srum_energy_usage"}
    assert declared == {name for name in CHILD_TABLE_SPECS if name.startswith("srum_")}
    for name in declared:
        spec = CHILD_TABLE_SPECS[name]
        assert spec.parent_table == "srum_rows"
        assert tuple(spec.record_columns) == ("time_kind",)
        assert not {"timestamp", "timestamp_unix_ms"} & set(spec.parent_columns)
        assert not {column.name for column in load_catalog().by_capability(name).time_columns} & set(spec.parent_columns)


def test_every_srum_capability_has_columns_a_unique_key_and_full_coverage() -> None:
    for name in srum_capability_names():
        if name in CHILD_TABLE_SPECS:
            [index] = CHILD_TABLE_SPECS[name].unique_indexes
            assert index.columns == ("_host_id", "_artifact_id", "_source", "source_file", "auto_inc_id")
            assert SOURCE_COVERAGE[(name, CHILD_RUNNER_NAME)] == "full"
            assert name not in CAPABILITY_COLUMNS
            continue
        assert CAPABILITY_UNIQUE_COLUMNS[name][:4] == ("_host_id", "_artifact_id", "_source", "source_file")
        assert set(CAPABILITY_UNIQUE_COLUMNS[name]) <= set(CAPABILITY_COLUMNS[name]) | {"_host_id", "_artifact_id", "_source"}
        assert SOURCE_COVERAGE[(name, RUNNER_NAME)] == "full"
    assert "srum_id_map" not in TIME_INDEX_COLUMNS
    assert TIME_INDEX_COLUMNS["srum_other_records"] == "timestamp_unix_ms"


def _chapter_default_fields() -> dict[str, tuple[str, ...]]:
    """The 既定射影 table of 10.8, which the catalog's ``default_fields`` must equal."""
    chapter = DESIGN_CHAPTER.read_text(encoding="utf-8")
    section = chapter[chapter.index("### 既定射影") :]
    table: dict[str, tuple[str, ...]] = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 2 and re.fullmatch(r"`srum_\w+`", cells[0]):
            table[cells[0].strip("`")] = tuple(re.findall(r"`([^`]+)`", cells[1]))
    return table


def test_the_default_projection_is_the_shared_columns_and_the_catalogs_default_fields() -> None:
    chapter = _chapter_default_fields()

    assert set(chapter) == set(load_catalog().capabilities)
    for table in load_catalog().tables:
        assert table.default_fields == chapter[table.capability]
        kind = ("time_kind",) if table.time_columns else ()
        assert not {column.name for column in table.time_columns} & set(table.default_fields)
        assert CAPABILITY_DEFAULT_FIELDS[table.capability] == ("timestamp", *kind, "app_name", "app_id_type", "user_sid", *chapter[table.capability])
        ssid = (srum_catalog.SSID_COLUMN,) if any(column.name == srum_catalog.SSID_COLUMN for column in table.columns) else ()
        assert CAPABILITY_SUMMARIZABLE_FIELDS[table.capability] == ("source_file", *kind, "app_name", "app_id_type", "user_sid", *ssid)
    assert CAPABILITY_DEFAULT_FIELDS["srum_id_map"] == ("id_index", "id_type", "value")
    assert CAPABILITY_DEFAULT_FIELDS["srum_other_records"] == ("table_name", "provider_name", "timestamp", "app_name", "user_sid")
    assert CAPABILITY_SUMMARIZABLE_FIELDS["srum_other_records"] == ("source_file", "table_name", "provider_name", "app_name", "user_sid")


def test_the_profile_of_a_srum_capability_is_evidence_derived_and_timed() -> None:
    profile = query_profile("srum_network_usage")

    assert profile.evidence_derived
    assert profile.time_field == ("timestamp", "timestamp_unix_ms")
    assert query_profile("srum_id_map").time_field == ()


# ----------------------------------------------------------------------
# SRM-003: value conversion
# ----------------------------------------------------------------------


def test_every_ese_type_converts_by_the_rules_of_the_chapter(tmp_path: Path) -> None:
    """The unknown table holds a column of each type; its first row is read back as `details.columns`."""
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records")

    assert _details(rows[0])["columns"] == {
        "TypeBit": 1,
        "TypeUnsignedByte": 255,
        "TypeShort": -32768,
        "TypeUnsignedShort": 65535,
        "TypeLong": -(2**31),
        "TypeUnsignedLong": 2**32 - 1,
        "TypeLongLong": 2**63 - 1,
        "TypeCurrency": -(2**63),
        "TypeSingle": 1.5,
        "TypeDouble": -2.25,
        "TypeDateTime": "2026-10-03T23:59:59.000000Z",
        "TypeBinary": "00ff10",
        "TypeLongBinary": "deadbeef" * 3,
        "TypeText": "plain",
        "TypeLongText": "日本語 text",
        "TypeGuid": "0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9",
    }


def test_time_stamp_is_utc_and_a_filetime_of_zero_is_not_a_time(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_app_timeline")

    children = _by_kind(rows)
    assert sorted(children) == [(1, "end_time"), (1, "timestamp"), (2, "timestamp")]
    assert (children[1, "timestamp"]["timestamp"], children[1, "timestamp"]["timestamp_unix_ms"]) == ("2026-10-01T12:00:00.000000Z", T1_MS)
    assert (children[1, "end_time"]["timestamp"], children[1, "end_time"]["timestamp_unix_ms"]) == ("2026-10-02T08:30:15.000000Z", T2_MS)
    assert all(row["action"] is None for row in rows)
    assert (children[1, "end_time"]["flags"], children[1, "end_time"]["duration_ms"]) == (17563648, 609494)
    assert children[2, "timestamp"]["duration_ms"] == 2**31 - 1
    assert not {"end_time", "end_time_unix_ms"} & set(rows[0])


def test_a_value_that_does_not_fit_in_64_bits_fails_with_the_column_named() -> None:
    assert check_int64("T", "C", 2**63 - 1) == 2**63 - 1
    assert check_int64("T", "C", -(2**63)) == -(2**63)
    with pytest.raises(ValueError, match="E_PARSE_FAILED: T: column 'C' holds 9223372036854775808"):
        check_int64("T", "C", 2**63)


def test_a_text_column_declared_utf16_is_read_as_utf16_whatever_its_code_page(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_tagged_energy")

    assert [row["tag"] for row in rows] == ["{00000000-0000-0000-0000-000000000000}:nv", "tag", None]
    assert _details(rows[0]) == {}
    assert _details(rows[2]) == {"undecodable_columns": {"Tag": "616263"}}
    assert [row["energy_data"] for row in rows] == ["00000000", "0102", None]


def test_a_text_column_that_is_not_declared_utf16_keeps_the_value_dissect_reads(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records")

    assert _details(rows[0])["columns"]["TypeText"] == "plain"
    assert srum._decode_utf16(b"a\x00b\x00\x00\x00") == "ab"  # noqa: SLF001
    assert srum._decode_utf16(b"a\x00b") is None  # noqa: SLF001
    assert srum._decode_utf16(b"\x00\xd8") is None  # noqa: SLF001 -- a lone surrogate


# ----------------------------------------------------------------------
# SRM-004: references
# ----------------------------------------------------------------------


def test_app_and_user_ids_resolve_through_the_identifier_table(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage")

    by_id = {row["auto_inc_id"]: row for row in rows}
    assert _filled(by_id[1]) == {
        "source_file": "SRUDB.dat",
        "timestamp": "2026-10-01T12:00:00.000000Z",
        "timestamp_unix_ms": T1_MS,
        "auto_inc_id": 1,
        "app_id": 3,
        "app_name": "C:\\Tools\\demo.exe",
        "app_id_type": "application",
        "user_id": 7,
        "user_sid": "S-1-5-18",
        "interface_luid": 1689399632855040,
        "l2_profile_id": 0,
        "bytes_sent": 1000,
        "bytes_recvd": 2000,
    }
    assert (by_id[2]["app_name"], by_id[2]["user_sid"]) == ("!!csrss.exe!2025/11/01:19:32:58!b226!", "S-1-5-21-111-222-333-1001")
    assert (by_id[2]["bytes_sent"], by_id[2]["bytes_recvd"]) == (2**62, -(2**62))
    assert len(rows) == 7
    assert len([warning for warning in context.warnings if warning.startswith("W_SRUM_ID_UNRESOLVED")]) == 1


def test_an_identifier_without_an_entry_leaves_the_resolved_columns_null_and_warns_once_per_capability(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage")

    missing = next(row for row in rows if row["auto_inc_id"] == 3)
    assert (missing["app_id"], missing["user_id"]) == (999, 998)
    assert (missing["app_name"], missing["app_id_type"], missing["user_sid"]) == (None, None, None)
    [warning] = [warning for warning in context.warnings if warning.startswith("W_SRUM_ID_UNRESOLVED")]
    assert f"capability=srum_network_usage source={RUNNER_NAME}" in warning
    assert "count=1 first=SRUDB.dat" in warning


def test_an_unknown_id_type_keeps_its_blob_and_an_empty_blob_gives_no_name(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage")

    by_id = {row["auto_inc_id"]: row for row in rows}
    assert (by_id[4]["app_id_type"], by_id[4]["app_name"], _details(by_id[4])) == ("9", None, {"unresolved_app_id_blob": "01020304"})
    assert (by_id[5]["app_id_type"], by_id[5]["app_name"], by_id[5]["user_sid"]) == ("application", None, None)


def test_a_user_that_is_not_a_sid_has_no_user_sid(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage")

    by_id = {row["auto_inc_id"]: row for row in rows}
    assert (by_id[6]["user_id"], by_id[6]["user_sid"]) == (10, None)  # a SID too short to be one
    assert (by_id[7]["user_id"], by_id[7]["user_sid"]) == (5, None)  # a service
    assert by_id[7]["app_name"] == "C:\\Tools\\demo.exe"


@pytest.mark.parametrize(
    ("blob", "expected"),
    [
        (bytes.fromhex("010100000000000512000000"), "S-1-5-18"),
        (bytes.fromhex("0105000000000005150000006f000000de0000004d010000e9030000"), "S-1-5-21-111-222-333-1001"),
        (b"\x01\x01\x00", None),
        (bytes.fromhex("0101000000000005120000"), None),
    ],
)
def test_a_sid_is_read_only_when_its_length_matches_its_count(blob: bytes, expected: str | None) -> None:
    assert srum._sid(blob) == expected  # noqa: SLF001


# ----------------------------------------------------------------------
# SRM-005: the catalog and the database differ
# ----------------------------------------------------------------------


def test_a_catalog_column_the_table_lacks_is_null(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage")

    assert all(row["wake_count"] is None for row in rows)
    assert rows[0]["bytes_sent"] == 1000


def test_a_column_the_catalog_lacks_goes_to_details_with_a_warning(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_app_resource_usage")

    assert _details(rows[0]) == {"undeclared_columns": {"ExtraCounter": 42, "ExtraText": "extra"}}
    assert rows[0]["foreground_cycle_time"] == 123456789012
    assert _details(rows[1]) == {}
    assert _warning_codes(context) == ["W_SRUM_UNDECLARED_COLUMN", "W_SRUM_UNDECLARED_COLUMN"]
    assert "column=ExtraCounter count=1 first=SRUDB.dat" in context.warnings[0]
    assert "column=ExtraText" in context.warnings[1]


def test_a_column_of_another_type_is_treated_like_one_the_catalog_lacks(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_vfu")

    row = _by_kind(rows)[1, "start_time"]
    assert row["flags"] is None
    assert _details(row) == {"undeclared_columns": {"Flags": 2**32 - 1}}
    assert (row["timestamp"], row["usage"]) == ("2026-10-01T12:00:00.000000Z", "a19f5e0005000000")
    assert _warning_codes(context)[0] == "W_SRUM_UNDECLARED_COLUMN"
    assert "column=Flags" in context.warnings[0]


def test_a_catalog_table_the_database_lacks_gives_no_rows_and_a_warning(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_push_notifications")

    assert rows == []
    assert _warning_codes(context) == ["W_SRUM_TABLE_ABSENT"]
    assert "reason=table={D10CA2FE-6FCF-4F6D-848E-B2E99266FA86} count=1 first=SRUDB.dat" in context.warnings[0]


def test_a_table_the_catalog_lacks_becomes_other_records(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records")

    assert [row["table_name"] for row in rows] == [UNKNOWN_TABLE] * 3
    assert _warning_codes(context) == ["W_SRUM_UNDECLARED_TABLE"]
    assert f"reason=table={UNKNOWN_TABLE} count=1 first=SRUDB.dat" in context.warnings[0]


def test_the_identifier_and_checkpoint_tables_and_system_tables_are_not_other_records(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records")

    assert {row["table_name"] for row in rows} == {UNKNOWN_TABLE}


def test_a_table_that_breaks_while_it_is_read_keeps_the_rows_before_the_break(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.runners import ese  # noqa: PLC0415 -- only this test patches it

    real = ese._records  # noqa: SLF001 -- the iterator of a table's records that ``read_rows`` reads

    def broken(table: Any) -> Any:  # noqa: ANN401 -- a generator of dissect records
        for index, record in enumerate(real(table)):
            if table.name == NETWORK_TABLE and index == 2:
                msg = "page number exceeds file size"
                raise IndexError(msg)
            yield record

    monkeypatch.setattr(ese, "_records", broken)

    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage")

    assert [row["auto_inc_id"] for row in rows] == [1, 2]
    assert "W_SRUM_TABLE_UNREADABLE" in _warning_codes(context)
    assert f"table={NETWORK_TABLE} stopped being readable" in next(w for w in context.warnings if w.startswith("W_SRUM_TABLE_UNREADABLE"))


# ----------------------------------------------------------------------
# SRM-006: srum_id_map and srum_other_records
# ----------------------------------------------------------------------


def test_the_identifier_table_is_stored_whole_including_what_nothing_refers_to(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_id_map")

    assert context.warnings == []
    assert [(row["id_index"], row["id_type"], row["value"]) for row in rows] == [
        (1, "application", None),
        (2, "sid", None),
        (3, "application", "C:\\Tools\\demo.exe"),
        (4, "application", "!!csrss.exe!2025/11/01:19:32:58!b226!"),
        (5, "service", "Dnscache"),
        (6, "package", "Contoso.Demo_1.0.0.0_x64__abc123"),
        (7, "sid", "S-1-5-18"),
        (8, "sid", "S-1-5-21-111-222-333-1001"),
        (9, "9", None),
        (10, "sid", None),
        (11, "application", "C:\\Never\\referenced.exe"),
    ]
    by_index = {row["id_index"]: row for row in rows}
    assert by_index[1]["id_blob"] is None
    assert by_index[7]["id_blob"] == "010100000000000512000000"
    assert by_index[9]["id_blob"] == "01020304"


def test_other_records_keep_the_read_order_and_what_is_not_a_common_column(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records")

    assert [row["row_index"] for row in rows] == [0, 1, 2]
    assert (rows[0]["auto_inc_id"], rows[0]["app_name"], rows[0]["user_sid"]) == (1, "C:\\Tools\\demo.exe", "S-1-5-18")
    assert _details(rows[1]) == {"columns": {}}
    # The third row has no TimeStamp, AppId or UserId: those columns are null, and TypeLong is the only value left.
    assert (rows[2]["timestamp"], rows[2]["timestamp_unix_ms"], rows[2]["app_id"], rows[2]["user_id"]) == (None, None, None, None)
    assert _details(rows[2]) == {"columns": {"TypeLong": 7}}


# ----------------------------------------------------------------------
# SRM-007: input
# ----------------------------------------------------------------------


def test_a_file_is_read_whatever_it_is_called(tmp_path: Path) -> None:
    folder = _unpack(tmp_path, target="anything.bin")

    context, rows = _run(tmp_path, folder / "anything.bin", "srum_network_usage")

    assert {row["source_file"] for row in rows} == {"anything.bin"}
    assert "first=anything.bin" in context.warnings[0]


def test_a_directory_is_searched_for_the_database_whatever_its_case(tmp_path: Path) -> None:
    (tmp_path / "sru" / "nested").mkdir(parents=True)
    (tmp_path / "sru" / "nested" / "srudb.DAT").write_bytes(lzma.decompress((FIXTURES / "SRUDB.dat.xz").read_bytes()))
    (tmp_path / "sru" / "SRU.log").write_bytes(b"not a database")

    _, rows = _run(tmp_path, tmp_path / "sru", "srum_network_usage")

    assert {row["source_file"] for row in rows} == {"nested/srudb.DAT"}


def test_two_databases_are_told_apart_by_source_file(tmp_path: Path) -> None:
    _unpack(tmp_path, directory="sru/a")
    _unpack(tmp_path, directory="sru/b")

    context, rows = _run(tmp_path, tmp_path / "sru", "srum_network_usage")

    assert [row["source_file"] for row in rows if row["auto_inc_id"] == 1] == ["a/SRUDB.dat", "b/SRUDB.dat"]
    assert len(rows) == 14
    assert all("count=2 first=a/SRUDB.dat" in warning for warning in context.warnings)


def test_a_directory_without_the_database_is_input_not_found(tmp_path: Path) -> None:
    (tmp_path / "sru").mkdir()
    (tmp_path / "sru" / "SRU.log").write_bytes(b"x")

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        SrumRunner().run(context=_context(tmp_path, "srum_vfu"), tool_path=None, artifact_path=tmp_path / "sru")


def test_a_file_that_is_not_an_ese_database_fails_without_retry(tmp_path: Path) -> None:
    folder = tmp_path / "sru"
    folder.mkdir()
    (folder / "SRUDB.dat").write_bytes(b"hello world" * 1000)

    with pytest.raises(RuntimeError, match="E_PARSE_SRUM_DATABASE_INVALID") as raised:
        SrumRunner().run(context=_context(tmp_path, "srum_vfu"), tool_path=None, artifact_path=folder)

    assert classify_runner_failure(str(raised.value)) == ("E_PARSE_SRUM_DATABASE_INVALID", False)


def test_a_database_that_cannot_be_opened_is_skipped_when_another_can(tmp_path: Path) -> None:
    _unpack(tmp_path, directory="sru/good")
    (tmp_path / "sru" / "bad").mkdir()
    (tmp_path / "sru" / "bad" / "SRUDB.dat").write_bytes(b"")

    context, rows = _run(tmp_path, tmp_path / "sru", "srum_network_usage")

    assert {row["source_file"] for row in rows} == {"good/SRUDB.dat"}
    warning = next(w for w in context.warnings if w.startswith("W_SRUM_DATABASE_UNREADABLE"))
    assert "count=1 first=bad/SRUDB.dat" in warning


def test_another_artifact_type_is_rejected(tmp_path: Path) -> None:
    context = RunContext(host_id="h", artifact_id="a", artifact_type=ArtifactType.REGISTRY_DIR, capability="srum_vfu", output_dir=tmp_path / "out")

    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        SrumRunner().run(context=context, tool_path=None, artifact_path=tmp_path)


# ----------------------------------------------------------------------
# SRM-009: a record with two or more times
# ----------------------------------------------------------------------


def test_each_time_of_a_record_is_a_child_row_and_the_record_is_its_parent(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _unpack(tmp_path), "srum_vfu")

    children = _by_kind(rows)
    assert sorted(children) == [(1, "end_time"), (1, "start_time"), (1, "timestamp"), (2, "end_time"), (2, "timestamp")]
    assert {kind: (row["timestamp"], row["timestamp_unix_ms"]) for (auto, kind), row in children.items() if auto == 1} == {
        "timestamp": ("2026-10-01T12:00:00.000000Z", T1_MS),
        "start_time": ("2026-10-01T12:00:00.000000Z", T1_MS),
        "end_time": ("2026-10-02T08:30:15.000000Z", T2_MS),
    }
    assert {row["time_kind"] for row in rows if row["auto_inc_id"] == 2} == {"timestamp", "end_time"}
    assert all(row["action"] is None and row["app_name"] for row in rows)


def test_a_filetime_of_zero_is_not_a_child_and_a_record_without_any_time_is_a_parent_only(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_vfu")

    assert 3 not in {row["auto_inc_id"] for row in rows}
    assert "W_SRUM_ROW_UNTIMED" not in _warning_codes(context)
    parents = _parents(tmp_path / "out" / "srum_vfu" / "normalized.sqlite")
    assert [parent["auto_inc_id"] for parent in parents] == [1, 2, 3]
    assert {"timestamp", "start_time", "end_time", "end_time_unix_ms"}.isdisjoint(parents[0])


def test_a_table_without_filetime_columns_stays_flat(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage")

    assert len(rows) == 7
    assert "time_kind" not in rows[0]
    assert "W_SRUM_ROW_UNTIMED" not in _warning_codes(context)


def _parents(db_path: Path) -> list[dict[str, Any]]:
    """Every ``srum_rows`` row, with or without children, in the order they were read."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute("SELECT * FROM srum_rows ORDER BY id")]
    finally:
        connection.close()


# ----------------------------------------------------------------------
# SRM-008: a database that was not shut down cleanly
# ----------------------------------------------------------------------


def test_a_clean_database_gives_no_dirty_warning(tmp_path: Path) -> None:
    context, _ = _run(tmp_path, _unpack(tmp_path), "srum_id_map")

    assert "W_ESE_DATABASE_DIRTY" not in _warning_codes(context)


def _unpack_logs(folder: Path) -> None:
    """The transaction logs the dirty database was left with, beside it."""
    for packed in sorted((FIXTURES / "dirty_logs").glob("*.xz")):
        (folder / packed.stem).write_bytes(lzma.decompress(packed.read_bytes()))


def _evidence_digest(folder: Path) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(folder.iterdir())}


def test_a_dirty_database_with_its_logs_is_read_with_them_applied(tmp_path: Path) -> None:
    """The connectivity table was added after the last flush: only the logs hold it, and the open transaction's row is undone."""
    folder = _unpack(tmp_path, "SRUDB.dirty.dat.xz")
    _unpack_logs(folder)
    before = _evidence_digest(folder)

    context, rows = _run(tmp_path, folder, "srum_network_connectivity")

    assert [row["connected_time"] for row in rows] == [60]
    assert "W_ESE_DATABASE_DIRTY" not in _warning_codes(context)
    assert "W_ESE_LOGS_UNUSED" not in _warning_codes(context)
    assert _evidence_digest(folder) == before
    assert not list((tmp_path / "out" / "srum_network_connectivity").glob("*.dat"))  # the copy is under _ese/, not the capability
    assert len(list((tmp_path / "out" / "_ese").glob("*/SRUDB.dat"))) == 1


def test_a_dirty_database_without_logs_is_read_as_it_is_with_a_warning_and_is_not_written(tmp_path: Path) -> None:
    folder = _unpack(tmp_path, "SRUDB.dirty.dat.xz")
    before = hashlib.sha256((folder / "SRUDB.dat").read_bytes()).hexdigest()

    context, rows = _run(tmp_path, folder, "srum_network_usage")

    assert len(rows) == 7
    [warning] = [w for w in context.warnings if w.startswith("W_ESE_DATABASE_DIRTY")]
    assert f"capability=srum_network_usage source={RUNNER_NAME}" in warning
    assert "no transaction log of the database's signature lies beside it" in warning
    assert "count=1 first=SRUDB.dat" in warning
    assert hashlib.sha256((folder / "SRUDB.dat").read_bytes()).hexdigest() == before


def test_what_only_the_transaction_logs_hold_is_missing_from_a_dirty_database_read_without_them(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path, "SRUDB.dirty.dat.xz"), "srum_network_connectivity")

    assert rows == []
    assert _warning_codes(context) == ["W_ESE_DATABASE_DIRTY", "W_SRUM_TABLE_ABSENT"]
    assert CONNECTIVITY_TABLE in context.warnings[1]


def test_a_single_file_input_does_not_use_the_logs_beside_it(tmp_path: Path) -> None:
    folder = _unpack(tmp_path, "SRUDB.dirty.dat.xz")
    _unpack_logs(folder)

    context, rows = _run(tmp_path, folder / "SRUDB.dat", "srum_network_connectivity")

    assert rows == []
    [warning] = [w for w in context.warnings if w.startswith("W_ESE_DATABASE_DIRTY")]
    assert "the artifact is a single file, and the logs beside it are not part of it" in warning


# ----------------------------------------------------------------------
# Reads that fail
# ----------------------------------------------------------------------


def _fail_get_on(monkeypatch: pytest.MonkeyPatch, *, table: str, attr: str, call: int) -> None:
    """Make ``Record.get(attr)`` of ``table`` raise EOFError on its ``call``-th (1-based) value read."""
    from dissect.database.ese.record import Record  # noqa: PLC0415 -- only these tests patch it

    real = Record.get
    seen = {"calls": 0}

    def get(self: Record, name: str, raw: bool = False) -> Any:  # noqa: ANN401, FBT001, FBT002 -- mirrors dissect's signature
        if self._table.name == table and name == attr and not raw:  # noqa: SLF001
            seen["calls"] += 1
            if seen["calls"] == call:
                msg = "lost value"
                raise EOFError(msg)
        return real(self, name, raw)

    monkeypatch.setattr(Record, "get", get)


def test_a_value_that_cannot_be_decoded_ends_the_table_instead_of_becoming_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fail_get_on(monkeypatch, table=NETWORK_TABLE, attr="BytesSent", call=3)

    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage")

    assert [row["auto_inc_id"] for row in rows] == [1, 2]
    assert any(warning.startswith("W_SRUM_TABLE_UNREADABLE") for warning in context.warnings)


def test_a_text_value_that_cannot_be_decoded_is_not_stored_as_an_error_string(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fail_get_on(monkeypatch, table=UNKNOWN_TABLE, attr="TypeText", call=1)

    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records")

    assert rows == []
    assert any(warning.startswith("W_SRUM_TABLE_UNREADABLE") for warning in context.warnings)


def test_a_database_that_cannot_be_opened_for_reading_is_skipped_when_another_can(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _unpack(tmp_path, directory="sru/good")
    _unpack(tmp_path, directory="sru/bad")
    real_open = Path.open

    def refuse(self: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- mirrors Path.open
        if self.parent.name == "bad":
            msg = "denied"
            raise PermissionError(msg)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse)

    context, rows = _run(tmp_path, tmp_path / "sru", "srum_network_usage")

    assert {row["source_file"] for row in rows} == {"good/SRUDB.dat"}
    assert any(warning.startswith("W_SRUM_DATABASE_UNREADABLE") and "first=bad/SRUDB.dat" in warning for warning in context.warnings)


# ----------------------------------------------------------------------
# SRM-010: names from host-shared values (ADR-0075)
# ----------------------------------------------------------------------


def test_the_derived_name_columns_sit_next_to_the_identifiers_they_name() -> None:
    usage = list(CAPABILITY_COLUMNS["srum_network_usage"])
    assert usage[usage.index("l2_profile_id") + 1] == "l2_profile_ssid"
    parents = list(CHILD_TABLE_SPECS["srum_network_connectivity"].parent_columns)
    assert parents[parents.index("l2_profile_id") + 1] == "l2_profile_ssid"
    other = list(CAPABILITY_COLUMNS["srum_other_records"])
    assert other[other.index("table_name") + 1 : other.index("table_name") + 3] == ["provider_name", "provider_dll"]


def test_the_srum_runners_declare_the_groups_they_read_and_their_new_runner_version() -> None:
    assert SrumRunner.host_value_groups == ("srum_extensions", "wlan_profiles")
    assert SrumChildTableRunner.host_value_groups == ("wlan_profiles",)
    assert SrumRunner.runner_version == SrumChildTableRunner.runner_version == 6


def test_the_extension_key_is_the_leading_guid_of_a_table_name() -> None:
    assert srum._provider_key(UNKNOWN_TABLE) == UNKNOWN_TABLE.lower()
    assert srum._provider_key(f"{UNKNOWN_TABLE}LT") == UNKNOWN_TABLE.lower()
    assert srum._provider_key("ExampleCustomTable") is None
    assert srum._provider_key("11111111-2222-3333-4444-555555555555") is None


class _NamedTable:
    """One real table presented under another name: the rows are the fixture's, only the name's shape changes."""

    def __init__(self, table: object, name: str) -> None:
        self._table = table
        self.name = name

    def __getattr__(self, attribute: str) -> object:
        return getattr(self._table, attribute)


def test_a_long_term_suffix_or_a_plain_name_reaches_the_same_extension_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixture is made on Windows and carries no such table, so the same rows are read under the names SRM-010 names."""
    guid_with_letters = "{aabbccdd-1111-2222-3333-444455555555}"
    long_term_name = guid_with_letters.upper() + "LT"
    host_values = {"srum_extensions": {"entries": {guid_with_letters: {"name": "Long-Term Provider", "dll_name": "madeup.dll"}}}}
    original_user_tables = srum.Database.user_tables

    def renamed_user_tables(self: srum.Database) -> Iterator[object]:
        for table in original_user_tables(self):
            if table.name.upper() == UNKNOWN_TABLE.upper():
                yield _NamedTable(table, long_term_name)
                yield _NamedTable(table, "ExampleCustomTable")
            else:
                yield table

    monkeypatch.setattr(srum.Database, "user_tables", renamed_user_tables)
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records", host_values=host_values)

    by_name = {row["table_name"]: row for row in rows}
    assert (by_name[long_term_name]["provider_name"], by_name[long_term_name]["provider_dll"]) == ("Long-Term Provider", "madeup.dll")
    assert (by_name["ExampleCustomTable"]["provider_name"], by_name["ExampleCustomTable"]["provider_dll"]) == (None, None)
    assert not [w for w in context.warnings if w.startswith("W_HOST_VALUE_CONFLICT")]


def test_a_profile_id_names_its_row_and_a_zero_id_stays_nameless(tmp_path: Path) -> None:
    host_values = {"wlan_profiles": {"entries": {"0": {"ssid": "Wired"}, "5": {"ssid": "Skynet-Guest"}}}}

    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage", host_values=host_values)

    by_id = {row["auto_inc_id"]: row for row in rows}
    assert (by_id[1]["l2_profile_id"], by_id[1]["l2_profile_ssid"]) == (0, None)
    assert (by_id[2]["l2_profile_id"], by_id[2]["l2_profile_ssid"]) == (5, "Skynet-Guest")
    assert not [w for w in context.warnings if w.startswith("W_HOST_VALUE_CONFLICT")]


def test_a_host_that_holds_nothing_for_a_profile_id_leaves_the_name_null(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage", host_values={"wlan_profiles": {"entries": {}}})

    assert all(row["l2_profile_ssid"] is None for row in rows)
    assert not [w for w in context.warnings if w.startswith("W_HOST_VALUE_CONFLICT")]


def test_a_conflicting_profile_id_is_nameless_and_warned_once_per_capability(tmp_path: Path) -> None:
    host_values = {"wlan_profiles": {"entries": {}, "conflicts": {"5"}}}

    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_network_usage", host_values=host_values)

    assert {row["l2_profile_ssid"] for row in rows} == {None}
    [warning] = [w for w in context.warnings if w.startswith("W_HOST_VALUE_CONFLICT")]
    assert warning == f"W_HOST_VALUE_CONFLICT: capability=srum_network_usage source={RUNNER_NAME} group=wlan_profiles count=1 first=5"


def test_an_extension_guid_names_every_other_record_row(tmp_path: Path) -> None:
    host_values = {"srum_extensions": {"entries": {UNKNOWN_TABLE.lower(): {"name": "Made-up Provider", "dll_name": "madeup.dll"}}}}

    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records", host_values=host_values)

    assert rows
    assert all((row["provider_name"], row["provider_dll"]) == ("Made-up Provider", "madeup.dll") for row in rows)
    assert not [w for w in context.warnings if w.startswith("W_HOST_VALUE_CONFLICT")]


def test_an_extension_guid_the_host_does_not_name_stays_nameless(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records")

    assert rows
    assert all((row["provider_name"], row["provider_dll"]) == (None, None) for row in rows)
    assert not [w for w in context.warnings if w.startswith("W_HOST_VALUE_CONFLICT")]


def test_a_conflicting_extension_guid_is_nameless_and_warned_once_per_capability(tmp_path: Path) -> None:
    host_values = {"srum_extensions": {"entries": {}, "conflicts": {UNKNOWN_TABLE.lower()}}}

    context, rows = _run(tmp_path, _unpack(tmp_path), "srum_other_records", host_values=host_values)

    assert rows
    assert all(row["provider_name"] is None for row in rows)
    [warning] = [w for w in context.warnings if w.startswith("W_HOST_VALUE_CONFLICT")]
    assert (
        warning
        == f"W_HOST_VALUE_CONFLICT: capability=srum_other_records source={RUNNER_NAME} group=srum_extensions count=1 first={UNKNOWN_TABLE.lower()}"
    )


def test_a_connectivity_parent_row_holds_the_ssid_column_its_table_cannot_fill(tmp_path: Path) -> None:
    """The fixture's connectivity table has no L2ProfileId column, so the derived name stays null and asks nothing of the host."""
    folder = _unpack(tmp_path, "SRUDB.dirty.dat.xz")
    _unpack_logs(folder)

    context, _ = _run(tmp_path, folder, "srum_network_connectivity", host_values={"wlan_profiles": {"entries": {"5": {"ssid": "Skynet-Guest"}}}})

    parents = _parents(tmp_path / "out" / "srum_network_connectivity" / "normalized.sqlite")
    assert parents
    assert all(parent["l2_profile_ssid"] is None for parent in parents)
    assert not [w for w in context.warnings if w.startswith("W_HOST_VALUE_CONFLICT")]
