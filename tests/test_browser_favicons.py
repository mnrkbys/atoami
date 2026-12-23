# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Shortcuts, Top Sites and Favicons through the browser runners (BRW-034; docs/design/14-quality-and-ops.md 14.27).

The files are written by tests/fixtures/browser/favicon_files.py; the Firefox tab's typed value, form data and session storage
are covered with the other session cases in tests/test_browser_runner.py.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import load_catalog
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import favicon_files as ff
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CHROME = f"alice/{fx.CHROME_ROOT}"
FIREFOX = f"alice/{fx.FIREFOX_ROOT}/Profiles/abcd.default"


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=tmp_path / "out"
    )
    runner = BrowserChildTableRunner() if load_catalog().get(capability).multi_time else BrowserRunner()  # type: ignore[union-attr]
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


@pytest.fixture
def firefox(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.firefox_profile(root / FIREFOX)
    return root


def _default(root: Path) -> Path:
    return root / CHROME / "Default"


@pytest.mark.parametrize("version", [1, 2])
def test_a_shortcut_is_the_typed_text_and_the_chosen_url(tmp_path: Path, chrome: Path, version: int) -> None:
    ff.chromium_shortcuts(_default(chrome) / "Shortcuts", version=version)

    context, rows = _run(tmp_path, chrome, "chromium_shortcuts")

    assert _codes(context) == []
    by_id = {row["shortcut_id"]: row for row in rows}
    first = by_id["guid-1"]
    assert (first["text"], first["url"], first["number_of_hits"], first["transition"], first["type"]) == ("exa", "https://example.test/a", 3, 1, 0)
    assert (first["last_access_time"], first["last_access_time_unix_ms"]) == (fx.WEBKIT_TRAP_ISO, fx.WEBKIT_TRAP_UNIX_MS)
    assert first["document_type"] == (0 if version >= 2 else None)
    assert (first["db_version"], first["row_id"] is not None) == (str(version), True)
    # 0 is no time.
    assert (by_id["guid-2"]["last_access_time"], by_id["guid-2"]["keyword"]) == (None, "search.test")


def test_top_sites_read_top_sites_and_a_version_3_file_is_no_fault(tmp_path: Path, chrome: Path) -> None:
    ff.chromium_top_sites(_default(chrome) / "Top Sites", version=5)

    context, rows = _run(tmp_path, chrome, "chromium_top_sites")

    assert _codes(context) == []
    assert {(row["url"], row["url_rank"], row["title"]) for row in rows} == {
        ("https://example.test/top-a", 0, "Top A"),
        ("https://example.test/top-b", 1, "Top B"),
    }

    ff.chromium_top_sites(_default(chrome) / "Top Sites", version=3)

    context, rows = _run(tmp_path / "v3", chrome, "chromium_top_sites")

    # The table of version 3 is thumbnails, which chromium_top_sites_thumbnails reads (BRW-075).
    assert rows == []
    assert _codes(context) == []


@pytest.mark.parametrize("version", [8, 9])
def test_a_favicon_mapping_joins_its_icon_and_keeps_a_page_without_one(tmp_path: Path, chrome: Path, version: int) -> None:
    ff.chromium_favicons(_default(chrome) / "Favicons", version=version)

    context, rows = _run(tmp_path, chrome, "chromium_favicons")

    assert _codes(context) == []
    by_page = {row["page_url"]: row for row in rows}
    assert len(rows) == 5
    assert (by_page["https://example.test/a"]["icon_url"], by_page["https://example.test/a"]["icon_type"]) == ("https://cdn.test/a.ico", 1)
    assert by_page["https://example.test/a2"]["icon_id"] == by_page["https://example.test/a"]["icon_id"] == 1
    assert (by_page["https://example.test/b"]["icon_url"], by_page["https://example.test/b"]["icon_type"]) == ("https://cdn.test/b.png", 2)
    assert (by_page["https://example.test/missing"]["icon_id"], by_page["https://example.test/missing"]["icon_url"]) == (99, None)
    assert (by_page["https://example.test/unmapped"]["icon_id"], by_page["https://example.test/unmapped"]["icon_url"]) == (None, None)
    assert {row["page_url_type"] for row in rows} == ({0} if version >= 9 else {None})
    assert {row["mapping_id"] for row in rows} == {1, 2, 3, 4, 5}


def test_a_visit_bitmap_has_its_updated_time_and_an_on_demand_bitmap_its_requested_time(tmp_path: Path, chrome: Path) -> None:
    ff.chromium_favicons(_default(chrome) / "Favicons")

    context, rows = _run(tmp_path, chrome, "chromium_favicon_bitmaps")

    assert _codes(context) == []
    by_bitmap: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_bitmap.setdefault(row["bitmap_id"], []).append(row)
    assert set(by_bitmap) == {1, 2, 3, 4}
    assert [(row["time_kind"], row["timestamp"]) for row in by_bitmap[1]] == [("last_updated", fx.WEBKIT_TRAP_ISO)]
    assert [row["time_kind"] for row in by_bitmap[2]] == ["last_updated"]
    assert [row["time_kind"] for row in by_bitmap[3]] == ["last_requested"]
    # An expired ON_VISIT bitmap (both 0) is a parent with no child.
    assert [(row["time_kind"], row["timestamp"]) for row in by_bitmap[4]] == [(None, None)]
    first = by_bitmap[1][0]
    assert (first["icon_url"], first["icon_type"], first["width"], first["height"]) == ("https://cdn.test/a.ico", 1, 16, 16)
    assert first["image_data"] == ff.PNG.hex()
    assert by_bitmap[2][0]["image_data"] == (ff.PNG + b"\x01").hex()


@pytest.mark.parametrize("current", [True, False])
def test_firefox_favicons_number_a_without_rowid_table_from_0_in_primary_key_order(tmp_path: Path, firefox: Path, current: bool) -> None:
    ff.firefox_favicons(firefox / FIREFOX / "favicons.sqlite", current=current)

    context, rows = _run(tmp_path, firefox, "firefox_favicons")

    assert _codes(context) == []
    assert [(row["row_id"], row["page_id"], row["icon_id"]) for row in sorted(rows, key=lambda row: row["row_id"])] == [
        (0, 1, 1),
        (1, 1, 2),
        (2, 2, 1),
    ]
    first = next(row for row in rows if row["row_id"] == 0)
    assert (first["page_url"], first["icon_url"]) == ("https://example.test/ff-a", "https://cdn.test/f.ico")
    assert first["expire_ms"] == ("2023-11-14T22:13:20.001000Z" if current else None)


@pytest.mark.parametrize("current", [True, False])
def test_a_firefox_icon_keeps_its_image_and_the_svg_width(tmp_path: Path, firefox: Path, current: bool) -> None:
    ff.firefox_favicons(firefox / FIREFOX / "favicons.sqlite", current=current)

    context, rows = _run(tmp_path, firefox, "firefox_favicon_icons")

    assert _codes(context) == []
    by_id = {row["icon_id"]: row for row in rows}
    assert (by_id[1]["data"], by_id[1]["width"], by_id[1]["root"], by_id[1]["flags"]) == (ff.PNG.hex(), 16, 0, 1 if current else None)
    assert (by_id[1]["expire_ms"], by_id[1]["expire_ms_unix_ms"]) == ("2023-11-14T22:13:20.123000Z", 1_700_000_000_123)
    assert (by_id[2]["width"], by_id[2]["data"], by_id[2]["expire_ms"]) == (65535, None, None)
