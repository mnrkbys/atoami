# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The browser catalog, the vocabulary and the configuration around it (BRW-001, BRW-002; docs/design/14-quality-and-ops.md 14.27).

No browser file is read here: the checks are of the catalog against the rules of 10.11 and of everything built from it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from atoami.config import load_runtime_config
from atoami.mcp.query_profile import (
    CAPABILITY_DEFAULT_FIELDS,
    CAPABILITY_SUMMARIZABLE_FIELDS,
    CAPABILITY_TIME_FIELDS,
    SOURCE_COVERAGE,
    json_fields,
)
from atoami.runners.browser import catalog as browser_catalog
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import CatalogError, load_catalog
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.schema import CAPABILITY_COLUMNS, CAPABILITY_UNIQUE_COLUMNS, CHILD_TABLE_SPECS, TIME_INDEX_COLUMNS
from atoami.vocabulary import ArtifactType, Capability, browser_capability_names

RUNNER_NAME = "atoami.runners.browser.browser.BrowserRunner"
CHILD_RUNNER_NAME = "atoami.runners.browser.browser.BrowserChildTableRunner"


def _entry(**changes: Any) -> dict[str, Any]:  # noqa: ANN401 -- a catalog entry is YAML
    entry: dict[str, Any] = {
        "capability": "chromium_example",
        "engine": "chromium",
        "files": ["History"],
        "format": "sqlite",
        "table": "example",
        "columns": [
            {"source": "id", "name": "example_id", "type": "INTEGER"},
            {"source": "label", "type": "TEXT"},
            {"source": "seen", "type": "INTEGER", "time": "webkit_us"},
        ],
        "default_fields": ["seen", "label"],
        "summarizable_fields": ["label"],
    }
    return {**entry, **changes}


def _column(**changes: Any) -> dict[str, Any]:  # noqa: ANN401 -- a catalog column is YAML
    return {"source": "extra", "type": "INTEGER", **changes}


# ----------------------------------------------------------------------
# BRW-001: the catalog
# ----------------------------------------------------------------------


def test_the_packaged_catalog_passes_its_own_checks() -> None:
    catalog = load_catalog()

    assert len(catalog.capabilities) == 80
    assert len(set(catalog.names)) == 80
    for capability in catalog.capabilities:
        assert capability.capability.startswith(f"{capability.engine}_")
        names = [column.name for column in capability.columns]
        assert len(names) == len(set(names))
        # A pattern-B capability may name the child's columns besides its own.
        assert set(capability.default_fields) <= {*(column.name for column in capability.data_columns), "timestamp", "time_kind"}
        assert set(capability.summarizable_fields) <= {*(column.name for column in capability.data_columns), "timestamp", "time_kind"}


def test_the_pattern_of_a_capability_follows_its_number_of_times() -> None:
    catalog = load_catalog()

    pattern_a = {"chromium_visits", "chromium_urls", "chromium_search_terms", "chromium_profiles"}
    pattern_a |= {"firefox_visits", "firefox_places", "firefox_input_history"}
    pattern_a |= {"chromium_shortcuts", "chromium_top_sites", "chromium_favicons", "firefox_favicons", "firefox_favicon_icons"}
    pattern_a |= {
        "chromium_network_action_predictor",
        "chromium_dips_popups",
        "chromium_address_tokens",
        "chromium_server_addresses",
        "chromium_permission_actions",
        "firefox_disabled_hosts",
        "firefox_signons_disabled_hosts",
        "firefox_signons_deleted_logins",
    }
    pattern_a |= {"chromium_address_edge_extended"}
    pattern_a |= {"firefox_origin_interactions", "firefox_webappsstore"}
    pattern_a |= {"chromium_url_search_terms", "firefox_url_search_terms"}
    pattern_a |= {
        "chromium_session_navigations",
        "chromium_session_commands",
        "chromium_session_frames",
        "chromium_session_form_controls",
        "chromium_session_storage",
        "chromium_indexeddb",
        "chromium_extension_storage",
        "chromium_sync_navigations",
        "chromium_file_system_origins",
        "chromium_file_system_entries",
    }
    assert {capability.capability for capability in catalog.capabilities if not capability.multi_time} == pattern_a
    assert {capability.capability for capability in catalog.capabilities if capability.multi_time} == set(CHILD_TABLE_SPECS) & set(catalog.names)
    # The ones with exactly one time are the time axes; the ones with none have no time index.
    assert {name for name in TIME_INDEX_COLUMNS if name in pattern_a} == pattern_a - {
        "chromium_search_terms",
        "firefox_input_history",
        "chromium_top_sites",
        "chromium_favicons",
        "chromium_session_storage",
        "chromium_indexeddb",
        "chromium_extension_storage",
        "chromium_file_system_origins",
        "chromium_network_action_predictor",
        "chromium_address_tokens",
        "chromium_address_edge_extended",
        "firefox_webappsstore",
        "firefox_disabled_hosts",
        "firefox_signons_disabled_hosts",
    }


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"capability": "srum_example"}, "must start with the engine"),
        ({"capability": "firefox_example"}, "must start with the engine"),
        ({"engine": "webkit"}, "must start with the engine"),
        ({"format": "xml"}, "is not one of"),
        ({"scope": "user"}, "is not one of"),
        ({"table": None}, "table is required"),
        ({"format": "json"}, "table is required"),
        ({"format": "snss", "table": None}, "has no source"),
        ({"format": "leveldb", "table": None}, "has no source"),
        ({"default_fields": ["missing"]}, "not columns"),
        ({"summarizable_fields": ["missing"]}, "not columns"),
        ({"columns": [_column(type="DATE")]}, "has the type"),
        ({"columns": [_column(time="julian")]}, "time format"),
        ({"columns": [_column(time="webkit_us", time_before={"version": 77, "time": "julian"})]}, "time_before"),
        ({"columns": [_column(time="webkit_us", time_before={"version": "77", "time": "unix_s"})]}, "time_before"),
        ({"columns": [_column(time_before={"version": 77, "time": "unix_s"})]}, "needs a time column"),
        ({"columns": [{"type": "TEXT"}]}, "needs a name"),
        # a meaning is the non-empty text of a time column (ADR-0254)
        ({"columns": [_column(meaning="text")]}, "declares a meaning"),
        ({"columns": [_column(time="webkit_us", meaning=" ")]}, "declares a meaning"),
        ({"columns": [_column(time="webkit_us", meaning=3)]}, "declares a meaning"),
        ({"columns": [_column(join="other")]}, "not in joins"),
        # tables are the several tables of one shape: no table beside them, no joins, a valid version range (ADR-0144).
        ({"tables": ["a", "b"]}, "exclusive"),
        ({"table": None, "tables": ["a", "b"], "joins": [{"table": "m", "local": "id", "remote": "id"}]}, "cannot be combined with joins"),
        ({"table_versions": {}}, "table_versions"),
        ({"table_optional": "yes"}, "table_optional"),
        ({"format": "json", "table": None, "table_optional": True}, "table_optional"),
        ({"table_versions": {"until": 3}}, "table_versions"),
        ({"table_versions": {"since": "107"}}, "table_versions"),
        ({"format": "json", "table": None, "table_versions": {"since": 3}}, "needs table or tables"),
        ({"columns": [_column(name="source_table")], "default_fields": [], "summarizable_fields": []}, "take a name"),
        # An original column named id is renamed in the catalog; the reserved names are refused (10.11「列の変換規則」).
        ({"columns": [_column(source="id")], "default_fields": [], "summarizable_fields": []}, "take a name"),
        ({"columns": [_column(name="details")], "default_fields": [], "summarizable_fields": []}, "take a name"),
        ({"columns": [_column(name="profile")], "default_fields": [], "summarizable_fields": []}, "take a name"),
        ({"columns": [_column(name="row_id")], "default_fields": [], "summarizable_fields": []}, "take a name"),
        ({"columns": [_column(name="timestamp")], "default_fields": [], "summarizable_fields": []}, "take a name"),
        ({"columns": [_column(name="a"), _column(name="a")], "default_fields": [], "summarizable_fields": []}, "same name"),
    ],
)
def test_a_catalog_entry_that_breaks_a_rule_is_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(CatalogError, match=message):
        browser_catalog._capability(_entry(**changes))  # noqa: SLF001 -- the check of one entry


def test_tables_are_read_in_their_order_and_a_version_range_says_where_they_are_expected() -> None:
    capability = browser_catalog._capability(_entry(table=None, tables=["a", "b"], table_versions={"since": 107, "before": 134}))  # noqa: SLF001

    assert (capability.table_names, capability.has_source_table) == (("a", "b"), True)
    assert [capability.expects_tables(version) for version in ("106", "107", "133", "134", None, "x")] == [False, True, True, False, True, True]
    assert not browser_catalog._capability(_entry()).has_source_table  # noqa: SLF001


@pytest.mark.parametrize("version", ["²", "\uff11\uff12", "1_0", " 12", "+12", "", "x"])
def test_a_version_that_is_no_ascii_decimal_is_unknown(version: str) -> None:
    capability = browser_catalog._capability(  # noqa: SLF001
        _entry(
            table=None,
            tables=["a"],
            table_versions={"since": 107},
            columns=[_column(source="made", time="webkit_us", time_before={"version": 77, "time": "unix_s"})],
            default_fields=[],
            summarizable_fields=[],
        )
    )

    assert browser_catalog.numeric_version(version) is None
    # An unknown version expects the tables and reads times in the format the column declares for current files.
    assert capability.expects_tables(version)
    assert capability.columns[0].time_format(version) == "webkit_us"


def test_an_optional_table_is_never_expected() -> None:
    optional = browser_catalog._capability(_entry(table_optional=True))  # noqa: SLF001

    assert not optional.expects_tables(None)
    assert browser_catalog._capability(_entry()).expects_tables(None)  # noqa: SLF001
    assert load_catalog().get("chromium_address_edge_extended").table_optional  # type: ignore[union-attr]


def test_the_address_capabilities_name_their_tables_and_the_versions_that_have_them() -> None:
    catalog = load_catalog()

    assert catalog.get("chromium_addresses").tables[0] == "addresses"  # type: ignore[union-attr]
    assert catalog.get("chromium_address_tokens").table_versions == (107, None)  # type: ignore[union-attr]
    server = catalog.get("chromium_server_addresses")
    assert (server.table, server.table_versions, server.has_source_table) == ("server_addresses", (None, 121), False)  # type: ignore[union-attr]
    # A capability that reads several tables keys its rows by the table, because the rowids of two tables collide.
    tokens, addresses = CAPABILITY_UNIQUE_COLUMNS["chromium_address_tokens"], CHILD_TABLE_SPECS["chromium_addresses"]
    assert tokens[-2:] == ("source_table", "row_id")
    assert addresses.unique_indexes[0].columns[-2:] == ("source_table", "row_id")
    assert "source_table" in addresses.parent_columns
    for name in ("chromium_addresses", "chromium_address_tokens"):
        assert CAPABILITY_DEFAULT_FIELDS[name][:3] == ("browser", "profile", "source_table")
        assert "source_table" in CAPABILITY_SUMMARIZABLE_FIELDS[name]
    assert "source_table" not in CAPABILITY_UNIQUE_COLUMNS["chromium_server_addresses"]


def test_a_time_column_converts_to_text_and_a_companion() -> None:
    capability = browser_catalog._capability(_entry())  # noqa: SLF001

    seen = next(column for column in capability.columns if column.name == "seen")
    assert (seen.sql_type, seen.unix_ms_name, seen.is_time) == ("TEXT", "seen_unix_ms", True)
    assert not capability.multi_time


def test_two_time_columns_make_the_capability_pattern_b_and_leave_them_out_of_the_parent() -> None:
    columns = [*_entry()["columns"], {"source": "gone", "type": "INTEGER", "time": "unix_s"}]
    capability = browser_catalog._capability(_entry(columns=columns, default_fields=["timestamp", "time_kind", "label"]))  # noqa: SLF001

    assert capability.multi_time
    assert [column.name for column in capability.data_columns] == ["example_id", "label"]


def test_a_time_column_declares_the_format_of_the_files_below_a_version() -> None:
    columns = [_column(source="made", time="webkit_us", time_before={"version": 77, "time": "unix_s"})]
    capability = browser_catalog._capability(_entry(columns=columns, default_fields=[], summarizable_fields=[]))  # noqa: SLF001

    assert capability.columns[0].time_before == (77, "unix_s")
    assert {column.name: column.time_before for column in load_catalog().get("chromium_keywords").columns}["date_created"] == (77, "unix_s")  # type: ignore[union-attr]


def test_a_hexadecimal_blob_is_a_text_column() -> None:
    capability = browser_catalog._capability(_entry(columns=[_column(source="blob", type="BLOB")], default_fields=[], summarizable_fields=[]))  # noqa: SLF001

    assert capability.columns[0].sql_type == "TEXT"


def test_the_same_capability_twice_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "catalog.yaml"
    entry = (
        "  - {capability: chromium_a, engine: chromium, files: [History], format: json, columns: [], default_fields: [], summarizable_fields: []}\n"
    )
    path.write_text("capabilities:\n" + entry * 2, encoding="utf-8")
    monkeypatch.setattr(browser_catalog, "CATALOG_PATH", path)
    load_catalog.cache_clear()
    try:
        with pytest.raises(CatalogError, match="more than once"):
            load_catalog()
    finally:
        monkeypatch.undo()
        load_catalog.cache_clear()


# ----------------------------------------------------------------------
# BRW-002: vocabulary, configuration, the profile
# ----------------------------------------------------------------------


def test_the_capability_enum_holds_the_catalog_in_order() -> None:
    members = [member.value for member in Capability if member.value.startswith(("chromium_", "firefox_", "ie_"))]

    assert members == list(load_catalog().names)
    assert members == browser_capability_names()
    assert Capability.CHROMIUM_VISITS == "chromium_visits"
    assert Capability.FIREFOX_SESSIONS == "firefox_sessions"


def test_the_browser_directory_is_an_artifact_type() -> None:
    assert ArtifactType.BROWSER_DIR == "browser_dir"


def test_config_runs_every_browser_capability_with_the_runner() -> None:
    config = load_runtime_config(Path("config/config.yaml"))

    for capability in load_catalog().capabilities:
        entry = config.capabilities[Capability(capability.capability)]
        assert entry.artifact_types == [ArtifactType.BROWSER_DIR]
        assert [(runner.class_name, [str(os) for os in runner.os], runner.enabled) for runner in entry.runners] == [
            (CHILD_RUNNER_NAME if capability.multi_time else RUNNER_NAME, ["windows", "linux"], True)
        ]


def test_the_runners_are_dispatched_without_a_tool_or_raw_output() -> None:
    for name, runner in ((RUNNER_NAME, BrowserRunner), (CHILD_RUNNER_NAME, BrowserChildTableRunner)):
        spec = RUNNER_DISPATCH_TABLE[name]

        assert spec.required_tool_key is None
        assert spec.raw_output_paths == ()
        assert runner.supported_artifact_types == (ArtifactType.BROWSER_DIR,)


def _row_key(capability: browser_catalog.BrowserCapability) -> tuple[str, ...]:
    """The unique key of a browser row; the table joins it for a capability that reads several tables (ADR-0144)."""
    key = ("_host_id", "_artifact_id", "_source", "source_file", "row_id")
    return (*key[:-1], "source_table", "row_id") if capability.has_source_table else key


def test_the_schema_has_a_layout_for_every_capability() -> None:
    for capability in load_catalog().capabilities:
        name = capability.capability
        if capability.multi_time:
            spec = CHILD_TABLE_SPECS[name]
            assert (spec.parent_table, spec.link_column) == ("browser_rows", "browser_row_id")
            assert set(spec.parent_columns) == {"_partition", "browser", "profile", "source_file", "db_version", "row_id", "details"} | {
                column.name for column in capability.data_columns
            } | ({"source_table"} if capability.has_source_table else set())
            assert spec.unique_indexes[0].columns == _row_key(capability)
        else:
            columns = CAPABILITY_COLUMNS[name]
            assert list(columns)[:6] == ["_partition", "browser", "profile", "source_file", "db_version", "row_id"]
            assert list(columns)[-1] == "details"
            assert CAPABILITY_UNIQUE_COLUMNS[name] == _row_key(capability)


def test_the_profile_follows_the_catalog() -> None:
    for capability in load_catalog().capabilities:
        name = capability.capability
        source_table = ("source_table",) if capability.has_source_table else ()
        assert CAPABILITY_DEFAULT_FIELDS[name] == ("browser", "profile", *source_table, *capability.default_fields)
        assert CAPABILITY_SUMMARIZABLE_FIELDS[name][:3] == ("browser", "profile", "source_file")
        assert CAPABILITY_SUMMARIZABLE_FIELDS[name][3 : 3 + len(source_table)] == source_table
        assert ("time_kind" in CAPABILITY_SUMMARIZABLE_FIELDS[name][3:]) == capability.multi_time
        runner = CHILD_RUNNER_NAME if capability.multi_time else RUNNER_NAME
        assert SOURCE_COVERAGE[(name, runner)] == "full"
        if capability.multi_time:
            assert CAPABILITY_TIME_FIELDS[name] == ("timestamp", "timestamp_unix_ms")


def test_the_chapter_lists_the_same_default_projection() -> None:
    chapter = Path("docs/design/10-normalized-schema.md").read_text(encoding="utf-8")
    section = chapter[chapter.index("### 既定射影", chapter.index("## 10.11")) :]
    for capability in load_catalog().capabilities:
        expected = " ".join(f"`{field}`" for field in capability.default_fields)
        assert f"| `{capability.capability}`" in section
        assert expected in section, capability.capability


# ----------------------------------------------------------------------
# JSON columns (10.11「列の変換規則」)
# ----------------------------------------------------------------------

JSON_COLUMNS_BY_CAPABILITY = {
    "chromium_downloads": {"url_chain"},
    "chromium_autofill_profiles": {"names", "emails", "phones", "structured_address", "birthdates"},
    "chromium_transport_security": {"dynamic_spki_hashes", "network_anonymization_key"},
    "chromium_content_settings": {"setting"},
    "chromium_bookmarks": {"meta_info"},
    "chromium_extensions": {"disable_reasons", "permissions"},
    "firefox_downloads": {"meta_data"},
    "firefox_sessions": {"entries", "formdata", "storage"},
    "chromium_session_navigations": {"extended_info", "children_task_ids"},
    "chromium_session_commands": {"fields"},
    "chromium_session_frames": {"state_object", "http_body", "referenced_files", "fields"},
    "chromium_session_form_controls": {"values"},
    "chromium_service_workers": {"fields"},
    "chromium_notifications": {"vibration_pattern", "actions", "serialized_metadata", "resource_action_icons"},
    "chromium_site_characteristics": {"load_time_estimates"},
    "chromium_sync_data": {"fields"},
    "chromium_shared_proto_db": {"url_chain", "fields"},
    "chromium_sync_navigations": {"fields"},
    "chromium_cache": {"certificate_sha256", "dns_aliases", "streams"},
    "chromium_code_cache": {"streams"},
    "chromium_cache_storage": {"request_headers", "response_headers", "response_url_list", "streams"},
    "firefox_cache": {"elements"},
    "firefox_indexeddb": {"files"},
}


def test_the_json_columns_are_the_ones_the_chapter_names() -> None:
    declared = {
        capability.capability: {column.name for column in capability.columns if column.json}
        for capability in load_catalog().capabilities
        if any(column.json for column in capability.columns)
    }

    assert declared == JSON_COLUMNS_BY_CAPABILITY


def test_the_profile_treats_exactly_those_columns_as_json() -> None:
    for capability in load_catalog().capabilities:
        expected = JSON_COLUMNS_BY_CAPABILITY.get(capability.capability, set())
        assert json_fields(capability.capability) - {"_partition", "details"} == expected
        assert not set(json_fields(capability.capability)) & set(CAPABILITY_DEFAULT_FIELDS[capability.capability])
        assert not set(json_fields(capability.capability)) & set(CAPABILITY_SUMMARIZABLE_FIELDS[capability.capability])


def test_a_json_column_is_stored_as_json_text_and_read_back_as_the_value() -> None:
    column = CHILD_TABLE_SPECS["chromium_extensions"].parent_columns["permissions"]

    assert column.json
    stored = column.store({"active": {"api": ["tabs"]}, "granted": None})
    assert stored == '{"active":{"api":["tabs"]},"granted":null}'
    assert json.loads(stored) == {"active": {"api": ["tabs"]}, "granted": None}
    assert column.store(None) is None


def test_a_json_column_in_the_default_projection_is_refused() -> None:
    columns = [*_entry()["columns"], _column(source="blob", name="chain", type="TEXT", json=True)]

    with pytest.raises(CatalogError, match="are json columns"):
        browser_catalog._capability(_entry(columns=columns, default_fields=["chain"]))  # noqa: SLF001
    with pytest.raises(CatalogError, match="not TEXT"):
        browser_catalog._capability(_entry(columns=[*columns[:-1], _column(name="n", json=True)], default_fields=[]))  # noqa: SLF001


def test_a_time_column_keeps_its_declared_meaning() -> None:
    capability = load_catalog().get("firefox_cookies")
    meanings = {column.name: column.meaning for column in capability.columns if column.is_time}  # type: ignore[union-attr]
    assert set(meanings) == {"expiry", "last_accessed", "creation_time", "update_time"}
    assert all(meanings.values())
