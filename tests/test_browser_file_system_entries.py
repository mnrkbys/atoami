# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The File System folders and files capability through the browser runner (BRW-036; docs/design/14-quality-and-ops.md 14.27, ADR-0116).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py and the ``entry`` values as ``base::Pickle`` writes them
(sandbox_directory_database.cc); every key, value and name is made up here.
"""

from __future__ import annotations

import errno
import json
import os
import sqlite3
import struct
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_file_system_entries"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
#: 2024-06-19T20:43:11Z in microseconds since 1601, and the same instant as text and as Unix milliseconds.
TIME, TIME_ISO, TIME_MS = 13_363_303_391_000_000, "2024-06-19T20:43:11.000000Z", 1_718_829_791_000

_BUCKETS = (
    "CREATE TABLE buckets (id INTEGER PRIMARY KEY AUTOINCREMENT, storage_key TEXT NOT NULL, host TEXT NOT NULL, name TEXT NOT NULL,"
    " use_count INTEGER NOT NULL, last_accessed INTEGER NOT NULL, last_modified INTEGER NOT NULL, expiration INTEGER NOT NULL,"
    " quota INTEGER NOT NULL, persistent INTEGER NOT NULL, durability INTEGER NOT NULL)"
)


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    db_path = BrowserRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, sorted(json.loads(json_path.read_text(encoding="utf-8")), key=lambda row: (row["source_file"], row["sequence"]))


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _string(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<i", len(raw)) + raw + b"\0" * (-len(raw) % 4)


def _entry(parent: int, data_path: str, name: str, time: int = 0) -> bytes:
    """The value of an ``entry`` record: ``base::Pickle`` of the parent, the data path, the name and the time."""
    payload = struct.pack("<q", parent) + _string(data_path) + _string(name) + struct.pack("<q", time)
    return struct.pack("<I", len(payload)) + payload


def _profile(root: Path) -> Path:
    return root / PROFILE


def _paths(root: Path, *operations: tuple[str, ...], where: str = "File System/000/t", sequence: int = 1, name: str = "000003.log") -> Path:
    """Write a ``Paths`` log under ``where`` and return the kind's directory."""
    kind_directory = _profile(root) / where
    log = kind_directory / "Paths" / name
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(ldb.log(ldb.batch(sequence, *operations)))
    return kind_directory


def _origins(root: Path, *operations: tuple[str, ...]) -> None:
    log = _profile(root) / "File System" / "Origins" / "000003.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(ldb.log(ldb.batch(1, *operations)))


def _by_kind(rows: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [row for row in rows if row["record_kind"] == kind]


def _tree(root: Path) -> Path:
    """A site with a folder and two files, one with data on disk."""
    kind_directory = _paths(
        root,
        ("put", b"0", _entry(0, "", "", TIME)),
        ("put", b"1", _entry(0, "", "docs", TIME + 1_000_000)),
        ("put", b"2", _entry(1, "00\\00000000", "a.txt")),
        ("put", b"3", _entry(1, "00/00000001", "b.bin")),
        ("put", b"CHILD_OF:0:docs", b"1"),
        ("put", b"CHILD_OF:1:a.txt", b"2"),
        ("put", b"CHILD_OF:1:b.bin", b"3"),
        ("put", b"LAST_FILE_ID", b"3"),
        ("put", b"LAST_INTEGER", b"1"),
    )
    (kind_directory / "00").mkdir()
    (kind_directory / "00" / "00000000").write_bytes(b"hello")
    return kind_directory


def test_the_folders_and_files_of_a_site_have_their_names_paths_times_and_data_files(tmp_path: Path, chrome: Path) -> None:
    _tree(chrome)
    _origins(chrome, ("put", b"ORIGIN:https_example.com_0", b"000"))
    data = f"{PROFILE}/File System/000/t/00"

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    entries = {row["file_id"]: row for row in _by_kind(rows, "entry")}
    assert [(entries[number]["name"], entries[number]["path"], entries[number]["is_directory"]) for number in range(4)] == [
        ("", "/", 1),
        ("docs", "/docs", 1),
        ("a.txt", "/docs/a.txt", 0),
        ("b.bin", "/docs/b.bin", 0),
    ]
    assert [(entries[number]["storage_type"], entries[number]["folder"], entries[number]["bucket_id"]) for number in (0, 2)] == [
        ("temporary", "000", None),
        ("temporary", "000", None),
    ]
    assert {row["origin"] for row in rows} == {"https://example.com"}
    # Only a folder has a time; a file's entry writes 0.
    assert (entries[1]["modification_time"], entries[1]["modification_time_unix_ms"]) == ("2024-06-19T20:43:12.000000Z", TIME_MS + 1000)
    assert (entries[0]["modification_time"], entries[2]["modification_time"], entries[3]["modification_time"]) == (TIME_ISO, None, None)
    # The data path is kept as written and the data file is named from the artifact's root, either separator.
    assert (entries[2]["data_path"], entries[2]["data_file"], entries[2]["data_file_exists"], entries[2]["data_file_size"]) == (
        "00\\00000000",
        f"{data}/00000000",
        1,
        5,
    )
    assert (entries[3]["data_path"], entries[3]["data_file"], entries[3]["data_file_exists"], entries[3]["data_file_size"]) == (
        "00/00000001",
        f"{data}/00000001",
        0,
        None,
    )
    assert (entries[1]["data_path"], entries[1]["data_file"], entries[1]["data_file_exists"]) == (None, None, None)


def test_a_name_in_a_folder_is_a_child_of_row_and_a_deleted_name_still_has_its_path(tmp_path: Path, chrome: Path) -> None:
    _paths(
        chrome,
        ("put", b"1", _entry(0, "", "docs", TIME)),
        ("put", b"CHILD_OF:1:a.txt", b"2"),
        ("delete", b"CHILD_OF:1:a.txt"),
        ("put", b"CHILD_OF:1:name:with:colons", b"4"),
    )

    _, rows = _run(tmp_path, chrome)

    children = _by_kind(rows, "child_of")
    assert [(row["operation"], row["parent_id"], row["name"], row["file_id"], row["path"], row["is_latest"]) for row in children] == [
        ("put", 1, "a.txt", 2, "/docs/a.txt", 0),
        ("delete", 1, "a.txt", None, "/docs/a.txt", 1),
        ("put", 1, "name:with:colons", 4, "/docs/name:with:colons", 1),
    ]


def test_an_entry_delete_keeps_only_the_number_and_the_counters_are_numbers(tmp_path: Path, chrome: Path) -> None:
    _paths(
        chrome,
        ("put", b"5", _entry(0, "", "gone", TIME)),
        ("delete", b"5"),
        ("put", b"LAST_FILE_ID", b"5"),
        ("put", b"LAST_INTEGER", b"-1"),
        ("put", b"LAST_INTEGER", b"many"),
    )

    _, rows = _run(tmp_path, chrome)

    entries = _by_kind(rows, "entry")
    assert [(row["operation"], row["file_id"], row["name"], row["path"], row["is_latest"]) for row in entries] == [
        ("put", 5, "gone", "/gone", 0),
        ("delete", 5, None, None, 1),
    ]
    assert [(row["record_kind"], row["counter"]) for row in rows if row["record_kind"].startswith("last_")] == [
        ("last_file_id", 5),
        ("last_integer", -1),
        ("last_integer", None),
    ]
    assert _by_kind(rows, "last_integer")[1]["details"] == {"unparsed_value": b"many".hex()}


def test_the_three_kinds_of_storage_and_a_directory_that_is_none_of_them(tmp_path: Path, chrome: Path) -> None:
    for kind in ("t", "p", "s", "x"):
        _paths(chrome, ("put", b"1", _entry(0, "", f"in-{kind}", TIME)), where=f"File System/000/{kind}")

    _, rows = _run(tmp_path, chrome)

    assert {row["name"]: row["storage_type"] for row in rows} == {"in-t": "temporary", "in-p": "persistent", "in-s": "syncable", "in-x": None}


def test_an_entry_whose_parent_is_missing_or_whose_parents_loop_has_no_path(tmp_path: Path, chrome: Path) -> None:
    _paths(
        chrome,
        ("put", b"1", _entry(9, "", "orphan", TIME)),
        ("put", b"2", _entry(3, "", "loop-a", TIME)),
        ("put", b"3", _entry(2, "", "loop-b", TIME)),
        ("put", b"4", _entry(4, "", "itself", TIME)),
        ("put", b"CHILD_OF:9:orphan", b"1"),
    )

    _, rows = _run(tmp_path, chrome)

    assert {row["name"]: row["path"] for row in _by_kind(rows, "entry")} == {"orphan": None, "loop-a": None, "loop-b": None, "itself": None}
    assert _by_kind(rows, "child_of")[0]["path"] is None


def test_a_path_follows_the_newest_entry_of_each_parent_not_an_older_one(tmp_path: Path, chrome: Path) -> None:
    _paths(
        chrome,
        ("put", b"1", _entry(0, "", "old-name", TIME)),
        ("put", b"2", _entry(1, "", "child", TIME)),
        ("put", b"1", _entry(0, "", "new-name", TIME)),
        ("delete", b"7"),
    )

    _, rows = _run(tmp_path, chrome)

    assert [(row["file_id"], row["name"], row["path"], row["is_latest"]) for row in _by_kind(rows, "entry") if row["operation"] == "put"] == [
        (1, "old-name", "/old-name", 0),
        (2, "child", "/new-name/child", 1),
        (1, "new-name", "/new-name", 1),
    ]


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need a privilege on Windows")
def test_a_data_file_that_is_a_link_out_of_the_artifact_is_absent(tmp_path: Path, chrome: Path) -> None:
    outside = tmp_path / "somewhere-else"
    outside.write_bytes(b"not evidence")
    kind_directory = _paths(chrome, ("put", b"2", _entry(0, "00/linked", "l.txt")))
    (kind_directory / "00").mkdir()
    (kind_directory / "00" / "linked").symlink_to(outside)

    _, rows = _run(tmp_path, chrome)

    entry = _by_kind(rows, "entry")[0]
    assert (entry["data_file"], entry["data_file_exists"], entry["data_file_size"]) == (f"{PROFILE}/File System/000/t/00/linked", 0, None)


def test_a_data_path_that_is_absolute_or_climbs_names_no_data_file(tmp_path: Path, chrome: Path) -> None:
    _paths(
        chrome,
        ("put", b"1", _entry(0, "/etc/passwd", "absolute")),
        ("put", b"2", _entry(0, "C:\\Windows\\x", "drive")),
        ("put", b"3", _entry(0, "..\\..\\x", "climbs")),
        ("put", b"4", _entry(0, "00/../x", "inside-climb")),
    )

    _, rows = _run(tmp_path, chrome)

    assert [(row["name"], row["data_path"], row["data_file"], row["data_file_exists"]) for row in _by_kind(rows, "entry")] == [
        ("absolute", "/etc/passwd", None, None),
        ("drive", "C:\\Windows\\x", None, None),
        ("climbs", "..\\..\\x", None, None),
        ("inside-climb", "00/../x", None, None),
    ]


def test_a_value_that_cannot_be_read_leaves_the_row_with_its_number_and_the_value_in_hex(tmp_path: Path, chrome: Path) -> None:
    truncated = _entry(0, "", "cut", TIME)[:-3]
    _paths(
        chrome,
        ("put", b"1", truncated),
        ("put", b"2", b"\x01\x02"),
        ("put", b"CHILD_OF:1:x", b"two"),
        ("put", b"CHILD_OF:\xff:x", b"2"),
        ("put", b"99999999999999999999", b"2"),
        ("put", b"CHILD_OF:3:" + b"\xff", b"4"),
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    entries = _by_kind(rows, "entry")
    assert [(row["file_id"], row["name"], row["details"]) for row in entries] == [
        (1, None, {"unparsed_value": truncated.hex()}),
        (2, None, {"unparsed_value": b"\x01\x02".hex()}),
    ]
    children = _by_kind(rows, "child_of")
    assert children[0]["details"] == {"unparsed_value": b"two".hex()}
    assert (children[1]["parent_id"], children[1]["name"], children[1]["details"]) == (3, None, {"undecodable_columns": {"name": b"\xff".hex()}})
    # A key that is not a number of the table's type (non-digits after CHILD_OF:, or too large for 64 bits) is other, with the key in hex.
    assert sorted(row["raw_key"] for row in _by_kind(rows, "other")) == sorted([b"CHILD_OF:\xff:x".hex(), b"99999999999999999999".hex()])


def test_the_site_of_a_file_system_folder_comes_from_the_newest_origins_put_for_that_folder(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)))
    _origins(
        chrome, ("put", b"ORIGIN:https_old.test_0", b"000"), ("put", b"ORIGIN:https_old.test_0", b"001"), ("put", b"ORIGIN:https_new.test_0", b"000")
    )

    _, rows = _run(tmp_path, chrome)

    assert {row["origin"] for row in rows} == {"https://new.test"}


def test_one_origins_record_kept_in_a_log_and_a_table_is_one_site(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)))
    directory = _profile(chrome) / "File System" / "Origins"
    directory.mkdir(parents=True)
    (directory / "000003.log").write_bytes(ldb.log(ldb.batch(4, ("put", b"ORIGIN:https_example.com_0", b"000"))))
    (directory / "000005.ldb").write_bytes(ldb.Table().block([ldb.put(b"ORIGIN:https_example.com_0", 4, b"000")]).bytes())

    _, rows = _run(tmp_path, chrome)

    assert {row["origin"] for row in rows} == {"https://example.com"}


def test_two_different_sites_for_one_folder_leave_the_site_unknown(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)))
    _origins(chrome, ("put", b"ORIGIN:https_one.test_0", b"000"), ("put", b"ORIGIN:https_two.test_0", b"000"))

    _, rows = _run(tmp_path, chrome)

    assert {row["origin"] for row in rows} == {None}


def test_a_folder_that_no_origins_record_names_has_no_site_and_the_rows_stay(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["name"], row["origin"], row["top_level_site"]) for row in rows] == [("a", None, None)]


def _quota_manager(root: Path, *rows: tuple[int, str]) -> None:
    with closing(fx.connect(_profile(root) / "WebStorage" / "QuotaManager")) as db:
        db.execute(_BUCKETS)
        for number, key in rows:
            db.execute("INSERT INTO buckets VALUES (?, ?, 'x', 'default', 1, 0, 0, 0, 0, 0, 0)", (number, key))
        db.commit()


def test_a_file_system_under_a_bucket_takes_its_site_from_the_quota_manager(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "embedded", TIME)), where="WebStorage/7/FileSystem/t")
    _paths(chrome, ("put", b"1", _entry(0, "", "first-party", TIME)), where="WebStorage/8/FileSystem/p")
    _paths(chrome, ("put", b"1", _entry(0, "", "unlisted", TIME)), where="WebStorage/9/FileSystem/t")
    _quota_manager(chrome, (7, "https://embedded.example/^0https://top.example"), (8, "https://example.com/"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {
        row["name"]: (row["bucket_id"], row["folder"], row["storage_type"], row["origin"], row["top_level_site"]) for row in _by_kind(rows, "entry")
    } == {
        "embedded": (7, None, "temporary", "https://embedded.example", "https://top.example"),
        "first-party": (8, None, "persistent", "https://example.com/", None),
        "unlisted": (9, None, "temporary", None, None),
    }


def test_a_file_system_under_a_bucket_names_its_data_file_from_the_artifact_root(tmp_path: Path, chrome: Path) -> None:
    kind_directory = _paths(chrome, ("put", b"2", _entry(0, "00\\00000000", "f")), where="WebStorage/7/FileSystem/t")
    (kind_directory / "00").mkdir()
    (kind_directory / "00" / "00000000").write_bytes(b"12")

    _, rows = _run(tmp_path, chrome)

    entry = _by_kind(rows, "entry")[0]
    assert (entry["data_file"], entry["data_file_exists"], entry["data_file_size"]) == (f"{PROFILE}/WebStorage/7/FileSystem/t/00/00000000", 1, 2)


def test_a_quota_manager_that_cannot_be_read_leaves_the_site_unknown_and_keeps_the_rows(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)), where="WebStorage/7/FileSystem/t")
    quota = _profile(chrome) / "WebStorage" / "QuotaManager"
    quota.write_bytes(b"this is not a database" * 100)

    _, rows = _run(tmp_path, chrome)

    assert [(row["name"], row["bucket_id"], row["origin"]) for row in rows] == [("a", 7, None)]


def test_a_bucket_number_that_is_not_a_number_is_not_a_bucket(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)), where="WebStorage/seven/FileSystem/t")

    _, rows = _run(tmp_path, chrome)

    assert [(row["name"], row["bucket_id"], row["origin"]) for row in rows] == [("a", None, None)]


def test_a_quota_manager_that_cannot_even_be_looked_at_leaves_the_site_unknown_and_keeps_the_rows(
    tmp_path: Path, chrome: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)), where="WebStorage/7/FileSystem/t")
    _quota_manager(chrome, (7, "https://example.com/"))
    quota = _profile(chrome) / "WebStorage" / "QuotaManager"
    real_is_file = type(quota).is_file

    def is_file(self: Path, *args: Any, **kwargs: Any) -> bool:  # noqa: ANN401 -- mirrors Path.is_file
        if self == quota:
            raise OSError(errno.EIO, "Input/output error", str(self))
        return real_is_file(self, *args, **kwargs)

    monkeypatch.setattr(type(quota), "is_file", is_file)

    _, rows = _run(tmp_path, chrome)

    assert [(row["name"], row["bucket_id"], row["origin"]) for row in rows] == [("a", 7, None)]


def test_an_origins_identifier_that_is_not_utf8_makes_no_site_for_the_entries_as_for_the_origins(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)))
    _origins(chrome, ("put", b"ORIGIN:https_\xff.test_0", b"000"))

    _, entries = _run(tmp_path, chrome)

    assert [(row["name"], row["origin"]) for row in entries] == [("a", None)]


def test_a_storage_key_that_is_not_text_is_not_a_site_for_the_entries_as_for_the_buckets(tmp_path: Path, chrome: Path) -> None:
    _paths(chrome, ("put", b"1", _entry(0, "", "a", TIME)), where="WebStorage/7/FileSystem/t")
    _quota_manager(chrome, (7, "placeholder"))
    with closing(sqlite3.connect(_profile(chrome) / "WebStorage" / "QuotaManager")) as db:
        db.execute("UPDATE buckets SET storage_key = ? WHERE id = 7", (b"https://example.com/",))
        db.commit()

    _, rows = _run(tmp_path, chrome)

    assert [(row["name"], row["bucket_id"], row["origin"], row["top_level_site"]) for row in rows] == [("a", 7, None, None)]
