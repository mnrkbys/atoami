# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Local Storage and Session Storage capabilities through the browser runners (BRW-020; docs/design/14-quality-and-ops.md 14.27).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py; every key and value is made up here.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

LOCAL = "chromium_local_storage"
SESSION = "chromium_session_storage"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
WRITTEN, ACCESSED = 13363303391354559, 13363303400000000
WRITTEN_ISO, ACCESSED_ISO = "2024-06-19T20:43:11.354559Z", "2024-06-19T20:43:20.000000Z"
SITE = "https://a.test"


def _context(tmp_path: Path, capability: str) -> RunContext:
    return RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=tmp_path / "out"
    )


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = _context(tmp_path, capability)
    runner = BrowserChildTableRunner() if capability == LOCAL else BrowserRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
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


def _proto(*fields: tuple[int, int]) -> bytes:
    """A protobuf message of varint fields ``(number, value)``."""
    return b"".join(ldb.varint(number << 3) + ldb.varint(value) for number, value in fields)


def _latin1(text: str) -> bytes:
    return b"\x01" + text.encode("latin-1")


def _utf16(text: str) -> bytes:
    return b"\x00" + text.encode("utf-16-le")


def _data_key(storage_key: str, script_key: bytes) -> bytes:
    return b"_" + storage_key.encode() + b"\0" + script_key


def _pick(rows: list[dict[str, Any]], **match: object) -> dict[str, Any]:
    """The one row with these column values (a pattern-B export does not keep the order of the records)."""
    (row,) = (row for row in rows if all(row[name] == value for name, value in match.items()))
    return row


# ----------------------------------------------------------------------
# Local Storage
# ----------------------------------------------------------------------


def test_a_data_record_has_the_script_key_and_value_in_either_form_and_the_storage_key_split(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", _data_key(SITE, _latin1("name")), _latin1("caf\xe9")),
        ("put", _data_key(SITE, _utf16("キー")), _utf16("値")),
        ("put", _data_key(f"{SITE}/^0https://top.test", _latin1("k")), _latin1("v")),
        ("put", _data_key(f"{SITE}/^0https://top.test^31234^41", _latin1("n")), _latin1("w")),
    ]
    _write(chrome, "Local Storage/leveldb/000003.log", ldb.log(ldb.batch(5, *operations)))

    context, rows = _run(tmp_path, chrome, LOCAL)

    assert context.warnings == []
    assert [(r["record_kind"], r["origin"], r["top_level_site"], r["key"], r["value"]) for r in rows] == [
        ("data", SITE, None, "name", "café"),
        ("data", SITE, None, "キー", "値"),
        ("data", SITE, "https://top.test", "k", "v"),
        ("data", SITE, "https://top.test", "n", "w"),
    ]
    assert [r["storage_key"] for r in rows][2:] == [f"{SITE}/^0https://top.test", f"{SITE}/^0https://top.test^31234^41"]
    assert [(r["sequence"], r["operation"], r["is_latest"], r["row_id"]) for r in rows] == [
        (5, "put", 1, 0),
        (6, "put", 1, 1),
        (7, "put", 1, 2),
        (8, "put", 1, 3),
    ]
    assert {r["record_offset"] for r in rows} == {0}
    assert rows[0]["source_file"].endswith("Local Storage/leveldb/000003.log")
    assert {r["db_version"] for r in rows} == {None}
    assert {r["raw_key"] for r in rows} == {None}


def test_a_script_string_that_cannot_be_read_is_null_and_kept_in_the_details(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", _data_key(SITE, b"\x02plain"), b"\x02plain-value"),  # another form byte
        ("put", _data_key(SITE, _latin1("odd")), b"\x00a\x00b"[:4]),  # UTF-16 of an odd length
        ("put", _data_key(SITE, _latin1("empty")), b""),
        ("put", b"_\xff\xfe\0" + _latin1("badsite"), _latin1("1")),  # a storage key that is not UTF-8
    ]
    _write(chrome, "Local Storage/leveldb/000003.log", ldb.log(ldb.batch(1, *operations)))

    context, rows = _run(tmp_path, chrome, LOCAL)

    assert context.warnings == []
    first, second, third, fourth = rows
    assert (first["key"], first["value"]) == (None, None)
    assert first["details"]["undecodable_columns"] == {"key": b"\x02plain".hex(), "value": b"\x02plain-value".hex()}
    assert (second["key"], second["value"]) == ("odd", None)
    assert second["details"]["undecodable_columns"] == {"value": b"\x00a\x00b".hex()}
    assert (third["key"], third["value"], third["details"]["undecodable_columns"]) == ("empty", None, {"value": ""})
    assert (fourth["storage_key"], fourth["origin"]) == (None, None)
    assert "storage_key" in fourth["details"]["undecodable_columns"]


def test_the_meta_records_give_the_times_and_the_size_of_the_storage_key(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", b"META:" + SITE.encode(), _proto((1, WRITTEN), (2, 321))),
        ("put", b"METAACCESS:" + SITE.encode(), _proto((1, ACCESSED))),
        ("put", b"META:https://b.test", _proto((1, 0), (2, 5))),
        ("put", b"VERSION", b"1"),
    ]
    _write(chrome, "Local Storage/leveldb/000003.log", ldb.log(ldb.batch(1, *operations)))

    _, rows = _run(tmp_path, chrome, LOCAL)

    write = _pick(rows, record_kind="write_meta", origin=SITE)
    access = _pick(rows, record_kind="access_meta")
    zero = _pick(rows, origin="https://b.test")
    version = _pick(rows, record_kind="version")
    assert (write["record_kind"], write["origin"], write["size_bytes"], write["time_kind"], write["timestamp"]) == (
        "write_meta",
        SITE,
        321,
        "last_modified",
        WRITTEN_ISO,
    )
    assert (access["record_kind"], access["size_bytes"], access["time_kind"], access["timestamp"]) == (
        "access_meta",
        None,
        "last_accessed",
        ACCESSED_ISO,
    )
    # A time of 0 is no time: the record is a parent row without a child.
    assert (zero["size_bytes"], zero["time_kind"], zero["timestamp"]) == (5, None, None)
    assert (version["record_kind"], version["value"], version["origin"]) == ("version", "1", None)


def test_a_protobuf_value_skips_other_fields_and_one_that_cannot_be_read_is_null(tmp_path: Path, chrome: Path) -> None:
    other_fields = _proto((3, 9)) + ldb.varint(4 << 3 | 2) + ldb.varint(3) + b"abc" + ldb.varint(5 << 3 | 1) + bytes(8) + _proto((1, WRITTEN), (2, 7))
    operations = [
        ("put", b"META:https://a.test", other_fields),
        ("put", b"META:https://b.test", b"\x08"),  # a tag whose value is cut off
        ("put", b"META:https://c.test", ldb.varint(1 << 3 | 2) + ldb.varint(1) + b"x"),  # field 1 written as bytes
        ("put", b"METAACCESS:https://d.test", ldb.varint(1 << 3 | 5) + bytes(2)),  # a 32-bit field that is cut off
    ]
    _write(chrome, "Local Storage/leveldb/000003.log", ldb.log(ldb.batch(1, *operations)))

    _, rows = _run(tmp_path, chrome, LOCAL)

    skipped = _pick(rows, origin="https://a.test")
    cut, bytes_field = _pick(rows, origin="https://b.test"), _pick(rows, origin="https://c.test")
    short = _pick(rows, origin="https://d.test")
    assert (skipped["size_bytes"], skipped["timestamp"], skipped["details"]) == (7, WRITTEN_ISO, {})
    for row, raw in ((cut, b"\x08"), (bytes_field, ldb.varint(1 << 3 | 2) + ldb.varint(1) + b"x"), (short, ldb.varint(1 << 3 | 5) + bytes(2))):
        assert (row["size_bytes"], row["timestamp"], row["time_kind"]) == (None, None, None)
        assert row["details"] == {"unparsed_value": raw.hex()}


def test_a_key_of_no_known_shape_is_other_with_its_bytes_and_a_delete_has_only_the_columns_of_its_key(tmp_path: Path, chrome: Path) -> None:
    data = _data_key(SITE, _latin1("gone"))
    _write(
        chrome,
        "Local Storage/leveldb/000003.log",
        ldb.log(
            ldb.batch(1, ("put", data, _latin1("old")), ("put", b"_no-separator", b"x"), ("put", b"\xffjunk", b"y")),
            ldb.batch(9, ("delete", data), ("delete", b"META:" + SITE.encode())),
        ),
    )

    _, rows = _run(tmp_path, chrome, LOCAL)

    old, no_separator, junk, deleted, deleted_meta = rows
    assert (old["operation"], old["value"], old["is_latest"]) == ("put", "old", 0)
    assert (no_separator["record_kind"], no_separator["raw_key"], no_separator["key"]) == ("other", b"_no-separator".hex(), None)
    assert (junk["record_kind"], junk["raw_key"]) == ("other", b"\xffjunk".hex())
    assert (deleted["operation"], deleted["sequence"], deleted["is_latest"], deleted["key"], deleted["value"], deleted["origin"]) == (
        "delete",
        9,
        1,
        "gone",
        None,
        SITE,
    )
    assert (deleted_meta["record_kind"], deleted_meta["size_bytes"], deleted_meta["timestamp"]) == ("write_meta", None, None)


def test_the_newest_mark_is_decided_over_all_the_files_of_the_directory(tmp_path: Path, chrome: Path) -> None:
    key = _data_key(SITE, _latin1("k"))
    table = ldb.Table().block([ldb.put(key, 5, _latin1("in-table")), ldb.put(_data_key(SITE, _latin1("t")), 6, _latin1("only"))])
    _write(chrome, "Local Storage/leveldb/000005.ldb", table.bytes())
    _write(chrome, "Local Storage/leveldb/000007.log", ldb.log(ldb.batch(10, ("put", key, _latin1("in-log")))))
    _write(chrome, "Local Storage/leveldb/MANIFEST-000001", b"not a record")
    _write(chrome, "Local Storage/leveldb/LOG", b"text")

    context, rows = _run(tmp_path, chrome, LOCAL)

    assert context.warnings == []
    assert sorted((r["source_file"].rsplit("/", 1)[1], r["key"], r["value"], r["is_latest"]) for r in rows) == [
        ("000005.ldb", "k", "in-table", 0),
        ("000005.ldb", "t", "only", 1),
        ("000007.log", "k", "in-log", 1),
    ]


def test_damage_in_one_file_warns_with_the_file_and_leaves_the_rows_of_the_others(tmp_path: Path, chrome: Path) -> None:
    good = ldb.log(ldb.batch(1, ("put", _data_key(SITE, _latin1("ok")), _latin1("1"))))
    bad = ldb.Log().raw(ldb.physical(ldb.FULL, ldb.batch(5, ("put", b"x", b"y")), checksum=1)).bytes()
    _write(chrome, "Local Storage/leveldb/000003.log", good)
    _write(chrome, "Local Storage/leveldb/000004.log", bad)
    _write(chrome, "Local Storage/leveldb/000005.ldb", b"x" * 100)

    context, rows = _run(tmp_path, chrome, LOCAL)

    assert [r["key"] for r in rows] == ["ok"]
    assert _codes(context) == ["W_BROWSER_LEVELDB_INVALID"] * 2
    reasons = sorted(w.split("reason=")[1].split(" count=")[0] for w in context.warnings)
    assert reasons == ["000004.log offset=0 checksum mismatch", "000005.ldb offset=52 table footer is not valid"]
    assert all("first=" in w and "Local Storage/leveldb/" in w for w in context.warnings)


def test_a_profile_without_the_directory_or_with_an_empty_one_gives_no_row(tmp_path: Path, chrome: Path) -> None:
    (chrome / PROFILE / "Local Storage" / "leveldb").mkdir(parents=True)

    context, rows = _run(tmp_path, chrome, LOCAL)
    assert (rows, context.warnings) == ([], [])

    context, rows = _run(tmp_path / "second", chrome, SESSION)
    assert (rows, context.warnings) == ([], [])


# ----------------------------------------------------------------------
# Session Storage
# ----------------------------------------------------------------------

NAMESPACE = "0123456789abcdef0123456789abcdef0123"


def test_session_storage_records_are_namespaces_maps_and_the_two_counters(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", b"version", b"1"),
        ("put", b"next-map-id", b"7"),
        ("put", f"namespace-{NAMESPACE}-{SITE}".encode(), b"3"),
        ("put", f"namespace-{NAMESPACE}-{SITE}/^0https://top.test".encode(), b"4"),
        ("put", b"map-3-name", "値".encode("utf-16-le")),
        ("put", "map-3-キー".encode(), "v".encode("utf-16-le")),
        ("put", b"map-4-with-dash-in-key", b""),
    ]
    _write(chrome, "Session Storage/000003.log", ldb.log(ldb.batch(1, *operations)))

    context, rows = _run(tmp_path, chrome, SESSION)

    assert context.warnings == []
    assert [(r["record_kind"], r["namespace_id"], r["origin"], r["top_level_site"], r["map_id"], r["key"], r["value"]) for r in rows] == [
        ("version", None, None, None, None, None, "1"),
        ("next_map_id", None, None, None, 7, None, None),
        ("namespace", NAMESPACE, SITE, None, 3, None, None),
        ("namespace", NAMESPACE, SITE, "https://top.test", 4, None, None),
        ("map", None, None, None, 3, "name", "値"),
        ("map", None, None, None, 3, "キー", "v"),
        ("map", None, None, None, 4, "with-dash-in-key", ""),
    ]
    assert rows[3]["storage_key"] == f"{SITE}/^0https://top.test"
    assert all("timestamp" not in r for r in rows)


def test_a_map_of_the_old_form_has_an_empty_key_and_a_value_that_is_not_utf16(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", b"map-12-", b"5"),
        ("put", b"namespace-short-key", b"1"),  # not a namespace id of 36 characters
        ("put", b"map-x-key", b"1"),  # not a number
        ("put", f"namespace-{NAMESPACE}-{SITE}".encode(), b"not-a-number"),
        ("delete", f"namespace-{NAMESPACE}-{SITE}".encode()),
        ("delete", b"map-12-"),
    ]
    _write(chrome, "Session Storage/000003.log", ldb.log(ldb.batch(1, *operations)))

    _, rows = _run(tmp_path, chrome, SESSION)

    old, short, number, bad_map_id, deleted_namespace, deleted_map = rows
    assert (old["record_kind"], old["map_id"], old["key"], old["value"]) == ("map", 12, "", None)
    assert old["details"]["undecodable_columns"] == {"value": b"5".hex()}
    assert [(r["record_kind"], r["raw_key"]) for r in (short, number)] == [("other", b"namespace-short-key".hex()), ("other", b"map-x-key".hex())]
    assert (bad_map_id["record_kind"], bad_map_id["map_id"], bad_map_id["details"]) == ("namespace", None, {"unparsed_value": b"not-a-number".hex()})
    assert (deleted_namespace["operation"], deleted_namespace["namespace_id"], deleted_namespace["map_id"], deleted_namespace["is_latest"]) == (
        "delete",
        NAMESPACE,
        None,
        1,
    )
    assert (deleted_map["operation"], deleted_map["map_id"], deleted_map["key"], deleted_map["value"]) == ("delete", 12, "", None)


def test_the_capabilities_read_only_their_own_directory(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, "Local Storage/leveldb/000003.log", ldb.log(ldb.batch(1, ("put", _data_key(SITE, _latin1("k")), _latin1("v")))))
    _write(chrome, "Session Storage/000003.log", ldb.log(ldb.batch(1, ("put", b"version", b"1"))))

    _, local = _run(tmp_path, chrome, LOCAL)
    _, session = _run(tmp_path / "second", chrome, SESSION)

    assert [r["record_kind"] for r in local] == ["data"]
    assert [r["record_kind"] for r in session] == ["version"]


def test_a_directory_that_is_a_link_out_of_the_artifact_is_not_read(tmp_path: Path, chrome: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "leveldb").mkdir(parents=True)
    (outside / "leveldb" / "000003.log").write_bytes(ldb.log(ldb.batch(1, ("put", _data_key(SITE, _latin1("k")), _latin1("v")))))
    (chrome / PROFILE / "Local Storage").symlink_to(outside, target_is_directory=True)

    context, rows = _run(tmp_path, chrome, LOCAL)

    assert (rows, context.warnings) == ([], [])


# ----------------------------------------------------------------------
# Numbers SQLite cannot hold, and files that cannot be read
# ----------------------------------------------------------------------

INT64_MAX = 2**63 - 1


def test_a_number_that_does_not_fit_an_integer_column_is_null_and_its_neighbours_survive(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", b"next-map-id", str(INT64_MAX).encode()),
        ("put", f"namespace-{NAMESPACE}-{SITE}".encode(), str(INT64_MAX + 1).encode()),
        ("put", b"next-map-id", b"9" * 4301),
        ("put", f"map-{INT64_MAX}-fits".encode(), b""),
        ("put", f"map-{INT64_MAX + 1}-too-big".encode(), b""),
        ("put", b"map-" + b"9" * 4301 + b"-many-digits", b""),
        ("put", b"map-5-after", b""),
    ]
    _write(chrome, "Session Storage/000003.log", ldb.log(ldb.batch(1, *operations)))

    context, rows = _run(tmp_path, chrome, SESSION)

    assert context.warnings == []
    assert [(r["record_kind"], r["map_id"]) for r in rows] == [
        ("next_map_id", INT64_MAX),
        ("namespace", None),
        ("next_map_id", None),
        ("map", INT64_MAX),
        ("other", None),
        ("other", None),
        ("map", 5),
    ]
    assert rows[1]["details"] == {"unparsed_value": str(INT64_MAX + 1).encode().hex()}
    assert rows[2]["details"] == {"unparsed_value": (b"9" * 4301).hex()}
    assert rows[4]["raw_key"] == f"map-{INT64_MAX + 1}-too-big".encode().hex()


def test_a_size_that_does_not_fit_an_integer_column_is_null_and_the_protobuf_value_is_kept(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", b"META:https://a.test", _proto((1, WRITTEN), (2, INT64_MAX))),
        ("put", b"META:https://b.test", _proto((1, WRITTEN), (2, 2**63))),
        ("put", b"META:https://c.test", _proto((1, WRITTEN), (2, 2**64 + 9))),  # a varint longer than 64 bits keeps its low bits
        ("put", b"VERSION", b"1"),
    ]
    _write(chrome, "Local Storage/leveldb/000003.log", ldb.log(ldb.batch(1, *operations)))

    context, rows = _run(tmp_path, chrome, LOCAL)

    assert context.warnings == []
    assert (_pick(rows, origin="https://a.test")["size_bytes"], _pick(rows, origin="https://c.test")["size_bytes"]) == (INT64_MAX, 9)
    too_big = _pick(rows, origin="https://b.test")
    assert (too_big["size_bytes"], too_big["details"]) == (None, {"unparsed_value": _proto((1, WRITTEN), (2, 2**63)).hex()})
    assert _pick(rows, record_kind="version")["value"] == "1"


def _failing_read(monkeypatch: pytest.MonkeyPatch, name: str, *, on_call: int) -> None:
    """Make the ``on_call``-th read of the file ``name`` fail with an I/O error."""
    from atoami.runners.browser import leveldb  # noqa: PLC0415

    real, calls = leveldb.read_records, {"count": 0}

    def read_records(path: Path, report: Any) -> Any:  # noqa: ANN401 -- the reader's own types
        if path.name == name:
            calls["count"] += 1
            if calls["count"] == on_call:
                raise OSError(5, "Input/output error")
        return real(path, report)

    monkeypatch.setattr(leveldb, "read_records", read_records)


@pytest.mark.parametrize("on_call", [1, 2])
def test_a_file_that_cannot_be_read_in_one_of_the_two_reads_is_reported_and_the_others_survive(
    tmp_path: Path, chrome: Path, monkeypatch: pytest.MonkeyPatch, on_call: int
) -> None:
    _write(chrome, "Session Storage/000003.log", ldb.log(ldb.batch(1, ("put", b"map-1-lost", b""))))
    _write(chrome, "Session Storage/000004.log", ldb.log(ldb.batch(5, ("put", b"map-1-lost", b""), ("put", b"map-2-kept", b""))))
    _failing_read(monkeypatch, "000003.log", on_call=on_call)

    context, rows = _run(tmp_path, chrome, SESSION)

    assert sorted((r["key"], r["is_latest"]) for r in rows) == [("kept", 1), ("lost", 1)]
    assert {r["source_file"].rsplit("/", 1)[1] for r in rows} == {"000004.log"}
    (warning,) = context.warnings
    assert warning.startswith("W_BROWSER_LEVELDB_INVALID")
    assert "reason=000003.log offset=0 Input/output error count=1" in warning
    assert warning.endswith("000003.log")


def test_a_directory_that_cannot_be_listed_is_reported_and_gives_no_row(tmp_path: Path, chrome: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.runners.browser import leveldb  # noqa: PLC0415

    _write(chrome, "Session Storage/000003.log", ldb.log(ldb.batch(1, ("put", b"version", b"1"))))

    def listing(_: Path) -> list[Path]:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(leveldb, "leveldb_files", listing)

    context, rows = _run(tmp_path, chrome, SESSION)

    assert rows == []
    (warning,) = context.warnings
    assert "reason=directory cannot be listed: Input/output error count=1" in warning


def test_damage_found_in_both_reads_is_reported_once(tmp_path: Path, chrome: Path) -> None:
    bad = ldb.Log().raw(ldb.physical(ldb.FULL, ldb.batch(5, ("put", b"x", b"y")), checksum=1)).bytes()
    _write(chrome, "Session Storage/000003.log", bad + bytes(0))

    context, rows = _run(tmp_path, chrome, SESSION)

    assert rows == []
    (warning,) = context.warnings
    assert "count=1" in warning


def test_the_namespace_marker_of_an_old_chromium_has_no_storage_key_and_no_map(tmp_path: Path, chrome: Path) -> None:
    marker = f"namespace-{NAMESPACE}-".encode()
    operations = [
        ("put", marker, b""),
        ("delete", marker),
        ("put", marker, b"3"),  # an empty storage key with a map is a namespace of its own
        ("put", f"namespace-{NAMESPACE}-{SITE}".encode(), b"x3"),  # a map number that is not decimal
    ]
    _write(chrome, "Session Storage/000003.log", ldb.log(ldb.batch(1, *operations)))

    context, rows = _run(tmp_path, chrome, SESSION)

    assert context.warnings == []
    put, deleted, with_map, not_decimal = rows
    for row in (put, deleted):
        assert (row["record_kind"], row["namespace_id"]) == ("namespace", NAMESPACE)
        assert (row["storage_key"], row["origin"], row["top_level_site"], row["map_id"], row["value"]) == (None, None, None, None, None)
        assert not row["details"]
    assert (put["operation"], deleted["operation"]) == ("put", "delete")
    assert (with_map["storage_key"], with_map["origin"], with_map["map_id"]) == ("", "", 3)
    assert (not_decimal["origin"], not_decimal["map_id"], not_decimal["details"]) == (SITE, None, {"unparsed_value": b"x3".hex()})
