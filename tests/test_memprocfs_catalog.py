# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The shipped MemProcFS catalog and everything derived from it (docs/design/14-quality-and-ops.md 14.75 MPF-001, MPF-002, MPF-003).

The conversion of a CSV's values is not tested here; the catalog files that ship with the package are held to the rules of
docs/design/10-normalized-schema.md 10.12 and docs/mcp/08-capability-query-profile.md「MemProcFS系Capabilityのプロファイル」.
"""

# ruff: noqa: S101

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.config import MEMPROCFS_RUNNER, load_runtime_config
from atoami.mcp.query_profile import BOOLEAN_COLUMNS, query_profile, source_coverage
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE, runner_accepted_artifact_types
from atoami.runners.catalog_specs import SUMMARIZE_RESULT_KEYS
from atoami.runners.memory.memprocfs import MemProcFSRunner
from atoami.runners.memory.memprocfs_catalog import (
    MemProcFSCatalogError,
    build_catalog,
    capability_name,
    catalog_entries,
    load_memprocfs_catalog,
)
from atoami.runners.schema import (
    CAPABILITY_COLUMNS,
    CAPABILITY_UNIQUE_COLUMNS,
    CHILD_TABLE_SPECS,
    HEX_COLUMNS,
    JSON_COLUMNS,
    TEXT,
    TIME_INDEX_COLUMNS,
    TIMESTAMP_TEXT_COLUMNS,
)
from atoami.vocabulary import ArtifactType, Capability

CONFIG_PATH = Path("config/config.yaml")

#: The CSVs MemProcFS 5.19.4's forensic mode writes (docs/design/10-normalized-schema.md 10.12). A record of the pinned version.
CSVS = [
    "amcache_applications",
    "amcache_device_containers",
    "amcache_devices_pnp",
    "amcache_driver_binaries",
    "amcache_driver_packages",
    "amcache_files",
    "amcache_shortcuts",
    "devices",
    "drivers",
    "eventlog",
    "eventlog_data",
    "eventlog_summary",
    "files",
    "findevil",
    "handles",
    "modules",
    "net",
    "netdns",
    "prefetch",
    "process",
    "services",
    "tasks",
    "threads",
    "timeline_all",
    "timeline_amcache",
    "timeline_eventlog",
    "timeline_kernelobject",
    "timeline_net",
    "timeline_ntfs",
    "timeline_prefetch",
    "timeline_process",
    "timeline_registry",
    "timeline_task",
    "timeline_thread",
    "timeline_web",
    "unloaded_modules",
    "virtualmachines",
    "yara",
]

#: The CSVs the pinned version writes only under a condition (a Windows build, YARA rules): the 20 of the chapter.
OPTIONAL_CSVS = {
    "eventlog",
    "eventlog_data",
    "eventlog_summary",
    "timeline_eventlog",
    "drivers",
    "devices",
    "timeline_kernelobject",
    "tasks",
    "timeline_task",
    "prefetch",
    "timeline_prefetch",
    "amcache_applications",
    "amcache_device_containers",
    "amcache_devices_pnp",
    "amcache_driver_binaries",
    "amcache_driver_packages",
    "amcache_files",
    "amcache_shortcuts",
    "timeline_amcache",
    "yara",
}

#: The CSVs with two or more ``datetime`` columns. A record of the current catalog, not a declaration.
PATTERN_B = {
    "mpfs_amcache_driver_binaries",
    "mpfs_amcache_files",
    "mpfs_eventlog",
    "mpfs_eventlog_summary",
    "mpfs_prefetch",
    "mpfs_process",
    "mpfs_tasks",
    "mpfs_threads",
}


def _document() -> dict[str, Any]:
    return yaml.safe_load(Path("atoami/runners/memory/memprocfs_catalog.yaml").read_text(encoding="utf-8"))


def _entry(*columns: dict[str, Any], csv: str = "example", **extra: Any) -> dict[str, Any]:  # noqa: ANN401 -- a catalog entry's values are what the check judges
    return {"csv": csv, "coverage": "full", "columns": list(columns), **extra}


def _time(header: str = "Time", **extra: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"header": header, "type": "datetime", "format": "%Y-%m-%d %H:%M:%S", **extra}


# --- MPF-001 ---------------------------------------------------------------------------------------------------------


def test_the_catalog_lists_the_38_csvs_of_the_pinned_version_as_mpfs_capabilities() -> None:
    catalog = load_memprocfs_catalog()

    assert [capability.csv for capability in catalog.capabilities] == CSVS
    assert catalog.names == tuple(f"mpfs_{csv}" for csv in CSVS)
    assert len(CSVS) == 38
    assert all(capability.os == "windows" for capability in catalog.capabilities)


def test_the_optional_csvs_and_the_coverages_are_the_ones_the_chapter_names() -> None:
    capabilities = load_memprocfs_catalog().capabilities

    assert {c.csv for c in capabilities if c.optional} == OPTIONAL_CSVS
    assert len(OPTIONAL_CSVS) == 20
    assert {c.csv for c in capabilities if c.coverage == "detection_filtered"} == {"findevil", "yara"}
    assert {c.coverage for c in capabilities if c.csv not in {"findevil", "yara"}} == {"full"}


def test_a_column_takes_the_snake_case_name_and_only_a_reserved_one_takes_the_prefix() -> None:
    capabilities = {c.csv: c for c in load_memprocfs_catalog().capabilities}

    names = {column.source: column.name for column in capabilities["process"].columns}
    assert names["PID"] == "pid"
    assert names["PPID"] == "ppid"
    assert names["CreateTime"] == "create_time"
    # Header spellings are kept as written, and the name follows the 10.1 rule.
    assert "RunTim8" in {column.source for column in capabilities["prefetch"].columns}
    assert "#Imports" in {column.source for column in capabilities["modules"].columns}
    for csv in ("timeline_all", "timeline_process", "timeline_web"):
        assert {column.source: column.name for column in capabilities[csv].columns}["Action"] == "mpfs_action"
    prefixed = {(c.csv, column.source) for c in capabilities.values() for column in c.columns if column.name.startswith("mpfs_")}
    assert {source for _, source in prefixed} == {"Action"}


def test_the_column_types_follow_the_leaders_decisions_for_the_values_that_need_them() -> None:
    capabilities = {c.csv: c for c in load_memprocfs_catalog().capabilities}

    def kind(csv: str, header: str) -> str:
        return {column.source: column.kind for column in capabilities[csv].columns}[header]

    assert kind("eventlog", "Keywords") == "address"
    assert kind("eventlog", "FileOffset") == "address"
    assert kind("timeline_all", "Value64") == "address"
    assert kind("timeline_all", "Value32") == "hex_integer"
    assert kind("threads", "BasePriority") == "hex_integer"
    assert kind("amcache_applications", "InstallDate") == "text"
    assert kind("amcache_files", "LinkDate") == "datetime"
    assert kind("amcache_driver_binaries", "DriverLastWriteTime") == "datetime"
    assert kind("amcache_driver_packages", "Date") == "text"
    assert {column.kind for c in capabilities.values() for column in c.columns} <= {
        "text",
        "integer",
        "hex_integer",
        "address",
        "datetime",
        "boolean",
    }


def test_a_datetime_column_declares_its_format_and_the_texts_that_mean_no_time() -> None:
    capabilities = {c.csv: c for c in load_memprocfs_catalog().capabilities}
    link_date = next(column for column in capabilities["amcache_files"].columns if column.source == "LinkDate")
    time = next(column for column in capabilities["net"].columns if column.source == "Time")

    assert (link_date.time_format, link_date.null_values) == ("%m/%d/%Y %H:%M:%S", ("01/01/1970 00:00:00",))
    assert (time.time_format, time.null_values) == ("%Y-%m-%d %H:%M:%S UTC", ("1970-01-01 00:00:00 UTC",))
    assert all(column.time_format for c in capabilities.values() for column in c.columns if column.kind == "datetime")
    assert not any(column.time_format or column.null_values for c in capabilities.values() for column in c.columns if column.kind != "datetime")


def test_the_check_reports_every_problem_of_a_bad_catalog_at_once() -> None:
    entries = [
        _entry({"header": "A", "type": "text"}, {"header": "a", "type": "text"}, csv="dup_name"),
        _entry({"header": "A", "type": "text"}, {"header": "A", "type": "text"}, csv="dup_header"),
        _entry({"header": "X", "type": "float"}, csv="bad_type"),
        _entry({"header": "T", "type": "datetime"}, csv="no_format"),
        _entry({"header": "T", "type": "datetime", "format": "not a format"}, csv="bad_format"),
        _entry({"header": "T", "type": "text", "format": "%Y"}, csv="format_on_text"),
        _entry({"header": "ID", "type": "integer"}, {"header": "Mpfs ID", "type": "integer"}, csv="still_reserved"),
        _entry({"header": "Time", "type": "datetime", "format": "%Y", "null_values": [""]}, csv="empty_null"),
        {**_entry({"header": "A", "type": "text"}, csv="bad_coverage"), "coverage": "most"},
        _entry({"header": "A", "type": "text"}, csv="same"),
        _entry({"header": "A", "type": "text"}, csv="same"),
        _entry(csv="no_columns"),
    ]

    with pytest.raises(MemProcFSCatalogError) as raised:
        build_catalog(entries)

    text = str(raised.value)
    for fragment in (
        "mpfs_dup_name: column 'a' converts to a, which another column already has",
        "mpfs_dup_header: the header 'A' is listed twice",
        "has type 'float'",
        "needs its strptime format",
        "does not read back what it writes",
        "only a datetime column has a format",
        "mpfs_still_reserved: column 'Mpfs ID' converts to mpfs_id, which another column already has",
        "null_values must be a list of non-empty texts",
        "coverage must be one of",
        "mpfs_same: the CSV is listed twice",
        "mpfs_no_columns: columns is empty",
    ):
        assert fragment in text


def test_a_column_that_collides_with_the_child_table_of_a_pattern_b_capability_is_refused() -> None:
    entry = _entry(_time("Time"), _time("Other"), {"header": "Timestamp", "type": "text"})

    with pytest.raises(MemProcFSCatalogError, match="which the child table of a pattern-B capability holds"):
        build_catalog([entry])
    assert [c.name for c in build_catalog([_entry(_time("Time"), {"header": "Timestamp", "type": "text"})]).capabilities] == ["mpfs_example"]


def test_a_catalog_document_without_csvs_is_refused() -> None:
    with pytest.raises(MemProcFSCatalogError, match="no csvs list"):
        catalog_entries({"capabilities": []})
    assert len(catalog_entries(_document())) == 38


def test_capability_name_is_the_prefix_and_the_csv() -> None:
    assert capability_name("process") == "mpfs_process"


# --- MPF-002 ---------------------------------------------------------------------------------------------------------


def test_the_capability_enum_holds_the_mpfs_capabilities_after_the_browser_ones_in_catalog_order() -> None:
    members = [member.value for member in Capability]
    mpfs = [value for value in members if value.startswith("mpfs_")]

    assert mpfs == list(load_memprocfs_catalog().names)
    first = members.index(mpfs[0])
    assert members[first : first + len(mpfs)] == mpfs, "the members are contiguous"
    assert not members[first - 1].startswith("mpfs_")
    assert members[first - 1].startswith(("chromium_", "firefox_", "ie_"))
    assert all(Capability(name).name == name.upper() for name in mpfs)


def test_the_shipped_config_lists_every_mpfs_capability_enabled() -> None:
    config = load_runtime_config(CONFIG_PATH)
    expected = set(load_memprocfs_catalog().names)

    in_config = {capability.value for capability in config.capabilities if capability.value.startswith("mpfs_")}
    assert in_config == expected
    for name in expected:
        entry = config.capabilities[Capability(name)]
        assert entry.artifact_types == [ArtifactType.MEMORY_DIR]
        [runner] = entry.runners
        assert runner.class_name == MEMPROCFS_RUNNER
        assert [host_os.value for host_os in runner.os] == ["windows"]
        assert [host_os.value for host_os in runner.run_on or []] == ["windows", "linux"]
        assert runner.enabled is True
        assert runner.memprocfs is not None
        assert (runner.memprocfs.timeout_seconds, runner.memprocfs.accept_elastic_license_2_0) == (3600.0, False)


def test_the_runner_is_dispatched_with_the_memprocfs_tool_and_accepts_a_memory_dir() -> None:
    spec = RUNNER_DISPATCH_TABLE[MEMPROCFS_RUNNER]

    assert spec.required_tool_key == "memprocfs"
    assert spec.missing_tool_error_code == "E_CONFIG_TOOL_MEMPROCFS_REQUIRED"
    assert spec.runner_class is MemProcFSRunner
    assert runner_accepted_artifact_types()[MEMPROCFS_RUNNER] == frozenset({ArtifactType.MEMORY_DIR})
    assert MemProcFSRunner.runner_version == 2


def _config_with(tmp_path: Path, runners: dict[str, str]) -> Path:
    """A config with one ``mpfs_*`` entry per name, each with the given text under its runner (an empty one for no block)."""
    lines = ["capabilities:"]
    for name, extra in runners.items():
        lines += [
            f"  {name}:",
            "    artifact_types: [memory_dir]",
            "    runners:",
            f"      - class: {MEMPROCFS_RUNNER}",
            "        os: [windows]",
            *([f"        {line}" for line in extra.splitlines()] if extra else []),
        ]
    path = tmp_path / "config.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_the_memprocfs_block_may_differ_from_the_default_only_if_every_entry_agrees(tmp_path: Path) -> None:
    block = "memprocfs:\n  timeout_seconds: 7200\n  accept_elastic_license_2_0: true"

    config = load_runtime_config(_config_with(tmp_path, {"mpfs_process": block, "mpfs_net": block}))
    assert [config.capabilities[Capability(name)].runners[0].memprocfs.timeout_seconds for name in ("mpfs_process", "mpfs_net")] == [7200.0, 7200.0]  # type: ignore[union-attr]
    load_runtime_config(_config_with(tmp_path, {"mpfs_process": "", "mpfs_net": "memprocfs:\n  timeout_seconds: 3600"}))


@pytest.mark.parametrize(
    "runners",
    [
        {"mpfs_process": "memprocfs:\n  accept_elastic_license_2_0: true", "mpfs_net": "memprocfs:\n  accept_elastic_license_2_0: false"},
        {"mpfs_process": "memprocfs:\n  timeout_seconds: 60", "mpfs_net": "memprocfs:\n  timeout_seconds: 61"},
        {"mpfs_process": "memprocfs:\n  timeout_seconds: 60", "mpfs_net": ""},
    ],
    ids=["license", "timeout", "block-against-default"],
)
def test_entries_with_different_memprocfs_values_are_a_config_error(tmp_path: Path, runners: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(_config_with(tmp_path, runners))


@pytest.mark.parametrize("block", ["memprocfs:\n  timeout_seconds: 0", "memprocfs:\n  accept: true", "memprocfs:\n  accept_elastic_license_2_0: 3"])
def test_a_malformed_memprocfs_block_is_rejected(tmp_path: Path, block: str) -> None:
    with pytest.raises(ValueError, match="E_CONFIG"):
        load_runtime_config(_config_with(tmp_path, {"mpfs_process": block}))


def test_an_mpfs_capability_outside_the_catalog_is_not_a_capability(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(_config_with(tmp_path, {"mpfs_nonexistent": ""}))


# --- MPF-003 ---------------------------------------------------------------------------------------------------------


def test_a_capability_is_pattern_b_exactly_when_its_csv_declares_two_or_more_datetime_columns() -> None:
    capabilities = load_memprocfs_catalog().capabilities

    assert {c.name for c in capabilities if c.multi_time} == PATTERN_B
    assert {name for name in CHILD_TABLE_SPECS if name.startswith("mpfs_")} == PATTERN_B
    for capability in capabilities:
        datetimes = [column.name for column in capability.columns if column.kind == "datetime"]
        assert capability.multi_time == (len(datetimes) >= 2)
        assert capability.time_field == (datetimes[0] if len(datetimes) == 1 else None)
    assert {c.csv for c in capabilities if not c.datetime_columns} >= {"handles", "findevil"}


def test_the_schema_tables_hold_every_flat_mpfs_capability_by_the_rules_of_the_chapter() -> None:
    for capability in load_memprocfs_catalog().capabilities:
        name = capability.name
        if capability.multi_time:
            _assert_pattern_b_tables(capability)
            continue
        expected: dict[str, str] = {"_partition": "TEXT", "row_index": "INTEGER"}
        for column in capability.columns:
            expected[column.name] = column.sql_type
            if column.kind == "datetime":
                expected[f"{column.name}_unix_ms"] = "INTEGER"
        expected["details"] = "TEXT"

        assert dict(CAPABILITY_COLUMNS[name]) == expected
        assert CAPABILITY_UNIQUE_COLUMNS[name] == ("_host_id", "_artifact_id", "_source", "row_index")
        assert JSON_COLUMNS[name] == {"_partition", "details"}
        assert TIMESTAMP_TEXT_COLUMNS[name] == {c.name for c in capability.columns if c.kind == "datetime"}
        assert BOOLEAN_COLUMNS[name] == {c.name for c in capability.columns if c.kind == "boolean"}
        assert HEX_COLUMNS[name] == {c.name for c in capability.columns if c.kind == "address"}
        assert not {"source_plugin", "tree_depth", "parent_row_index"} & set(expected)
        if capability.time_field:
            assert TIME_INDEX_COLUMNS[name] == f"{capability.time_field}_unix_ms"
        else:
            assert name not in TIME_INDEX_COLUMNS


def _assert_pattern_b_tables(capability: Any) -> None:  # noqa: ANN401 -- a MemProcFSCapability; typed loosely to keep the import list short
    """The parent ``mpfs_rows`` has the CSV's columns without the times; each time is a ``time_kind`` of the child."""
    name = capability.name
    spec = CHILD_TABLE_SPECS[name]
    parent = dict(spec.parent_columns)
    times = {c.name for c in capability.columns if c.kind == "datetime"}

    assert spec.parent_table == "mpfs_rows"
    assert spec.link_column == "mpfs_row_id"
    assert list(parent) == ["_partition", "row_index", *(c.name for c in capability.columns if c.kind != "datetime"), "details"]
    assert not (times | {f"{t}_unix_ms" for t in times}) & set(parent)
    assert [index.columns for index in spec.unique_indexes] == [("_host_id", "_artifact_id", "_source", "row_index")]
    assert dict(spec.record_columns) == {"time_kind": TEXT}
    assert name not in CAPABILITY_COLUMNS
    assert name not in TIME_INDEX_COLUMNS
    assert TIMESTAMP_TEXT_COLUMNS[name] == {"timestamp"}
    assert BOOLEAN_COLUMNS[name] == {c.name for c in capability.columns if c.kind == "boolean"}
    assert HEX_COLUMNS[name] == {c.name for c in capability.columns if c.kind == "address"}


def test_the_query_profile_follows_the_rules_of_the_mpfs_section() -> None:
    for capability in load_memprocfs_catalog().capabilities:
        profile = query_profile(capability.name)
        names = [column.name for column in capability.columns if not (capability.multi_time and column.kind == "datetime")]
        types = profile.field_types
        address = {c.name for c in capability.columns if c.kind == "address"}
        axes = [
            name
            for name in names
            if types[name] in {"text", "boolean", "integer"}
            and name not in address
            and not name.endswith("_unix_ms")
            and name not in SUMMARIZE_RESULT_KEYS
        ]

        if capability.multi_time:
            assert profile.default_fields == ("timestamp", "time_kind", *names)
            assert profile.summarizable_fields == ("time_kind", *axes)
            assert profile.time_field == ("timestamp", "timestamp_unix_ms")
            assert profile.order_key == ("_host_id", "_artifact_id", "_source", "p.id", "r.id")
        else:
            assert profile.default_fields == tuple(names)
            assert profile.summarizable_fields == tuple(axes)
            assert profile.time_field == ((capability.time_field, f"{capability.time_field}_unix_ms") if capability.time_field else ())
            assert profile.order_key == ("_host_id", "_artifact_id", "_source", "row_index", "id")
        assert "source_plugin" not in profile.default_fields + profile.summarizable_fields
        assert not set(profile.default_fields) & {"details", "row_index", "tree_depth", "parent_row_index"}
        assert not [field for field in profile.default_fields if field.endswith("_unix_ms")]
        assert profile.time_alternative is None
        assert source_coverage(capability.name, MEMPROCFS_RUNNER) == capability.coverage


def test_a_hex_integer_column_is_of_the_integer_type_class_and_an_address_column_is_not() -> None:
    profile = query_profile("mpfs_threads")
    kinds = {column.source: column.kind for column in load_memprocfs_catalog().capability("mpfs_threads").columns}

    assert kinds["BasePriority"] == "hex_integer"
    assert profile.field_types["base_priority"] == "integer"
    assert "base_priority" in profile.summarizable_fields
    assert profile.field_types["pid"] == "integer"
    address = next(name for name, kind in kinds.items() if kind == "address")
    column = next(c.name for c in load_memprocfs_catalog().capability("mpfs_threads").columns if c.source == address)
    assert profile.field_types[column] == "address"
    assert column not in profile.summarizable_fields


def test_no_mpfs_capability_has_an_intent_tag() -> None:
    mcp = yaml.safe_load(Path("config/mcp.yaml").read_text(encoding="utf-8"))
    tagged = {name for tags in mcp.get("capability_tags", {}).values() for name in (tags if isinstance(tags, list) else [])}

    assert not {name for name in tagged if str(name).startswith("mpfs_")}


def test_a_datetime_column_may_declare_its_meaning_and_nothing_else_may() -> None:
    capability = build_catalog([_entry(_time("A", meaning="the first"), _time("B"), {"header": "N", "type": "text"})]).capabilities[0]
    assert [(column.source, column.meaning) for column in capability.columns] == [("A", "the first"), ("B", None), ("N", None)]
    for bad in (_time("A", meaning=" "), _time("A", meaning=3), {"header": "N", "type": "text", "meaning": "x"}):
        with pytest.raises(MemProcFSCatalogError, match="meaning is the non-empty text of a datetime column"):
            build_catalog([_entry(bad, _time("B"))])
