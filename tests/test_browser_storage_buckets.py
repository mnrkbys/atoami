# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The storage buckets capability through the browser runner (BRW-037; docs/design/14-quality-and-ops.md 14.27, ADR-0116).

The ``QuotaManager`` database is written here with the columns docs/design/10-normalized-schema.md 10.11 lists for ``buckets``; every
value is made up.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_storage_buckets"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
#: 2024-06-19T20:43:11Z, 20:43:12Z and 20:43:13Z in microseconds since 1601.
ACCESSED, MODIFIED, EXPIRES = 13_363_303_391_000_000, 13_363_303_392_000_000, 13_363_303_393_000_000
ACCESSED_ISO, MODIFIED_ISO, EXPIRES_ISO = "2024-06-19T20:43:11.000000Z", "2024-06-19T20:43:12.000000Z", "2024-06-19T20:43:13.000000Z"

_BUCKETS = (
    "CREATE TABLE buckets (id INTEGER PRIMARY KEY AUTOINCREMENT, storage_key TEXT NOT NULL, host TEXT NOT NULL,"
    " name TEXT NOT NULL, use_count INTEGER NOT NULL, last_accessed INTEGER NOT NULL, last_modified INTEGER NOT NULL, expiration INTEGER NOT NULL,"
    " quota INTEGER NOT NULL, persistent INTEGER NOT NULL, durability INTEGER NOT NULL)"
)
#: ``(id, storage_key, name, use_count, last_accessed, last_modified, expiration)``
_ROWS = (
    (1, "https://example.com/", "default", 5, ACCESSED, MODIFIED, 0),
    (2, "https://embedded.example/^0https://top.example", "default", 2, ACCESSED, 0, 0),
    (3, "https://example.com/", "named-bucket", 1, ACCESSED, MODIFIED, EXPIRES),
)


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    db_path = BrowserChildTableRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserChildTableRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _web_storage(root: Path) -> Path:
    return root / PROFILE / "WebStorage"


def _quota_manager(root: Path, rows: tuple[tuple[Any, ...], ...] = _ROWS) -> None:
    with closing(fx.connect(_web_storage(root) / "QuotaManager")) as db:
        db.execute(_BUCKETS)
        for number, key, name, use_count, accessed, modified, expiration in rows:
            db.execute(
                "INSERT INTO buckets VALUES (?, ?, 'example.com', ?, ?, ?, ?, ?, 0, 0, 0)",
                (number, key, name, use_count, accessed, modified, expiration),
            )
        db.commit()


def _by_bucket(rows: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["bucket_id"], []).append(row)
    return grouped


def test_a_bucket_is_a_row_with_its_three_times_as_children_and_a_zero_time_is_left_out(tmp_path: Path, chrome: Path) -> None:
    _quota_manager(chrome)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    grouped = _by_bucket(rows)
    assert {(row["time_kind"], row["timestamp"]) for row in grouped[1]} == {("last_accessed", ACCESSED_ISO), ("last_modified", MODIFIED_ISO)}
    assert {(row["time_kind"], row["timestamp"]) for row in grouped[2]} == {("last_accessed", ACCESSED_ISO)}
    assert {(row["time_kind"], row["timestamp"]) for row in grouped[3]} == {
        ("last_accessed", ACCESSED_ISO),
        ("last_modified", MODIFIED_ISO),
        ("expiration", EXPIRES_ISO),
    }
    assert [(row["name"], row["use_count"]) for row in (grouped[1][0], grouped[3][0])] == [("default", 5), ("named-bucket", 1)]


def test_the_storage_key_is_split_into_the_origin_and_the_top_level_site(tmp_path: Path, chrome: Path) -> None:
    _quota_manager(chrome)

    _, rows = _run(tmp_path, chrome)

    grouped = _by_bucket(rows)
    assert (grouped[1][0]["storage_key"], grouped[1][0]["origin"], grouped[1][0]["top_level_site"]) == (
        "https://example.com/",
        "https://example.com/",
        None,
    )
    assert (grouped[2][0]["origin"], grouped[2][0]["top_level_site"]) == ("https://embedded.example", "https://top.example")


def test_a_bucket_folder_is_present_only_when_its_directory_is_in_the_artifact(tmp_path: Path, chrome: Path) -> None:
    _quota_manager(chrome)
    (_web_storage(chrome) / "2").mkdir()

    _, rows = _run(tmp_path, chrome)

    assert {bucket: group[0]["folder_present"] for bucket, group in _by_bucket(rows).items()} == {1: 0, 2: 1, 3: 0}


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need a privilege on Windows")
def test_a_bucket_folder_that_is_a_link_out_of_the_artifact_is_not_present(tmp_path: Path, chrome: Path) -> None:
    _quota_manager(chrome)
    outside = tmp_path / "somewhere-else"
    outside.mkdir()
    (_web_storage(chrome) / "1").symlink_to(outside, target_is_directory=True)

    _, rows = _run(tmp_path, chrome)

    assert _by_bucket(rows)[1][0]["folder_present"] == 0


def test_a_database_without_the_buckets_table_has_no_rows_and_a_warning(tmp_path: Path, chrome: Path) -> None:
    with closing(fx.connect(_web_storage(chrome) / "QuotaManager")) as db:
        db.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")
        db.commit()

    context, rows = _run(tmp_path, chrome)

    assert rows == []
    assert any(warning.startswith("W_BROWSER_TABLE_ABSENT") and "table=buckets" in warning for warning in context.warnings)


def test_a_column_the_catalog_does_not_declare_is_kept_in_details_and_reported(tmp_path: Path, chrome: Path) -> None:
    _quota_manager(chrome, rows=())
    with closing(sqlite3.connect(_web_storage(chrome) / "QuotaManager")) as db:
        db.execute("ALTER TABLE buckets ADD COLUMN extra INTEGER")
        db.execute("INSERT INTO buckets VALUES (1, 'https://example.com/', 'example.com', 'default', 1, ?, ?, 0, 0, 0, 0, 7)", (ACCESSED, MODIFIED))
        db.commit()

    context, rows = _run(tmp_path, chrome)

    assert rows[0]["details"]["undeclared_columns"] == {"extra": 7}
    assert any(warning.startswith("W_BROWSER_UNDECLARED_COLUMN") for warning in context.warnings)
