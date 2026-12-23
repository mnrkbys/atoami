# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""CQP-019: the ``time_kind`` values of every pattern-B capability and what each one is (docs/mcp/08「`time_kinds`」, ADR-0251)."""

from __future__ import annotations

from pathlib import Path

from atoami.mcp.discovery import _UNDECLARED_MEANING
from atoami.runners.capabilities import CAPABILITY_SPECS
from atoami.runners.memory.catalog.model import load_catalog as load_memory_catalog
from atoami.runners.prefetch import pecmd
from atoami.runners.registry.amcache_catalog import TABLES as AMCACHE_TABLES
from atoami.runners.registry.plugin_time_meanings import KEY_LAST_WRITE_MEANING, PLUGIN_TIME_MEANINGS
from atoami.runners.registry.plugin_times import KEY_LAST_WRITE, PLUGIN_TIME_FIELDS
from atoami.runners.time_kind_meanings import (
    TIME_KIND_MEANINGS,
    declared_srum_kinds,
    render_meaning_tables,
    time_kinds,
    undeclared_capabilities,
)
from tests.mcp_harness import make_context, ok

PATTERN_B = sorted(name for name, spec in CAPABILITY_SPECS.items() if spec.child is not None)


def test_every_pattern_b_capability_lists_its_time_kinds() -> None:
    assert PATTERN_B
    assert [name for name in PATTERN_B if not time_kinds(name)] == []
    assert [name for name, spec in CAPABILITY_SPECS.items() if spec.child is None and time_kinds(name)] == []


def test_the_registry_meanings_are_the_declared_plugin_times() -> None:
    assert set(PLUGIN_TIME_MEANINGS) == {(plugin, kind) for plugin, fields in PLUGIN_TIME_FIELDS.items() for _, kind in fields}
    assert all(meaning is None or meaning.strip() for meaning in PLUGIN_TIME_MEANINGS.values())
    assert PLUGIN_TIME_MEANINGS[("DeviceClasses", "timestamp")]  # the one plugin Timestamp whose source was read from a hive
    listed = time_kinds("registry_entries")
    assert (listed[0].time_kind, listed[0].meaning, listed[0].scope) == (KEY_LAST_WRITE, KEY_LAST_WRITE_MEANING, None)
    assert {(entry.scope, entry.time_kind) for entry in listed[1:]} == set(PLUGIN_TIME_MEANINGS)


def test_the_hand_written_capabilities_declare_exactly_the_kinds_their_runners_write() -> None:
    assert {name: tuple(kinds) for name, kinds in TIME_KIND_MEANINGS.items() if name.startswith("srum_")} == {
        name: tuple(kinds) for name, kinds in declared_srum_kinds().items()
    }
    for table in AMCACHE_TABLES.values():
        if table.pattern_b:
            assert set(TIME_KIND_MEANINGS[table.capability]) == {column.name for column in table.time_columns}, table.capability
    assert set(TIME_KIND_MEANINGS["prefetch_execution"]) == {"last_run", *(f"previous_run_{n}" for n in range(pecmd._PREVIOUS_RUN_COUNT))}
    assert set(TIME_KIND_MEANINGS["lnk_access"]) == {"target_created", "target_modified", "target_accessed", "tracker_created_on"}
    assert set(TIME_KIND_MEANINGS["jumplist_access"]) == {
        "target_created",
        "target_modified",
        "target_accessed",
        "tracker_created_on",
        "destlist_creation_time",
        "destlist_last_modified",
    }
    assert set(TIME_KIND_MEANINGS["shellbag_access"]) == {"timestamp", "subkey_last_write", "created", "modified", "accessed"}
    assert set(TIME_KIND_MEANINGS["ual_client_access"]) == {"day", "insert_date", "last_access"}
    assert set(TIME_KIND_MEANINGS["ual_role_access"]) == {"first_seen", "last_seen"}
    assert set(TIME_KIND_MEANINGS["ual_virtual_machines"]) == {"creation_time", "last_seen_active"}
    assert set(TIME_KIND_MEANINGS["ual_system_identity"]) == {"creation_time", "os_last_boot_up_time"}


def test_a_catalog_family_lists_its_kinds_with_no_meaning_rather_than_leaving_them_out() -> None:
    undeclared = undeclared_capabilities()
    assert undeclared
    assert set(undeclared) == {
        "ie_webcache_entries",
        "ie_webcache_cookies",
        "ie_webcache_hsts",
    }  # no source describes the WebCache columns (ADR-0254)
    for name in undeclared:
        assert name in PATTERN_B
        kinds = time_kinds(name)
        assert len(kinds) >= 2
        assert all(entry.meaning is None and entry.scope is None for entry in kinds)
    # every pattern-B capability is either declared, declared by its catalog, or listed as undeclared: none is in neither
    assert set(PATTERN_B) == set(TIME_KIND_MEANINGS) | {"registry_entries"} | set(undeclared) | set(_declared_by_catalog())
    assert len(_declared_by_catalog()) == len(PATTERN_B) - len(TIME_KIND_MEANINGS) - 1 - len(undeclared)


def _declared_by_catalog() -> list[str]:
    return [
        name
        for name in PATTERN_B
        if name.startswith(("vol_", "mpfs_", "chromium_", "firefox_", "ie_")) and all(entry.meaning for entry in time_kinds(name))
    ]


def test_every_memory_time_kind_has_a_meaning_from_its_catalog() -> None:
    memory = [name for name in PATTERN_B if name.startswith(("vol_", "mpfs_"))]
    assert len(memory) == 18
    assert sorted(memory) == sorted(name for name in _declared_by_catalog() if name.startswith(("vol_", "mpfs_")))
    assert all(entry.scope is None for name in memory for entry in time_kinds(name))


def test_volatility_scheduled_tasks_names_its_swapped_creation_and_last_run_times() -> None:
    meanings = {entry.time_kind: entry.meaning for entry in time_kinds("vol_windows_registry_scheduled_tasks")}
    assert "最終実行時刻" in (meanings["creation_time"] or "")
    assert "作成時刻" in (meanings["last_run_time"] or "")
    # the MemProcFS columns the two were checked against
    mpfs = {entry.time_kind: entry.meaning for entry in time_kinds("mpfs_tasks")}
    assert "作成時刻" in (mpfs["time_create"] or "")
    assert "最終実行時刻" in (mpfs["time_last_run"] or "")


def test_the_shim_cache_modified_time_is_not_an_execution_time() -> None:
    meaning = PLUGIN_TIME_MEANINGS[("AppCompat", "modified_time")]
    assert "実行時刻でも" in meaning
    assert "最終更新時刻" in meaning


def test_list_capabilities_returns_the_time_kinds(tmp_path: Path) -> None:
    context = make_context(tmp_path / "cases")
    registry = ok(context, "list_capabilities", {"capability": "registry_entries"})["items"][0]["time_kinds"]
    assert registry[0] == {"time_kind": KEY_LAST_WRITE, "meaning": KEY_LAST_WRITE_MEANING, "scope": None, "note": None}
    shim = next(entry for entry in registry if entry["scope"] == "AppCompat")
    assert shim["time_kind"] == "modified_time"
    assert shim["note"] is None
    assert "実行時刻でも" in shim["meaning"]

    assert ok(context, "list_capabilities", {"capability": "event_timeline"})["items"][0]["time_kinds"] == []

    undeclared = ok(context, "list_capabilities", {"capability": undeclared_capabilities()[0]})["items"][0]["time_kinds"]
    assert undeclared
    assert all(entry["meaning"] is None and entry["note"] == _UNDECLARED_MEANING for entry in undeclared)

    prefetch = ok(context, "list_capabilities", {"capability": "prefetch_execution"})["items"][0]["time_kinds"]
    assert [entry["time_kind"] for entry in prefetch][:2] == ["last_run", "previous_run_0"]
    assert all(entry["note"] is None and entry["scope"] is None for entry in prefetch)


def test_the_chapter_tables_are_the_declarations() -> None:
    chapter = Path("docs/mcp/08-capability-query-profile.md").read_text(encoding="utf-8")
    assert render_meaning_tables() in chapter


def test_the_volatility_meanings_were_checked_against_the_version_the_catalog_was_made_with() -> None:
    # The scheduled-tasks creation/last-run swap and the other texts were read from this version's source. A new `columns.json` is a
    # new version: read the plugins' time columns again, then change this value.
    assert load_memory_catalog().volatility_version == "2.28.2"
