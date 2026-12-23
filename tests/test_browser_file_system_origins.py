# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The File System sites capability through the browser runner (BRW-035; docs/design/14-quality-and-ops.md 14.27, ADR-0116).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py; every key and value is made up here.
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_file_system_origins"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"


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


def _file_system(root: Path) -> Path:
    return root / PROFILE / "File System"


def _log(root: Path, *operations: tuple[str, ...], name: str = "000003.log", sequence: int = 1) -> None:
    path = _file_system(root) / "Origins" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(sequence, *operations)))


def test_an_origin_put_names_its_site_and_folder_and_a_later_delete_is_a_row_that_keeps_only_the_site(tmp_path: Path, chrome: Path) -> None:
    (_file_system(chrome) / "000").mkdir(parents=True)
    _log(chrome, ("put", b"ORIGIN:https_example.com_0", b"000"), ("delete", b"ORIGIN:https_example.com_0"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["record_kind"], row["operation"], row["origin"], row["folder"], row["folder_present"], row["is_latest"]) for row in rows] == [
        ("origin", "put", "https://example.com", "000", 1, 0),
        ("origin", "delete", "https://example.com", None, None, 1),
    ]
    assert rows[0]["source_file"].endswith("File System/Origins/000003.log")


def test_the_default_port_is_left_out_and_an_explicit_port_and_the_suffix_after_the_at_sign_are_read(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        ("put", b"ORIGIN:https_example.com_0", b"000"),
        ("put", b"ORIGIN:https_example.com_8443", b"001"),
        ("put", b"ORIGIN:http_localhost_0@1", b"002"),
        ("put", b"ORIGIN:not-an-identifier", b"003"),
    )

    _, rows = _run(tmp_path, chrome)

    assert [(row["origin"], row["folder"]) for row in rows] == [
        ("https://example.com", "000"),
        ("https://example.com:8443", "001"),
        ("http://localhost", "002"),
        (None, "003"),
    ]


def test_the_last_folder_number_is_a_signed_number_that_is_minus_one_until_a_folder_is_given_out(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, ("put", b"LAST_PATH", b"-1"), ("put", b"LAST_PATH", b"12"), ("put", b"LAST_PATH", b"twelve"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["record_kind"], row["last_path_number"], row["is_latest"]) for row in rows] == [
        ("last_path", -1, 0),
        ("last_path", 12, 0),
        ("last_path", None, 1),
    ]
    assert rows[2]["details"] == {"undecodable_columns": {"last_path_number": b"twelve".hex()}}


def test_a_folder_is_present_only_when_its_directory_is_in_the_artifact(tmp_path: Path, chrome: Path) -> None:
    (_file_system(chrome) / "000").mkdir(parents=True)
    _log(chrome, ("put", b"ORIGIN:https_a.test_0", b"000"), ("put", b"ORIGIN:https_b.test_0", b"001"), ("put", b"ORIGIN:https_c.test_0", b"../x"))

    _, rows = _run(tmp_path, chrome)

    # A folder named by anything but a number is not looked for: it could name a place outside the artifact.
    assert [(row["origin"], row["folder"], row["folder_present"]) for row in rows] == [
        ("https://a.test", "000", 1),
        ("https://b.test", "001", 0),
        ("https://c.test", "../x", None),
    ]


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need a privilege on Windows")
def test_a_folder_that_is_a_link_out_of_the_artifact_is_not_present(tmp_path: Path, chrome: Path) -> None:
    outside = tmp_path / "somewhere-else"
    outside.mkdir()
    _file_system(chrome).mkdir(parents=True)
    (_file_system(chrome) / "000").symlink_to(outside, target_is_directory=True)
    _log(chrome, ("put", b"ORIGIN:https_example.com_0", b"000"))

    _, rows = _run(tmp_path, chrome)

    assert [(row["origin"], row["folder_present"]) for row in rows] == [("https://example.com", 0)]


def test_a_key_that_is_none_of_them_is_other_with_its_key_in_hex_and_a_value_that_is_not_text_is_held_back(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, ("put", b"SOMETHING", b"x"), ("put", b"ORIGIN:https_a.test_0", b"\xff\xfe"), ("put", b"ORIGIN:\xff", b"000"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["record_kind"], row["raw_key"], row["origin"], row["folder"]) for row in rows] == [
        ("other", b"SOMETHING".hex(), None, None),
        ("origin", None, "https://a.test", None),
        ("other", b"ORIGIN:\xff".hex(), None, None),
    ]
    assert rows[1]["details"] == {"undecodable_columns": {"folder": b"\xff\xfe".hex()}}


def test_the_records_of_a_log_and_a_table_are_all_rows_and_the_newest_sequence_of_a_key_is_the_latest(tmp_path: Path, chrome: Path) -> None:
    directory = _file_system(chrome) / "Origins"
    directory.mkdir(parents=True)
    (directory / "000005.ldb").write_bytes(ldb.Table().block([ldb.put(b"ORIGIN:https_a.test_0", 3, b"000"), ldb.put(b"LAST_PATH", 4, b"0")]).bytes())
    _log(chrome, ("put", b"ORIGIN:https_a.test_0", b"001"), sequence=10)

    _, rows = _run(tmp_path, chrome)

    assert [(row["source_file"].rsplit("/", 1)[1], row["folder"], row["is_latest"]) for row in rows if row["record_kind"] == "origin"] == [
        ("000003.log", "001", 1),
        ("000005.ldb", "000", 0),
    ]
