# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Firefox IndexedDB capability through the browser runner: tables, names, keys and files (BRW-033; docs/design/14-quality-and-ops.md 14.27).

The databases are written by tests/fixtures/browser/firefox_idb_files.py; every name and value is made up here.
"""

from __future__ import annotations

import json
import sqlite3
import struct
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import firefox_idb_files as fi
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "firefox_indexeddb"
PROFILE = "alice/AppData/Roaming/Mozilla/Firefox/Profiles/abcd1234.default"
IDB = f"{PROFILE}/storage/default/https+++a.test/idb"
DATABASE = f"{IDB}/1234abcd.sqlite"


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    db_path = BrowserChildTableRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserChildTableRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


@pytest.fixture
def artifact(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.firefox_places(root / PROFILE / "places.sqlite")  # the marker of a Firefox profile
    return root


def _database(artifact: Path, relative: str = DATABASE) -> sqlite3.Connection:
    connection = fi.database(artifact / relative)
    connection.execute("INSERT INTO database VALUES ('notes', 'https://a.test', 416, 1718829791123456, 0, 4096)")
    connection.execute("INSERT INTO object_store VALUES (1, 1, 'memos', 'id')")
    connection.execute("INSERT INTO object_store VALUES (2, 0, 'tags', NULL)")
    connection.execute("INSERT INTO object_store_index VALUES (5, 1, 'by_title', 'title', 1, 0, NULL, 0)")
    connection.execute("INSERT INTO object_store_index VALUES (6, 1, 'by_tag', 'tags', 0, 1, 'en-US', 0)")
    return connection


def _data(connection: sqlite3.Connection, store: int, key: bytes, data: bytes | int | None = None, file_ids: str | None = None) -> None:
    data = fi.inline(fi.pair(fi.NULL_TAG)) if data is None else data
    connection.execute("INSERT INTO object_data (object_store_id, key, file_ids, data) VALUES (?, ?, ?, ?)", (store, key, file_ids, data))


def _one(rows: list[dict[str, Any]], **match: object) -> dict[str, Any]:
    return next(row for row in rows if all(row[name] == value for name, value in match.items()))


def test_every_table_gives_rows_with_the_names_of_the_stores_and_indexes_and_a_running_row_number(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    _data(connection, 1, fi.string("m1"))
    _data(connection, 1, fi.string("m2"))
    connection.execute("INSERT INTO index_data VALUES (6, ?, ?, 1, NULL)", (fi.string("red"), fi.string("m1")))
    connection.execute("INSERT INTO unique_index_data VALUES (5, ?, 1, ?, NULL)", (fi.string("First"), fi.string("m1")))
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_kind.setdefault(row["record_kind"], []).append(row)
    assert {kind: len({row["row_id"] for row in group}) for kind, group in by_kind.items()} == {
        "database": 1,
        "object_store": 2,
        "index_meta": 2,
        "data": 2,
        "index": 2,
    }
    assert sorted({row["row_id"] for row in rows}) == list(range(9))
    assert {(row["storage"], row["origin"], row["database_name"]) for row in rows} == {("default", "https://a.test", "notes")}
    database = by_kind["database"][0]
    assert (database["database_version"], database["last_vacuum_size"]) == (416, 4096)
    assert {(row["time_kind"], row["timestamp"]) for row in by_kind["database"] if row["time_kind"]} == {
        ("last_vacuum_time", "2024-06-19T20:43:11.123456Z")
    }
    store = _one(by_kind["object_store"], object_store_id=1)
    assert (store["object_store_name"], store["auto_increment"], store["key_path"]) == ("memos", 1, "id")
    assert _one(by_kind["object_store"], object_store_id=2)["key_path"] is None
    meta = _one(by_kind["index_meta"], index_id=6)
    assert (meta["index_name"], meta["object_store_id"], meta["object_store_name"], meta["key_path"], meta["unique_index"], meta["multi_entry"], meta["locale"]) == (
        "by_tag", 1, "memos", "tags", 0, 1, "en-US"
    )  # fmt: skip
    assert sorted(row["primary_key"] for row in by_kind["data"]) == ['"m1"', '"m2"']
    assert all(row["object_store_name"] == "memos" and row["value"] == "null" for row in by_kind["data"])
    plain = _one(by_kind["index"], unique_index=0)
    unique = _one(by_kind["index"], unique_index=1)
    assert (plain["index_id"], plain["index_name"], plain["index_key"], plain["primary_key"], plain["object_store_name"]) == (
        6,
        "by_tag",
        '"red"',
        '"m1"',
        "memos",
    )
    assert (unique["index_name"], unique["index_key"]) == ("by_title", '"First"')


def test_a_database_in_the_permanent_and_temporary_storage_is_read_with_its_storage(tmp_path: Path, artifact: Path) -> None:
    for kind in ("permanent", "temporary"):
        connection = _database(artifact, f"{PROFILE}/storage/{kind}/moz-extension+++x/idb/ff00.sqlite")
        connection.commit()
        connection.close()

    _, rows = _run(tmp_path, artifact)

    assert {row["storage"] for row in rows} == {"permanent", "temporary"}


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (fi.number(1.5), "1.5"),
        (fi.number(-2.5), "-2.5"),
        (fi.number(0.0), "0"),
        (fi.number(7.0), "7"),
        (fi.number(2.0**60), str(2.0**60)),
        (fi.number(float("inf")), '{"$type":"number","value":"Infinity"}'),
        (fi.number(0.25, trim=True), "0.25"),
        (fi.number(1.0, trim=True), "1"),
        (fi.date(1_700_000_000_123), '{"$type":"date","value":"2023-11-14T22:13:20.123Z"}'),
        (fi.date(-86_400_000), '{"$type":"date","value":"1969-12-31T00:00:00.000Z"}'),
        (fi.string("abc"), '"abc"'),
        (fi.string(""), '""'),
        (fi.string("日本語"), '"日本語"'),
        (fi.string("éÿĀ"), '"éÿĀ"'),
        (fi.string("😀"), '"😀"'),
        (fi.string("a\ud800b"), '"a\\ud800b"'),
        (fi.binary(b"\x00\x01\x7e\x7f\xff"), '{"$type":"binary","base64":"AAF+f/8="}'),
        (fi.binary(b""), '{"$type":"binary","base64":""}'),
        (fi.array(), "[]"),
        (fi.array(fi.number(1.0)), "[1]"),
        (fi.array(fi.string("a"), fi.number(2.0), fi.date(0)), '["a",2,{"$type":"date","value":"1970-01-01T00:00:00.000Z"}]'),
        (fi.array(fi.array(fi.number(3.0))), "[[3]]"),
        (fi.array(fi.array()), "[[]]"),
        (fi.array(fi.string("x"), fi.array(fi.string("y"), fi.array())), '["x",["y",[]]]'),
        (bytes([0xF0]) + fi.number(5.0) + b"\0\0\0", "[[[5]]]"),
        (fi.string("a")[:-1], '"a"'),
    ],
)
def test_a_key_is_decoded_into_the_json_form_of_the_chromium_keys(tmp_path: Path, artifact: Path, key: bytes, expected: str) -> None:
    connection = _database(artifact)
    _data(connection, 1, key)
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    assert _one(rows, record_kind="data")["primary_key"] == expected


@pytest.mark.parametrize(
    "key",
    [b"", b"\x00", b"\x08abc", b"\x30abc\x00trailing", b"\x10", fi.array(fi.string("a"))[:-1] + b"\x99", bytes([0xA0] * 70) + b"\0"],
)
def test_a_key_that_does_not_read_is_null_with_its_bytes_in_details_and_no_warning(tmp_path: Path, artifact: Path, key: bytes) -> None:
    connection = _database(artifact)
    _data(connection, 1, key)
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    row = _one(rows, record_kind="data")
    expected_null = key != b"\x10"  # a number with all its bytes left out is the number 0
    if expected_null:
        assert (row["primary_key"], row["details"]) == (None, {"unparsed_key": {"primary_key": key.hex()}})
    assert context.warnings == []


def test_file_ids_name_each_file_by_kind_and_say_whether_it_is_there(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    _data(connection, 1, fi.string("a"), file_ids="3 -4 .5 /6 \\7 x8")
    _data(connection, 1, fi.string("b"), 0, file_ids=".1")
    connection.commit()
    connection.close()
    files = artifact / (DATABASE.removesuffix(".sqlite") + ".files")
    files.mkdir()
    (files / "3").write_bytes(b"blob")
    (files / "5").write_bytes(b"value")
    (files / "6").symlink_to(artifact.parent / "outside")
    (artifact.parent / "outside").write_bytes(b"secret")

    context, rows = _run(tmp_path, artifact)

    first = _one(rows, primary_key='"a"')
    # Firefox fails the whole row when an item of file_ids is not one it reads
    assert [w for w in context.warnings if "VALUE_UNPARSED" in w and "file_ids cannot be read" in w] != []
    assert len(context.warnings) == 1
    assert first["value"] is None
    assert (first["file_ids"], first["value_storage"]) == ("3 -4 .5 /6 \\7 x8", "inline")
    base = DATABASE.removesuffix(".sqlite") + ".files"
    assert first["files"] == [
        {"kind": "blob", "id": 3, "path": f"{base}/3", "exists": True},
        {"kind": "mutable_file", "id": 4, "path": f"{base}/4", "exists": False},
        {"kind": "external_value", "id": 5, "path": f"{base}/5", "exists": True},
        {"kind": "wasm_bytecode", "id": 6, "path": f"{base}/6", "exists": False},
        {"kind": "wasm_compiled", "id": 7, "path": f"{base}/7", "exists": False},
        {"kind": "unknown", "id": None, "path": None, "exists": False},
    ]
    second = _one(rows, primary_key='"b"')
    assert (second["value_storage"], second["files"][0]["exists"], second["value"]) == ("file", False, None)
    assert second["details"] == {"blob_absent": True}


def test_a_database_with_a_wal_file_is_read_with_the_rows_in_it(tmp_path: Path, artifact: Path) -> None:
    path = artifact / DATABASE
    connection = fi.database(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute("INSERT INTO database VALUES ('notes', 'https://a.test', 416, 0, 0, 0)")
    connection.execute("INSERT INTO object_store VALUES (1, 0, 'memos', NULL)")
    connection.commit()
    assert path.with_name(path.name + "-wal").exists()

    _, rows = _run(tmp_path, artifact)
    connection.close()

    assert {row["record_kind"] for row in rows} == {"database", "object_store"}


def test_a_table_the_file_lacks_is_a_warning_and_the_other_tables_are_read(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    connection.execute("DROP TABLE unique_index_data")
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    assert {row["record_kind"] for row in rows} >= {"database", "object_store", "index_meta"}
    assert any("W_BROWSER_TABLE_ABSENT" in warning and "unique_index_data" in warning for warning in context.warnings)


def test_a_file_that_is_not_a_database_is_a_warning_and_a_neighbour_is_read(tmp_path: Path, artifact: Path) -> None:
    (artifact / f"{IDB}").mkdir(parents=True, exist_ok=True)
    (artifact / IDB / "aaaa.sqlite").write_bytes(b"this is not a database at all")
    connection = _database(artifact)
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    assert "database" in {row["record_kind"] for row in rows}
    assert any(warning.startswith("W_BROWSER_DATABASE_UNREADABLE") for warning in context.warnings)


def test_a_text_that_is_not_utf8_is_null_with_its_bytes(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    connection.text_factory = bytes
    connection.execute("UPDATE object_store SET name = CAST(x'ff66' AS TEXT) WHERE id = 2")
    connection.commit()
    connection.close()

    _, rows = _run(tmp_path, artifact)

    row = _one(rows, record_kind="object_store", object_store_id=2)
    assert (row["object_store_name"], row["details"]) == (None, {"undecodable_columns": {"object_store_name": "ff66"}})


def test_a_file_id_beyond_int32_is_unknown_and_the_neighbouring_rows_are_kept(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    _data(connection, 1, fi.string("a"), file_ids="." + "9" * 5000)
    _data(connection, 1, fi.string("b"), file_ids="2147483648 2147483647")
    _data(connection, 1, fi.string("c"), file_ids="7")
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    assert len(context.warnings) == 2  # the rows of "a" and "b" hold an item that Firefox does not read
    unknown = {"kind": "unknown", "id": None, "path": None, "exists": False}
    assert _one(rows, primary_key='"a"')["files"] == [unknown]
    second = _one(rows, primary_key='"b"')["files"]
    assert (second[0], second[1]["id"]) == (unknown, 2147483647)
    assert _one(rows, primary_key='"c"')["files"][0]["id"] == 7


def test_a_column_the_file_lacks_is_null_and_not_its_own_name(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    connection.execute("ALTER TABLE object_store DROP COLUMN key_path")
    connection.commit()
    connection.close()

    _, rows = _run(tmp_path, artifact)

    stores = [row for row in rows if row["record_kind"] == "object_store"]
    assert [row["object_store_name"] for row in stores] == ["memos", "tags"]
    assert [row["key_path"] for row in stores] == [None, None]


def test_db_version_is_the_user_version_and_database_version_the_one_in_the_table(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    connection.execute("PRAGMA user_version = 33")
    connection.commit()
    connection.close()

    _, rows = _run(tmp_path, artifact)

    assert {row["db_version"] for row in rows} == {"33"}
    assert _one(rows, record_kind="database")["database_version"] == 416


# ----------------------------------------------------------------------
# Values
# ----------------------------------------------------------------------


def _files_directory(artifact: Path) -> Path:
    directory = artifact / (DATABASE.removesuffix(".sqlite") + ".files")
    directory.mkdir(exist_ok=True)
    return directory


def _unparsed(context: RunContext) -> list[str]:
    return [warning for warning in context.warnings if "W_BROWSER_INDEXEDDB_VALUE_UNPARSED" in warning]


def test_an_inline_value_is_snappy_and_a_clone_read_into_json(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    _data(connection, 1, fi.string("o"), fi.inline(fi.obj(fi.clone_string("a"), fi.i32(1), fi.clone_string("b"), fi.clone_string("x\ud800y"))))
    _data(connection, 1, fi.string("t"), fi.inline(fi.clone_string("日本")))
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    assert _one(rows, primary_key='"o"')["value"] == '{"a":1,"b":"x\\ud800y"}'
    assert _one(rows, primary_key='"t"')["value"] == '"日本"'


def test_a_value_in_a_file_is_framed_snappy_named_by_file_ids(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    _data(connection, 1, fi.string("big"), 1, file_ids="3 .7")
    connection.commit()
    connection.close()
    text = "z" * 200_000
    (_files_directory(artifact) / "7").write_bytes(fi.snappy_framed(fi.clone(fi.clone_string(text))))

    context, rows = _run(tmp_path, artifact)

    row = _one(rows, primary_key='"big"')
    assert context.warnings == []
    assert (row["value"], row["value_storage"]) == (f'"{text}"', "file")
    assert row["details"] == {}


def test_a_blob_in_a_value_names_the_file_of_file_ids_it_is(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    blob = fi.pair(0xFFFF8001, 0) + struct.pack("<Q", 4) + fi.byte_string("text/plain")
    _data(connection, 1, fi.string("ok"), fi.inline(blob), file_ids="3")
    _data(connection, 1, fi.string("bad"), fi.inline(blob), file_ids=None)
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    assert _one(rows, primary_key='"ok"')["value"] == '{"$type":"Blob","index":0,"size":4,"type":"text/plain"}'
    bad = _one(rows, primary_key='"bad"')
    assert bad["value"] is None
    assert len(_unparsed(context)) == 1


def test_a_value_that_cannot_be_read_is_null_with_its_bytes_and_a_warning_and_the_next_row_is_kept(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    broken = fi.inline(fi.pair(0xFFFF0000 + 100))
    _data(connection, 1, fi.string("a"), broken)
    _data(connection, 1, fi.string("b"), fi.inline(fi.i32(5)))
    _data(connection, 1, fi.string("c"), b"\x05not snappy")
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    first, second, third = (_one(rows, primary_key=f'"{name}"') for name in "abc")
    assert (first["value"], first["details"]) == (None, {"unparsed_value": broken.hex()})
    assert second["value"] == "5"
    assert (third["value"], third["details"]) == (None, {"unparsed_value": b"\x05not snappy".hex()})
    warnings = _unparsed(context)
    assert len(warnings) == 2
    assert all("row_id=" in warning and "1234abcd.sqlite" in warning for warning in warnings)


def test_a_file_that_cannot_be_read_is_null_with_its_path_and_a_warning(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    _data(connection, 1, fi.string("a"), 0, file_ids=".2")
    _data(connection, 1, fi.string("b"), 0, file_ids=".3")
    _data(connection, 1, fi.string("c"), 4, file_ids=".4")
    connection.commit()
    connection.close()
    directory = _files_directory(artifact)
    good = fi.snappy_framed(fi.clone(fi.pair(fi.NULL_TAG)))
    (directory / "2").write_bytes(good[:-3])  # cut off
    (directory / "3").write_bytes(good[:14] + bytes([good[14] ^ 1]) + good[15:])  # the CRC is wrong
    (directory / "4").write_bytes(good)

    context, rows = _run(tmp_path, artifact)

    base = DATABASE.removesuffix(".sqlite") + ".files"
    assert _one(rows, primary_key='"a"')["details"] == {"unparsed_file": f"{base}/2"}
    assert _one(rows, primary_key='"b"')["details"] == {"unparsed_file": f"{base}/3"}
    # the INTEGER names the fifth item of file_ids, which is not there
    assert _one(rows, primary_key='"c"')["details"] == {"unparsed_file": None}
    assert all(_one(rows, primary_key=f'"{name}"')["value"] is None for name in "abc")
    assert len(_unparsed(context)) == 3


def test_a_file_the_artifact_does_not_hold_is_absent_and_not_read(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    _data(connection, 1, fi.string("a"), 0, file_ids=".2")
    connection.commit()
    connection.close()
    outside = artifact.parent / "outside"
    outside.write_bytes(fi.snappy_framed(fi.clone(fi.i32(1))))
    (_files_directory(artifact) / "2").symlink_to(outside)

    context, rows = _run(tmp_path, artifact)

    row = _one(rows, primary_key='"a"')
    assert (row["value"], row["details"]) == (None, {"blob_absent": True})
    assert context.warnings == []


def test_a_file_that_cannot_be_checked_is_unparsed_and_not_absent(tmp_path: Path, artifact: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _database(artifact)
    _data(connection, 1, fi.string("a"), 0, file_ids=".2")
    _data(connection, 1, fi.string("b"), 0, file_ids=".3")
    connection.commit()
    connection.close()
    directory = _files_directory(artifact)
    good = fi.snappy_framed(fi.clone(fi.i32(1)))
    (directory / "2").write_bytes(good)
    (directory / "3").write_bytes(good)
    real = type(directory).is_file

    def is_file(path: Path, **kwargs: object) -> bool:
        if path.name == "2":
            raise PermissionError(13, "Permission denied")
        return real(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(type(directory), "is_file", is_file)

    context, rows = _run(tmp_path, artifact)

    base = DATABASE.removesuffix(".sqlite") + ".files"
    first = _one(rows, primary_key='"a"')
    assert (first["value"], first["details"]) == (None, {"unparsed_file": f"{base}/2"})
    assert _one(rows, primary_key='"b"')["value"] == "1"
    assert len(_unparsed(context)) == 1


def test_a_clone_whose_length_is_not_a_multiple_of_eight_is_unparsed(tmp_path: Path, artifact: Path) -> None:
    connection = _database(artifact)
    short = fi.snappy_literal(fi.clone(fi.clone_string("a"))[:-7])  # the padding of the string is cut off
    _data(connection, 1, fi.string("a"), short)
    _data(connection, 1, fi.string("b"), fi.inline(fi.clone_string("a")))
    connection.commit()
    connection.close()

    context, rows = _run(tmp_path, artifact)

    assert _one(rows, primary_key='"a"')["details"] == {"unparsed_value": short.hex()}
    assert _one(rows, primary_key='"b"')["value"] == '"a"'
    assert len(_unparsed(context)) == 1
