# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The shipped plugin catalog and everything derived from it (docs/design/14-quality-and-ops.md 14.14 VOL-001, VOL-002, VOL-012).

The conversion rules have their own tests in test_volatility_conversion.py; here the catalog files that ship with the
package are held to the rules of docs/design/10-normalized-schema.md 10.1, read from the chapter where it states them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.config import load_runtime_config
from atoami.mcp.query_profile import (
    BOOLEAN_COLUMNS,
    COVERAGE_VALUES,
    VOLATILITY_RUNNER,
    query_profile,
    source_coverage,
)
from atoami.runners.catalog_specs import SUMMARIZE_RESULT_KEYS
from atoami.runners.memory.catalog.model import (
    CAPABILITIES_PATH,
    COLUMNS_PATH,
    RESERVED_COLUMN_NAMES,
    TYPE_RULES,
    CatalogError,
    DeclaredColumn,
    build_catalog,
    load_catalog,
    read_declared_columns,
    snake_case,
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
from atoami.vocabulary import Capability

if TYPE_CHECKING:
    from atoami.runners.memory.catalog.model import MemoryCapability

CHAPTER = Path("docs/design/10-normalized-schema.md")
CONFIG_PATH = Path("config/config.yaml")

_PLUGIN_NAME = re.compile(r"^(windows|linux)(\.[a-z0-9_]+)+\.[A-Za-z0-9_]+$")


def _entries() -> list[dict[str, Any]]:
    return list(yaml.safe_load(CAPABILITIES_PATH.read_text(encoding="utf-8"))["capabilities"])


def _columns_json() -> dict[str, Any]:
    return json.loads(COLUMNS_PATH.read_text(encoding="utf-8"))


def _chapter_type_names() -> set[str]:
    """The Volatility types the chapter's conversion table lists, as the full names the renderer writes."""
    text = CHAPTER.read_text(encoding="utf-8")
    section = text[text.index("**型:**") : text.index("表に無い型の列を持つプラグイン")]
    names: set[str] = set()
    for row in section.splitlines():
        if not row.startswith("| `"):
            continue
        for short in re.findall(r"`([^`]+)`", row.split("|")[1]):
            if short.startswith("format_hints."):
                names.add(f"volatility3.framework.renderers.{short}")
            elif short.startswith("renderers."):
                names.add(f"volatility3.framework.{short}")
            elif short == "datetime.datetime":
                names.add(short)
            else:
                names.add(f"builtins.{short}")
    assert names, "the type table of 10.1 parsed to nothing; the chapter changed shape"
    return names


def _derived_name(entry: dict[str, Any]) -> str:
    """10.1 「Capabilityの単位と名前」: vol_<os>_<module path>, written out here independently of the code under test."""
    parts = entry["plugins"][0].split(".")
    return "_".join(["vol", parts[0], *parts[1:-1]])


# --- VOL-001 ---------------------------------------------------------------------------------------------------------


def test_every_listed_plugin_has_columns_and_no_other_plugin_does() -> None:
    listed = [plugin for entry in _entries() for plugin in entry["plugins"]]

    assert sorted(listed) == sorted(set(listed)), "a plugin is listed more than once"
    assert set(listed) == set(_columns_json()["plugins"])


def test_plugins_are_fully_qualified_names() -> None:
    bad = [plugin for entry in _entries() for plugin in entry["plugins"] if not _PLUGIN_NAME.match(plugin)]

    assert bad == []


def test_a_capability_of_several_plugins_declares_its_name_and_its_plugins_share_their_columns() -> None:
    declared = _columns_json()["plugins"]

    for entry in _entries():
        if len(entry["plugins"]) > 1:
            assert entry.get("name"), f"{entry['plugins']} share a capability but it has no name"
        shapes = {json.dumps(declared[plugin]) for plugin in entry["plugins"]}
        assert len(shapes) == 1, f"the plugins {entry['plugins']} do not declare the same columns"


def test_every_column_type_is_in_the_chapters_type_table() -> None:
    used = {column["type"] for columns in _columns_json()["plugins"].values() for column in columns}

    assert used <= _chapter_type_names()
    assert set(TYPE_RULES) == _chapter_type_names()


def test_converted_column_names_do_not_collide() -> None:
    for plugin, columns in _columns_json()["plugins"].items():
        names = []
        for column in columns:
            if column["name"] == "File output":
                continue
            name = snake_case(column["name"])
            if name in RESERVED_COLUMN_NAMES:
                name = f"vol_{name}"
            names.append(name)
            if column["type"] == "datetime.datetime":
                names.append(f"{name}_unix_ms")
        assert len(names) == len(set(names)), f"{plugin}: two columns convert to one name"
        assert not set(names) & RESERVED_COLUMN_NAMES, f"{plugin}: a column converts to a common column"


def test_capability_names_follow_the_rule_and_are_unique() -> None:
    names = []
    for entry in _entries():
        name = entry.get("name") or _derived_name(entry)
        assert name.startswith(f"vol_{entry['os']}_")
        if "name" not in entry:
            assert name == _derived_name(entry)
        names.append(name)

    assert len(names) == len(set(names))
    assert tuple(names) == load_catalog().names


def test_a_plugin_that_shares_its_module_with_another_names_its_capability() -> None:
    modules: dict[str, list[str]] = {}
    for entry in _entries():
        for plugin in entry["plugins"]:
            modules.setdefault(plugin.rpartition(".")[0], []).append(entry.get("name", ""))

    for module, names in modules.items():
        if len(names) > 1:
            assert all(names), f"{module} holds several plugins of the catalog, so each capability needs an explicit name"


def test_no_entry_declares_a_time_field_and_the_coverage_is_a_known_value() -> None:
    """MTR-003: the times of a row follow from the column types, so the catalog has no key for them."""
    for entry in _entries():
        assert "time_field" not in entry
        assert entry["coverage"] in COVERAGE_VALUES


def test_the_catalog_loads() -> None:
    catalog = load_catalog()

    assert catalog.volatility_version
    assert len(catalog.capabilities) == len(_entries())


def _minimal_catalog() -> tuple[list[dict[str, Any]], dict[str, tuple[DeclaredColumn, ...]]]:
    entries = [{"os": "windows", "plugins": ["windows.example.One"], "coverage": "full", "name": "vol_windows_example"}]
    return entries, {"windows.example.One": (DeclaredColumn("When", "datetime.datetime"),)}


def test_the_minimal_catalog_used_by_the_rejection_tests_is_itself_valid() -> None:
    entries, declared = _minimal_catalog()

    assert build_catalog(entries, "0", declared).names == ("vol_windows_example",)


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("plugin-without-columns", "no columns"),
        ("columns-without-plugin", "does not list"),
        ("no-coverage", "coverage is required"),
        ("time-field-declared", "not a catalog key"),
        ("listed-twice", "listed in both"),
        ("two-plugins-without-a-name", "needs an explicit name"),
    ],
)
def test_the_check_rejects_an_inconsistent_catalog(kind: str, message: str) -> None:
    entries, declared = _minimal_catalog()
    if kind == "plugin-without-columns":
        declared.pop("windows.example.One")
    elif kind == "columns-without-plugin":
        declared["windows.example.Extra"] = ()
    elif kind == "no-coverage":
        entries[0].pop("coverage")
    elif kind == "time-field-declared":
        entries[0]["time_field"] = "When"
    elif kind == "listed-twice":
        entries.append({**entries[0], "name": "vol_windows_example_two"})
    elif kind == "two-plugins-without-a-name":
        entries[0].pop("name")
        entries[0]["plugins"] = ["windows.example.One", "windows.example.Two"]
        declared["windows.example.Two"] = declared["windows.example.One"]

    with pytest.raises(CatalogError, match=message):
        build_catalog(entries, "0", declared)


def test_the_check_reports_a_column_that_still_collides_after_the_prefix() -> None:
    entries, _ = _minimal_catalog()

    with pytest.raises(CatalogError, match="another column already has"):
        build_catalog(
            entries, "0", {"windows.example.One": (DeclaredColumn("Details", "builtins.str"), DeclaredColumn("Vol Details", "builtins.str"))}
        )
    with pytest.raises(CatalogError, match="no rule"):
        build_catalog(entries, "0", {"windows.example.One": (DeclaredColumn("Thing", "volatility3.framework.renderers.Unknown"),)})


# --- VOL-002 ---------------------------------------------------------------------------------------------------------


def test_the_capability_enum_holds_the_catalog_capabilities_first_in_catalog_order() -> None:
    catalog = load_catalog()
    members = list(Capability)

    assert [member.value for member in members[: len(catalog.names)]] == list(catalog.names)
    assert all(member.name == member.value.upper() for member in members)
    assert not any(member.value.startswith("vol_") for member in members[len(catalog.names) :])


def test_the_shipped_config_runs_every_catalog_capability_with_the_volatility_runner() -> None:
    config = load_runtime_config(CONFIG_PATH)

    for capability in load_catalog().capabilities:
        entry = config.capabilities[Capability(capability.name)]
        assert [runner.class_name for runner in entry.runners] == [VOLATILITY_RUNNER]
        assert [host_os.value for host_os in entry.runners[0].os] == [capability.os]
    memory_in_config = {capability.value for capability in config.capabilities if capability.value.startswith("vol_")}
    assert memory_in_config == set(load_catalog().names)


def test_only_the_mftscan_and_statistics_capabilities_are_shipped_disabled() -> None:
    config = load_runtime_config(CONFIG_PATH)

    disabled = {capability.value for capability, entry in config.capabilities.items() if not entry.runners[0].enabled}
    memory = {name for name in disabled if name.startswith("vol_")}

    assert memory == {"vol_windows_mftscan_ads", "vol_windows_mftscan_mft_scan", "vol_windows_mftscan_resident_data", "vol_windows_statistics"}
    assert memory <= set(load_catalog().names)
    # The MemProcFS entries ship enabled like Volatility's (docs/design/05-configuration.md, ADR-0215); a host without the tool stops at the run's tool check.
    assert disabled == memory


def _config_with(tmp_path: Path, name: str, runner_lines: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(
        f"capabilities:\n  {name}:\n    artifact_types: [memory_dir]\n    runners:\n      - class: {VOLATILITY_RUNNER}\n{runner_lines}",
        encoding="utf-8",
    )
    return path


def test_a_memory_capability_name_outside_the_catalog_is_rejected(tmp_path: Path) -> None:
    path = _config_with(tmp_path, "vol_windows_nonexistent", "        os: [windows]\n")

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(path)


def test_a_runner_entry_for_another_os_than_the_catalogs_is_rejected(tmp_path: Path) -> None:
    capability = load_catalog().capabilities[0]
    other = "linux" if capability.os == "windows" else "windows"
    path = _config_with(tmp_path, capability.name, f"        os: [{other}]\n")

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(path)


def test_a_plugins_key_is_rejected_because_the_catalog_decides_the_plugins(tmp_path: Path) -> None:
    capability = load_catalog().capabilities[0]
    path = _config_with(
        tmp_path, capability.name, f"        os: [{capability.os}]\n        plugins:\n          {capability.os}: [{capability.plugins[0]}]\n"
    )

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(path)


# --- VOL-012 ---------------------------------------------------------------------------------------------------------


#: The capabilities the reference catalog makes pattern B: those whose plugin declares two or more ``datetime`` columns
#: (docs/design/10-normalized-schema.md 10.1「時刻を2つ以上持つCapability」). A record of the current catalog, not a declaration.
PATTERN_B_MEMORY = {
    "vol_windows_processes",
    "vol_windows_pstree",
    "vol_windows_threads",
    "vol_windows_thrdscan",
    "vol_windows_orphan_kernel_threads",
    "vol_windows_registry_amcache",
    "vol_windows_registry_scheduled_tasks",
    "vol_windows_registry_userassist",
    "vol_windows_shimcachemem",
    "vol_windows_mftscan_mft_scan",
}


def test_a_capability_is_pattern_b_exactly_when_its_plugin_declares_two_or_more_datetime_columns() -> None:
    """MTR-003: decided from the column types alone; the catalog declares nothing for it."""
    capabilities = load_catalog().capabilities

    assert {c.name for c in capabilities if c.multi_time} == PATTERN_B_MEMORY
    assert {name for name in CHILD_TABLE_SPECS if name.startswith("vol_")} == PATTERN_B_MEMORY
    for capability in capabilities:
        datetimes = [column.name for column in capability.columns if column.kind == "datetime"]
        assert capability.multi_time == (len(datetimes) >= 2)
        # One datetime column is the time axis; none, or two or more (the child rows' ``timestamp``), is no column of the capability.
        assert capability.time_field == (datetimes[0] if len(datetimes) == 1 else None)


def test_the_schema_tables_hold_every_memory_capability_by_the_rules_of_the_chapter() -> None:
    for capability in load_catalog().capabilities:
        name = capability.name
        if capability.multi_time:
            _assert_pattern_b_tables(capability)
            continue
        expected: dict[str, str] = {
            "_partition": "TEXT",
            "source_plugin": "TEXT",
            "row_index": "INTEGER",
            "tree_depth": "INTEGER",
            "parent_row_index": "INTEGER",
        }
        for column in capability.columns:
            expected[column.name] = column.sql_type
            if column.kind == "datetime":
                expected[f"{column.name}_unix_ms"] = "INTEGER"
        expected["details"] = "TEXT"

        assert dict(CAPABILITY_COLUMNS[name]) == expected
        assert CAPABILITY_UNIQUE_COLUMNS[name] == ("_host_id", "_artifact_id", "_source", "source_plugin", "row_index")
        assert JSON_COLUMNS[name] == {"_partition", "details"}
        assert TIMESTAMP_TEXT_COLUMNS[name] == {c.name for c in capability.columns if c.kind == "datetime"}
        assert BOOLEAN_COLUMNS[name] == {c.name for c in capability.columns if c.kind == "boolean"}
        assert HEX_COLUMNS[name] == {c.name for c in capability.columns if c.type.endswith((".Hex", ".Bin"))}
        if capability.time_field:
            assert TIME_INDEX_COLUMNS[name] == f"{capability.time_field}_unix_ms"
        else:
            assert name not in TIME_INDEX_COLUMNS


def _assert_pattern_b_tables(capability: MemoryCapability) -> None:
    """MTR-003: the parent ``mem_rows`` has the plugin's columns without the times; each time is a ``time_kind`` of the child."""
    name = capability.name
    spec = CHILD_TABLE_SPECS[name]
    parent = dict(spec.parent_columns)
    times = {c.name for c in capability.columns if c.kind == "datetime"}

    assert spec.parent_table == "mem_rows"
    assert list(parent) == [
        "_partition",
        "source_plugin",
        "row_index",
        "tree_depth",
        "parent_row_index",
        *(c.name for c in capability.columns if c.kind != "datetime"),
        "details",
    ]
    assert not (times | {f"{t}_unix_ms" for t in times}) & set(parent)
    assert [index.columns for index in spec.unique_indexes] == [("_host_id", "_artifact_id", "_source", "source_plugin", "row_index")]
    assert dict(spec.record_columns) == {"time_kind": TEXT}
    assert name not in CAPABILITY_COLUMNS
    assert name not in CAPABILITY_UNIQUE_COLUMNS
    assert name not in JSON_COLUMNS
    assert name not in TIME_INDEX_COLUMNS
    assert TIMESTAMP_TEXT_COLUMNS[name] == {"timestamp"}
    assert BOOLEAN_COLUMNS[name] == {c.name for c in capability.columns if c.kind == "boolean"}
    assert HEX_COLUMNS[name] == {c.name for c in capability.columns if c.type.endswith((".Hex", ".Bin"))}


def test_the_query_profile_follows_the_rules_of_the_memory_section() -> None:
    for capability in load_catalog().capabilities:
        profile = query_profile(capability.name)
        names = [column.name for column in capability.columns]
        if capability.multi_time:
            names = [column.name for column in capability.columns if column.kind != "datetime"]
        types = profile.field_types
        hex_names = {c.name for c in capability.columns if c.type.endswith((".Hex", ".Bin"))}
        text_or_boolean = [
            name
            for name in names
            if types[name] in {"text", "boolean", "integer"}
            and name not in hex_names
            and not name.endswith("_unix_ms")
            and name not in SUMMARIZE_RESULT_KEYS
        ]
        text_without_hex = [name for name in names if types[name] == "text" and name not in hex_names]

        if capability.multi_time:
            assert profile.default_fields == ("timestamp", "time_kind", "source_plugin", *names)
            assert profile.summarizable_fields == ("source_plugin", "time_kind", *text_or_boolean)
            assert profile.time_field == ("timestamp", "timestamp_unix_ms")
        else:
            assert profile.default_fields == ("source_plugin", *names)
            assert profile.summarizable_fields == ("source_plugin", *text_or_boolean)
            assert profile.time_field == ((capability.time_field, f"{capability.time_field}_unix_ms") if capability.time_field else ())
        assert not set(profile.default_fields) & {"details", "row_index", "tree_depth", "parent_row_index"}
        assert not [field for field in profile.default_fields if field.endswith("_unix_ms")]
        assert profile.time_alternative is None
        assert profile.evidence_derived == bool(text_without_hex)
        assert source_coverage(capability.name, VOLATILITY_RUNNER) == capability.coverage
        if capability.multi_time:
            assert profile.order_key == ("_host_id", "_artifact_id", "_source", "p.id", "r.id")
        else:
            assert profile.order_key == ("_host_id", "_artifact_id", "_source", "source_plugin", "row_index", "id")


def test_the_declared_columns_reader_matches_the_file() -> None:
    version, declared = read_declared_columns()

    assert version == _columns_json()["volatility_version"]
    assert set(declared) == set(_columns_json()["plugins"])


def test_time_meanings_are_set_on_the_named_datetime_columns_and_checked() -> None:
    entries, declared = _minimal_catalog()
    declared["windows.example.One"] = (
        DeclaredColumn("When", "datetime.datetime"),
        DeclaredColumn("Then", "datetime.datetime"),
        DeclaredColumn("Who", "builtins.str"),
    )
    entries[0]["time_meanings"] = {"When": "the first"}
    columns = build_catalog(entries, "0", declared).capabilities[0].columns
    assert [(column.source, column.meaning) for column in columns] == [("When", "the first"), ("Then", None), ("Who", None)]

    for meanings, message in (
        ({"Who": "text"}, "is not a datetime column"),
        ({"Nope": "x"}, "is not a datetime column"),
        ({"When": " "}, "non-empty text"),
        (["When"], "must map"),
    ):
        entries[0]["time_meanings"] = meanings
        with pytest.raises(CatalogError, match=message):
            build_catalog(entries, "0", declared)
