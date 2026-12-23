# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A case made before ADR-0135 still holds an ``amcache_entries`` store; nothing reads it and nothing breaks (docs/adr/0135)."""

# ruff: noqa: S101

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import pytest

from atoami.vocabulary import Capability
from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_meta_for_store, write_pattern_b_store

if TYPE_CHECKING:
    from pathlib import Path

CHILD_TABLE_RUNNER = "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"
OLD_RUNNER = "atoami.runners.registry.amcache_parser.AmcacheParserRunner"


def _case_with_a_legacy_store(tmp_path: Path) -> Path:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("amc-001", "amcache_dir"),))])
    legacy = case_dir / "DC01" / "amc-001" / "amcache_entries" / "normalized.sqlite"
    legacy.parent.mkdir(parents=True)
    with closing(sqlite3.connect(legacy)) as conn:
        conn.execute(
            "CREATE TABLE amcache_items (id INTEGER PRIMARY KEY, _host_id TEXT, _artifact_id TEXT, _source TEXT, result_type TEXT, path TEXT)"
        )
        conn.execute(
            "INSERT INTO amcache_items (_host_id, _artifact_id, _source, result_type, path) VALUES ('DC01', 'amc-001', ?, 'x', 'C:/old.exe')",
            (OLD_RUNNER,),
        )
        conn.commit()
    write_meta_for_store(case_dir, "DC01", "amc-001", "amcache_entries", {OLD_RUNNER: 1})
    parents = [{"source_file": "Amcache.hve", "row_index": 0, "is_associated": 0, "full_path": "C:/new.exe"}]
    write_pattern_b_store(case_dir, "DC01", "amc-001", "amcache_file_entries", parents, source=CHILD_TABLE_RUNNER)
    return cases


def test_the_old_capability_is_gone_from_the_vocabulary_and_the_new_ones_are_there() -> None:
    names = {member.value for member in Capability}

    assert "amcache_entries" not in names
    assert {
        "amcache_file_entries",
        "amcache_driver_binaries",
        "amcache_device_containers",
        "amcache_device_pnps",
        "amcache_driver_packages",
    } <= names


def test_a_query_reads_the_new_store_and_ignores_the_old_directory(tmp_path: Path) -> None:
    context = make_context(_case_with_a_legacy_store(tmp_path))

    body = ok(context, "query_records", {"case_id": "IR-1", "capability": "amcache_file_entries", "fields": ["full_path"]})

    assert [item["full_path"] for item in body["items"]] == ["C:/new.exe"]


def test_the_old_capability_name_is_refused_without_an_alias(tmp_path: Path) -> None:
    context = make_context(_case_with_a_legacy_store(tmp_path))

    body = error(context, "query_records", {"case_id": "IR-1", "capability": "amcache_entries"})

    assert body["error_code"] == "E_QUERY_CAPABILITY_NOT_FOUND"


@pytest.mark.parametrize("capability", ["amcache_driver_binaries", "amcache_device_containers", "amcache_device_pnps", "amcache_driver_packages"])
def test_a_capability_that_has_not_run_yet_has_no_rows_and_no_error(tmp_path: Path, capability: str) -> None:
    context = make_context(_case_with_a_legacy_store(tmp_path))

    body = ok(context, "query_records", {"case_id": "IR-1", "capability": capability})

    assert body["items"] == []
