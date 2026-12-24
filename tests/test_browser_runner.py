# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""BrowserRunner and BrowserChildTableRunner on the SQLite capabilities (BRW-003 to BRW-008, BRW-010, BRW-012; docs/design/14-quality-and-ops.md 14.27).

The files are made up by ``tests/fixtures/browser/synthetic.py``; no value comes from a real user.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser import browser as browser_module
from atoami.runners.browser import json_files as json_module
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import load_catalog
from atoami.runners.browser.convert import convert_time
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import synthetic as fx


def _context(tmp_path: Path, capability: str) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="browser-001",
        artifact_type=ArtifactType.BROWSER_DIR,
        capability=capability,
        output_dir=tmp_path / "out",
    )


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = _context(tmp_path, capability)
    spec = load_catalog().get(capability)
    assert spec is not None
    runner = BrowserChildTableRunner() if spec.multi_time else BrowserRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    rows = json.loads(json_path.read_text(encoding="utf-8"))
    return context, rows


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


def _details(row: dict[str, Any]) -> dict[str, Any]:
    return row.get("details") or {}


def _digests(root: Path) -> dict[str, str]:
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(root.rglob("*")) if path.is_file()}


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    """A ``browser_dir`` with Chrome (a ``Local State`` and the profile ``Default``) of the user ``alice``."""
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


# ----------------------------------------------------------------------
# BRW-003: times
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "form", "iso", "unix_ms"),
    [
        (fx.WEBKIT_TRAP, "webkit_us", fx.WEBKIT_TRAP_ISO, fx.WEBKIT_TRAP_UNIX_MS),
        (str(fx.WEBKIT_TRAP), "webkit_us", fx.WEBKIT_TRAP_ISO, fx.WEBKIT_TRAP_UNIX_MS),
        (fx.WEBKIT_TRAP.to_bytes(8, "big").hex(), "webkit_us", None, None),
        (11_644_473_600_000_000, "webkit_us", "1970-01-01T00:00:00.000000Z", 0),
        (fx.WEBKIT_TRAP // 1000, "webkit_ms", "2024-06-19T20:43:11.354000Z", fx.WEBKIT_TRAP_UNIX_MS),
        (str(fx.WEBKIT_TRAP // 1000), "webkit_ms", "2024-06-19T20:43:11.354000Z", fx.WEBKIT_TRAP_UNIX_MS),
        (11_644_473_600_000, "webkit_ms", "1970-01-01T00:00:00.000000Z", 0),
        (fx.PRTIME_SAMPLE, "unix_us", "2023-11-14T22:13:20.123456Z", 1_700_000_000_123),
        (1_700_000_000_123, "unix_ms", "2023-11-14T22:13:20.123000Z", 1_700_000_000_123),
        (1_700_000_000, "unix_s", "2023-11-14T22:13:20.000000Z", 1_700_000_000_000),
        ("1718829478.123", "unix_s", "2024-06-19T20:37:58.123000Z", 1_718_829_478_123),
        (1718829478.1234567, "unix_s", "2024-06-19T20:37:58.123456Z", 1_718_829_478_123),
    ],
)
def test_a_time_is_converted_with_integers(value: object, form: str, iso: str | None, unix_ms: int | None) -> None:
    instant, unconvertible = convert_time(value, form)

    if iso is None:
        assert (instant, unconvertible) == (None, True)
    else:
        assert (instant.text, instant.unix_ms, unconvertible) == (iso, unix_ms, False)  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("value", "form", "unconvertible"),
    [
        (0, "webkit_us", False),
        (0, "webkit_ms", False),
        (-1, "webkit_ms", True),
        (-1, "unix_ms", True),
        (10**20, "unix_s", True),
        (2**62, "webkit_us", True),
        (1.5, "unix_ms", True),
        ("abc", "unix_us", True),
    ],
)
def test_a_missing_or_impossible_time_is_null(value: object, form: str, unconvertible: bool) -> None:  # noqa: FBT001
    assert convert_time(value, form) == (None, unconvertible)


def test_a_float_trap_value_is_exact_in_the_stored_row(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_visits")

    first = next(row for row in rows if row["visit_id"] == 1)
    assert (first["visit_time"], first["visit_time_unix_ms"]) == (fx.WEBKIT_TRAP_ISO, fx.WEBKIT_TRAP_UNIX_MS)


def test_a_zero_time_is_null_and_a_row_without_one_is_kept(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_visits")

    orphan = next(row for row in rows if row["visit_id"] == 4)
    assert (orphan["visit_time"], orphan["visit_time_unix_ms"]) == (None, None)
    assert not _details(orphan)


def test_an_impossible_time_is_null_and_its_value_is_kept(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    with closing(sqlite3.connect(base / "Default" / "History")) as db:
        db.execute("UPDATE visits SET visit_time = -5 WHERE id = 2")
        db.execute("UPDATE visits SET visit_time = 9223372036854775807 WHERE id = 3")
        db.commit()

    _, rows = _run(tmp_path, root, "chromium_visits")

    by_id = {row["visit_id"]: row for row in rows}
    assert by_id[2]["visit_time"] is None
    assert _details(by_id[2])["unconvertible_times"] == {"visit_time": -5}
    assert _details(by_id[3])["unconvertible_times"] == {"visit_time": 9223372036854775807}


# ----------------------------------------------------------------------
# BRW-004: values
# ----------------------------------------------------------------------


def test_text_integer_and_blob_values_are_converted(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_cookies")

    cookie = next(row for row in rows if row["name"] == "c0" and row["time_kind"] == "creation_utc")
    assert cookie["host_key"] == ".example.test"
    assert cookie["value"] == ""
    assert cookie["encrypted_value"] == "763130aabbcc"
    assert (cookie["is_secure"], cookie["is_httponly"]) == (1, 1)
    assert cookie["timestamp"] == fx.WEBKIT_TRAP_ISO
    # The cookie has no expiry (0) and no update (0): those are no child rows.
    assert {row["time_kind"] for row in rows if row["name"] == "c0"} == {"creation_utc", "last_access_utc"}


def test_a_text_that_is_not_utf8_is_null_and_its_bytes_are_kept(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    with closing(sqlite3.connect(base / "Default" / "History")) as db:
        db.execute("UPDATE urls SET title = CAST(x'ff fe41' AS TEXT) WHERE id = 1".replace("ff fe", "fffe"))
        db.commit()

    _, rows = _run(tmp_path, root, "chromium_urls")

    first = next(row for row in rows if row["url_id"] == 1)
    assert first["title"] is None
    assert _details(first)["undecodable_columns"] == {"title": "fffe41"}


def test_a_real_value_is_a_real_and_a_declared_blob_is_hexadecimal(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    with closing(sqlite3.connect(base / "Default" / "Login Data")) as db:
        db.execute("UPDATE logins SET password_value = x'0a0b' WHERE id = 1")
        db.commit()

    _, rows = _run(tmp_path, root, "chromium_logins")

    login = next(row for row in rows if row["login_id"] == 1 and row["time_kind"] == "date_created")
    assert login["password_value"] == "0a0b"  # noqa: S105 -- hexadecimal of a made-up blob
    assert login["username_value"] == "user-a"


# ----------------------------------------------------------------------
# BRW-005: differences from the catalog
# ----------------------------------------------------------------------


def test_a_column_the_catalog_does_not_know_goes_to_details_with_a_warning(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    fx.chromium_history(base / "Default" / "History", extra_visit_column=True)

    context, rows = _run(tmp_path, root, "chromium_visits")

    assert _details(next(row for row in rows if row["visit_id"] == 1))["undeclared_columns"] == {"note": "n"}
    assert any(w.startswith("W_BROWSER_UNDECLARED_COLUMN") and "reason=column=note" in w for w in context.warnings)


def test_a_column_missing_from_the_table_is_null(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_visits")

    # The synthetic table has no ``opener_visit`` or ``app_id``, which the catalog declares.
    assert all(row["opener_visit"] is None and row["app_id"] is None for row in rows)


def test_a_value_of_another_storage_class_is_null_and_kept(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    with closing(sqlite3.connect(base / "Default" / "History")) as db:
        db.execute("UPDATE visits SET transition = 'typed' WHERE id = 1")
        db.commit()

    context, rows = _run(tmp_path, root, "chromium_visits")

    first = next(row for row in rows if row["visit_id"] == 1)
    assert first["transition"] is None
    assert _details(first)["mismatched_columns"] == {"transition": "typed"}
    assert any(w.startswith("W_BROWSER_VALUE_TYPE_MISMATCH") and "reason=column=transition" in w for w in context.warnings)


def test_a_table_the_database_lacks_gives_no_rows_and_a_warning(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    with closing(sqlite3.connect(base / "Default" / "History")) as db:
        db.execute("DROP TABLE keyword_search_terms")
        db.commit()

    context, rows = _run(tmp_path, root, "chromium_search_terms")

    assert rows == []
    assert any(w.startswith("W_BROWSER_TABLE_ABSENT") and "table=keyword_search_terms" in w for w in context.warnings)


def test_a_file_the_profile_does_not_have_gives_no_rows_and_no_warning(tmp_path: Path, chrome: Path) -> None:
    (chrome / "alice" / fx.CHROME_ROOT / "Default" / "Web Data").unlink()

    context, rows = _run(tmp_path, chrome, "chromium_autofill")

    assert rows == []
    assert context.warnings == []


def test_a_joined_table_the_database_lacks_leaves_its_columns_null(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    with closing(sqlite3.connect(base / "Default" / "History")) as db:
        db.execute("DROP TABLE visit_source")
        db.commit()

    context, rows = _run(tmp_path, root, "chromium_visits")

    assert rows
    assert all(row["visit_source"] is None for row in rows)
    assert context.warnings == []


# ----------------------------------------------------------------------
# BRW-006: reading a SQLite file
# ----------------------------------------------------------------------


def _big_history(path: Path, rows: int = 3000) -> Path:
    fx.chromium_history(path, visits=rows)
    return path


def test_a_wal_is_read_for_its_committed_transactions_only(tmp_path: Path) -> None:
    source = tmp_path / "source" / "History"
    fx.chromium_history(source, visits=3)
    live = sqlite3.connect(source, isolation_level=None)
    live.execute("PRAGMA journal_mode = WAL")
    live.execute("PRAGMA wal_autocheckpoint = 0")
    live.execute("INSERT INTO visits (id, url, visit_time, transition) VALUES (100, 1, ?, 0)", (fx.WEBKIT_TRAP,))
    live.execute("PRAGMA cache_size = 1")
    live.execute("BEGIN")
    for number in range(2000):
        live.execute("INSERT INTO visits (id, url, visit_time, transition) VALUES (?, 1, 1, 0)", (1000 + number,))
    root = tmp_path / "artifact"
    profile = fx.chromium_profile(root / "alice" / fx.CHROME_ROOT / "Default")
    fx.write_text(root / "alice" / fx.CHROME_ROOT / "Local State")
    fx.copy_with_sidecars(source, profile / "History")
    live.close()
    before = _digests(root)
    assert (profile / "History-wal").stat().st_size > 0

    _, rows = _run(tmp_path, root, "chromium_visits")

    ids = {row["visit_id"] for row in rows}
    assert 100 in ids
    assert not any(identifier >= 1000 for identifier in ids)
    assert _digests(root) == before
    assert not list(root.rglob("*-shm"))
    assert not (tmp_path / "out" / "chromium_visits" / "_tmp").exists()


def test_a_hot_journal_is_rolled_back_in_the_copy(tmp_path: Path) -> None:
    source = tmp_path / "source" / "History"
    fx.chromium_history(source, visits=3)
    root = tmp_path / "artifact"
    profile = fx.chromium_profile(root / "alice" / fx.CHROME_ROOT / "Default")
    fx.write_text(root / "alice" / fx.CHROME_ROOT / "Local State")
    with fx.open_transaction(source, mode="DELETE") as live:
        for number in range(2000):
            live.execute("INSERT INTO visits (id, url, visit_time, transition) VALUES (?, 1, 1, 0)", (1000 + number,))
        live.execute("UPDATE visits SET transition = 7")
        assert source.with_name("History-journal").exists()
        fx.copy_with_sidecars(source, profile / "History")
    before = _digests(root)

    _, rows = _run(tmp_path, root, "chromium_visits")

    assert {row["visit_id"] for row in rows} == {1, 2, 3, 4}
    assert all(row["transition"] != 7 for row in rows)
    assert _digests(root) == before


@pytest.mark.parametrize("content", [b"this is not a database at all, only some text" * 20, b"SQLite format 3\x00" + b"\xff" * 200, b""])
def test_a_file_that_is_not_a_database_is_skipped_with_a_warning(tmp_path: Path, content: bytes) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root, profiles=("Default", "Profile 1"))
    (base / "Default" / "Network" / "Cookies").write_bytes(content)

    context, rows = _run(tmp_path, root, "chromium_cookies")

    assert {row["profile"] for row in rows} == {"Profile 1"}
    assert "W_BROWSER_DATABASE_UNREADABLE" in _codes(context) or content == b""


def test_a_database_with_a_damaged_page_keeps_the_rows_before_it(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    history = _big_history(base / "Default" / "History")
    with closing(sqlite3.connect(history)) as db:
        if not db.execute("SELECT 1 FROM pragma_module_list WHERE name = 'dbstat'").fetchone():
            pytest.skip("this SQLite has no dbstat table to find the table's leaf pages with")
        leaves = [row[0] for row in db.execute("SELECT pageno FROM dbstat WHERE name = 'visits' AND pagetype = 'leaf' ORDER BY path")]
        total = db.execute("SELECT COUNT(*) FROM visits").fetchone()[0]
    # A leaf in the second half of the table: the rows of the leaves before it can still be read.
    fx.corrupt_page(history, leaves[len(leaves) * 2 // 3])

    context, rows = _run(tmp_path, root, "chromium_visits")

    assert 0 < len(rows) < total
    assert "W_BROWSER_DATABASE_UNREADABLE" in _codes(context)
    assert not (tmp_path / "out" / "chromium_visits" / "_tmp").exists()


# ----------------------------------------------------------------------
# BRW-007: profiles and browsers
# ----------------------------------------------------------------------


def _browsers(rows: list[dict[str, Any]]) -> set[tuple[str | None, str]]:
    return {(row["browser"], row["profile"]) for row in rows}


def test_profiles_are_found_below_the_chromium_root_and_the_browser_is_named(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    fx.chromium_tree(root, profiles=("Default", "Profile 1", "Guest Profile"))
    fx.chromium_tree(root, user="bob", browser_root=fx.EDGE_ROOT)

    _, rows = _run(tmp_path, root, "chromium_urls")

    assert _browsers(rows) == {("chrome", "Default"), ("chrome", "Profile 1"), ("chrome", "Guest Profile"), ("edge", "Default")}


@pytest.mark.parametrize(
    ("browser_root", "browser"),
    [
        ("AppData/Local/Chromium/User Data", "chromium"),
        ("AppData/Local/BraveSoftware/Brave-Browser/User Data", "brave"),
        ("AppData/Local/Vivaldi/User Data", "vivaldi"),
        (".config/google-chrome", "chrome"),
        (".config/chromium", "chromium"),
        ("snap/chromium/common/chromium", "chromium"),
        (".var/app/com.google.Chrome/config/google-chrome", "chrome"),
        (".config/microsoft-edge", "edge"),
        (".config/BraveSoftware/Brave-Browser", "brave"),
        (".config/vivaldi", "vivaldi"),
        ("appdata/local/google/chrome/user data", "chrome"),
        ("somewhere/else", None),
    ],
)
def test_the_browser_follows_the_place_below_the_home(tmp_path: Path, browser_root: str, browser: str | None) -> None:
    root = tmp_path / "artifact"
    fx.chromium_tree(root, browser_root=browser_root)

    _, rows = _run(tmp_path, root, "chromium_urls")

    assert _browsers(rows) == {(browser, "Default")}


@pytest.mark.parametrize(
    ("directory", "browser"),
    [
        ("AppData/Roaming/Opera Software/Opera Stable", "opera"),
        ("AppData/Roaming/Opera Software/Opera GX Stable", "opera_gx"),
        (".config/opera", "opera"),
    ],
)
def test_an_opera_directory_is_its_own_profile_and_root(tmp_path: Path, directory: str, browser: str) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_profile(root / "alice" / directory)
    fx.chromium_history(base / "History")
    fx.chromium_local_state(base / "Local State")

    _, urls = _run(tmp_path, root, "chromium_urls")
    _, profiles = _run(tmp_path, root, "chromium_profiles")

    assert _browsers(urls) == {(browser, base.name)}
    # The Local State of the directory itself is the one read.
    assert {row["source_file"] for row in profiles} == {f"alice/{directory}/Local State"}
    assert {row["browser"] for row in profiles} == {browser}


def test_a_profile_without_a_local_state_takes_its_parent_as_the_root(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    (base / "Local State").unlink()

    _, rows = _run(tmp_path, root, "chromium_urls")

    assert _browsers(rows) == {("chrome", "Default")}


def test_a_directory_that_is_not_below_a_user_directory_has_no_browser(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    fx.chromium_history(fx.chromium_profile(root / "Default") / "History")

    _, rows = _run(tmp_path, root, "chromium_urls")

    assert _browsers(rows) == {(None, "Default")}


def test_firefox_profiles_with_and_without_profiles_ini(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    fx.firefox_profile(root / "alice" / fx.FIREFOX_ROOT / "Profiles" / "abcd.default")
    fx.firefox_profile(root / "bob" / ".mozilla" / "firefox" / "wxyz.default-release", ini=False)

    _, rows = _run(tmp_path, root, "firefox_places")

    assert _browsers(rows) == {("firefox", "Profiles/abcd.default"), ("firefox", "wxyz.default-release")}


def test_a_directory_without_a_profile_is_not_found(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    fx.write_text(root / "alice" / "notes.txt", "x")

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        _run(tmp_path, root, "chromium_urls")


def test_a_capability_of_the_other_engine_gives_no_rows(tmp_path: Path, chrome: Path) -> None:
    context, rows = _run(tmp_path, chrome, "firefox_places")

    assert rows == []
    assert context.warnings == []


def test_a_link_that_leads_out_of_the_artifact_is_not_read(tmp_path: Path) -> None:
    outside = fx.chromium_history(tmp_path / "outside" / "History")
    root = tmp_path / "artifact"
    profile = fx.chromium_profile(root / "alice" / fx.CHROME_ROOT / "Default")
    (profile / "History").symlink_to(outside)

    _, rows = _run(tmp_path, root, "chromium_urls")

    assert rows == []


# ----------------------------------------------------------------------
# BRW-008: Chromium capabilities
# ----------------------------------------------------------------------


def test_visits_join_their_url_and_source(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_visits")

    by_id = {row["visit_id"]: row for row in rows}
    assert (by_id[1]["url"], by_id[1]["title"], by_id[1]["url_id"], by_id[1]["visit_source"]) == ("https://example.test/a", "Page A", 1, 6)
    assert by_id[2]["visit_source"] is None
    # A visit whose URL row is gone stays, with the join columns null.
    assert (by_id[4]["url_id"], by_id[4]["url"], by_id[4]["title"]) == (99, None, None)
    assert (by_id[1]["browser"], by_id[1]["profile"], by_id[1]["db_version"]) == ("chrome", "Default", "70")
    assert by_id[1]["source_file"] == f"alice/{fx.CHROME_ROOT}/Default/History"
    assert by_id[1]["row_id"] == 1


def test_search_terms_join_their_url(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_search_terms")

    by_term = {row["term"]: row for row in rows}
    assert (by_term["Made Up Term"]["url"], by_term["Made Up Term"]["title"]) == ("https://example.test/a", "Page A")
    assert by_term["orphan term"]["url"] is None


def test_a_download_has_its_url_chain_in_chain_order_and_its_times_as_children(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_downloads")

    first = [row for row in rows if row["download_id"] == 7]
    assert {row["time_kind"] for row in first} == {"start_time", "end_time"}
    assert all(row["url_chain"] == ["https://example.test/dl1", "https://example.test/dl2", "https://example.test/dl3"] for row in first)
    assert first[0]["hash"] == "00ff10"
    # A download with no times is one row with no time kind; with no chain rows its chain is empty.
    second = [row for row in rows if row["download_id"] == 8]
    assert [(row["time_kind"], row["timestamp"]) for row in second] == [(None, None)]
    assert second[0]["url_chain"] == []


def test_cookies_of_both_files_are_told_apart_by_source_file(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    fx.chromium_cookies(base / "Default" / "Cookies", rows=1)
    fx.chromium_cookies(base / "Default" / "Extension Cookies", rows=1)

    _, rows = _run(tmp_path, root, "chromium_cookies")

    assert {row["source_file"].rsplit("/", 1)[-1] for row in rows} == {"Cookies", "Extension Cookies"}
    assert {row["source_file"] for row in rows} >= {f"alice/{fx.CHROME_ROOT}/Default/Network/Cookies", f"alice/{fx.CHROME_ROOT}/Default/Cookies"}


def test_an_edge_cookie_column_is_a_declared_column(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    fx.chromium_cookies(base / "Default" / "Network" / "Cookies", edge_column=True)

    context, rows = _run(tmp_path, root, "chromium_cookies")

    assert rows
    assert context.warnings == []


def test_login_data_for_account_is_read_beside_login_data(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    fx.chromium_logins(base / "Default" / "Login Data For Account")

    _, rows = _run(tmp_path, root, "chromium_logins")

    assert {row["source_file"].rsplit("/", 1)[-1] for row in rows} == {"Login Data", "Login Data For Account"}
    never = [row for row in rows if row["origin_url"] == "https://never.test/"]
    assert all(row["blacklisted_by_user"] == 1 for row in never)


def test_autofill_times_are_seconds(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_autofill")

    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {
        ("date_created", "2023-11-14T22:13:20.000000Z"),
        ("date_last_used", "2023-11-14T22:15:00.000000Z"),
    }


def test_a_local_card_keeps_its_encrypted_number_and_both_times(tmp_path: Path, chrome: Path) -> None:
    context, rows = _run(tmp_path, chrome, "chromium_credit_cards")

    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {
        ("date_modified", "2023-11-14T22:13:20.000000Z"),
        ("use_date", "2023-11-14T22:15:00.000000Z"),
    }
    assert {row["card_number_encrypted"] for row in rows} == {"763130aabbcc"}
    assert {(row["guid"], row["name_on_card"], row["expiration_month"], row["expiration_year"], row["origin"], row["use_count"]) for row in rows} == {
        ("card-1", "A. Example", 12, 2031, "https://pay.example.test", 3)
    }
    assert {row["nickname"] for row in rows} == {"work"}
    assert context.warnings == []


def test_unmasked_cards_are_a_table_the_capability_does_not_read(tmp_path: Path, chrome: Path) -> None:
    _, rows = _run(tmp_path, chrome, "chromium_credit_cards")

    assert not any("unmasked" in json.dumps(row) for row in rows)
    assert {row["card_number_encrypted"] for row in rows} == {"763130aabbcc"}


def test_a_card_table_of_an_old_version_leaves_the_missing_columns_null(tmp_path: Path, chrome: Path) -> None:
    web_data = chrome / "alice" / fx.CHROME_ROOT / "Default" / "Web Data"
    with closing(sqlite3.connect(web_data)) as db:
        db.execute("DROP TABLE credit_cards")
        db.execute(
            "CREATE TABLE credit_cards (guid VARCHAR, name_on_card VARCHAR, expiration_month INTEGER, expiration_year INTEGER,"
            " card_number_encrypted BLOB, date_modified INTEGER)"
        )
        db.execute("INSERT INTO credit_cards VALUES ('old', 'B', 1, 2030, x'76313000', 1700000000)")
        db.commit()

    context, rows = _run(tmp_path, chrome, "chromium_credit_cards")

    assert {row["time_kind"] for row in rows} == {"date_modified"}
    assert {(row["origin"], row["use_count"], row["nickname"], row["billing_address_id"]) for row in rows} == {(None, None, None, None)}
    assert context.warnings == []


def test_a_credit_card_table_of_version_153_has_is_user_confirmed_and_no_origin(tmp_path: Path, chrome: Path) -> None:
    web_data = chrome / "alice" / fx.CHROME_ROOT / "Default" / "Web Data"
    with closing(sqlite3.connect(web_data)) as db:
        db.execute("DROP TABLE credit_cards")
        db.execute(
            "CREATE TABLE credit_cards (guid VARCHAR PRIMARY KEY, name_on_card VARCHAR, expiration_month INTEGER, expiration_year INTEGER,"
            " card_number_encrypted BLOB, date_modified INTEGER NOT NULL DEFAULT 0, is_user_confirmed INTEGER DEFAULT 0,"
            " use_count INTEGER NOT NULL DEFAULT 0, use_date INTEGER NOT NULL DEFAULT 0, billing_address_id VARCHAR, nickname VARCHAR)"
        )
        db.execute(
            "INSERT INTO credit_cards VALUES ('confirmed', 'C. Example', 5, 2032, x'763130aabbcc', 1700000000, 1, 2, 1700000100, 'addr-2', 'saved')"
        )
        db.execute(
            "INSERT INTO credit_cards VALUES ('imported', 'D. Example', 6, 2033, x'763130aabbcc', 1700000000, 0, 1, 1700000100, 'addr-3', 'taken')"
        )
        db.commit()

    context, rows = _run(tmp_path, chrome, "chromium_credit_cards")

    assert {(row["guid"], row["is_user_confirmed"], row["origin"]) for row in rows} == {("confirmed", 1, None), ("imported", 0, None)}
    assert context.warnings == []


# ----------------------------------------------------------------------
# BRW-010: Firefox capabilities
# ----------------------------------------------------------------------


@pytest.fixture
def firefox(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.firefox_profile(root / "alice" / fx.FIREFOX_ROOT / "Profiles" / "abcd.default")
    return root


def test_firefox_visits_join_their_place(tmp_path: Path, firefox: Path) -> None:
    _, rows = _run(tmp_path, firefox, "firefox_visits")

    by_id = {row["visit_id"]: row for row in rows}
    assert (by_id[1]["url"], by_id[1]["title"], by_id[1]["place_id"]) == ("https://example.test/ff-a", "FF A", 1)
    assert (by_id[1]["visit_date"], by_id[1]["visit_date_unix_ms"]) == ("2023-11-14T22:13:20.123456Z", 1_700_000_000_123)
    assert (by_id[1]["db_version"], by_id[1]["browser"], by_id[1]["profile"]) == ("41", "firefox", "Profiles/abcd.default")


def test_firefox_places_and_input_history(tmp_path: Path, firefox: Path) -> None:
    _, places = _run(tmp_path, firefox, "firefox_places")
    _, inputs = _run(tmp_path, firefox, "firefox_input_history")

    assert {row["place_id"] for row in places} == {1, 2, 3}
    assert next(row for row in places if row["place_id"] == 2)["last_visit_date"] is None
    assert [(row["input"], row["url"], row["use_count"]) for row in inputs] == [("made up input", "https://example.test/ff-a", 2.0)]


def test_firefox_downloads_pair_the_destination_with_the_metadata(tmp_path: Path, firefox: Path) -> None:
    _, rows = _run(tmp_path, firefox, "firefox_downloads")

    by_place: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_place.setdefault(row["place_id"], []).append(row)
    first = by_place[1]
    assert {row["time_kind"] for row in first} == {"date_added", "end_time"}
    assert first[0]["destination_file_uri"] == "file:///C:/dl/a.bin"
    assert first[0]["meta_data"] == {"state": 1, "endTime": 1700000005123, "fileSize": 10}
    assert next(row for row in first if row["time_kind"] == "end_time")["timestamp"] == "2023-11-14T22:13:25.123000Z"
    assert (first[0]["url"], first[0]["title"]) == ("https://example.test/ff-a", "FF A")
    # No metaData: a row with the destination, and only the added time.
    assert [(row["time_kind"], row["meta_data"]) for row in by_place[2]] == [("date_added", None)]
    # metaData that is not JSON: the text is kept in details.
    assert by_place[3][0]["meta_data"] is None
    assert _details(by_place[3][0])["meta_data_raw"] == {"content": "not json"}
    assert by_place[1][0]["row_id"] == 1


def test_firefox_bookmarks_cookies_and_form_history(tmp_path: Path, firefox: Path) -> None:
    _, bookmarks = _run(tmp_path, firefox, "firefox_bookmarks")
    _, cookies = _run(tmp_path, firefox, "firefox_cookies")
    _, forms = _run(tmp_path, firefox, "firefox_form_history")

    assert {(row["bookmark_id"], row["type"], row["url"]) for row in bookmarks} == {(1, 2, None), (2, 1, "https://example.test/ff-a")}
    assert {row["time_kind"] for row in bookmarks} == {"date_added", "last_modified"}
    by_kind = {row["time_kind"]: row["timestamp"] for row in cookies}
    assert by_kind == {
        "creation_time": "2023-11-14T22:13:20.123456Z",
        "expiry": "2023-11-14T22:13:20.000000Z",
        "last_accessed": "2023-11-14T22:13:20.123458Z",
    }
    assert {(row["entry_id"], row["time_kind"]) for row in forms} == {(1, "first_used"), (1, "last_used"), (2, None)}


# ----------------------------------------------------------------------
# BRW-012: pattern B
# ----------------------------------------------------------------------


def test_a_row_is_one_parent_and_a_child_per_non_empty_time(tmp_path: Path, chrome: Path) -> None:
    context = _context(tmp_path, "chromium_cookies")
    BrowserChildTableRunner().run(context=context, tool_path=None, artifact_path=chrome)
    database = tmp_path / "out" / "chromium_cookies" / "normalized.sqlite"

    with closing(sqlite3.connect(database)) as db:
        parents = db.execute("SELECT COUNT(*) FROM browser_rows").fetchone()[0]
        children = db.execute("SELECT time_kind, action FROM records ORDER BY id").fetchall()
        parent_columns = {row[1] for row in db.execute("PRAGMA table_info(browser_rows)")}

    assert parents == 2
    # Each cookie has a creation and a last-access time; expiry and update are 0.
    assert sorted(kind for kind, _ in children) == ["creation_utc", "creation_utc", "last_access_utc", "last_access_utc"]
    assert all(action is None for _, action in children)
    assert not parent_columns & {"creation_utc", "expires_utc", "last_access_utc", "last_update_utc", "timestamp"}


def test_the_rows_of_a_run_are_replaced_by_the_next(tmp_path: Path, chrome: Path) -> None:
    _run(tmp_path, chrome, "chromium_visits")
    _, rows = _run(tmp_path, chrome, "chromium_visits")

    assert len(rows) == 4


# ----------------------------------------------------------------------
# Rework of the first review (BRW-006): copies, sidecars, overflow, chains
# ----------------------------------------------------------------------


def test_a_copy_that_fails_half_way_leaves_nothing_to_the_next_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root, profiles=("Default", "Profile 1"))
    source = tmp_path / "source" / "History"
    fx.chromium_history(source)
    live = sqlite3.connect(source, isolation_level=None)
    live.execute("PRAGMA journal_mode = WAL")
    live.execute("PRAGMA wal_autocheckpoint = 0")
    live.execute("UPDATE urls SET title = 'FIRST PROFILE WAL' WHERE id = 1")
    fx.copy_with_sidecars(source, base / "Default" / "History")
    live.close()
    (base / "Default" / "History-journal").write_bytes(b"y" * 64)
    real = browser_module.shutil.copyfile

    def failing(source: Path, target: Path) -> object:
        if str(source).endswith("History-journal"):
            raise PermissionError(13, "Permission denied")
        return real(source, target)

    monkeypatch.setattr(browser_module.shutil, "copyfile", failing)

    context, rows = _run(tmp_path, root, "chromium_urls")

    assert {row["profile"] for row in rows} == {"Profile 1"}
    assert all(row["title"] != "FIRST PROFILE WAL" for row in rows)
    assert "W_BROWSER_DATABASE_UNREADABLE" in _codes(context)


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_a_sidecar_that_leads_out_of_the_artifact_is_not_replayed(tmp_path: Path, suffix: str) -> None:
    outside = tmp_path / "outside" / "History"
    fx.chromium_history(outside, visits=3)
    live = sqlite3.connect(outside, isolation_level=None)
    live.execute("PRAGMA journal_mode = WAL")
    live.execute("PRAGMA wal_autocheckpoint = 0")
    live.execute("INSERT INTO visits (id, url, visit_time, transition) VALUES (999, 1, 1, 0)")
    root = tmp_path / "artifact"
    profile = fx.chromium_profile(root / "alice" / fx.CHROME_ROOT / "Default")
    fx.chromium_history(profile / "History", visits=3)
    target = outside.with_name("History-wal")
    assert target.exists()
    (profile / f"History{suffix}").symlink_to(target)

    context, rows = _run(tmp_path, root, "chromium_visits")
    live.close()

    assert 999 not in {row["visit_id"] for row in rows}
    assert {1, 2, 3} <= {row["visit_id"] for row in rows}
    assert any(w.startswith("W_BROWSER_DATABASE_UNREADABLE") and f"History{suffix}" in w for w in context.warnings)


def test_an_infinite_or_huge_time_is_null_and_the_row_is_kept(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    with closing(sqlite3.connect(base / "Default" / "Web Data")) as db:
        db.execute("UPDATE autofill SET date_created = 9e999, date_last_used = -9e999")
        db.commit()

    _, rows = _run(tmp_path, root, "chromium_autofill")

    row = next(iter(rows))
    assert row["time_kind"] is None
    assert set(_details(row)["unconvertible_times"]) == {"date_created", "date_last_used"}


@pytest.mark.parametrize("value", ["1e9999999999999999999", "inf", "nan"])
def test_a_number_that_does_not_fit_is_unconvertible(value: str) -> None:
    assert convert_time(value, "unix_s") == (None, True)
    assert convert_time(float(value), "unix_s") == (None, True)


def test_a_chain_table_that_cannot_be_read_is_reported_and_the_downloads_stay(tmp_path: Path) -> None:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root)
    with closing(sqlite3.connect(base / "Default" / "History")) as db:
        db.execute("ALTER TABLE downloads_url_chains RENAME COLUMN chain_index TO position")
        db.commit()

    context, rows = _run(tmp_path, root, "chromium_downloads")

    assert {row["download_id"] for row in rows} == {7, 8}
    assert all(row["url_chain"] is None for row in rows)
    assert any(w.startswith("W_BROWSER_DATABASE_UNREADABLE") and "downloads_url_chains" in w for w in context.warnings)


# ----------------------------------------------------------------------
# BRW-009: Chromium JSON
# ----------------------------------------------------------------------


def _chromium_with(tmp_path: Path, *, profiles: tuple[str, ...] = ("Default",)) -> tuple[Path, Path]:
    root = tmp_path / "artifact"
    base = fx.chromium_tree(root, profiles=profiles)
    return root, base


def test_bookmarks_are_one_row_per_node_in_tree_order(tmp_path: Path) -> None:
    root, base = _chromium_with(tmp_path)
    fx.chromium_bookmarks(base / "Default" / "Bookmarks")

    _, rows = _run(tmp_path, root, "chromium_bookmarks")

    nodes = {}
    for row in rows:
        nodes.setdefault(row["node_id"], row)
    assert [row["node_id"] for row in sorted(nodes.values(), key=lambda row: row["row_id"])] == ["1", "5", "6", "7", "2", "3"]
    assert {key: (row["parent_id"], row["root"], row["position"], row["type"]) for key, row in nodes.items()} == {
        "1": (None, "bookmark_bar", None, "folder"),
        "5": ("1", "bookmark_bar", 0, "url"),
        "6": ("1", "bookmark_bar", 1, "folder"),
        "7": ("6", "bookmark_bar", 0, "url"),
        "2": (None, "other", None, "folder"),
        "3": (None, "synced", None, "folder"),
    }
    leaf = nodes["5"]
    assert leaf["meta_info"] == {"power_bookmark_meta": ""}
    assert nodes["7"]["meta_info"] == {}
    assert _details(leaf)["undeclared_keys"] == {"show_icon": False}
    # date_last_used is "0" on node 5: no child for it; the folder has date_added and date_modified.
    assert {row["time_kind"] for row in rows if row["node_id"] == "5"} == {"date_added"}
    assert {row["time_kind"] for row in rows if row["node_id"] == "6"} == {"date_added", "date_modified"}
    assert next(row for row in rows if row["node_id"] == "5")["timestamp"] == fx.WEBKIT_TRAP_ISO


def test_an_extension_takes_its_name_from_the_settings_the_file_or_neither(tmp_path: Path) -> None:
    root, base = _chromium_with(tmp_path)
    fx.chromium_extensions_preferences(base / "Default")

    _, rows = _run(tmp_path, root, "chromium_extensions")

    secure = {row["extension_id"]: row for row in rows if row["source_file"].endswith("Secure Preferences")}
    plain = {row["extension_id"]: row for row in rows if row["source_file"].endswith("/Preferences")}
    assert set(secure) == {"aaaa", "bbbb", "cccc", "dddd", "eeee", "ffff", "gggg"}
    assert set(plain) == {"aaaa"}
    first = secure["aaaa"]
    assert (first["name"], first["version"], first["description"], first["manifest_source"]) == ("Ext A", "1.0", "first", "settings")
    assert (first["location"], first["state"], first["from_webstore"], first["disable_reasons"]) == (1, 1, 1, [1])
    assert first["permissions"] == {"active": {"api": ["tabs"]}, "granted": {"api": ["tabs", "storage"]}}
    assert _details(first)["settings"] == {"unknown_key": {"x": 1}}
    assert {row["time_kind"] for row in rows if row is first or (row["extension_id"] == "aaaa" and row["source_file"] == first["source_file"])} == {
        "first_install_time"
    }
    assert (secure["bbbb"]["name"], secure["bbbb"]["version"], secure["bbbb"]["manifest_source"]) == ("Ext B", "2.0", "file")
    assert secure["cccc"]["name"] is None
    assert secure["cccc"]["manifest_source"] is None
    assert secure["cccc"]["permissions"] == {}
    assert plain["aaaa"]["manifest_source"] is None
    assert plain["aaaa"]["name"] is None


def test_a_manifest_outside_the_artifact_is_never_read(tmp_path: Path) -> None:
    root, base = _chromium_with(tmp_path)
    profile = base / "Default"
    fx.chromium_extensions_preferences(profile)
    # The host's own extension would be named by an absolute path, a ".." element or a link.
    host = tmp_path / "host" / "dddd"
    fx.write_text(host / "manifest.json", fx.json_dump({"name": "HOST", "version": "9"}))
    fx.write_text(tmp_path / "eeee" / "1.0" / "manifest.json", fx.json_dump({"name": "HOST", "version": "9"}))
    fx.write_text(tmp_path / "outside" / "manifest.json", fx.json_dump({"name": "HOST", "version": "9"}))
    (profile / "Extensions" / "ffff").symlink_to(tmp_path / "outside", target_is_directory=True)
    secure_path = profile / "Secure Preferences"
    document = json.loads(secure_path.read_text(encoding="utf-8"))
    document["extensions"]["settings"]["dddd"]["path"] = str(host)
    fx.write_text(secure_path, fx.json_dump(document))

    _, rows = _run(tmp_path, root, "chromium_extensions")

    by_id = {row["extension_id"]: row for row in rows if row["source_file"].endswith("Secure Preferences")}
    for identifier in ("dddd", "eeee", "ffff"):
        assert (by_id[identifier]["name"], by_id[identifier]["version"], by_id[identifier]["manifest_source"]) == (None, None, None)
    assert by_id["dddd"]["path"] == str(host)
    assert by_id["eeee"]["path"] == "../eeee/1.0"
    assert all(row["name"] != "HOST" for row in rows)


def test_a_profiles_row_is_a_key_of_info_cache_once_per_root(tmp_path: Path) -> None:
    root, base = _chromium_with(tmp_path, profiles=("Default", "Profile 1"))
    fx.chromium_local_state(base / "Local State")

    _, rows = _run(tmp_path, root, "chromium_profiles")

    assert [(row["profile"], row["row_id"], row["is_last_used"]) for row in sorted(rows, key=lambda row: row["row_id"])] == [
        ("Default", 0, 0),
        ("Profile 1", 1, 1),
    ]
    work = next(row for row in rows if row["profile"] == "Profile 1")
    assert (work["name"], work["user_name"], work["gaia_name"], work["is_ephemeral"]) == ("Work", "user@example.test", "G", 0)
    assert (work["active_time"], work["active_time_unix_ms"]) == ("2024-06-19T20:37:58.123000Z", 1_718_829_478_123)
    assert work["source_file"] == f"alice/{fx.CHROME_ROOT}/Local State"
    assert _details(next(row for row in rows if row["profile"] == "Default"))["undeclared_keys"] == {"avatar_icon": "x"}
    assert "os_crypt" not in json.dumps(rows)


def test_a_root_without_a_local_state_gives_no_profile_rows(tmp_path: Path) -> None:
    root, base = _chromium_with(tmp_path)
    (base / "Local State").unlink()

    _, rows = _run(tmp_path, root, "chromium_profiles")

    assert rows == []


def test_a_json_file_that_is_not_json_is_skipped_with_a_warning(tmp_path: Path) -> None:
    root, base = _chromium_with(tmp_path, profiles=("Default", "Profile 1"))
    fx.chromium_bookmarks(base / "Profile 1" / "Bookmarks")
    fx.write_text(base / "Default" / "Bookmarks", "{ not json")

    context, rows = _run(tmp_path, root, "chromium_bookmarks")

    assert {row["profile"] for row in rows} == {"Profile 1"}
    assert any(w.startswith("W_BROWSER_JSON_INVALID") and "Default/Bookmarks" in w for w in context.warnings)


def test_a_json_value_of_another_type_is_kept_and_warned(tmp_path: Path) -> None:
    root, base = _chromium_with(tmp_path)
    fx.chromium_extensions_preferences(base / "Default")
    secure_path = base / "Default" / "Secure Preferences"
    document = json.loads(secure_path.read_text(encoding="utf-8"))
    document["extensions"]["settings"]["aaaa"]["location"] = "unpacked"
    fx.write_text(secure_path, fx.json_dump(document))

    context, rows = _run(tmp_path, root, "chromium_extensions")

    first = next(row for row in rows if row["extension_id"] == "aaaa" and row["source_file"].endswith("Secure Preferences"))
    assert first["location"] is None
    assert _details(first)["mismatched_columns"] == {"location": "unpacked"}
    assert any(w.startswith("W_BROWSER_VALUE_TYPE_MISMATCH") for w in context.warnings)


# ----------------------------------------------------------------------
# BRW-010 (JSON) and BRW-011: Firefox JSON and sessions
# ----------------------------------------------------------------------


def test_firefox_logins_keep_the_encrypted_values_as_written(tmp_path: Path, firefox: Path) -> None:
    profile = next(firefox.rglob("abcd.default"))
    fx.firefox_logins_json(profile / "logins.json")

    _, rows = _run(tmp_path, firefox, "firefox_logins")

    login = next(row for row in rows if row["time_kind"] == "time_created")
    assert (login["login_id"], login["hostname"], login["form_submit_url"], login["http_realm"]) == (
        1,
        "https://example.test",
        "https://example.test",
        None,
    )
    assert (login["encrypted_username"], login["encrypted_password"], login["enc_type"], login["times_used"]) == ("QUJD", "REVG", 1, 3)
    assert login["timestamp"] == "2023-11-14T22:13:20.123000Z"
    assert {row["time_kind"] for row in rows} == {"time_created", "time_last_used", "time_password_changed"}
    assert _details(login)["undeclared_keys"] == {"syncCounter": 0}
    assert "never.test" not in json.dumps(rows)


def test_firefox_extensions_take_names_from_the_default_locale(tmp_path: Path, firefox: Path) -> None:
    profile = next(firefox.rglob("abcd.default"))
    fx.firefox_extensions_json(profile / "extensions.json")

    _, rows = _run(tmp_path, firefox, "firefox_extensions")

    addon = next(row for row in rows if row["addon_id"] == "ext@example.test" and row["time_kind"] == "install_date")
    assert (addon["name"], addon["description"], addon["creator"], addon["version"], addon["type"], addon["active"]) == (
        "Ext",
        "d",
        "c",
        "1.2",
        "extension",
        1,
    )
    assert (addon["user_disabled"], addon["signed_state"], addon["location"]) == (0, 2, "app-profile")
    assert addon["timestamp"] == "2023-11-14T22:13:20.123000Z"
    assert _details(addon)["undeclared_keys"] == {"defaultLocale.homepageURL": "https://example.test/", "iconURL": None}
    theme = next(row for row in rows if row["addon_id"] == "theme@example.test")
    assert (theme["type"], theme["name"]) == ("theme", None)


def _session_profile(firefox: Path) -> Path:
    return next(firefox.rglob("abcd.default"))


def test_a_session_has_a_row_per_tab_and_a_closed_time_only_once(tmp_path: Path, firefox: Path) -> None:
    profile = _session_profile(firefox)
    fx.firefox_session(profile / "sessionstore.jsonlz4")

    _, rows = _run(tmp_path, firefox, "firefox_sessions")

    tabs: dict[int, dict[str, Any]] = {}
    for row in rows:
        tabs.setdefault(row["row_id"], row)
    assert len(tabs) == 4
    open_tab, pinned, closed, in_closed_window = (tabs[number] for number in range(4))
    assert (open_tab["window_index"], open_tab["window_closed"], open_tab["tab_index"], open_tab["tab_closed"]) == (0, 0, 0, 0)
    # ``index`` 2 is the second entry; the history is kept in order.
    assert (open_tab["url"], open_tab["title"]) == ("https://example.test/open2", "open 2")
    assert [entry["url"] for entry in open_tab["entries"]] == [f"https://example.test/open{n}" for n in (1, 2, 3)]
    assert pinned["pinned"] == 1
    assert (closed["tab_closed"], closed["tab_index"], closed["url"]) == (1, 0, "https://example.test/gone3")
    assert (in_closed_window["window_index"], in_closed_window["window_closed"], in_closed_window["tab_closed"]) == (1, 1, 0)
    # ``index`` 9 is out of range: no url or title.
    assert (in_closed_window["url"], in_closed_window["title"]) == (None, None)
    kinds = {number: sorted(row["time_kind"] for row in rows if row["row_id"] == number and row["time_kind"]) for number in range(4)}
    assert kinds == {0: ["last_accessed"], 1: [], 2: ["closed_at", "last_accessed"], 3: ["closed_at", "last_accessed"]}
    assert next(row for row in rows if row["row_id"] == 2 and row["time_kind"] == "closed_at")["timestamp"] == "2023-11-14T22:13:23.000000Z"
    # The window's closing time is the closing time of its tab; it is not repeated on the entries.
    assert next(row for row in rows if row["row_id"] == 3 and row["time_kind"] == "closed_at")["timestamp"] == "2023-11-14T22:13:25.000000Z"
    assert "startTime" not in json.dumps(rows)


def test_the_backup_files_of_a_session_are_read_and_a_file_that_is_not_mozlz4_is_not(tmp_path: Path, firefox: Path) -> None:
    profile = _session_profile(firefox)
    fx.firefox_session(profile / "sessionstore-backups" / "recovery.jsonlz4")
    fx.firefox_session(profile / "sessionstore-backups" / "previous.jsonlz4")
    fx.firefox_session(profile / "sessionstore-backups" / "recovery.baklz4")
    (profile / "sessionstore-backups" / "upgrade.jsonlz4-1700000000").write_bytes(b"plain text, not mozlz4")

    context, rows = _run(tmp_path, firefox, "firefox_sessions")

    assert {row["source_file"].rsplit("/", 1)[-1] for row in rows} == {"recovery.jsonlz4", "previous.jsonlz4", "recovery.baklz4"}
    assert any(w.startswith("W_BROWSER_JSON_INVALID") and "upgrade.jsonlz4-1700000000" in w for w in context.warnings)


@pytest.mark.parametrize(
    "damage", [lambda data: data[:-30], lambda data: data[:8] + (10**9).to_bytes(4, "little") + data[12:], lambda data: data[:12] + b"\xff" * 40]
)
def test_a_damaged_mozlz4_is_skipped_with_a_warning(tmp_path: Path, firefox: Path, damage: Any) -> None:  # noqa: ANN401
    profile = _session_profile(firefox)
    fx.firefox_session(profile / "sessionstore.jsonlz4")
    path = profile / "sessionstore.jsonlz4"
    path.write_bytes(damage(path.read_bytes()))

    context, rows = _run(tmp_path, firefox, "firefox_sessions")

    assert rows == []
    assert "W_BROWSER_JSON_INVALID" in _codes(context)


# ----------------------------------------------------------------------
# Rework of the review of the JSON capabilities
# ----------------------------------------------------------------------


def _lz4_decoders() -> list[Any]:
    from dissect.util.compression import lz4_native, lz4_python  # noqa: PLC0415 -- the two implementations, whichever exist

    return [pytest.param(decoder, id=name) for name, decoder in (("python", lz4_python), ("native", lz4_native)) if decoder is not None]


def test_a_tab_stores_its_typed_value_form_data_and_session_storage_as_they_are_written(tmp_path: Path, firefox: Path) -> None:
    profile = _session_profile(firefox)
    form = {"id": {"q": "made up"}, "xpath": {"//input": "x"}, "children": [{"id": {"inner": "y"}, "url": "https://frame.test/"}]}
    storage = {"https://example.test": {"key": "value"}}
    document = {
        "windows": [
            {
                "tabs": [
                    {
                        "entries": [{"url": "https://example.test/x", "title": "x"}],
                        "index": 1,
                        "formdata": form,
                        "userTypedValue": "https://typed.test/page",
                        "userTypedClear": 2,
                        "storage": storage,
                        "lastAccessed": 1700000000123,
                        "extra": 1,
                    },
                    {"entries": [{"url": "https://example.test/y"}], "index": 1},
                ],
                "_closedTabs": [
                    {
                        "state": {"entries": [], "formdata": {"id": {"v": "closed"}}, "storage": {"k": {"a": "b"}}, "userTypedValue": "typed"},
                        "closedAt": 1,
                    }
                ],
            }
        ],
    }
    (profile / "sessionstore.jsonlz4").write_bytes(fx.mozlz4(document))

    _, rows = _run(tmp_path, firefox, "firefox_sessions")

    by_id = {row["row_id"]: row for row in rows}
    assert (by_id[0]["user_typed_value"], by_id[0]["user_typed_clear"]) == ("https://typed.test/page", 2)
    assert by_id[0]["formdata"] == form
    assert by_id[0]["storage"] == storage
    assert _details(by_id[0])["undeclared_keys"] == {"extra": 1}
    assert [by_id[1][name] for name in ("user_typed_value", "user_typed_clear", "formdata", "storage")] == [None] * 4
    assert (by_id[2]["user_typed_value"], by_id[2]["formdata"], by_id[2]["storage"]) == (
        "typed",
        {"id": {"v": "closed"}},
        {"k": {"a": "b"}},
    )


def test_a_lone_surrogate_in_a_tab_field_neither_aborts_the_capability_nor_loses_the_neighbouring_tab(tmp_path: Path, firefox: Path) -> None:
    profile = _session_profile(firefox)
    entries = [{"url": "https://example.test/x", "title": "x"}]
    document = {
        "windows": [
            {
                "tabs": [
                    {"entries": entries, "index": 1, "formdata": {"id": {"q": "a\ud800b"}}, "storage": {"https://a.test": {"k": "a\udc00b"}}},
                    {"entries": entries, "index": 1, "userTypedValue": "a\ud800b", "extra": "a\ud800b"},
                    {"entries": entries, "index": 1, "userTypedValue": "healthy"},
                ]
            }
        ],
    }
    # json.dumps escapes the lone surrogates, as the browsers' own JSON writers do.
    (profile / "sessionstore.jsonlz4").write_bytes(fx.mozlz4(json.dumps(document).encode()))

    # Read the stored rows: the JSON export decodes a JSON column, which a lone surrogate cannot survive in a UTF-8 file.
    db_path = BrowserChildTableRunner().run(context=_context(tmp_path, "firefox_sessions"), tool_path=None, artifact_path=firefox)
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        by_id = {row["row_id"]: dict(row) for row in db.execute("SELECT * FROM browser_rows")}
    assert json.loads(by_id[0]["formdata"]) == {"id": {"q": "a\ud800b"}}
    assert "\\ud800" in by_id[0]["formdata"]
    assert "\\udc00" in by_id[0]["storage"]
    assert by_id[1]["user_typed_value"] is None
    details = json.loads(by_id[1]["details"])
    assert details["undecodable_columns"] == {"user_typed_value": "0061d8000062"}
    assert details["undeclared_keys"] == {"extra": "a\ud800b"}
    assert by_id[2]["user_typed_value"] == "healthy"


@pytest.mark.parametrize("decoder", _lz4_decoders())
@pytest.mark.parametrize("damage", [lambda data: data[:-30], lambda data: data[:12] + b"\xff" * 40])
def test_a_damaged_mozlz4_beside_a_healthy_backup_is_skipped_by_either_decoder(
    tmp_path: Path,
    firefox: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoder: Any,  # noqa: ANN401
    damage: Any,  # noqa: ANN401
) -> None:
    monkeypatch.setattr(json_module, "lz4", decoder)
    profile = _session_profile(firefox)
    fx.firefox_session(profile / "sessionstore-backups" / "recovery.jsonlz4")
    broken = profile / "sessionstore.jsonlz4"
    fx.firefox_session(broken)
    broken.write_bytes(damage(broken.read_bytes()))

    context, rows = _run(tmp_path, firefox, "firefox_sessions")

    assert {row["source_file"].rsplit("/", 1)[-1] for row in rows} == {"recovery.jsonlz4"}
    assert any(w.startswith("W_BROWSER_JSON_INVALID") and "sessionstore.jsonlz4" in w for w in context.warnings)


@pytest.mark.parametrize(
    "document",
    [{"windows": 1}, {"windows": [{"tabs": "x"}]}, {"_closedWindows": {"a": 1}}, {"windows": [{"tabs": [], "_closedTabs": 5}]}],
)
def test_a_session_with_other_containers_is_skipped_beside_a_healthy_backup(tmp_path: Path, firefox: Path, document: dict[str, Any]) -> None:
    profile = _session_profile(firefox)
    fx.firefox_session(profile / "sessionstore-backups" / "recovery.jsonlz4")
    (profile / "sessionstore.jsonlz4").write_bytes(fx.mozlz4(document))

    context, rows = _run(tmp_path, firefox, "firefox_sessions")

    assert {row["source_file"].rsplit("/", 1)[-1] for row in rows} == {"recovery.jsonlz4"}
    assert any(w.startswith("W_BROWSER_JSON_INVALID") and "sessionstore.jsonlz4" in w for w in context.warnings)


@pytest.mark.parametrize(
    ("capability", "name", "document"),
    [
        ("chromium_bookmarks", "Bookmarks", {"roots": []}),
        ("chromium_bookmarks", "Bookmarks", {"roots": {"bookmark_bar": {"id": "1", "children": {"a": 1}}}}),
        ("chromium_extensions", "Secure Preferences", {"extensions": {"settings": [1]}}),
        ("chromium_profiles", "../Local State", {"profile": {"info_cache": [1]}}),
    ],
)
def test_a_chromium_file_with_other_containers_gives_no_row_of_it(tmp_path: Path, capability: str, name: str, document: dict[str, Any]) -> None:
    root, base = _chromium_with(tmp_path)
    fx.chromium_bookmarks(base / "Default" / "Bookmarks")
    fx.write_text(base / "Default" / name, fx.json_dump(document))

    context, rows = _run(tmp_path, root, capability)

    assert rows == []
    assert any(w.startswith("W_BROWSER_JSON_INVALID") for w in context.warnings)


def test_a_firefox_file_with_another_container_gives_no_row_of_it(tmp_path: Path, firefox: Path) -> None:
    profile = _session_profile(firefox)
    fx.write_text(profile / "logins.json", fx.json_dump({"logins": {"a": 1}}))

    context, rows = _run(tmp_path, firefox, "firefox_logins")

    assert rows == []
    assert any(w.startswith("W_BROWSER_JSON_INVALID") for w in context.warnings)


def test_the_install_time_of_an_old_extension_is_a_time_of_its_own(tmp_path: Path) -> None:
    root, base = _chromium_with(tmp_path)
    fx.chromium_extensions_preferences(base / "Default")

    _, rows = _run(tmp_path, root, "chromium_extensions")

    old = [row for row in rows if row["extension_id"] == "gggg"]
    assert [(row["time_kind"], row["timestamp"]) for row in old] == [("install_time", "2024-06-19T20:43:11.354566Z")]
    assert _details(old[0]) == {}
    current = [row for row in rows if row["extension_id"] == "aaaa" and row["source_file"].endswith("Secure Preferences")]
    assert {row["time_kind"] for row in current} == {"first_install_time"}


def test_the_runners_are_at_their_runner_versions_and_a_completion_of_version_one_is_stale() -> None:
    from atoami.runners.catalog import RUNNER_DISPATCH_TABLE  # noqa: PLC0415

    assert (BrowserRunner.runner_version, BrowserChildTableRunner.runner_version) == (19, 24)
    # The scheduler compares the version a completion recorded with the runner class's own (scheduler.py).
    assert RUNNER_DISPATCH_TABLE["atoami.runners.browser.browser.BrowserChildTableRunner"].runner_class.runner_version != 1
