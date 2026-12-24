# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Chromium caches kept outside the profile: the local profiles (BRW-069; ADR-0146).

Every tree is synthetic. The HTTP caches are written by tests/fixtures/browser/blockfile_files.py and simple_files.py.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import load_catalog
from atoami.runners.browser.profiles import find_profiles
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import blockfile_files as bf
from tests.fixtures.browser import simple_files as sf
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

KEY = b"1/0/https://a.test/index.html"
SCRIPT_KEY = b"_keyhttps://a.test/app.js \nhttps://a.test"


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=tmp_path / "out"
    )
    runner = BrowserChildTableRunner() if load_catalog().get(capability).multi_time else BrowserRunner()  # type: ignore[union-attr]
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _profiles(root: Path) -> set[tuple[str, str | None, str, str, bool]]:
    """``(engine, browser, profile, root directory name, local)`` of every profile found."""
    return {(p.engine, p.browser, p.name, p.root.name, p.local) for p in find_profiles(root)}


def _blockfile(directory: Path, url: bytes = KEY) -> None:
    cache = bf.Cache(version=0x20001)
    cache.link(0, cache.add_entry(url))
    cache.write(directory)


def _simple(directory: Path, key: bytes = KEY) -> None:
    sf.write(directory, {sf.name(0xAB): sf.entry_file(key, b"info", b"body")}, real_index=sf.index_file({0xAB: 13363303400000000}))


def _code_cache(directory: Path) -> None:
    head = (13363303391999999).to_bytes(8, "little", signed=True) + (4).to_bytes(4, "little")
    sf.write(directory, {sf.name(0xCD): sf.entry_file(SCRIPT_KEY, head + b"code")}, real_index=sf.index_file({0xCD: 13363303400000000}, version=8))


def _urls(rows: list[dict[str, Any]]) -> set[str | None]:
    return {row["url"] for row in rows if row["url"]}


@pytest.fixture
def artifact(tmp_path: Path) -> Path:
    return tmp_path / "artifact"


# ----------------------------------------------------------------------
# Linux
# ----------------------------------------------------------------------


def test_a_linux_cache_below_the_cache_home_is_the_local_profile_of_its_profile(artifact: Path) -> None:
    home = artifact / "alice"
    fx.chromium_profile(home / ".config/google-chrome/Default")
    fx.write_text(home / ".config/google-chrome/Local State")
    _simple(home / ".cache/google-chrome/Default/Cache/Cache_Data")
    _code_cache(home / ".cache/google-chrome/Default/Code Cache/js")

    # The local profile is named like the profile it belongs to, and its root is the cache location.
    assert _profiles(artifact) == {
        ("chromium", "chrome", "Default", "google-chrome", False),
        ("chromium", "chrome", "Default", "google-chrome", True),
    }
    roots = {(p.local, p.root.relative_to(artifact).as_posix()) for p in find_profiles(artifact)}
    assert roots == {(False, "alice/.config/google-chrome"), (True, "alice/.cache/google-chrome")}


@pytest.mark.parametrize(
    ("location", "browser"),
    [
        (".cache/google-chrome", "chrome"),
        (".var/app/com.google.Chrome/cache/google-chrome", "chrome"),
        (".cache/chromium", "chromium"),
        ("snap/chromium/common/.cache/chromium", "chromium"),
        (".var/app/org.chromium.Chromium/cache/chromium", "chromium"),
        (".cache/microsoft-edge", "edge"),
        (".var/app/com.microsoft.Edge/cache/microsoft-edge", "edge"),
        (".cache/BraveSoftware/Brave-Browser", "brave"),
        (".var/app/com.brave.Browser/cache/BraveSoftware/Brave-Browser", "brave"),
        (".cache/vivaldi", "vivaldi"),
        (".cache/opera", "opera"),
    ],
)
def test_every_listed_linux_location_names_its_browser(tmp_path: Path, artifact: Path, location: str, browser: str) -> None:
    _simple(artifact / "alice" / location / "Default/Cache/Cache_Data")
    _code_cache(artifact / "alice" / location / "Default/Code Cache/js")

    # The profile has no profile of its own here: the local cache is still found, and names the profile it would belong to.
    assert {(name, b, local) for _, b, name, _, local in _profiles(artifact)} == {("Default", browser, True)}
    _, cache = _run(tmp_path / "cache", artifact, "chromium_cache")
    _, code = _run(tmp_path / "code", artifact, "chromium_code_cache")
    assert {(row["browser"], row["profile"]) for row in cache + code} == {(browser, "Default")}
    assert "https://a.test/index.html" in _urls(cache)
    assert "https://a.test/app.js" in _urls(code)


def test_the_cache_of_a_linux_profile_gives_rows_through_both_capabilities(tmp_path: Path, artifact: Path) -> None:
    home = artifact / "alice"
    fx.chromium_profile(home / ".config/google-chrome/Default")
    fx.write_text(home / ".config/google-chrome/Local State")
    _simple(home / ".cache/google-chrome/Default/Cache/Cache_Data")

    context, rows = _run(tmp_path, artifact, "chromium_cache")

    assert context.warnings == []
    assert {(row["browser"], row["profile"], row["source_file"]) for row in rows} == {
        ("chrome", "Default", "alice/.cache/google-chrome/Default/Cache/Cache_Data/index")
    }


# ----------------------------------------------------------------------
# Opera on Windows
# ----------------------------------------------------------------------


def test_operas_current_layout_keeps_the_cache_below_default(tmp_path: Path, artifact: Path) -> None:
    roaming = artifact / "alice/AppData/Roaming/Opera Software/Opera Stable"
    fx.chromium_profile(roaming / "Default")
    fx.write_text(roaming / "Local State")
    _blockfile(artifact / "alice/AppData/Local/Opera Software/Opera Stable/Default/Cache/Cache_Data")

    assert _profiles(artifact) == {
        ("chromium", "opera", "Default", "Opera Stable", False),
        ("chromium", "opera", "Default", "Opera Stable", True),
    }
    _, rows = _run(tmp_path, artifact, "chromium_cache")
    assert {(row["browser"], row["profile"]) for row in rows} == {("opera", "Default")}
    assert "https://a.test/index.html" in _urls(rows)


def test_operas_older_layout_is_a_local_profile_named_by_its_directory(tmp_path: Path, artifact: Path) -> None:
    roaming = artifact / "alice/AppData/Roaming/Opera Software/Opera Stable"
    fx.chromium_profile(roaming)
    fx.write_text(roaming / "Local State")
    _blockfile(artifact / "alice/AppData/Local/Opera Software/Opera Stable/Cache")

    assert _profiles(artifact) == {
        ("chromium", "opera", "Opera Stable", "Opera Stable", False),
        ("chromium", "opera", "Opera Stable", "Opera Stable", True),
    }
    _, rows = _run(tmp_path, artifact, "chromium_cache")
    assert {(row["browser"], row["profile"]) for row in rows} == {("opera", "Opera Stable")}


def test_opera_gx_has_its_own_local_location(artifact: Path) -> None:
    _blockfile(artifact / "alice/AppData/Local/Opera Software/Opera GX Stable/Cache")

    assert _profiles(artifact) == {("chromium", "opera_gx", "Opera GX Stable", "Opera GX Stable", True)}


# ----------------------------------------------------------------------
# What a local profile is not
# ----------------------------------------------------------------------


def test_a_cache_outside_the_local_locations_is_no_profile(artifact: Path) -> None:
    fx.chromium_tree(artifact)
    _blockfile(artifact / "alice/Documents/stray/Cache")
    _blockfile(artifact / "alice/AppData/Local/Google/Chrome/User Data/Default/GPUCache/Cache")
    _simple(artifact / "alice/.cache/not-a-browser/Default/Cache/Cache_Data")
    _code_cache(artifact / "alice/Downloads/Code Cache/js")

    assert {(p.browser, p.name, p.local) for p in find_profiles(artifact)} == {("chrome", "Default", False)}


def test_only_the_cache_capabilities_read_a_local_profile(tmp_path: Path, artifact: Path) -> None:
    home = artifact / "alice"
    fx.chromium_profile(home / ".config/google-chrome/Default")
    fx.write_text(home / ".config/google-chrome/Local State")
    local = home / ".cache/google-chrome/Default"
    _simple(local / "Cache/Cache_Data")
    # Files the profile alone keeps: were they here, they would not be read.
    fx.chromium_history(local / "History")
    fx.chromium_cookies(local / "Network" / "Cookies")
    fx.chromium_web_data(local / "Web Data")
    fx.write_text(local / "Bookmarks", "{}")

    _, visits = _run(tmp_path / "visits", artifact, "chromium_visits")
    _, cookies = _run(tmp_path / "cookies", artifact, "chromium_cookies")
    _, bookmarks = _run(tmp_path / "bookmarks", artifact, "chromium_bookmarks")
    _, profiles = _run(tmp_path / "profiles", artifact, "chromium_profiles")

    assert [row for row in visits + cookies + bookmarks if row["source_file"].startswith("alice/.cache")] == []
    assert [row for row in profiles if "/.cache/" in row.get("source_file", "")] == []


def test_the_profiles_of_a_windows_chrome_are_unchanged(tmp_path: Path, artifact: Path) -> None:
    fx.chromium_tree(artifact, profiles=("Default", "Profile 1"))
    _blockfile(artifact / "alice" / fx.CHROME_ROOT / "Default/Cache/Cache_Data")

    assert _profiles(artifact) == {
        ("chromium", "chrome", "Default", "User Data", False),
        ("chromium", "chrome", "Profile 1", "User Data", False),
    }
    _, rows = _run(tmp_path, artifact, "chromium_cache")
    assert {(row["browser"], row["profile"]) for row in rows} == {("chrome", "Default")}


@pytest.mark.parametrize("name", ["Cache", "Code Cache"])
def test_a_cache_directory_at_the_top_of_the_artifact_is_ignored(tmp_path: Path, artifact: Path, name: str) -> None:
    fx.chromium_tree(artifact)
    _blockfile(artifact / name)

    assert {(p.browser, p.name, p.local) for p in find_profiles(artifact)} == {("chrome", "Default", False)}
    _, rows = _run(tmp_path, artifact, "chromium_visits")
    assert {row["profile"] for row in rows} == {"Default"}


def test_a_cache_directory_directly_below_a_user_is_ignored(artifact: Path) -> None:
    fx.chromium_tree(artifact)
    _blockfile(artifact / "alice" / "Cache")

    assert {(p.browser, p.name, p.local) for p in find_profiles(artifact)} == {("chrome", "Default", False)}
