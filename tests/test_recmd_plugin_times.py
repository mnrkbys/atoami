# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""REG-007 to REG-012 and REG-014: the times a RECmd plugin writes are child rows of ``registry_entries`` (docs/design/10-normalized-schema.md 10.3, ADR-0187)."""

# ruff: noqa: ANN401 -- the contexts are stand-ins (MagicMock) for the run and the MCP context
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from atoami.runners.base import RunContext
from atoami.runners.common import _utc_timestamp_and_unix_ms
from atoami.runners.registry.plugin_times import (
    KEY_LAST_WRITE,
    LEFT_OFF_THE_AXIS,
    PLUGIN_TIME_FIELDS,
    declared_time_fields,
    plugin_of,
    undeclared_time_shaped,
    utc_instant,
)
from atoami.runners.registry.recmd import RECmdRunner
from atoami.vocabulary import ArtifactType
from tests.mcp_harness import host_entry, make_context, ok, write_case, write_registry_store

RECMD = "atoami.runners.registry.recmd.RECmdRunner"
KEY_TIME = "2024-06-20 06:32:01"


@pytest.fixture
def runner() -> RECmdRunner:
    return RECmdRunner()


@pytest.fixture
def context(tmp_path: Path) -> Any:  # noqa: ANN401 -- a stand-in for the run's context
    ctx = MagicMock(spec=RunContext)
    ctx.output_dir = tmp_path / "output"
    ctx.artifact_id = "art-001"
    ctx.host_id = "host-01"
    ctx.capability = "registry_entries"
    ctx.artifact_type = ArtifactType.REGISTRY_DIR
    ctx.actor_username = "test"
    ctx.runner_config = None
    return ctx


def _entry(
    runner: RECmdRunner, context: Any, tmp_path: Path, plugin: str, line: dict[str, Any], *, file_name: str | None = None, key_path: str = "ROOT\\K"
) -> dict[str, Any]:  # noqa: ANN401
    """The record of one ``(plugin)`` row, on the key ``key_path``, whose plugin file holds ``line``."""
    detail = tmp_path / (file_name or f"DFIRBatch_{plugin}.json")
    detail.write_text(json.dumps(line) + "\n", encoding="utf-8")
    event = {
        "LastWriteTimestamp": KEY_TIME,
        "ValueType": "(plugin)",
        "PluginDetailFile": str(detail),
        "_batch": "DFIRBatch.reb",
        "HivePath": "C:\\NTUSER.DAT",
        "KeyPath": key_path,
        "ValueName": "v",
        "Category": "Program Execution",
        "Description": plugin,
    }
    return runner._build_entry(event, context)  # noqa: SLF001 -- the row builder under test


def _times(record: dict[str, Any]) -> list[tuple[str, str]]:
    return [(kind, timestamp) for _action, timestamp, kind in record["events"]]


# --- REG-008: how a declared time is read ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2024-06-20T06:32:01.8255201Z", ("2024-06-20T06:32:01.825520Z", 1718865121825)),
        ("2024-06-20 06:32:01.8255201+00:00", ("2024-06-20T06:32:01.825520Z", 1718865121825)),
        ("2024-06-20 15:32:01.5+09:00", ("2024-06-20T06:32:01.500000Z", 1718865121500)),
        ("2024-06-20T06:32:01-02:30", ("2024-06-20T09:02:01.000000Z", 1718874121000)),
        ("2024-06-20T06:32:01.123Z", ("2024-06-20T06:32:01.123000Z", 1718865121123)),
        ("2024-06-20T06:32:01Z", ("2024-06-20T06:32:01.000000Z", 1718865121000)),
    ],
)
def test_a_datetime_with_an_explicit_zone_is_read_as_utc(text: str, expected: tuple[str, int]) -> None:
    assert utc_instant(text) == expected


def test_a_time_that_cannot_have_existed_is_kept_as_recmd_wrote_it() -> None:
    """A FILETIME read wrongly gives ``1619-01-28T…``: still a time of the row, before the epoch."""
    instant = utc_instant("1619-01-28T23:04:12.7538040Z")

    assert instant is not None
    assert instant[0] == "1619-01-28T23:04:12.753804Z"
    assert instant[1] < 0


def test_the_stored_milliseconds_are_those_the_shared_reader_gives() -> None:
    """A time before the epoch rounds as every runner's does (toward zero), not by a rule of this module."""
    instant = utc_instant("1969-12-31T23:59:59.9995Z")

    assert instant == _utc_timestamp_and_unix_ms("1969-12-31T23:59:59.9995Z", require_tz=True)


@pytest.mark.parametrize(
    "text",
    [
        "2024-06-20T06:32:01+99:99",
        "2024-06-20T03:02:01+01:90",
        "2024-06-20T03:02:01-00:60",
        "2024-06-20T06:32:01+24:00",
        "2024-13-40T06:32:01Z",
        "2024-06-20T25:00:00Z",
    ],
)
def test_a_malformed_offset_or_date_is_no_time(text: str) -> None:
    assert utc_instant(text) is None


@pytest.mark.parametrize("text", ["1601-01-01T00:00:00Z", "1601-01-01 00:00:00.0000000+00:00", "1601-01-01T00:00:00"])
def test_the_zero_filetime_is_no_time(text: str) -> None:
    assert utc_instant(text) is None


@pytest.mark.parametrize("text", ["1601-01-01T00:00:00.0000001Z", "1600-12-31T23:59:59.9995000Z", "1601-01-01T00:00:00.0000009+00:00"])
def test_a_value_near_the_zero_filetime_is_kept(text: str) -> None:
    assert utc_instant(text) is not None


@pytest.mark.parametrize(
    "text", ["2024-06-20 06:32:01", "2024-06-20T06:32:01", "20240620", "2024-06-20", "6/20/2024 6:32:01 AM +00:00", "not a time", "", None, 5]
)
def test_a_value_without_an_explicit_zone_or_without_a_time_is_never_promoted(text: object) -> None:
    assert utc_instant(text) is None


# --- plugin names ------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "stem", "plugin"),
    [
        ("DFIRBatch_UserAssist.json", "DFIRBatch", "UserAssist"),
        ("20260415012930_UserAssist_NTUSER.DAT.json", "20260415012930", "UserAssist"),
        ("DFIRBatch_USB.json", "DFIRBatch", "USB"),
        ("DFIRBatch_USBSTOR.json", "DFIRBatch", "USBSTOR"),
        ("wmi-persistence_BamDam.json", "wmi-persistence", "BamDam"),
        ("DFIRBatch_SomethingElse.json", "DFIRBatch", None),
        # A custom batch whose own name holds a plugin's name is not that plugin.
        ("my_USB_batch_SomethingElse.json", "my_USB_batch", None),
        ("USB_batch_UserAssist.json", "USB_batch", "UserAssist"),
        ("Other_UserAssist.json", "DFIRBatch", None),
    ],
)
def test_the_plugin_is_the_declared_word_after_the_batch_stem(name: str, stem: str, plugin: str | None) -> None:
    assert plugin_of(name, stem) == plugin


# --- REG-007 / REG-010: the children of a plugin row -------------------------------------------------------------------------------


def test_a_plugin_row_has_a_child_for_the_key_and_one_for_each_declared_time_it_wrote(runner: RECmdRunner, context: Any, tmp_path: Path) -> None:  # noqa: ANN401
    line = {
        "BatchKeyPath": "ROOT\\K",
        "Installed": "2024-06-20T02:57:45.7660570Z",
        "FirstInstalled": "2024-06-20T02:57:45.7660570Z",
        "LastConnected": "2024-08-11T08:35:35.4258254Z",
        "DeviceName": "x",
    }

    record = _entry(runner, context, tmp_path, "USB", line)

    assert _times(record) == [
        (KEY_LAST_WRITE, "2024-06-20T06:32:01.000000Z"),
        ("installed", "2024-06-20T02:57:45.766057Z"),
        ("first_installed", "2024-06-20T02:57:45.766057Z"),  # the same instant as `installed`, a child of its own (ADR-0133)
        ("last_connected", "2024-08-11T08:35:35.425825Z"),
    ]
    assert json.loads(record["details"])["LastConnected"] == "2024-08-11T08:35:35.4258254Z"  # the plugin's own string is kept


def test_a_null_or_unreadable_declared_time_is_no_child_and_stays_in_details(runner: RECmdRunner, context: Any, tmp_path: Path) -> None:  # noqa: ANN401
    record = _entry(runner, context, tmp_path, "UserAssist", {"BatchKeyPath": "ROOT\\K", "ProgramName": "p", "LastExecuted": None})
    unreadable = _entry(runner, context, tmp_path, "UserAssist", {"BatchKeyPath": "ROOT\\K", "LastExecuted": "2024-06-20 06:32:01"})

    assert _times(record) == [(KEY_LAST_WRITE, "2024-06-20T06:32:01.000000Z")]
    assert _times(unreadable) == [(KEY_LAST_WRITE, "2024-06-20T06:32:01.000000Z")]  # no offset: not promoted
    assert json.loads(unreadable["details"])["LastExecuted"] == "2024-06-20 06:32:01"


def test_a_row_without_a_key_time_still_has_the_plugin_times(runner: RECmdRunner, context: Any, tmp_path: Path) -> None:  # noqa: ANN401
    detail = tmp_path / "DFIRBatch_UserAssist.json"
    detail.write_text(json.dumps({"BatchKeyPath": "ROOT\\K", "LastExecuted": "2024-08-11T07:37:32.2608464Z"}) + "\n", encoding="utf-8")
    event = {
        "LastWriteTimestamp": None,
        "ValueType": "(plugin)",
        "PluginDetailFile": str(detail),
        "_batch": "DFIRBatch.reb",
        "KeyPath": "ROOT\\K",
        "ValueName": "v",
    }

    record = runner._build_entry(event, context)  # noqa: SLF001

    assert _times(record) == [("last_executed", "2024-08-11T07:37:32.260846Z")]


def test_a_plugin_row_that_fell_back_to_value_data_has_only_the_key_time(runner: RECmdRunner, context: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The plugin line named another key (ADR-0140), so none of its times is the row's."""
    record = _entry(runner, context, tmp_path, "UserAssist", {"BatchKeyPath": "ROOT\\Other", "LastExecuted": "2024-08-11T07:37:32.2608464Z"})

    assert _times(record) == [(KEY_LAST_WRITE, "2024-06-20T06:32:01.000000Z")]


# --- REG-009: what is left off the axis, whatever the value --------------------------------------------------------------------------


@pytest.mark.parametrize(("plugin", "field"), [(plugin, field) for plugin, fields in LEFT_OFF_THE_AXIS.items() for field in sorted(fields)])
def test_a_field_left_off_the_axis_is_no_child_even_when_it_looks_like_a_utc_time(
    runner: RECmdRunner,
    context: Any,
    tmp_path: Path,
    plugin: str,
    field: str,  # noqa: ANN401
) -> None:
    record = _entry(
        runner, context, tmp_path, plugin, {"BatchKeyPath": "ROOT\\K", field: "2024-06-19T16:51:29.7650000Z"}, file_name=f"DFIRBatch_{plugin}.json"
    )

    assert [kind for kind, _ in _times(record)] == [KEY_LAST_WRITE]
    assert field not in dict(declared_time_fields(plugin))
    assert json.loads(record["details"])[field] == "2024-06-19T16:51:29.7650000Z"


# --- REG-011: the table is held to the output the plugins write ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("plugin", "field", "kind"), [(plugin, field, kind) for plugin, fields in PLUGIN_TIME_FIELDS.items() for field, kind in fields]
)
def test_every_declared_field_becomes_a_child_of_its_kind(
    runner: RECmdRunner, context: Any, tmp_path: Path, plugin: str, field: str, kind: str
) -> None:  # noqa: ANN401
    record = _entry(runner, context, tmp_path, plugin, {"BatchKeyPath": "ROOT\\K", field: "2024-06-20T06:32:01.0000000Z"})

    assert (kind, "2024-06-20T06:32:01.000000Z") in _times(record)


def test_a_time_shaped_field_that_nobody_decided_about_is_named() -> None:
    fields = [("OpenedOn", "2024-06-20T06:32:01Z"), ("BrandNewTime", "2024-06-20T06:32:01.1Z"), ("DriverVersion", "10.0.1"), ("Note", None)]

    assert undeclared_time_shaped("RecentDocs", fields) == ["BrandNewTime"]
    assert undeclared_time_shaped("RecentDocs", [("OpenedOn", "2024-06-20T06:32:01Z"), ("ExtensionLastOpened", "2024-06-20T06:32:01Z")]) == []
    assert undeclared_time_shaped("KnownNetworks", [("FirstConnectLOCAL", "2024-06-20T06:32:01Z")]) == []  # decided: left off the axis


def test_no_declared_kind_repeats_within_a_plugin_and_none_is_the_key_kind() -> None:
    for plugin, fields in PLUGIN_TIME_FIELDS.items():
        kinds = [kind for _, kind in fields]
        assert len(kinds) == len(set(kinds)), plugin
        assert KEY_LAST_WRITE not in kinds, plugin
        assert not set(dict(fields)) & LEFT_OFF_THE_AXIS.get(plugin, frozenset()), plugin


# --- the stored layout (REG-007) and the reads (REG-012) ------------------------------------------------------------------------------


def test_the_merge_stores_a_parent_and_a_child_for_each_time(runner: RECmdRunner, context: Any, tmp_path: Path) -> None:  # noqa: ANN401
    record = _entry(runner, context, tmp_path, "UserAssist", {"BatchKeyPath": "ROOT\\K", "LastExecuted": "2024-08-11T07:37:32.2608464Z"})
    record.update({"row_index": 0, "batch": "DFIRBatch.reb"})
    db = tmp_path / "normalized.sqlite"
    run_context = RunContext(
        host_id="host-01", artifact_id="art-001", artifact_type=ArtifactType.REGISTRY_DIR, capability="registry_entries", output_dir=tmp_path
    )

    runner._merge_records(normalized_db_path=db, incoming=[record], context=run_context)  # noqa: SLF001

    with sqlite3.connect(db) as conn:
        parents = conn.execute("SELECT COUNT(*) FROM registry_items").fetchone()[0]
        children = conn.execute("SELECT time_kind, timestamp FROM records ORDER BY id").fetchall()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(registry_items)")}
    assert parents == 1
    assert children == [(KEY_LAST_WRITE, "2024-06-20T06:32:01.000000Z"), ("last_executed", "2024-08-11T07:37:32.260846Z")]
    assert "timestamp" not in columns


@pytest.fixture
def mcp_context(tmp_path: Path) -> Any:  # noqa: ANN401
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("reg-001", "registry_dir"),))])
    ua = {
        "hive_path": "NTUSER.DAT",
        "category": "execution",
        "sub_category": "UserAssist",
        "key_path": "ROOT\\UA",
        "value_type": "(plugin)",
        "batch": "DFIRBatch.reb",
    }
    rows = [
        {
            **ua,
            "value_name": "prog",
            "row_index": 0,
            "events": [
                (None, "2024-06-20T06:32:01.000000Z", 1718865121000, "key_last_write_timestamp"),
                (None, "2024-08-11T07:37:32.260846Z", 1723361852260, "last_executed"),
            ],
        },
        {**ua, "value_name": "never", "row_index": 1, "events": [(None, "2024-06-20T06:32:01.000000Z", 1718865121000, "key_last_write_timestamp")]},
        {**ua, "value_name": "untimed", "row_index": 2},
    ]
    write_registry_store(case_dir, "DC01", "reg-001", rows, source=RECMD)
    return make_context(cases)


def test_a_range_selects_a_row_by_any_of_its_times(mcp_context: Any) -> None:  # noqa: ANN401
    body = ok(
        mcp_context,
        "query_records",
        {"case_id": "IR-1", "capability": "registry_entries", "fields": ["value_name"], "from": "2024-08-01T00:00:00Z", "to": "2024-08-31T00:00:00Z"},
    )

    assert [(item["value_name"], item["time_kind"]) for item in body["items"]] == [("prog", "last_executed")]
    assert body["applied_fields"] == ["value_name", "timestamp", "time_kind"]


def test_the_plugin_time_is_placed_in_time_order_and_time_kind_aggregates(mcp_context: Any) -> None:  # noqa: ANN401
    ordered = ok(
        mcp_context, "query_records", {"case_id": "IR-1", "capability": "registry_entries", "fields": ["value_name"], "order": "time", "limit": 10}
    )
    summary = ok(mcp_context, "summarize_records", {"case_id": "IR-1", "capability": "registry_entries", "group_by": ["time_kind"]})

    assert [(item["value_name"], item["time_kind"]) for item in ordered["items"]] == [
        ("prog", "key_last_write_timestamp"),
        ("never", "key_last_write_timestamp"),
        ("prog", "last_executed"),
        ("untimed", None),
    ]
    assert {item["time_kind"]: item["count"] for item in summary["items"]} == {"key_last_write_timestamp": 2, "last_executed": 1, None: 1}


def test_program_execution_returns_the_last_run_of_a_user_assist_row(mcp_context: Any) -> None:  # noqa: ANN401
    body = ok(mcp_context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution", "limit": 20})

    kinds = [(item["record"]["value_name"], item["record"]["time_kind"]) for item in body["items"] if item["capability"] == "registry_entries"]
    assert ("prog", "last_executed") in kinds


def test_a_count_without_a_time_range_counts_the_children_and_a_childless_parent_once(mcp_context: Any) -> None:  # noqa: ANN401
    body = ok(mcp_context, "query_records", {"case_id": "IR-1", "capability": "registry_entries", "count_only": True})

    assert body["count"] == 4


# --- REG-014: real hives, where samples exist -----------------------------------------------------------------------------------------

SAMPLES = os.environ.get("ATOAMI_REGISTRY_SAMPLES")


BATCH_STEM = "DFIRBatch"


def _plugin_files(raw: Path) -> list[tuple[str, Path]]:
    """Every plugin detail file RECmd wrote below ``raw`` (in the stamped directories, not the batch output), with the plugin word of its name.

    A file is found by the ``<jsonf stem>_`` prefix alone, so a plugin nobody declared is listed too, with its own name.
    """
    prefix = f"{BATCH_STEM}_"
    return [
        (path.name.removeprefix(prefix).removesuffix(".json").split("_", 1)[0], path)
        for path in sorted(raw.rglob(f"{prefix}*.json"))
        if path.parent != raw
    ]


def _survey(plugin: str, path: Path, runner: RECmdRunner, context: Any, scratch: Path) -> tuple[list[str], int, int]:  # noqa: ANN401
    """Of one plugin file: its time-shaped fields in none of the three tables, the valid declared times it holds, and the children built from it.

    Each line is built as the row of the key it names (``BatchKeyPath``), so the line is matched to its row as in a run.
    """
    undecided: list[str] = []
    valid = built = 0
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines()):
        if not line.startswith("{"):
            continue
        fields = json.loads(line)
        undecided.extend(undeclared_time_shaped(plugin, list(fields.items())))
        valid += sum(1 for name, _kind in declared_time_fields(plugin) if utc_instant(fields.get(name)) is not None)
        folder = scratch / str(number)
        folder.mkdir(parents=True)
        key_path = fields.get("BatchKeyPath") or "ROOT\\K"
        record = _entry(runner, context, folder, plugin, fields, file_name=f"{BATCH_STEM}_{plugin}.json", key_path=key_path)
        built += sum(1 for kind, _ in _times(record) if kind != KEY_LAST_WRITE)
    return undecided, valid, built


def _survey_raw(raw: Path, runner: RECmdRunner, context: Any, scratch: Path) -> tuple[set[str], dict[str, list[str]], int, int]:  # noqa: ANN401
    """The plugins seen below ``raw``, the undecided time-shaped fields by file, the valid declared times, and the children built from them."""
    files = _plugin_files(raw)
    surveyed = {path: _survey(plugin, path, runner, context, scratch / path.parent.name / path.stem) for plugin, path in files}
    undecided = {path.name: found for path, (found, _valid, _built) in surveyed.items() if found}
    return {plugin for plugin, _ in files}, undecided, sum(v for _, v, _ in surveyed.values()), sum(b for _, _, b in surveyed.values())


def test_the_survey_path_counts_a_normal_key_and_names_an_unknown_plugin(tmp_path: Path, context: Any) -> None:  # noqa: ANN401
    """REG-011 / REG-014 without samples: the very path the real-hive check takes, over a stamped directory of synthetic plugin files."""
    stamped = tmp_path / "raw" / "20260101000000"
    stamped.mkdir(parents=True)
    ua = {"BatchKeyPath": "ROOT\\Software\\UserAssist", "LastExecuted": "2024-08-11T07:37:32.2608464Z", "Name": "x"}
    (stamped / "DFIRBatch_UserAssist.json").write_text(json.dumps(ua) + "\n", encoding="utf-8")
    other = {"BatchKeyPath": "ROOT\\Other", "Seen": "2024-01-01T00:00:00.0000000Z"}
    (stamped / "DFIRBatch_NewPlugin.json").write_text(json.dumps(other) + "\n", encoding="utf-8")

    seen, undecided, valid, built = _survey_raw(tmp_path / "raw", RECmdRunner(), context, tmp_path / "scratch")

    assert seen == {"UserAssist", "NewPlugin"}
    assert undecided == {"DFIRBatch_NewPlugin.json": ["Seen"]}
    assert (valid, built) == (1, 1)


@pytest.mark.skipif(
    not SAMPLES or not Path(SAMPLES or "").is_dir(), reason="ATOAMI_REGISTRY_SAMPLES names no directory of hives (REG-014 is run by hand)"
)
def test_real_recmd_output_holds_no_time_nobody_decided_about(tmp_path: Path, context: Any) -> None:  # noqa: ANN401
    from atoami.config import load_tool_path  # noqa: PLC0415
    from atoami.runners.registry.recmd import run_recmd_on_registry_input  # noqa: PLC0415
    from atoami.runners.tool_exec import dotnet_host  # noqa: PLC0415

    tools = Path("config/tools.yaml")
    recmd = load_tool_path(tools, "recmd", missing_error="recmd is not configured")
    dotnet = load_tool_path(tools, "dotnet", missing_error="dotnet is not configured")
    assert SAMPLES is not None
    with dotnet_host(dotnet):
        run_recmd_on_registry_input(recmd_path=recmd, registry_input=Path(SAMPLES), output_dir=tmp_path / "raw")
    seen, undecided, valid, built = _survey_raw(tmp_path / "raw", RECmdRunner(), context, tmp_path / "scratch")
    untested = sorted(set(PLUGIN_TIME_FIELDS) - seen)
    print(f"plugins seen: {sorted(seen)}; declared but not seen (untested): {untested}; valid declared times: {valid}")  # noqa: T201
    assert seen, "RECmd wrote no plugin output for the samples"
    assert not undecided, f"time-shaped fields in none of the three tables: {undecided}"
    assert built == valid, "the children built differ from the declared times the plugin files hold"
