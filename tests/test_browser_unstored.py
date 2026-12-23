# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The omnibox predictor, DIPS, search engines, addresses, Firefox permissions and Local Storage before LSNG (BRW-003, BRW-055; ADR-0122).

The files are written by tests/fixtures/browser/unstored_files.py.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import Column, load_catalog
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import synthetic as fx
from tests.fixtures.browser import unstored_files as uf

if TYPE_CHECKING:
    from pathlib import Path

CHROME = f"alice/{fx.CHROME_ROOT}"
FIREFOX = f"alice/{fx.FIREFOX_ROOT}/Profiles/abcd.default"
KEYWORD_UNIX_MS = uf.UNIX_SECONDS * 1000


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


def _times(rows: list[dict[str, Any]], key: str) -> dict[Any, dict[str, str]]:
    """The time of each kind of every parent row, by the parent's ``key`` column; a parent without a time is left out."""
    by_parent: dict[Any, dict[str, str]] = {}
    for row in rows:
        if row["time_kind"] is not None:
            by_parent.setdefault(row[key], {})[row["time_kind"]] = row["timestamp"]
    return by_parent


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


# ----------------------------------------------------------------------
# BRW-003: time_before
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("db_version", "expected"),
    [("76", "unix_s"), ("1", "unix_s"), ("77", "webkit_us"), ("158", "webkit_us"), (None, "webkit_us"), ("abc", "webkit_us")],
)
def test_a_column_uses_its_older_format_only_below_the_declared_version(db_version: str | None, expected: str) -> None:
    column = Column(source="d", name="d", declared_type="INTEGER", sql_type="TEXT", time="webkit_us", time_before=(77, "unix_s"))

    assert column.time_format(db_version) == expected


@pytest.mark.parametrize(
    ("version", "created_ms"),
    [(76, KEYWORD_UNIX_MS), (77, fx.WEBKIT_TRAP_UNIX_MS), (158, fx.WEBKIT_TRAP_UNIX_MS)],
)
def test_the_times_of_a_keyword_follow_the_version_of_its_file(tmp_path: Path, chrome: Path, version: int, created_ms: int) -> None:
    uf.keywords(_default(chrome) / "Web Data", version=version)

    context, rows = _run(tmp_path, chrome, "chromium_keywords")

    assert _codes(context) == []
    created = [row for row in rows if row["time_kind"] == "date_created"]
    assert [(row["timestamp_unix_ms"], row["db_version"]) for row in created] == [(created_ms, str(version))]


@pytest.mark.parametrize(("version", "legacy"), [(76, True), (77, True), (158, False)])
def test_the_instant_columns_of_an_older_keywords_file_are_columns_not_details(tmp_path: Path, chrome: Path, version: int, legacy: bool) -> None:
    uf.keywords(_default(chrome) / "Web Data", version=version)

    context, rows = _run(tmp_path, chrome, "chromium_keywords")

    assert _codes(context) == []
    example = next(row for row in rows if row["keyword"] == "example.test")
    expected = (1, "https://instant.test/", "rk", "ip") if legacy else (None, None, None, None)
    assert (
        example["show_in_default_list"],
        example["instant_url"],
        example["search_terms_replacement_key"],
        example["instant_url_post_params"],
    ) == expected
    assert not example["details"]


def test_a_keywords_file_without_a_version_is_read_as_webkit_microseconds(tmp_path: Path, chrome: Path) -> None:
    uf.keywords(_default(chrome) / "Web Data", version=None)

    _, rows = _run(tmp_path, chrome, "chromium_keywords")

    created = [row for row in rows if row["time_kind"] == "date_created"]
    assert [(row["timestamp"], row["db_version"]) for row in created] == [(fx.WEBKIT_TRAP_ISO, None)]


# ----------------------------------------------------------------------
# BRW-055: Chromium
# ----------------------------------------------------------------------


def test_the_predictor_pairs_a_typed_prefix_with_a_suggested_url(tmp_path: Path, chrome: Path) -> None:
    uf.network_action_predictor(_default(chrome) / "Network Action Predictor")

    context, rows = _run(tmp_path, chrome, "chromium_network_action_predictor")

    assert _codes(context) == []
    by_id = {row["predictor_id"]: row for row in rows}
    assert (by_id["g-1"]["user_text"], by_id["g-1"]["url"], by_id["g-1"]["number_of_hits"], by_id["g-1"]["number_of_misses"]) == (
        "ex",
        "https://example.test/",
        2,
        1,
    )
    assert {row["db_version"] for row in rows} == {None}


@pytest.mark.parametrize("version", [1, 11])
def test_dips_bounces_keep_the_columns_of_their_version(tmp_path: Path, chrome: Path, version: int) -> None:
    uf.dips(_default(chrome) / "DIPS", version=version)

    context, rows = _run(tmp_path, chrome, "chromium_dips_bounces")

    assert _codes(context) == []
    example = _times(rows, "site")["example.test"]
    if version == 1:
        assert set(example) == {
            "first_site_storage_time",
            "first_user_interaction_time",
            "last_user_interaction_time",
            "first_stateless_bounce_time",
            "last_stateless_bounce_time",
        }
        assert example["first_user_interaction_time"] == fx.WEBKIT_TRAP_ISO
    else:
        assert set(example) == {"first_user_activation_time", "last_user_activation_time", "first_bounce_time", "last_bounce_time"}
        assert example["first_user_activation_time"] == fx.WEBKIT_TRAP_ISO
    # A site with no time is still a row: 0 is no time.
    assert {row["site"] for row in rows} == ({"example.test"} if version == 1 else {"example.test", "quiet.test"})


def test_dips_popups_are_a_version_4_table_and_a_file_without_it_is_an_absent_table(tmp_path: Path, chrome: Path) -> None:
    uf.dips(_default(chrome) / "DIPS", version=11)

    context, rows = _run(tmp_path, chrome, "chromium_dips_popups")

    assert _codes(context) == []
    assert [(row["opener_site"], row["popup_site"], row["is_authentication_interaction"], row["last_popup_time"]) for row in rows] == [
        ("example.test", "login.test", 1, fx.WEBKIT_TRAP_ISO)
    ]

    uf.dips(_default(chrome) / "DIPS", version=1)
    context, rows = _run(tmp_path, chrome, "chromium_dips_popups")
    assert (rows, _codes(context)) == ([], ["W_BROWSER_TABLE_ABSENT"])


def test_keywords_keep_the_builtin_engine_without_a_creation_time(tmp_path: Path, chrome: Path) -> None:
    uf.keywords(_default(chrome) / "Web Data", version=158)

    _, rows = _run(tmp_path, chrome, "chromium_keywords")

    assert {row["keyword"] for row in rows} == {"example.test", "builtin.test"}
    builtin = [row for row in rows if row["keyword"] == "builtin.test"]
    assert builtin[0]["prepopulate_id"] == 1
    # A parent without a time is one row whose time is null.
    assert [row["time_kind"] for row in rows if row["keyword"] == "builtin.test"] == [None]
    example = next(row for row in rows if row["keyword"] == "example.test")
    assert example["url_hash"] == "0a0b"


def test_addresses_and_their_tokens_join_by_guid(tmp_path: Path, chrome: Path) -> None:
    uf.addresses(_default(chrome) / "Web Data", version=158)

    context, rows = _run(tmp_path, chrome, "chromium_addresses")
    _, tokens = _run(tmp_path, chrome, "chromium_address_tokens")

    assert _codes(context) == []
    assert {(row["guid"], row["time_kind"], row["timestamp_unix_ms"]) for row in rows} >= {
        ("addr-1", "use_date", uf.UNIX_SECONDS * 1000),
        ("addr-1", "date_modified", (uf.UNIX_SECONDS - 60) * 1000),
        ("addr-1", "use_date2", (uf.UNIX_SECONDS - 5) * 1000),
    }
    # use_date3 is 0, which is no time.
    assert "use_date3" not in {row["time_kind"] for row in rows}
    assert {row["last_modifier_id"] for row in rows} == {70000}
    by_type = {row["type"]: row for row in tokens}
    assert (by_type[7]["guid"], by_type[7]["value"], by_type[7]["observations"]) == ("addr-1", "Alice Example", "0102")
    assert by_type[33]["observations"] is None


def test_an_older_address_layout_is_an_absent_table(tmp_path: Path, chrome: Path) -> None:
    uf.addresses(_default(chrome) / "Web Data", version=133)

    for capability in ("chromium_addresses", "chromium_address_tokens"):
        context, rows = _run(tmp_path, chrome, capability)
        assert (rows, _codes(context)) == ([], ["W_BROWSER_TABLE_ABSENT"])


def test_bookmarks_bak_is_a_second_file_of_the_bookmarks(tmp_path: Path, chrome: Path) -> None:
    fx.chromium_bookmarks(_default(chrome) / "Bookmarks")
    fx.chromium_bookmarks(_default(chrome) / "Bookmarks.bak")

    context, rows = _run(tmp_path, chrome, "chromium_bookmarks")

    assert _codes(context) == []
    files = {row["source_file"].rsplit("/", 1)[-1] for row in rows}
    assert files == {"Bookmarks", "Bookmarks.bak"}
    assert len([row for row in rows if row["source_file"].endswith(".bak")]) == len([row for row in rows if not row["source_file"].endswith(".bak")])


# ----------------------------------------------------------------------
# BRW-055: Firefox
# ----------------------------------------------------------------------


def test_permissions_keep_a_login_saving_refusal(tmp_path: Path, firefox: Path) -> None:
    uf.permissions(firefox / FIREFOX / "permissions.sqlite", version=13)

    context, rows = _run(tmp_path, firefox, "firefox_permissions")

    assert _codes(context) == []
    refusal = next(row for row in rows if row["type"] == "login-saving" and row["time_kind"] == "modification_time")
    assert (refusal["origin"], refusal["permission"], refusal["expire_type"], refusal["timestamp_unix_ms"]) == (
        "https://login.test",
        2,
        1,
        1700000000456,
    )
    assert {row["permission_id"] for row in rows} == {1, 2}
    # expireTime 0 (no expiry) is no time.
    assert [row["timestamp_unix_ms"] for row in rows if row["permission_id"] == 1 and row["time_kind"] == "expire_time"] == []
    assert {row["db_version"] for row in rows} == {"13"}


def test_origin_interactions_are_kept_as_written_and_a_version_9_file_has_none(tmp_path: Path, firefox: Path) -> None:
    uf.permissions(firefox / FIREFOX / "permissions.sqlite", version=13)

    context, rows = _run(tmp_path, firefox, "firefox_origin_interactions")

    assert {row["origin"]: row["last_interaction_time_unix_ms"] for row in rows} == {
        "https://example.test": 1700000000789,
        "https://example.test^userContextId=1": None,
    }
    # The column is declared by Firefox's own name, so nothing is left undeclared.
    assert _codes(context) == []
    assert all(row["details"] is None for row in rows)

    # The table is from version 13 (table_versions), so a version 9 file lacks it without fault (ADR-0159).
    uf.permissions(firefox / FIREFOX / "permissions.sqlite", version=9)
    context, rows = _run(tmp_path, firefox, "firefox_origin_interactions")
    assert (rows, _codes(context)) == ([], [])


def test_webappsstore_reads_both_files_and_names_the_origin_by_its_key(tmp_path: Path, firefox: Path) -> None:
    uf.webappsstore(firefox / FIREFOX / "webappsstore.sqlite")
    uf.webappsstore(firefox / FIREFOX / "storage" / "ls-archive.sqlite")

    context, rows = _run(tmp_path, firefox, "firefox_webappsstore")

    assert _codes(context) == []
    assert {(row["source_file"].rsplit("/", 1)[-1], row["origin_key"], row["key"], row["value"]) for row in rows} == {
        ("webappsstore.sqlite", "moc.elpmaxe.:https:443", "theme-webappsstore", "dark"),
        ("ls-archive.sqlite", "moc.elpmaxe.:https:443", "theme-ls-archive", "dark"),
    }


# ----------------------------------------------------------------------
# BRW-055: Firefox Local Storage (LSNG) and the session file
# ----------------------------------------------------------------------

LS_FILE = f"{FIREFOX}/storage/default/https+++example.test/ls/data.sqlite"


def _ls(tmp_path: Path, firefox: Path, rows: list[tuple[str, int, int, int, bytes]], **kwargs: Any) -> tuple[RunContext, list[dict[str, Any]]]:  # noqa: ANN401
    uf.local_storage(firefox / LS_FILE, rows, **kwargs)
    return _run(tmp_path, firefox, "firefox_local_storage")


def _by_key(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {row["key"]: row for row in rows}


def test_the_four_shapes_of_a_local_storage_value_are_read(tmp_path: Path, firefox: Path) -> None:
    text = "héllo".encode()
    wide = "héllo".encode("utf-16-le")
    rows = [
        ("utf8", 5, 1, 0, text),
        ("utf8_snappy", 5, 1, 1, uf.snappy_literal(text)),
        ("utf16", 5, 0, 0, wide),
        ("utf16_snappy", 5, 0, 1, uf.snappy_literal(wide)),
    ]

    context, parsed = _ls(tmp_path, firefox, rows)

    assert _codes(context) == []
    by_key = _by_key(parsed)
    assert {key: row["value"] for key, row in by_key.items()} == dict.fromkeys(["utf8", "utf8_snappy", "utf16", "utf16_snappy"], "héllo")
    assert (by_key["utf16_snappy"]["conversion_type"], by_key["utf16_snappy"]["compression_type"], by_key["utf16_snappy"]["utf16_length"]) == (
        0,
        1,
        5,
    )
    # The origin and the maintenance times come from the database table, the origin not from the directory's name.
    assert {row["origin"] for row in parsed} == {"https://example.test"}
    assert {row["db_version"] for row in parsed} == {"80"}
    assert {(row["time_kind"], row["timestamp_unix_ms"]) for row in parsed if row["time_kind"]} == {("last_vacuum_time", 1700000000123)}
    assert {row["usage"] for row in parsed} == {120}


@pytest.mark.parametrize(
    ("conversion", "compression", "value"),
    [(2, 0, b"abc"), (1, 3, b"abc"), (1, 1, b"\x09\x10abcde")],
    ids=["unknown conversion", "unknown compression", "snappy that does not expand"],
)
def test_a_local_storage_value_that_cannot_be_read_keeps_its_row_and_its_bytes(
    tmp_path: Path, firefox: Path, conversion: int, compression: int, value: bytes
) -> None:
    rows = [("bad", 3, conversion, compression, value), ("good", 2, 1, 0, b"ok")]

    context, parsed = _ls(tmp_path, firefox, rows)

    assert _codes(context) == ["W_BROWSER_LOCAL_STORAGE_VALUE_UNPARSED"]
    by_key = _by_key(parsed)
    assert by_key["bad"]["value"] is None
    assert by_key["bad"]["details"] == {"unparsed_value": value.hex()}
    assert by_key["good"]["value"] == "ok"


@pytest.mark.parametrize(("conversion", "raw"), [(1, b"\xff\xfe\xfd"), (0, "\ud800".encode("utf-16-le", "surrogatepass"))])
def test_a_value_that_is_not_text_of_its_declared_form_is_null_with_its_bytes(tmp_path: Path, firefox: Path, conversion: int, raw: bytes) -> None:
    context, parsed = _ls(tmp_path, firefox, [("binary", 1, conversion, 0, raw)])

    assert _codes(context) == []
    assert parsed[0]["value"] is None
    assert parsed[0]["details"] == {"undecodable_columns": {"value": raw.hex()}}


def test_a_local_storage_database_without_its_database_row_has_no_origin_or_times(tmp_path: Path, firefox: Path) -> None:
    context, parsed = _ls(tmp_path, firefox, [("k", 1, 1, 0, b"v")], origin=None)

    assert _codes(context) == []
    assert [(row["origin"], row["usage"], row["time_kind"], row["key"]) for row in parsed] == [(None, None, None, "k")]


def test_a_session_file_is_one_row_with_its_session_times(tmp_path: Path, firefox: Path) -> None:
    session = {"startTime": 1700000000123, "lastUpdate": 1700000100456, "recentCrashes": 2, "state": "running"}
    (firefox / FIREFOX / "sessionstore.jsonlz4").write_bytes(fx.mozlz4({"session": session, "windows": []}))
    (firefox / FIREFOX / "sessionstore-backups").mkdir()
    (firefox / FIREFOX / "sessionstore-backups" / "previous.jsonlz4").write_bytes(fx.mozlz4({"windows": []}))

    context, parsed = _run(tmp_path, firefox, "firefox_session_files")

    assert _codes(context) == []
    with_session = [row for row in parsed if row["source_file"].endswith("/sessionstore.jsonlz4")]
    assert {(row["time_kind"], row["timestamp_unix_ms"]) for row in with_session} == {("start_time", 1700000000123), ("last_update", 1700000100456)}
    assert {row["recent_crashes"] for row in with_session} == {2}
    assert with_session[0]["details"] == {"undeclared_keys": {"session.state": "running"}}
    # A file without ``session`` is still a row, with no value.
    without = [row for row in parsed if row["source_file"].endswith("previous.jsonlz4")]
    assert [(row["time_kind"], row["recent_crashes"], row["details"] or None) for row in without] == [(None, None, None)]


def test_a_local_storage_row_keeps_the_rowid_of_the_file_and_no_diagnostic_of_another_row(tmp_path: Path, firefox: Path) -> None:
    # "a" has rowid 1 and "b" rowid 42: row_id is the rowid of the file, not a count in key order.
    path = firefox / LS_FILE
    uf.local_storage(path, [("a", 1, 1, 0, b"ok")], origin=None)
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO data(rowid, key, utf16_length, conversion_type, compression_type, value) VALUES (42, 'b', 1, 1, 0, X'FE')")
        db.execute("INSERT INTO database VALUES (CAST(X'FF' AS TEXT), 0, 0, 0, 0)")
        db.commit()

    context, parsed = _run(tmp_path, firefox, "firefox_local_storage")

    by_key = _by_key(parsed)
    assert (by_key["a"]["row_id"], by_key["b"]["row_id"]) == (1, 42)
    # The origin cannot be read as text and every row says so; the bad value of "b" stays with "b".
    assert by_key["b"]["details"]["undecodable_columns"].keys() == {"origin", "value"}
    assert by_key["a"]["details"]["undecodable_columns"].keys() == {"origin"}
    assert _codes(context) == []


def test_a_local_storage_database_damaged_midway_keeps_the_rows_before_it(tmp_path: Path, firefox: Path) -> None:
    path = firefox / LS_FILE
    uf.local_storage(path, [(f"key-{index:04d}", 40, 1, 0, b"x" * 40) for index in range(1000)])
    fx.corrupt_page(path, 12)

    context, parsed = _run(tmp_path, firefox, "firefox_local_storage")

    assert 0 < len(parsed) < 1000
    assert any(code == "W_BROWSER_DATABASE_UNREADABLE" for code in _codes(context))
