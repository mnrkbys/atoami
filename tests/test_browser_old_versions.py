# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The older layouts of Top Sites and Firefox's permissions, downloads and logins through the browser runners (BRW-075; ADR-0159).

The files are written by tests/fixtures/browser/old_version_files.py from the browsers' own table definitions.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import load_catalog
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import old_version_files as ov
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CHROME = f"alice/{fx.CHROME_ROOT}"
FIREFOX = f"alice/{fx.FIREFOX_ROOT}/Profiles/abcd.default"
WEBKIT_ISO_LATER = "2024-06-19T20:43:12.354559Z"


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


def _top_sites(root: Path) -> Path:
    return root / CHROME / "Default" / "Top Sites"


# ----------------------------------------------------------------------
# Top Sites: thumbnails
# ----------------------------------------------------------------------


def test_thumbnails_keep_every_column_and_both_times_of_a_version_3_file(tmp_path: Path, chrome: Path) -> None:
    ov.top_sites_v3(_top_sites(chrome), version=3)

    context, rows = _run(tmp_path, chrome, "chromium_top_sites_thumbnails")

    assert _codes(context) == []
    first = [row for row in rows if row["url"] == "https://example.test/a"]
    assert [(row["time_kind"], row["timestamp"]) for row in first] == [("last_updated", fx.WEBKIT_TRAP_ISO)]
    assert (first[0]["thumbnail"], first[0]["redirects"], first[0]["boring_score"]) == (
        ov.JPEG.hex(),
        "https://example.test/a0 https://example.test/a1",
        0.25,
    )
    assert (first[0]["url_rank"], first[0]["good_clipping"], first[0]["at_top"], first[0]["load_completed"]) == (0, 1, 1, 1)
    # A pinned row (rank -1) has both times; last_forced is a second later.
    pinned = {row["time_kind"]: row["timestamp"] for row in rows if row["url"] == "https://example.test/pinned"}
    assert pinned == {"last_updated": fx.WEBKIT_TRAP_ISO, "last_forced": WEBKIT_ISO_LATER}
    # 0 is no time, and a NULL thumbnail stays null.
    untimed = [row for row in rows if row["url"] == "https://example.test/none"]
    assert [(row["time_kind"], row["timestamp"], row["thumbnail"]) for row in untimed] == [(None, None, None)]


def test_a_version_2_file_has_no_last_forced(tmp_path: Path, chrome: Path) -> None:
    ov.top_sites_v3(_top_sites(chrome), version=2)

    context, rows = _run(tmp_path, chrome, "chromium_top_sites_thumbnails")

    assert _codes(context) == []
    assert {row["time_kind"] for row in rows} == {"last_updated", None}
    assert {row["db_version"] for row in rows} == {"2"}


def test_a_version_4_file_has_no_thumbnails_table_and_no_fault_either_way(tmp_path: Path, chrome: Path) -> None:
    ov.top_sites_v3(_top_sites(chrome), version=3)
    context, rows = _run(tmp_path / "old", chrome, "chromium_top_sites")
    assert (rows, _codes(context)) == ([], [])

    from tests.fixtures.browser import favicon_files as ff  # noqa: PLC0415

    ff.chromium_top_sites(_top_sites(chrome), version=4)
    context, rows = _run(tmp_path / "new", chrome, "chromium_top_sites_thumbnails")
    assert (rows, _codes(context)) == ([], [])


# ----------------------------------------------------------------------
# The moz_hosts table of permissions.sqlite
# ----------------------------------------------------------------------


def _hosts(tmp_path: Path, firefox: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    return _run(tmp_path, firefox, "firefox_host_permissions")


def test_a_version_1_file_has_four_columns_and_no_time(tmp_path: Path, firefox: Path) -> None:
    ov.hosts_table(firefox / FIREFOX / "permissions.sqlite", version=1)

    context, rows = _hosts(tmp_path, firefox)

    assert _codes(context) == []
    assert sorted((row["permission_id"], row["host"], row["type"], row["permission"]) for row in rows) == [
        (1, "old.test", "cookie", 1),
        (2, "other.test", "popup", 2),
    ]
    assert {(row["expire_type"], row["app_id"], row["is_in_browser_element"], row["time_kind"]) for row in rows} == {(None, None, None, None)}


def test_a_version_3_file_has_the_app_columns_but_no_modification_time(tmp_path: Path, firefox: Path) -> None:
    ov.hosts_table(firefox / FIREFOX / "permissions.sqlite", version=3)

    _, rows = _hosts(tmp_path, firefox)

    other = [row for row in rows if row["permission_id"] == 2]
    assert [(row["time_kind"], row["timestamp_unix_ms"]) for row in other] == [("expire_time", ov.UNIX_MS + 100_000)]
    assert (other[0]["app_id"], other[0]["is_in_browser_element"], other[0]["expire_type"]) == (7, 1, 1)
    # expireTime 0 is no time.
    assert [(row["time_kind"], row["timestamp"]) for row in rows if row["permission_id"] == 1] == [(None, None)]


@pytest.mark.parametrize("version", [4, 7])
def test_versions_4_and_7_keep_the_times_of_both_columns(tmp_path: Path, firefox: Path, version: int) -> None:
    ov.hosts_table(firefox / FIREFOX / "permissions.sqlite", version=version)

    context, rows = _hosts(tmp_path, firefox)

    assert _codes(context) == []
    other = {row["time_kind"]: row["timestamp_unix_ms"] for row in rows if row["permission_id"] == 2}
    assert other == {"expire_time": ov.UNIX_MS + 100_000, "modification_time": ov.UNIX_MS}
    assert {row["db_version"] for row in rows} == {str(version)}


def test_an_empty_moz_hosts_of_version_9_is_no_rows_and_no_fault(tmp_path: Path, firefox: Path) -> None:
    ov.hosts_table(firefox / FIREFOX / "permissions.sqlite", version=9)

    context, rows = _hosts(tmp_path, firefox)

    assert (rows, _codes(context)) == ([], [])


def test_a_file_without_moz_hosts_is_an_absent_table(tmp_path: Path, firefox: Path) -> None:
    ov.permissions_without_hosts(firefox / FIREFOX / "permissions.sqlite")

    context, rows = _hosts(tmp_path, firefox)

    assert (rows, _codes(context)) == ([], ["W_BROWSER_TABLE_ABSENT"])


@pytest.mark.parametrize("version", [1, 3, 4, 9])
@pytest.mark.parametrize("capability", ["firefox_permissions", "firefox_origin_interactions"])
def test_a_file_older_than_the_permission_tables_is_no_fault(tmp_path: Path, firefox: Path, capability: str, version: int) -> None:
    # moz_perms is from version 7 and moz_origin_interactions from version 13; an older file lacks them by its version.
    ov.hosts_table(firefox / FIREFOX / "permissions.sqlite", version=version)

    context, rows = _run(tmp_path, firefox, capability)

    assert (rows, _codes(context)) == ([], [])


def test_a_version_13_file_without_moz_origin_interactions_is_an_absent_table(tmp_path: Path, firefox: Path) -> None:
    path = ov.permissions_without_hosts(firefox / FIREFOX / "permissions.sqlite")
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 13")
        db.commit()

    context, rows = _run(tmp_path, firefox, "firefox_origin_interactions")

    assert (rows, _codes(context)) == ([], ["W_BROWSER_TABLE_ABSENT"])


# ----------------------------------------------------------------------
# downloads.sqlite
# ----------------------------------------------------------------------


def test_a_version_9_download_keeps_every_column_and_both_times(tmp_path: Path, firefox: Path) -> None:
    ov.downloads(firefox / FIREFOX / "downloads.sqlite", version=9)

    context, rows = _run(tmp_path, firefox, "firefox_legacy_downloads")

    assert _codes(context) == []
    first = {row["time_kind"]: row for row in rows if row["download_id"] == 1}
    assert set(first) == {"start_time", "end_time"}
    row = first["start_time"]
    assert (row["name"], row["source"], row["target"], row["state"], row["referrer"]) == (
        "file.zip",
        "https://example.test/file.zip",
        "file:///C:/Users/alice/file.zip",
        1,
        "https://example.test/",
    )
    assert (row["entity_id"], row["temp_path"], row["curr_bytes"], row["max_bytes"]) == ("etag-1", "C:\\Users\\alice\\file.zip.part", 100, 100)
    assert (row["mime_type"], row["preferred_application"], row["preferred_action"], row["auto_resume"], row["guid"]) == (
        "application/zip",
        "C:\\Tools\\unzip.exe",
        2,
        1,
        "guid-1",
    )
    assert (first["start_time"]["timestamp_unix_ms"], first["end_time"]["timestamp_unix_ms"]) == (1_700_000_000_123, 1_700_000_005_123)
    # endTime 0 is no time.
    assert [(r["time_kind"], r["timestamp"]) for r in rows if r["download_id"] == 2 and r["time_kind"] == "end_time"] == []


@pytest.mark.parametrize(
    ("version", "absent"), [(2, {"referrer", "entity_id", "temp_path", "curr_bytes", "mime_type", "auto_resume", "guid"}), (8, {"guid"})]
)
def test_a_column_a_version_lacks_is_null(tmp_path: Path, firefox: Path, version: int, absent: set[str]) -> None:
    ov.downloads(firefox / FIREFOX / "downloads.sqlite", version=version)

    context, rows = _run(tmp_path, firefox, "firefox_legacy_downloads")

    assert _codes(context) == []
    assert rows
    assert all(row[column] is None for row in rows for column in absent)
    assert {row["name"] for row in rows} == {"file.zip", "part.zip"}
    if version == 8:
        assert {row["auto_resume"] for row in rows if row["download_id"] == 1} == {1}


# ----------------------------------------------------------------------
# The disabledHosts array of logins.json
# ----------------------------------------------------------------------


def test_disabled_hosts_are_the_strings_of_the_array(tmp_path: Path, firefox: Path) -> None:
    ov.disabled_hosts_json(firefox / FIREFOX / "logins.json", ["https://never.test", 7, None, {"a": 1}, "https://also.test"])

    context, rows = _run(tmp_path, firefox, "firefox_disabled_hosts")

    assert _codes(context) == []
    assert sorted((row["row_id"], row["hostname"]) for row in rows) == [(0, "https://never.test"), (4, "https://also.test")]


def test_a_fractional_or_exponent_number_is_no_host_and_keeps_the_row_ids(tmp_path: Path, firefox: Path) -> None:
    # The JSON parser keeps the literal of such a number in a str subclass, which must not pass for a string.
    ov.disabled_hosts_json(firefox / FIREFOX / "logins.json", [1.25, 1e20, "https://valid.test", "1.25"])

    context, rows = _run(tmp_path, firefox, "firefox_disabled_hosts")

    assert _codes(context) == []
    assert sorted((row["row_id"], row["hostname"]) for row in rows) == [(2, "https://valid.test"), (3, "1.25")]


@pytest.mark.parametrize("hosts", [[], None])
def test_an_empty_array_and_a_missing_key_are_no_rows_and_no_fault(tmp_path: Path, firefox: Path, hosts: list[str] | None) -> None:
    ov.disabled_hosts_json(firefox / FIREFOX / "logins.json", hosts or [], key=hosts is not None)

    context, rows = _run(tmp_path, firefox, "firefox_disabled_hosts")

    assert (rows, _codes(context)) == ([], [])


@pytest.mark.parametrize("hosts", ["https://never.test", {"a": 1}, 3])
def test_a_value_that_is_no_array_is_an_invalid_json_file(tmp_path: Path, firefox: Path, hosts: object) -> None:
    ov.disabled_hosts_json(firefox / FIREFOX / "logins.json", hosts)

    context, rows = _run(tmp_path, firefox, "firefox_disabled_hosts")

    assert (rows, _codes(context)) == ([], ["W_BROWSER_JSON_INVALID"])


# ----------------------------------------------------------------------
# signons.sqlite
# ----------------------------------------------------------------------


def test_a_version_5_signons_file_gives_logins_disabled_hosts_and_deleted_logins(tmp_path: Path, firefox: Path) -> None:
    ov.signons(firefox / FIREFOX / "signons.sqlite", version=5)

    context, logins = _run(tmp_path / "a", firefox, "firefox_signons")
    assert _codes(context) == []
    by_kind = {row["time_kind"]: row for row in logins}
    assert set(by_kind) == {"time_created", "time_last_used"}
    login = by_kind["time_created"]
    assert (login["login_id"], login["hostname"], login["http_realm"], login["form_submit_url"], login["times_used"]) == (
        1,
        "https://example.test",
        None,
        "https://example.test",
        3,
    )
    # The ciphertext is kept as written and nothing is decrypted.
    assert (login["encrypted_username"], login["encrypted_password"], login["guid"], login["enc_type"]) == ("MDIE-user", "MDIE-pass", "{guid-1}", 1)
    assert not any(column.startswith("decrypted_") for column in login)
    assert (by_kind["time_created"]["timestamp_unix_ms"], by_kind["time_last_used"]["timestamp_unix_ms"]) == (ov.UNIX_MS, ov.UNIX_MS + 1000)

    context, hosts = _run(tmp_path / "b", firefox, "firefox_signons_disabled_hosts")
    assert (_codes(context), [(row["host_id"], row["hostname"]) for row in hosts]) == ([], [(1, "https://never.test")])

    context, deleted = _run(tmp_path / "c", firefox, "firefox_signons_deleted_logins")
    assert _codes(context) == []
    assert sorted((row["deleted_id"], row["guid"], row["time_deleted_unix_ms"]) for row in deleted) == [
        (1, "{guid-gone}", ov.UNIX_MS + 2000),
        (2, "{guid-untimed}", None),
    ]


def test_a_version_4_signons_file_has_no_deleted_logins_table_and_no_fault(tmp_path: Path, firefox: Path) -> None:
    ov.signons(firefox / FIREFOX / "signons.sqlite", version=4)

    context, rows = _run(tmp_path, firefox, "firefox_signons_deleted_logins")

    assert (rows, _codes(context)) == ([], [])


def test_a_version_1_signons_file_has_no_guid_type_or_times(tmp_path: Path, firefox: Path) -> None:
    ov.signons(firefox / FIREFOX / "signons.sqlite", version=1)

    context, rows = _run(tmp_path, firefox, "firefox_signons")

    assert _codes(context) == []
    assert len(rows) == 1
    assert (rows[0]["guid"], rows[0]["enc_type"], rows[0]["times_used"], rows[0]["time_kind"]) == (None, None, None, None)
    assert rows[0]["encrypted_password"] == "MDIE-pass"  # noqa: S105 -- a made-up ciphertext


def test_a_secrets_run_does_not_decrypt_signons() -> None:
    from atoami.core.browser_decryption import DECRYPTING_CAPABILITIES  # noqa: PLC0415

    assert "firefox_signons" not in DECRYPTING_CAPABILITIES
    assert "firefox_disabled_hosts" not in DECRYPTING_CAPABILITIES


# --- firefox_cookies: expiry is seconds before cookies.sqlite version 16 and milliseconds from it on ------------------------


@pytest.mark.parametrize(
    ("user_version", "expiry"),
    [(9, 1700000000), (15, 1700000000), (16, 1700000000123), (17, 1700000000123)],
)
def test_a_firefox_cookie_expiry_is_read_in_the_unit_of_its_schema_version(tmp_path: Path, user_version: int, expiry: int) -> None:
    artifact = tmp_path / "artifact"
    profile = fx.firefox_profile(artifact / "alice" / fx.FIREFOX_ROOT / "Profiles" / "abcd.default")
    fx.firefox_cookies(profile / "cookies.sqlite", user_version=user_version, expiry=expiry)

    _, rows = _run(tmp_path, artifact, "firefox_cookies")

    expiry_text = next(row["timestamp"] for row in rows if row["time_kind"] == "expiry")
    assert expiry_text == ("2023-11-14T22:13:20.123000Z" if user_version >= 16 else "2023-11-14T22:13:20.000000Z")


def test_the_firefox_cookie_expiry_declares_the_version_that_changed_its_unit() -> None:
    column = next(column for column in load_catalog().get("firefox_cookies").columns if column.name == "expiry")  # type: ignore[union-attr]
    assert (column.time, column.time_before) == ("unix_ms", (16, "unix_s"))
