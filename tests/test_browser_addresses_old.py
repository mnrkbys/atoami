# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The address tables of Chromium versions before 134 and the Google Payments addresses (BRW-066; ADR-0144).

The files are synthetic: the tables carry the columns Chromium's source gives them for the version each test names.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import load_catalog
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import synthetic as fx
from tests.fixtures.browser import unstored_files as uf

if TYPE_CHECKING:
    from pathlib import Path

CHROME = f"alice/{fx.CHROME_ROOT}"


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


def _web_data(root: Path) -> Path:
    return root / CHROME / "Default" / "Web Data"


def test_the_two_stores_of_versions_107_to_133_are_read_with_the_table_each_row_came_from(tmp_path: Path, chrome: Path) -> None:
    uf.separate_address_stores(_web_data(chrome), version=120)

    context, rows = _run(tmp_path, chrome, "chromium_addresses")
    _, tokens = _run(tmp_path, chrome, "chromium_address_tokens")

    assert _codes(context) == []
    parents = {(row["source_table"], row["row_id"], row["guid"]) for row in rows}
    # The rowid of the two tables collides; the table keeps the rows apart.
    assert parents == {("contact_info", 1, "account-1"), ("local_addresses", 1, "device-1")}
    # record_type is the column of version 134 and later: absent from these tables, it stays null rather than being made up.
    assert {row["record_type"] for row in rows} == {None}
    assert {row["db_version"] for row in rows} == {"120"}
    assert {(row["source_table"], row["row_id"], row["guid"], row["value"]) for row in tokens} == {
        ("contact_info_type_tokens", 1, "account-1", "1 Account Road"),
        ("local_addresses_type_tokens", 1, "device-1", "2 Device Road"),
    }


def test_the_tables_of_a_file_are_read_in_the_order_the_catalog_names_them(tmp_path: Path, chrome: Path) -> None:
    uf.separate_address_stores(_web_data(chrome), version=120, edge=True)

    _, rows = _run(tmp_path, chrome, "chromium_addresses")
    _, tokens = _run(tmp_path, chrome, "chromium_address_tokens")

    assert {row["source_table"] for row in rows} == {"contact_info", "local_addresses", "edge_server_addresses"}
    assert {row["source_table"] for row in tokens} == {"contact_info_type_tokens", "local_addresses_type_tokens", "edge_server_addresses_type_tokens"}
    edge = next(row for row in rows if row["source_table"] == "edge_server_addresses" and row["time_kind"] == "use_date")
    assert (edge["guid"], edge["timestamp_unix_ms"]) == ("edge-1", uf.UNIX_SECONDS * 1000)


def test_a_version_134_file_names_its_table_too(tmp_path: Path, chrome: Path) -> None:
    uf.addresses(_web_data(chrome), version=158)

    _, rows = _run(tmp_path, chrome, "chromium_addresses")
    _, tokens = _run(tmp_path, chrome, "chromium_address_tokens")

    assert {row["source_table"] for row in rows} == {"addresses"}
    assert {row["source_table"] for row in tokens} == {"address_type_tokens"}
    assert {row["record_type"] for row in rows} == {0}


@pytest.mark.parametrize(
    ("version", "warns"),
    [
        # A file that has none of the tables warns only when its version should have them.
        (106, False),
        (107, True),
        (133, True),
        (158, True),
    ],
)
def test_a_missing_address_table_warns_only_inside_the_versions_that_have_it(tmp_path: Path, chrome: Path, version: int, warns: bool) -> None:  # noqa: FBT001
    uf.bare_web_data(_web_data(chrome), version=version)

    for capability in ("chromium_addresses", "chromium_address_tokens"):
        context, rows = _run(tmp_path, chrome, capability)
        assert (rows, _codes(context)) == ([], ["W_BROWSER_TABLE_ABSENT"] if warns else [])


def test_a_table_that_exists_is_read_outside_the_versions_and_an_absent_sibling_is_no_warning(tmp_path: Path, chrome: Path) -> None:
    # Only contact_info exists (an account without device addresses): the other tables are not an absence.
    uf.separate_address_stores(_web_data(chrome), version=120)
    import sqlite3  # noqa: PLC0415 -- only this test edits the file

    with sqlite3.connect(_web_data(chrome)) as db:
        db.execute("DROP TABLE local_addresses")
        db.execute("DROP TABLE local_addresses_type_tokens")

    context, rows = _run(tmp_path, chrome, "chromium_addresses")

    assert _codes(context) == []
    assert {row["source_table"] for row in rows} == {"contact_info"}


def test_the_google_payments_addresses_join_their_metadata_and_read_the_use_date_as_webkit(tmp_path: Path, chrome: Path) -> None:
    uf.server_addresses(_web_data(chrome), version=120)

    context, rows = _run(tmp_path, chrome, "chromium_server_addresses")

    assert _codes(context) == []
    by_id = {row["address_id"]: row for row in rows}
    first = by_id["p-1"]
    assert (first["recipient_name"], first["street_address"], first["address_1"], first["address_2"], first["postal_code"]) == (
        "Alice Example",
        "1 Pay Street",
        "CA",
        "Pay City",
        "90001",
    )
    assert (first["use_count"], first["has_converted"], first["use_date"], first["use_date_unix_ms"]) == (
        4,
        1,
        fx.WEBKIT_TRAP_ISO,
        fx.WEBKIT_TRAP_UNIX_MS,
    )
    # A server address without a metadata row is still a row; its use is unknown.
    second = by_id["p-2"]
    assert (second["use_count"], second["use_date"], second["has_converted"]) == (None, None, None)
    assert {row["row_id"] for row in rows} == {1, 2}


def test_server_addresses_without_the_metadata_table_keep_their_rows(tmp_path: Path, chrome: Path) -> None:
    uf.server_addresses(_web_data(chrome), version=100, metadata=False)

    context, rows = _run(tmp_path, chrome, "chromium_server_addresses")

    assert (_codes(context), len(rows), {row["use_date"] for row in rows}) == ([], 2, {None})


@pytest.mark.parametrize(("version", "warns"), [(99, True), (120, True), (121, False), (158, False)])
def test_missing_server_addresses_warn_only_in_the_versions_before_121(tmp_path: Path, chrome: Path, version: int, warns: bool) -> None:  # noqa: FBT001
    uf.bare_web_data(_web_data(chrome), version=version)

    context, rows = _run(tmp_path, chrome, "chromium_server_addresses")

    assert (rows, _codes(context)) == ([], ["W_BROWSER_TABLE_ABSENT"] if warns else [])


def test_a_file_without_a_version_warns_for_a_missing_table(tmp_path: Path, chrome: Path) -> None:
    import sqlite3  # noqa: PLC0415

    with sqlite3.connect(_web_data(chrome)) as db:
        db.execute("CREATE TABLE unrelated (x INTEGER)")

    for capability in ("chromium_addresses", "chromium_server_addresses"):
        context, _ = _run(tmp_path, chrome, capability)
        assert _codes(context) == ["W_BROWSER_TABLE_ABSENT"]


@pytest.mark.parametrize("version", ["²", "\uff11\uff12"])
def test_a_version_that_is_not_a_number_is_unknown_and_the_run_goes_on(tmp_path: Path, chrome: Path, version: str) -> None:
    # str.isdigit accepts these, int() does not: the file warns for a missing table instead of failing the capability.
    import sqlite3  # noqa: PLC0415

    uf.bare_web_data(_web_data(chrome), version=1)
    with sqlite3.connect(_web_data(chrome)) as db:
        db.execute("UPDATE meta SET value = ? WHERE key = 'version'", (version,))

    for capability in ("chromium_addresses", "chromium_address_tokens", "chromium_server_addresses"):
        context, rows = _run(tmp_path, chrome, capability)
        assert (rows, _codes(context)) == ([], ["W_BROWSER_TABLE_ABSENT"])


# ----------------------------------------------------------------------
# chromium_autofill_profiles (version 112 and earlier)
# ----------------------------------------------------------------------


def _profiles(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """One parent row per address by ``guid``; the child rows of a parent repeat its columns."""
    return {row["guid"]: row for row in rows}


def test_each_address_is_a_row_with_its_side_tables_as_arrays(tmp_path: Path, chrome: Path) -> None:
    uf.old_address_profiles(_web_data(chrome), version=98)

    context, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    assert _codes(context) == []
    alice = _profiles(rows)["p-1"]
    assert (alice["source_table"], alice["row_id"], alice["db_version"]) == ("autofill_profiles", 1, "98")
    assert (alice["company_name"], alice["street_address"], alice["city"], alice["origin"], alice["use_count"]) == (
        "Acme",
        "1 Old Road",
        "Oldtown",
        "https://example.test/form",
        3,
    )
    # Every row of a side table is kept, in rowid order, under the side table's own column names.
    assert alice["emails"] == [{"email": "alice@example.test"}, {"email": "alice2@example.test"}]
    assert alice["phones"] == [{"number": "+15550100"}, {"number": "+15550101"}]
    assert alice["names"] == [{"first_name": "Alice", "middle_name": "", "last_name": "Example", "full_name": "Alice Example"}]
    assert alice["structured_address"] == [{"street_address": "1 Old Road", "street_address_status": 2, "city": "Oldtown"}]
    assert alice["birthdates"] == [{"day": 1, "month": 2, "year": 1990}]
    assert {(row["time_kind"], row["timestamp_unix_ms"]) for row in rows if row["guid"] == "p-1"} == {
        ("use_date", uf.UNIX_SECONDS * 1000),
        ("date_modified", (uf.UNIX_SECONDS - 60) * 1000),
    }
    # A table that has no row of this address gives [], not null.
    bob = _profiles(rows)["p-2"]
    assert (bob["emails"], bob["phones"], bob["birthdates"]) == ([], [], [])
    assert (alice["in_trash"], bob["in_trash"]) == (0, 1)


def test_an_address_only_the_trash_or_a_side_table_names_is_still_a_row(tmp_path: Path, chrome: Path) -> None:
    uf.old_address_profiles(_web_data(chrome), version=98)

    _, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    profiles = _profiles(rows)
    assert set(profiles) == {"p-1", "p-2", "orphan-trash", "orphan-mail"}
    trash, mail = profiles["orphan-trash"], profiles["orphan-mail"]
    # The guid is kept, the autofill_profiles columns are null, and the row is placed by the first table that names the guid.
    assert (trash["source_table"], trash["row_id"], trash["in_trash"]) == ("autofill_profiles_trash", 2, 1)
    assert (mail["source_table"], mail["row_id"], mail["in_trash"]) == ("autofill_profile_emails", 3, 0)
    assert mail["emails"] == [{"email": "ghost@example.test"}]
    assert (mail["company_name"], mail["use_count"], mail["time_kind"], mail["names"]) == (None, None, None, [])
    # No two rows share a place, although the rowids of different tables collide.
    places = [(row["source_table"], row["row_id"]) for row in rows if row["time_kind"] in (None, "use_date")]
    assert len(places) == len(set(places)) == 4


def test_an_orphan_is_placed_by_the_first_table_in_the_stated_order(tmp_path: Path, chrome: Path) -> None:
    import sqlite3  # noqa: PLC0415

    uf.old_address_profiles(_web_data(chrome), version=98)
    with sqlite3.connect(_web_data(chrome)) as db:
        db.execute("INSERT INTO autofill_profile_addresses VALUES ('both', '3 Ghost Road', 0, 'Ghosttown')")
        db.execute("INSERT INTO autofill_profile_phones VALUES ('both', '+15550199')")
        db.execute("INSERT INTO autofill_profiles_trash VALUES ('both')")

    _, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    both = _profiles(rows)["both"]
    # The trash comes before every side table, and the first rowid of the guid in that table is the row_id.
    assert (both["source_table"], both["row_id"], both["in_trash"]) == ("autofill_profiles_trash", 3, 1)
    assert (both["phones"], both["structured_address"]) == (
        [{"number": "+15550199"}],
        [{"street_address": "3 Ghost Road", "street_address_status": 0, "city": "Ghosttown"}],
    )


@pytest.mark.parametrize(
    ("side_tables", "absent"),
    [
        ((), ("names", "emails", "phones", "structured_address", "birthdates")),
        (("names", "emails"), ("phones", "structured_address", "birthdates")),
        (("names", "emails", "phones"), ("structured_address", "birthdates")),
    ],
)
def test_a_side_table_the_file_lacks_is_null_and_the_trash_flag_is_null_without_the_trash_table(
    tmp_path: Path, chrome: Path, side_tables: tuple[str, ...], absent: tuple[str, ...]
) -> None:
    uf.old_address_profiles(_web_data(chrome), version=82, side_tables=side_tables)

    context, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    assert _codes(context) == []
    alice = _profiles(rows)["p-1"]
    assert {column: alice[column] for column in absent} == dict.fromkeys(absent)
    assert alice["in_trash"] is None
    # A guid only the e-mail table names is a row too, whenever that table is there.
    assert set(_profiles(rows)) == {"p-1", "p-2", *(["orphan-mail"] if "emails" in side_tables else [])}


def test_the_trash_flag_is_zero_when_the_trash_table_exists_and_the_address_is_not_in_it(tmp_path: Path, chrome: Path) -> None:
    uf.old_address_profiles(_web_data(chrome), version=98, side_tables=("trash",))

    _, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    profiles = _profiles(rows)
    assert (profiles["p-1"]["in_trash"], profiles["p-2"]["in_trash"], profiles["p-1"]["emails"]) == (0, 1, None)
    assert "orphan-trash" in profiles


def test_version_113_has_the_table_but_no_row(tmp_path: Path, chrome: Path) -> None:
    uf.old_address_profiles(_web_data(chrome), version=113, rows=False)

    context, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    assert (rows, _codes(context)) == ([], [])


@pytest.mark.parametrize(("version", "warns"), [(82, True), (113, True), (114, False), (158, False)])
def test_no_address_table_warns_only_in_the_versions_before_114(tmp_path: Path, chrome: Path, version: int, warns: bool) -> None:  # noqa: FBT001
    uf.bare_web_data(_web_data(chrome), version=version)

    context, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    assert (rows, _codes(context)) == ([], ["W_BROWSER_TABLE_ABSENT"] if warns else [])


def test_a_file_that_has_only_a_side_table_still_gives_its_addresses(tmp_path: Path, chrome: Path) -> None:
    import sqlite3  # noqa: PLC0415

    uf.old_address_profiles(_web_data(chrome), version=98)
    with sqlite3.connect(_web_data(chrome)) as db:
        db.execute("DROP TABLE autofill_profiles")

    context, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    assert _codes(context) == []
    assert {row["guid"]: row["source_table"] for row in rows} == {
        "p-1": "autofill_profile_names",
        "p-2": "autofill_profiles_trash",
        "orphan-trash": "autofill_profiles_trash",
        "orphan-mail": "autofill_profile_emails",
    }


def _details(row: dict[str, Any]) -> dict[str, Any]:
    details = row["details"]
    return json.loads(details) if isinstance(details, str) else (details or {})


def test_a_nested_value_that_is_not_utf8_is_null_with_its_bytes_in_details(tmp_path: Path, chrome: Path) -> None:
    import sqlite3  # noqa: PLC0415

    uf.old_address_profiles(_web_data(chrome), version=98)
    with sqlite3.connect(_web_data(chrome)) as db:
        db.execute("UPDATE autofill_profile_names SET first_name = CAST(x'ff' AS TEXT) WHERE guid = 'p-1'")
        db.execute("UPDATE autofill_profile_emails SET email = CAST(x'fe41' AS TEXT) WHERE email = 'alice2@example.test'")

    context, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    alice = _profiles(rows)["p-1"]
    # The value is null, not a string of hex that looks like one; where it was is told by the array position and the column.
    assert alice["names"][0]["first_name"] is None
    assert alice["emails"] == [{"email": "alice@example.test"}, {"email": None}]
    assert _details(alice)["undecodable_columns"] == {"names[0].first_name": "ff", "emails[1].email": "fe41"}
    assert _codes(context) == []


def test_side_rows_whose_guid_cannot_join_an_address_are_rows_of_their_own(tmp_path: Path, chrome: Path) -> None:
    import sqlite3  # noqa: PLC0415

    uf.old_address_profiles(_web_data(chrome), version=98)
    with sqlite3.connect(_web_data(chrome)) as db:
        db.execute("INSERT INTO autofill_profile_emails VALUES (CAST(x'fe' AS TEXT), 'bad-text@example.test')")
        db.execute("INSERT INTO autofill_profile_emails VALUES (x'414243', 'blob@example.test')")
        db.execute("INSERT INTO autofill_profile_emails VALUES (NULL, 'null@example.test')")
        db.execute("INSERT INTO autofill_profiles_trash VALUES (NULL)")

    context, rows = _run(tmp_path, chrome, "chromium_autofill_profiles")

    by_email = {row["emails"][0]["email"]: row for row in rows if row["guid"] is None and row["source_table"] == "autofill_profile_emails"}
    assert set(by_email) == {"bad-text@example.test", "blob@example.test", "null@example.test"}
    # Each keeps its place in the file (the existing rowids 4, 5 and 6) and the raw guid as a column would: no hex string is made a guid.
    assert [by_email[email]["row_id"] for email in ("bad-text@example.test", "blob@example.test", "null@example.test")] == [4, 5, 6]
    assert _details(by_email["bad-text@example.test"])["undecodable_columns"] == {"guid": "fe"}
    assert _details(by_email["blob@example.test"])["mismatched_columns"] == {"guid": "414243"}
    assert "mismatched_columns" not in _details(by_email["null@example.test"])
    assert "414243" not in {row["guid"] for row in rows}
    assert _codes(context) == ["W_BROWSER_VALUE_TYPE_MISMATCH"]
    # A trash row without a usable guid is a deleted address that is still a row.
    trash = next(row for row in rows if row["source_table"] == "autofill_profiles_trash" and row["guid"] is None)
    assert (trash["row_id"], trash["in_trash"]) == (3, 1)
    # The addresses that have a guid are unchanged.
    assert set(_profiles(rows)) >= {"p-1", "p-2", "orphan-trash", "orphan-mail", None}


# ----------------------------------------------------------------------
# BRW-071: Edge's autofill_profile_edge_extended (ADR-0148)
# ----------------------------------------------------------------------


def test_edges_extended_addresses_are_rows_as_written(tmp_path: Path, chrome: Path) -> None:
    uf.edge_extended_addresses(_web_data(chrome))

    context, rows = _run(tmp_path, chrome, "chromium_address_edge_extended")

    assert _codes(context) == []
    by_guid = {row["guid"]: row for row in rows}
    assert set(by_guid) == {"e-1", "e-2", "e-3"}
    first = by_guid["e-1"]
    # The birth date parts are strings, kept as written; the numeric columns stay numbers and nothing is named.
    assert (first["date_of_birth_day"], first["date_of_birth_month"], first["date_of_birth_year"]) == ("07", "03", "1990")
    assert (first["source"], first["source_id"], first["digital_id_category"], first["row_id"], first["db_version"]) == (2, "src-1", 1, 1, "138")
    partly = by_guid["e-2"]
    assert (partly["date_of_birth_day"], partly["date_of_birth_month"], partly["date_of_birth_year"], partly["source_id"]) == ("", "", "1985", None)
    assert (by_guid["e-3"]["date_of_birth_year"], by_guid["e-3"]["source"]) == (None, 0)


@pytest.mark.parametrize("version", [82, 120, 134, 158])
def test_a_file_without_the_edge_table_gives_nothing_and_no_warning(tmp_path: Path, chrome: Path, version: int) -> None:
    # Chrome's Web Data never has the table, whatever its version.
    uf.bare_web_data(_web_data(chrome), version=version)

    context, rows = _run(tmp_path, chrome, "chromium_address_edge_extended")

    assert (rows, _codes(context)) == ([], [])
