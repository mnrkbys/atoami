# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The IndexedDB capability through the browser runner: keys, metadata and external objects (BRW-021, BRW-023; 14.27).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py and the keys by tests/fixtures/browser/indexeddb_files.py;
every name and value is made up here.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import indexeddb_files as idb
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_indexeddb"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
DIRECTORY = "https_a.test_0.indexeddb.leveldb"
ORIGIN = "https://a.test"
UNPARSED = "W_BROWSER_INDEXEDDB_VALUE_UNPARSED"
#: A value of V8's format that is just the boolean true (the header of wire format 15, then the tag).
VALUE = b"\xff\x0fT"


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    db_path = BrowserRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / PROFILE / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _log(root: Path, directory: str, *operations: tuple[str, ...], sequence: int = 1) -> None:
    """One write batch of the operations as the log of ``IndexedDB/<directory>``."""
    _write(root, f"IndexedDB/{directory}/000003.log", ldb.log(ldb.batch(sequence, *operations)))


def _pick(rows: list[dict[str, Any]], **match: object) -> dict[str, Any]:
    (row,) = (row for row in rows if all(row[name] == value for name, value in match.items()))
    return row


def _kinds(rows: list[dict[str, Any]]) -> list[str]:
    return [row["record_kind"] for row in rows]


# ----------------------------------------------------------------------
# BRW-021: keys and metadata
# ----------------------------------------------------------------------


def test_the_global_records_have_their_kinds_and_values(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", idb.global_key(0), idb.integer(5)),
        ("put", idb.global_key(1), idb.integer(256)),
        ("put", idb.global_key(2), idb.integer((16 << 32) | 21, 8)),
        ("put", idb.global_key(3), ldb.varint(1) + ldb.varint(3) + ldb.varint(2) + ldb.varint(9)),
        ("put", idb.global_key(4), b""),
        ("put", idb.global_key(5), idb.integer(13363303391354559)),
        ("put", idb.global_key(6), idb.integer(0)),
        ("put", idb.global_key(50, b"anything"), b"not read"),
        ("put", idb.global_key(100, ldb.varint(7)), b""),
        ("put", idb.database_name_key("https_a.test_0@1", "notes"), idb.integer(1)),
    ]
    _log(chrome, DIRECTORY, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert _kinds(rows) == [
        "schema_version",
        "max_database_id",
        "data_version",
        "recovery_blob_journal",
        "active_blob_journal",
        "earliest_sweep",
        "earliest_compaction",
        "scopes",
        "database_free_list",
        "database_name",
    ]
    assert [row["value"] for row in rows] == ["5", "256", str((16 << 32) | 21), "[[1,3],[2,9]]", "[]", "13363303391354559", "0", None, None, "1"]
    scopes, free, name = rows[7], rows[8], rows[9]
    assert scopes["raw_key"] == idb.global_key(50, b"anything").hex()
    assert (free["database_id"], free["raw_key"]) == (7, None)
    assert (name["database_id"], name["database_name"], name["origin"]) == (1, "notes", ORIGIN)
    assert all(row["bucket_id"] is None for row in rows)


def test_a_database_object_store_and_index_name_every_row_from_their_newest_put(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", idb.database_name_key("https_a.test_0@1", "old"), idb.integer(1)),
        ("put", idb.database_name_key("https_a.test_0@1", "notes"), idb.integer(1)),
        ("put", idb.store_meta_key(1, 2, 0), idb.string("memos")),
        ("put", idb.index_meta_key(1, 2, 31, 0), idb.string("by_title")),
        ("put", idb.record_key(1, 2, 1, idb.key_string("m1")), ldb.varint(1) + VALUE),
        ("put", idb.record_key(1, 2, 31, idb.key_string("t"), ldb.varint(0), idb.key_string("m1")), ldb.varint(1) + idb.key_string("m1")),
        ("put", idb.record_key(1, 9, 1, idb.key_string("lost")), ldb.varint(1) + VALUE),
        ("put", idb.record_key(5, 2, 1, idb.key_string("other db")), ldb.varint(1) + VALUE),
    ]
    _log(chrome, DIRECTORY, *operations)
    _write(chrome, f"IndexedDB/{DIRECTORY}/000005.log", ldb.log(ldb.batch(20, ("put", idb.store_meta_key(1, 2, 0), idb.string("renamed")))))

    _, rows = _run(tmp_path, chrome)

    named = {(row["record_kind"], row["primary_key"]): row for row in rows if row["record_kind"] in ("data", "index")}
    first = named["data", '"m1"']
    assert (first["database_id"], first["database_name"], first["object_store_id"], first["object_store_name"]) == (1, "notes", 2, "renamed")
    index = named["index", None] if ("index", None) in named else named["index", '"m1"']
    assert (index["index_id"], index["index_name"], index["index_key"], index["primary_key"]) == (31, "by_title", '"t"', '"m1"')
    assert (named["data", '"lost"']["object_store_id"], named["data", '"lost"']["object_store_name"]) == (9, None)
    assert (named["data", '"other db"']["database_name"], named["data", '"other db"']["object_store_name"]) == (None, None)
    # The record that holds a name is named by the newest put too.
    assert _pick(rows, record_kind="object_store_meta", sequence=3)["object_store_name"] == "renamed"


def test_the_metadata_of_a_database_an_object_store_and_an_index_has_a_field_name_and_a_typed_value(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", idb.database_meta_key(1, 0), idb.string("https_a.test_0@1")),
        ("put", idb.database_meta_key(1, 1), idb.string("notes")),
        ("put", idb.database_meta_key(1, 2), idb.string("")),
        ("put", idb.database_meta_key(1, 3), idb.integer(2)),
        ("put", idb.database_meta_key(1, 4), ldb.varint(300)),
        ("put", idb.database_meta_key(1, 5), ldb.varint(4)),
        ("put", idb.store_meta_key(1, 1, 0), idb.string("memos")),
        ("put", idb.store_meta_key(1, 1, 1), idb.path_string("id")),
        ("put", idb.store_meta_key(1, 1, 2), b"\x01"),
        ("put", idb.store_meta_key(1, 1, 3), b"\x00"),
        ("put", idb.store_meta_key(1, 1, 4), idb.integer(12)),
        ("put", idb.store_meta_key(1, 1, 5), idb.integer(31)),
        ("put", idb.store_meta_key(1, 1, 6), b"\x01"),
        ("put", idb.store_meta_key(1, 1, 7), idb.integer(8)),
        ("put", idb.index_meta_key(1, 1, 30, 0), idb.string("by_a")),
        ("put", idb.index_meta_key(1, 1, 30, 1), b"\x01"),
        ("put", idb.index_meta_key(1, 1, 30, 2), idb.path_array("a", "b")),
        ("put", idb.index_meta_key(1, 1, 30, 3), b"\x00"),
    ]
    _log(chrome, DIRECTORY, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["record_kind"], row["meta_field"], row["value"]) for row in rows] == [
        ("database_meta", "origin_name", '"https_a.test_0@1"'),
        ("database_meta", "database_name", '"notes"'),
        ("database_meta", "string_version", '""'),
        ("database_meta", "max_object_store_id", "2"),
        ("database_meta", "version", "300"),
        ("database_meta", "blob_number_generator", "4"),
        ("object_store_meta", "name", '"memos"'),
        ("object_store_meta", "key_path", '"id"'),
        ("object_store_meta", "auto_increment", "true"),
        ("object_store_meta", "evictable", "false"),
        ("object_store_meta", "last_version", "12"),
        ("object_store_meta", "max_index_id", "31"),
        ("object_store_meta", "has_key_path", "true"),
        ("object_store_meta", "key_generator_current_number", "8"),
        ("index_meta", "name", '"by_a"'),
        ("index_meta", "unique", "true"),
        ("index_meta", "key_path", '["a","b"]'),
        ("index_meta", "multi_entry", "false"),
    ]
    assert (rows[14]["object_store_id"], rows[14]["index_id"], rows[14]["index_name"], rows[14]["object_store_name"]) == (1, 30, "by_a", "memos")


def test_a_key_path_is_null_a_string_an_array_or_the_old_form_without_a_prefix(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", idb.store_meta_key(1, 1, 1), idb.path_null()),
        ("put", idb.store_meta_key(1, 2, 1), idb.string("legacy")),
        ("put", idb.store_meta_key(1, 3, 1), idb.path_array()),
        ("put", idb.store_meta_key(1, 4, 1), b"\0\0\x07"),
    ]
    _log(chrome, DIRECTORY, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [row["value"] for row in rows] == [None, '"legacy"', "[]", None]
    assert [row["details"] for row in rows] == [None, None, None, {"unparsed_value": "000007"}]


def test_an_unknown_field_number_is_other_and_a_value_of_the_wrong_form_is_kept_as_hexadecimal_without_a_warning(
    tmp_path: Path, chrome: Path
) -> None:
    operations = [
        ("put", idb.store_meta_key(1, 1, 99), b"abc"),
        ("put", idb.index_meta_key(1, 1, 30, 99), b"abc"),
        ("put", idb.database_meta_key(1, 3), b""),
        ("put", idb.database_meta_key(1, 4), b"\x80"),
        ("put", idb.store_meta_key(1, 1, 2), b"\x01\x01"),
        ("put", idb.store_meta_key(1, 1, 4), b"\x01" * 9),
        ("put", idb.store_meta_key(1, 1, 0), b"\x00"),
        ("put", idb.global_key(100, ldb.varint(2)), b"not empty"),
    ]
    _log(chrome, DIRECTORY, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["record_kind"], row["meta_field"]) for row in rows] == [
        ("object_store_meta", "other"),
        ("index_meta", "other"),
        ("database_meta", "max_object_store_id"),
        ("database_meta", "version"),
        ("object_store_meta", "auto_increment"),
        ("object_store_meta", "last_version"),
        ("object_store_meta", "name"),
        ("database_free_list", None),
    ]
    assert [row["value"] for row in rows] == [None] * 8
    assert [row["details"]["unparsed_value"] for row in rows[2:]] == ["", "80", "0101", "01" * 9, "00", b"not empty".hex()]
    assert rows[0]["details"] is None


def test_numbers_of_several_bytes_in_a_prefix_and_a_value_are_read_little_endian(tmp_path: Path, chrome: Path) -> None:
    long_prefix = idb.prefix(70000, 258, 1, lengths=(3, 2, 1))
    operations = [
        ("put", long_prefix + idb.key_string("k"), ldb.varint(3) + VALUE),
        ("put", idb.prefix(1, 1, 2, lengths=(8, 8, 4)) + idb.key_number(7), idb.integer(300)),
        ("put", idb.record_key(1, 1, 2, idb.key_number(8)), idb.integer(128)),
        ("put", idb.record_key(1, 1, 2, idb.key_number(9)), idb.integer(2**40 + 5)),
    ]
    _log(chrome, DIRECTORY, *operations)

    _, rows = _run(tmp_path, chrome)

    assert _kinds(rows) == ["data", "exists", "exists", "exists"]
    assert [(row["database_id"], row["object_store_id"]) for row in rows] == [(70000, 258), (1, 1), (1, 1), (1, 1)]
    assert [row["record_version"] for row in rows] == [3, 300, 128, 2**40 + 5]


def test_data_exists_and_index_keys_carry_primary_keys_of_every_kind(tmp_path: Path, chrome: Path) -> None:
    nested = idb.key_array(idb.key_string("a"), idb.key_array(idb.key_number(1.5), idb.key_binary(b"\x01\xff")), idb.key_date(1_700_000_000_123))
    operations = [
        ("put", idb.record_key(1, 1, 1, idb.key_string("名前")), ldb.varint(1) + VALUE),
        ("put", idb.record_key(1, 1, 2, idb.key_number(5)), idb.integer(1)),
        ("put", idb.record_key(1, 1, 1, nested), ldb.varint(2) + VALUE),
        ("put", idb.record_key(1, 1, 1, idb.key_number(2**60)), ldb.varint(2) + VALUE),
        ("put", idb.record_key(1, 1, 1, idb.key_number(float("inf"))), ldb.varint(2) + VALUE),
        ("put", idb.record_key(1, 1, 1, idb.key_date(float("nan"))), ldb.varint(2) + VALUE),
        ("put", idb.record_key(1, 1, 31, idb.key_string("i"), ldb.varint(0), idb.key_number(3)), ldb.varint(4) + idb.key_number(3)),
        ("put", idb.record_key(1, 1, 31, idb.key_string("i"), ldb.varint(0)), ldb.varint(4) + idb.key_number(3)),
        ("put", idb.record_key(1, 1, 31, idb.key_string("i")), ldb.varint(4) + idb.key_number(3)),
        ("put", idb.record_key(1, 1, 40, idb.key_array(idb.key_number(1), idb.key_number(2)), ldb.varint(0), idb.key_string("p")), ldb.varint(1)),
    ]
    _log(chrome, DIRECTORY, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["record_kind"], row["index_id"], row["primary_key"], row["index_key"], row["record_version"]) for row in rows] == [
        ("data", None, '"名前"', None, 1),
        ("exists", None, "5", None, 1),
        ("data", None, '["a",[1.5,{"$type":"binary","base64":"Af8="}],{"$type":"date","value":"2023-11-14T22:13:20.123Z"}]', None, 2),
        ("data", None, str(2.0**60), None, 2),
        ("data", None, '{"$type":"number","value":"Infinity"}', None, 2),
        ("data", None, '{"$type":"date","value":null}', None, 2),
        ("index", 31, "3", '"i"', 4),
        ("index", 31, None, '"i"', 4),
        ("index", 31, None, '"i"', 4),
        ("index", 40, '"p"', "[1,2]", 1),
    ]
    assert [row["value"] for row in rows] == ["true", None, "true", "true", "true", "true", None, None, None, None]


def test_a_key_of_no_known_shape_is_other_with_its_bytes_and_no_value(tmp_path: Path, chrome: Path) -> None:
    keys = [
        b"\x00\x00\x00",  # a prefix with nothing after it
        b"\xff",  # lengths that run past the key
        idb.global_key(7),  # an unknown global type
        idb.global_key(0, b"\x00"),  # a byte too many
        idb.record_key(1, 1, 1, idb.key_string("k"), b"\x00"),  # a byte too many after the key
        idb.record_key(1, 1, 1, b"\x05"),  # an unknown key type
        idb.record_key(1, 1, 1, idb.key_string("cut")[:-1]),  # a string that is cut off
        idb.record_key(1, 1, 5, idb.key_string("k")),  # an index number that is no index
        idb.record_key(1, 1, 31, idb.key_string("k"), b"\x80"),  # a sequence number that is cut off
        idb.database_meta_key(1, 9),
        idb.store_meta_key(1, 1, 0) + b"\x00",
        idb.global_key(201, idb.sized("o")),  # a database name without the name
        b"",
    ]
    _log(chrome, DIRECTORY, *(("put", key, b"value") for key in keys))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert _kinds(rows) == ["other"] * len(keys)
    assert [row["raw_key"] for row in rows] == [key.hex() for key in keys]
    assert all(row["value"] is None and row["details"] is None for row in rows)


def test_a_deleted_record_has_the_columns_its_key_gives_and_a_put_overwrites_the_name_lookup_only_when_newer(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", idb.database_name_key("https_a.test_0@1", "notes"), idb.integer(1)),
        ("put", idb.store_meta_key(1, 1, 0), idb.string("memos")),
        ("put", idb.record_key(1, 1, 1, idb.key_string("m1")), ldb.varint(1) + VALUE),
        ("delete", idb.record_key(1, 1, 1, idb.key_string("m1"))),
        ("delete", idb.store_meta_key(1, 1, 0)),
        ("delete", idb.database_name_key("https_a.test_0@1", "gone")),
    ]
    _log(chrome, DIRECTORY, *operations)

    _, rows = _run(tmp_path, chrome)

    assert [(row["record_kind"], row["operation"], row["is_latest"]) for row in rows] == [
        ("database_name", "put", 1),
        ("object_store_meta", "put", 0),
        ("data", "put", 0),
        ("data", "delete", 1),
        ("object_store_meta", "delete", 1),
        ("database_name", "delete", 1),
    ]
    deleted = rows[3]
    assert (deleted["primary_key"], deleted["record_version"], deleted["value"], deleted["object_store_name"]) == ('"m1"', None, None, "memos")
    assert (rows[5]["database_name"], rows[5]["database_id"]) == ("gone", None)


def test_the_origin_comes_from_the_database_name_records_then_the_directory_name(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, "https_b.test_8080.indexeddb.leveldb", ("put", idb.global_key(0), idb.integer(5)))
    _log(chrome, "file__0.indexeddb.leveldb", ("put", idb.global_key(0), idb.integer(5)))
    _log(chrome, "odd.indexeddb.leveldb", ("put", idb.global_key(0), idb.integer(5)))
    _log(chrome, "https_c.test_0.indexeddb.leveldb", ("put", idb.database_name_key("https_named.test_443@2", "n"), idb.integer(1)))
    _log(
        chrome,
        "https_d.test_0.indexeddb.leveldb",
        ("put", idb.database_name_key("https_one.test_0", "n"), idb.integer(1)),
        ("put", idb.database_name_key("https_two.test_0", "n"), idb.integer(2)),
    )

    _, rows = _run(tmp_path, chrome)

    origins = {row["source_file"].split("/")[-2]: row["origin"] for row in rows if row["record_kind"] != "database_name"}
    assert origins == {
        "https_b.test_8080.indexeddb.leveldb": "https://b.test:8080",
        "file__0.indexeddb.leveldb": "file://",
        "odd.indexeddb.leveldb": None,
    }
    named = {row["source_file"].split("/")[-2]: row["origin"] for row in rows if row["record_kind"] == "database_name"}
    assert named["https_c.test_0.indexeddb.leveldb"] == "https://named.test:443"
    assert named["https_d.test_0.indexeddb.leveldb"] == "https://d.test"


def test_a_directory_under_web_storage_has_a_bucket_number_and_takes_its_origin_from_the_records_only(tmp_path: Path, chrome: Path) -> None:
    _write(
        chrome,
        "WebStorage/12/IndexedDB/indexeddb.leveldb/000003.log",
        ldb.log(ldb.batch(1, ("put", idb.database_name_key("https_p.test_0@1", "n"), idb.integer(1)))),
    )
    _write(chrome, "WebStorage/13/IndexedDB/indexeddb.leveldb/000003.log", ldb.log(ldb.batch(1, ("put", idb.global_key(0), idb.integer(5)))))
    _log(chrome, DIRECTORY, ("put", idb.global_key(0), idb.integer(5)))

    _, rows = _run(tmp_path, chrome)

    assert {row["bucket_id"]: row["origin"] for row in rows} == {12: "https://p.test", 13: None, None: ORIGIN}


# ----------------------------------------------------------------------
# BRW-023: external objects
# ----------------------------------------------------------------------

BLOB_DIRECTORY = f"{PROFILE.removeprefix('alice/')}/IndexedDB/https_a.test_0.indexeddb.blob"


def _external(chrome: Path, value: bytes, *, schema: int = 5, key: bytes | None = None) -> None:
    operations = [
        ("put", idb.global_key(0), idb.integer(schema)),
        ("put", key or idb.record_key(1, 1, 3, idb.key_string("m1")), value),
    ]
    _log(chrome, DIRECTORY, *operations)


def _blob(chrome: Path, relative: str, data: bytes = b"blob") -> Path:
    return _write(chrome, f"IndexedDB/https_a.test_0.indexeddb.blob/{relative}", data)


def test_an_external_object_row_lists_blobs_files_and_handles_with_their_paths(tmp_path: Path, chrome: Path) -> None:
    modified = 13363303391354559
    value = idb.external_blob(1, "image/png", 10) + idb.external_file(300, "text/plain", 20, "a.txt", modified) + idb.external_handle(b"\x01\xab")
    _external(chrome, value)
    _blob(chrome, "1/00/1")
    _blob(chrome, "1/01/12c")

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = _pick(rows, record_kind="external_object")
    assert row["primary_key"] == '"m1"'
    assert json.loads(row["value"]) == [
        {
            "object_type": 0,
            "blob_number": 1,
            "type": "image/png",
            "size": 10,
            "file_name": None,
            "last_modified": None,
            "token": None,
            "path": f"alice/{BLOB_DIRECTORY}/1/00/1",
            "exists": True,
        },
        {
            "object_type": 1,
            "blob_number": 300,
            "type": "text/plain",
            "size": 20,
            "file_name": "a.txt",
            "last_modified": "2024-06-19T20:43:11.354559Z",
            "token": None,
            "path": f"alice/{BLOB_DIRECTORY}/1/01/12c",
            "exists": True,
        },
        {"object_type": 2, "blob_number": None, "type": None, "size": None, "file_name": None, "last_modified": None, "token": "01ab"},
    ]


def test_a_file_that_is_absent_or_a_link_out_of_the_artifact_does_not_exist(tmp_path: Path, chrome: Path) -> None:
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret")
    _external(chrome, idb.external_blob(1, "", 1) + idb.external_blob(2, "", 1) + idb.external_file(3, "", 1, "", 0))
    link = _blob(chrome, "1/00/2")
    link.unlink()
    link.symlink_to(outside)
    _blob(chrome, "1/00/3", b"here")

    context, rows = _run(tmp_path, chrome)

    items = json.loads(_pick(rows, record_kind="external_object")["value"])
    assert [(item["blob_number"], item["exists"]) for item in items] == [(1, False), (2, False), (3, True)]
    assert items[2]["last_modified"] is None
    assert context.warnings == []


def test_the_external_objects_of_a_schema_version_3_directory_have_the_old_form(tmp_path: Path, chrome: Path) -> None:
    _external(chrome, idb.external_v3(2, "image/gif", size=77) + idb.external_v3(3, "text/csv", name="f.csv"), schema=3)
    _blob(chrome, "1/00/2")

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    items = json.loads(_pick(rows, record_kind="external_object")["value"])
    assert [(item["object_type"], item["blob_number"], item["type"], item["size"], item["file_name"], item["last_modified"]) for item in items] == [
        (0, 2, "image/gif", 77, None, None),
        (1, 3, "text/csv", None, "f.csv", None),
    ]
    assert [item["exists"] for item in items] == [True, False]


def test_the_schema_version_is_the_newest_put_of_the_directory(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", idb.global_key(0), idb.integer(5)),
        ("put", idb.record_key(1, 1, 3, idb.key_string("m1")), idb.external_v3(3, "text/csv", name="f.csv")),
        ("put", idb.global_key(0), idb.integer(3)),
    ]
    _log(chrome, DIRECTORY, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    (item,) = json.loads(_pick(rows, record_kind="external_object")["value"])
    assert (item["object_type"], item["blob_number"], item["file_name"]) == (1, 3, "f.csv")


@pytest.mark.parametrize(
    "value",
    [
        b"\x00\x01",  # a blob that stops after its number
        b"\x07",  # an object type that is none
        b"\x02\x05\x01",  # a handle whose token is cut off
        idb.external_blob(1, "t", 1) + b"\x00",  # an object that stops after its type byte
        b"\x01\x01" + idb.sized("t") + b"\x05",  # a file that stops after its size
    ],
)
def test_an_external_object_sequence_that_cannot_be_read_is_kept_as_hexadecimal_with_a_warning(tmp_path: Path, chrome: Path, value: bytes) -> None:
    _external(chrome, value)

    context, rows = _run(tmp_path, chrome)

    row = _pick(rows, record_kind="external_object")
    assert row["value"] is None
    assert row["details"] == {"unparsed_value": value.hex()}
    assert _codes(context) == [UNPARSED]
    assert "000003.log" in context.warnings[0]
    assert "offset=" in context.warnings[0]


def test_an_empty_external_object_value_is_an_empty_list(tmp_path: Path, chrome: Path) -> None:
    _external(chrome, b"")

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert _pick(rows, record_kind="external_object")["value"] == "[]"


# ----------------------------------------------------------------------
# BRW-021: keys and names that SQLite or the stack could not take
# ----------------------------------------------------------------------


def test_a_name_with_an_unpaired_surrogate_is_null_and_kept_as_its_bytes(tmp_path: Path, chrome: Path) -> None:
    broken = "a\ud800b"
    operations = [
        ("put", idb.database_name_key("https_a.test_0@1", broken), idb.integer(1)),
        ("put", idb.store_meta_key(1, 1, 0), idb.string(broken)),
        ("put", idb.index_meta_key(1, 1, 30, 0), idb.string("by")),
        ("put", idb.record_key(1, 1, 1, idb.key_string(broken)), ldb.varint(1) + VALUE),
        ("put", idb.record_key(1, 1, 30, idb.key_string("i"), ldb.varint(0), idb.key_string("p")), ldb.varint(1) + idb.key_string("p")),
    ]
    _log(chrome, DIRECTORY, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    name = _pick(rows, record_kind="database_name")
    assert name["database_name"] is None
    assert name["details"] == {"undecodable_columns": {"database_name": idb.string(broken).hex()}}
    meta = _pick(rows, record_kind="object_store_meta")
    assert meta["value"] == '"a\\ud800b"'  # a JSON escape, which UTF-8 can hold
    data = _pick(rows, record_kind="data")
    assert (data["object_store_name"], data["details"], data["primary_key"]) == (None, None, '"a\\ud800b"')
    assert _pick(rows, record_kind="index")["index_name"] == "by"


def test_an_origin_identifier_with_an_unpaired_surrogate_falls_back_to_the_directory_name(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, DIRECTORY, ("put", idb.database_name_key("https_a\ud800.test_0@1", "n"), idb.integer(1)))

    _, rows = _run(tmp_path, chrome)

    assert [row["origin"] for row in rows] == [ORIGIN]


def test_a_key_whose_numbers_do_not_fit_a_signed_integer_is_other(tmp_path: Path, chrome: Path) -> None:
    big = 2**63
    keys = [
        idb.prefix(big, 1, 1, lengths=(8, 1, 1)) + idb.key_string("k"),
        idb.prefix(1, big, 1, lengths=(1, 8, 1)) + idb.key_string("k"),
        idb.prefix(1, 1, 2**32 - 1, lengths=(1, 1, 4)) + idb.key_string("k"),
        idb.prefix(1, 0, 0) + b"\x32" + ldb.varint(big) + b"\x00",
    ]
    _log(chrome, DIRECTORY, *(("put", key, ldb.varint(1)) for key in keys))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert _kinds(rows) == ["other", "other", "index", "other"]
    assert [row["database_id"] for row in rows] == [None, None, 1, None]


def test_an_array_key_nested_too_deep_is_other_and_does_not_stop_the_run(tmp_path: Path, chrome: Path) -> None:
    def nested(depth: int) -> bytes:
        key = idb.key_number(1)
        for _ in range(depth):
            key = idb.key_array(key)
        return key

    _log(
        chrome,
        DIRECTORY,
        ("put", idb.record_key(1, 1, 1, nested(30)), ldb.varint(1) + VALUE),
        ("put", idb.record_key(1, 1, 1, nested(5000)), ldb.varint(1) + VALUE),
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert _kinds(rows) == ["data", "other"]


def test_a_directory_number_or_port_that_is_not_a_plain_bounded_number_stays_unresolved_and_the_rest_is_read(tmp_path: Path, chrome: Path) -> None:
    record = ("put", idb.global_key(0), idb.integer(5))
    for bucket in ("9223372036854775808", "²", "٣", "7"):
        _write(chrome, f"WebStorage/{bucket}/IndexedDB/indexeddb.leveldb/000003.log", ldb.log(ldb.batch(1, record)))
    _log(chrome, DIRECTORY, ("put", idb.database_name_key(f"https_big.test_{'9' * 4301}@1", "n"), idb.integer(1)))
    _log(chrome, "https_p.test_80000.indexeddb.leveldb", record)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    buckets = {row["source_file"].split("/")[-4]: row["bucket_id"] for row in rows if "WebStorage" in row["source_file"]}
    assert buckets == {"9223372036854775808": None, "²": None, "٣": None, "7": 7}
    assert [row["origin"] for row in rows if row["source_file"].split("/")[-2] == DIRECTORY] == [ORIGIN]
    assert [row["origin"] for row in rows if "https_p.test" in row["source_file"]] == [None]
