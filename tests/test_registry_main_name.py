# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``registry_entries.main_name``: the declared field of a plugin's output that names what the row is about (docs/design/10 10.3, ADR-0250)."""

# ruff: noqa: ANN401 -- the contexts are stand-ins (MagicMock) for the run and the MCP context
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from atoami.mcp.access_log import access_log_path
from atoami.runners.base import RunContext
from atoami.runners.registry.plugin_names import PLUGIN_MAIN_NAME_FIELDS, main_name_of, plugin_name_of
from atoami.runners.registry.recmd import RECmdRunner
from atoami.vocabulary import ArtifactType
from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_registry_store

RECMD = "atoami.runners.registry.recmd.RECmdRunner"


# --- the declaration -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("file_name", "expected"),
    [
        ("DFIRBatch_UserAssist.json", "UserAssist"),
        ("DFIRBatch_AppCompat.json", "AppCompat"),
        ("DFIRBatch_AppCompatFlags2.json", "AppCompatFlags2"),
        ("DFIRBatch_FirewallRules.json", "FirewallRules"),
        ("DFIRBatch_SevenZip.json", "SevenZip"),
        # an older RECmd appends the hive's name after the plugin's
        ("DFIRBatch_Services_SYSTEM.json", "Services"),
        ("DFIRBatch_NobodyDeclaredThis.json", "NobodyDeclaredThis"),
        ("Other_UserAssist.json", None),
        ("DFIRBatch_.json", None),
    ],
)
def test_the_plugin_is_the_first_word_after_the_batch_stem(file_name: str, expected: str | None) -> None:
    assert plugin_name_of(file_name, "DFIRBatch") == expected


def test_the_declared_value_is_copied_as_the_plugin_wrote_it() -> None:
    details = {"ProgramName": "C:\\Users\\Bob\\AppData\\Local\\Temp\\mimikatz.exe", "RunCounter": 1}

    assert main_name_of("UserAssist", details) == "C:\\Users\\Bob\\AppData\\Local\\Temp\\mimikatz.exe"


@pytest.mark.parametrize(
    ("plugin", "details"),
    [
        (None, {"ProgramName": "x.exe"}),  # no plugin file: the row fell back to ValueData
        ("NobodyDeclaredThis", {"ProgramName": "x.exe"}),
        ("UserAssist", {}),
        ("UserAssist", {"ProgramName": None}),
        ("UserAssist", {"ProgramName": ""}),
        ("UserAssist", {"ProgramName": 7}),
        ("UserAssist", {"ProgramName": ["a"]}),
        ("UserAssist", {"Name": "x"}),  # another plugin's field is not this plugin's name
    ],
)
def test_a_row_without_a_declared_text_value_has_no_main_name(plugin: str | None, details: dict[str, Any]) -> None:
    assert main_name_of(plugin, details) is None


def test_every_declared_field_is_a_name_the_declaration_spells_once_per_plugin() -> None:
    assert all(field and field[0].isupper() for field in PLUGIN_MAIN_NAME_FIELDS.values())
    assert "UserAssist" in PLUGIN_MAIN_NAME_FIELDS
    assert "AppCompat" in PLUGIN_MAIN_NAME_FIELDS


# --- the runner ------------------------------------------------------------------------------------------------------------------


@pytest.fixture
def runner() -> RECmdRunner:
    return RECmdRunner()


@pytest.fixture
def context(tmp_path: Path) -> Any:
    ctx = MagicMock(spec=RunContext)
    ctx.output_dir = tmp_path / "output"
    ctx.artifact_id = "art-001"
    ctx.host_id = "host-01"
    ctx.capability = "registry_entries"
    ctx.artifact_type = ArtifactType.REGISTRY_DIR
    ctx.actor_username = "test"
    ctx.runner_config = None
    return ctx


def _record(runner: RECmdRunner, context: Any, tmp_path: Path, plugin: str, line: dict[str, Any], *, value_name: str = "v") -> dict[str, Any]:
    detail = tmp_path / f"DFIRBatch_{plugin}.json"
    detail.write_text(json.dumps(line) + "\n", encoding="utf-8")
    event = {
        "LastWriteTimestamp": "2024-06-20 06:32:01",
        "ValueType": "(plugin)",
        "PluginDetailFile": str(detail),
        "_batch": "DFIRBatch.reb",
        "HivePath": "C:\\NTUSER.DAT",
        "KeyPath": "ROOT\\K",
        "ValueName": value_name,
        "Category": "Program Execution",
        "Description": plugin,
    }
    return runner._build_entry(event, context)  # noqa: SLF001 -- the row builder under test


def test_a_user_assist_row_keeps_the_rot13_value_name_and_has_the_decoded_main_name(runner: RECmdRunner, context: Any, tmp_path: Path) -> None:
    record = _record(
        runner,
        context,
        tmp_path,
        "UserAssist",
        {"ProgramName": "C:\\Users\\Bob\\AppData\\Local\\Temp\\mimikatz.exe", "RunCounter": 1},
        value_name="P:\\Hfref\\Obo\\NccQngn\\Ybpny\\Grzc\\zvzvxngm.rkr",
    )

    assert record["main_name"] == "C:\\Users\\Bob\\AppData\\Local\\Temp\\mimikatz.exe"
    assert record["value_name"] == "P:\\Hfref\\Obo\\NccQngn\\Ybpny\\Grzc\\zvzvxngm.rkr"  # as the hive wrote it (ADR-0150)
    assert json.loads(record["details"])["ProgramName"] == record["main_name"]  # details is unchanged


@pytest.mark.parametrize(
    ("plugin", "line", "expected"),
    [
        ("AppCompat", {"ProgramName": "C:\\Windows\\system32\\svchost.exe", "CacheEntryPosition": 3}, "C:\\Windows\\system32\\svchost.exe"),
        ("Services", {"Name": "Spooler", "ImagePath": "%SystemRoot%\\System32\\spoolsv.exe"}, "Spooler"),
        ("TaskCache", {"Path": "\\Microsoft\\Windows_Services", "Command": "7.exe"}, "\\Microsoft\\Windows_Services"),
        ("FirewallRules", {"Name": "Allow 4444", "App": "C:\\x.exe"}, "Allow 4444"),
        ("RecentDocs", {"TargetName": "hi.txt", "MruPosition": 0}, "hi.txt"),
        ("UnInstall", {"DisplayName": None, "KeyName": "k"}, None),
    ],
)
def test_other_declared_plugins_get_their_main_name_too(
    runner: RECmdRunner, context: Any, tmp_path: Path, plugin: str, line: dict[str, Any], expected: str | None
) -> None:
    assert _record(runner, context, tmp_path, plugin, line)["main_name"] == expected


def test_a_plugin_that_nobody_declared_has_no_main_name(runner: RECmdRunner, context: Any, tmp_path: Path) -> None:
    assert _record(runner, context, tmp_path, "USB", {"FriendlyName": "Thumb drive", "SerialNumber": "1"})["main_name"] is None


def test_a_value_row_without_a_plugin_has_no_main_name(runner: RECmdRunner, context: Any) -> None:
    event = {
        "LastWriteTimestamp": "2024-06-20 06:32:01",
        "ValueType": "RegSz",
        "ValueData": "C:\\x.exe",
        "_batch": "DFIRBatch.reb",
        "HivePath": "C:\\NTUSER.DAT",
        "KeyPath": "ROOT\\Run",
        "ValueName": "evil",
        "Category": "Autoruns",
        "Description": "Run (NTUSER)",
    }

    assert runner._build_entry(event, context)["main_name"] is None  # noqa: SLF001 -- the row builder under test


def test_the_runner_is_version_seven() -> None:
    assert RECmdRunner.runner_version == 7  # the Office locations of the persistence batch


# --- the query surface -----------------------------------------------------------------------------------------------------------


@pytest.fixture
def mcp_context(tmp_path: Path) -> Any:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("reg-001", "registry_dir"),))])
    base = {
        "hive_path": "NTUSER.DAT",
        "category": "execution",
        "key_path": "ROOT\\UA",
        "value_type": "(plugin)",
        "batch": "DFIRBatch.reb",
        "details": {},
    }
    rows = [
        {
            **base,
            "sub_category": "UserAssist",
            "value_name": "P:\\Hfref\\Obo\\zvzvxngm.rkr",
            "row_index": 0,
            "main_name": "C:\\Users\\Bob\\mimikatz.exe",
        },
        {**base, "sub_category": "UserAssist", "value_name": "HRZR_PGYFRFFVBA", "row_index": 1, "main_name": "UEME_CTLSESSION"},
        {**base, "sub_category": "AppCompatCache", "value_name": "AppCompatCache", "row_index": 2, "main_name": "C:\\Windows\\system32\\svchost.exe"},
        {**base, "sub_category": "Run (NTUSER)", "value_name": "evil", "row_index": 3, "main_name": None},
    ]
    write_registry_store(case_dir, "DC01", "reg-001", rows, source=RECMD)
    return make_context(cases)


def _names(body: dict[str, Any]) -> list[str | None]:
    return [item["main_name"] for item in body["items"]]


def _query(context: Any, where: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return ok(
        context,
        "query_records",
        {"case_id": "IR-1", "capability": "registry_entries", "fields": ["main_name", "value_name"], "where": where, **extra},
    )


def test_the_decoded_name_finds_the_row_whose_value_name_is_rot13(mcp_context: Any) -> None:
    body = _query(mcp_context, {"main_name": {"contains": "mimikatz"}})

    assert _names(body) == ["C:\\Users\\Bob\\mimikatz.exe"]
    assert [item["value_name"] for item in body["items"]] == ["P:\\Hfref\\Obo\\zvzvxngm.rkr"]


def test_a_constant_value_name_row_is_found_by_its_program(mcp_context: Any) -> None:
    body = _query(mcp_context, {"main_name": {"prefix": "c:\\windows\\"}})

    assert _names(body) == ["C:\\Windows\\system32\\svchost.exe"]  # prefix ignores case, like every text comparison


def test_eq_and_in_work_and_a_row_without_a_main_name_never_matches(mcp_context: Any) -> None:
    assert _names(_query(mcp_context, {"main_name": {"eq": "UEME_CTLSESSION"}})) == ["UEME_CTLSESSION"]
    assert len(_query(mcp_context, {"main_name": {"in": ["UEME_CTLSESSION", "nope"]}})["items"]) == 1
    assert _query(mcp_context, {"main_name": {"contains": "evil"}})["items"] == []


def test_main_name_can_be_grouped_on_and_matched_exactly(mcp_context: Any) -> None:
    grouped = ok(
        mcp_context,
        "summarize_records",
        {"case_id": "IR-1", "capability": "registry_entries", "group_by": ["main_name"], "where": {"sub_category": "UserAssist"}},
    )
    matched = ok(
        mcp_context,
        "summarize_records",
        {
            "case_id": "IR-1",
            "capability": "registry_entries",
            "group_by": ["sub_category"],
            "where": {"main_name": "C:\\Windows\\system32\\svchost.exe"},
        },
    )

    assert {row["main_name"]: row["count"] for row in grouped["items"]} == {"C:\\Users\\Bob\\mimikatz.exe": 1, "UEME_CTLSESSION": 1}
    assert {row["sub_category"]: row["count"] for row in matched["items"]} == {"AppCompatCache": 1}


def test_list_capabilities_names_the_column_as_filterable_and_summarizable() -> None:
    from atoami.mcp.query_profile import query_profile  # noqa: PLC0415 -- the profile list_capabilities is made from

    body = ok(make_context(Path("cases")), "list_capabilities", {"capability": "registry_entries"})
    (item,) = [entry for entry in body["items"] if entry["capability"] == "registry_entries"]

    assert "main_name" in item["fields"]
    assert {"eq", "in", "contains", "prefix"} <= set(item["filterable"]["main_name"])
    assert "main_name" not in item["default_fields"]
    assert "main_name" in query_profile("registry_entries").summarizable_fields


def _drop_the_column(tmp_path: Path) -> None:
    store = tmp_path / "cases" / "IR-1" / "DC01" / "reg-001" / "registry_entries" / "normalized.sqlite"
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("ALTER TABLE registry_items DROP COLUMN main_name")
        conn.commit()


def test_a_store_without_the_column_is_an_error_not_zero_rows(mcp_context: Any, tmp_path: Path) -> None:
    _drop_the_column(tmp_path)

    failure = error(
        mcp_context,
        "query_records",
        {
            "case_id": "IR-1",
            "capability": "registry_entries",
            "fields": ["value_name"],
            "where": {"main_name": {"contains": "mimikatz"}},
        },
    )

    assert failure["error_code"] == "E_QUERY_STORE_OUTDATED"
    assert failure["details"]["column"] == "main_name"
    assert (failure["details"]["host_id"], failure["details"]["artifact_id"], failure["details"]["capability"]) == (
        "DC01",
        "reg-001",
        "registry_entries",
    )
    assert failure["details"]["remedy"] == "start_analysis"
    assert failure["details"]["remedy_arguments"] == {"mode": "force", "capabilities": ["registry_entries"]}


@pytest.mark.parametrize("how", ["fields", "group_by"])
def test_naming_the_column_any_other_way_fails_the_same_way(mcp_context: Any, tmp_path: Path, how: str) -> None:
    _drop_the_column(tmp_path)
    if how == "fields":
        failure = error(mcp_context, "query_records", {"case_id": "IR-1", "capability": "registry_entries", "fields": ["main_name"]})
    else:
        failure = error(mcp_context, "summarize_records", {"case_id": "IR-1", "capability": "registry_entries", "group_by": ["main_name"]})

    assert failure["error_code"] == "E_QUERY_STORE_OUTDATED"


def test_a_query_that_does_not_name_the_column_still_reads_an_old_store(mcp_context: Any, tmp_path: Path) -> None:
    _drop_the_column(tmp_path)

    body = ok(
        mcp_context,
        "query_records",
        {
            "case_id": "IR-1",
            "capability": "registry_entries",
            "fields": ["value_name"],
            "where": {"sub_category": {"eq": "UserAssist"}},
        },
    )

    assert len(body["items"]) == 2


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("query_records", {"fields": ["value_name"], "where": {"main_name": {"contains": "mimikatz"}}}),
        ("query_records", {"fields": ["main_name"]}),
        ("query_records", {"fields": ["value_name"], "count_only": True, "where": {"main_name": {"contains": "mimikatz"}}}),
        ("summarize_records", {"group_by": ["main_name"]}),
    ],
)
def test_an_audited_read_of_an_old_store_is_recorded_as_a_failed_read_not_as_invalid_input(
    tmp_path: Path, tool: str, arguments: dict[str, Any]
) -> None:
    """The request was well-formed and reached the store: the access log says ``read_failed`` (docs/design/03-data-model.md 3.7節)."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("reg-001", "registry_dir"),))])
    row = {
        "hive_path": "N",
        "category": "execution",
        "sub_category": "UserAssist",
        "key_path": "K",
        "value_name": "v",
        "value_type": "(plugin)",
        "batch": "B",
        "row_index": 0,
        "details": {},
        "main_name": "x",
    }
    write_registry_store(case_dir, "DC01", "reg-001", [row], source=RECMD)
    _drop_the_column(tmp_path)
    context = make_context(cases)
    context.mcp_config.mcp.access_log.level = "all"

    failure = error(context, tool, {"case_id": "IR-1", "capability": "registry_entries", **arguments})

    assert failure["error_code"] == "E_QUERY_STORE_OUTDATED"
    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        ((result_status, failure_phase, error_code),) = conn.execute("SELECT result_status, failure_phase, error_code FROM access_entries").fetchall()
    assert (result_status, failure_phase, error_code) == ("error", "read_failed", "E_QUERY_STORE_OUTDATED")
