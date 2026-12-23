# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The extension storage capability through the browser runner (BRW-024; docs/design/14-quality-and-ops.md 14.27).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py; every key and value is made up here.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_extension_storage"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
EXTENSION = "abcdefghijklmnopabcdefghijklmnop"
OTHER = "ponmlkjihgfedcbaponmlkjihgfedcba"


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    db_path = BrowserRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _log(root: Path, directory: str, *batches: bytes) -> None:
    path = root / PROFILE / directory / "000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(*batches))


def _settings(*pairs: tuple[str, str]) -> bytes:
    return ldb.batch(1, *(("put", name.encode(), value.encode()) for name, value in pairs))


def test_every_area_directory_gives_its_area_and_the_extension_id_from_its_name(tmp_path: Path, chrome: Path) -> None:
    areas = {
        "Local Extension Settings": "local",
        "Sync Extension Settings": "sync",
        "Managed Extension Settings": "managed",
        "Local App Settings": "local_app",
        "Sync App Settings": "sync_app",
    }
    for directory in areas:
        _log(chrome, f"{directory}/{EXTENSION}", _settings(("k", '{"a":1}')))
    _log(chrome, f"Local Extension Settings/{OTHER}", _settings(("other", '"v"')))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert sorted((row["area"], row["extension_id"]) for row in rows) == sorted([(area, EXTENSION) for area in areas.values()] + [("local", OTHER)])
    assert {row["record_kind"] for row in rows} == {"setting"}


def test_a_value_is_the_json_text_as_written_and_a_rewrite_or_delete_is_its_own_row(tmp_path: Path, chrome: Path) -> None:
    text = '{"b": [1,  2], "a": "é\\u00e9", "n": 1.50}'  # spacing, escapes and a number form that parsing and writing again would change
    _log(
        chrome,
        f"Local Extension Settings/{EXTENSION}",
        ldb.batch(1, ("put", b"config", b'{"old":true}'), ("put", b"gone", b"1")),
        ldb.batch(3, ("put", b"config", text.encode()), ("delete", b"gone")),
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["key"], row["operation"], row["is_latest"], row["value"]) for row in rows] == [
        ("config", "put", 0, '{"old":true}'),
        ("gone", "put", 0, "1"),
        ("config", "put", 1, text),
        ("gone", "delete", 1, None),
    ]


def test_a_key_or_value_that_is_not_utf8_is_other_or_null_with_its_bytes(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        f"Local Extension Settings/{EXTENSION}",
        ldb.batch(1, ("put", b"\xff\xfe", b"{}"), ("put", b"fine", b"\xc3\x28"), ("put", b"empty", b"")),
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    other, bad, empty = rows
    assert (other["record_kind"], other["key"], other["raw_key"], other["value"]) == ("other", None, "fffe", "{}")
    assert (bad["record_kind"], bad["value"], bad["details"]) == ("setting", None, {"undecodable_columns": {"value": "c328"}})
    assert (empty["value"], empty["details"]) == ("", None)


def test_only_the_five_area_directories_are_read(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, f"Extension State/{EXTENSION}", _settings(("k", "1")))
    _log(chrome, f"Local Extension Settings/{EXTENSION}", _settings(("k", "1")))
    stray = chrome / PROFILE / "Local Extension Settings" / "not-a-directory"
    stray.write_bytes(b"x")

    _, rows = _run(tmp_path, chrome)

    assert [row["extension_id"] for row in rows] == [EXTENSION]


STATE_STORES = {"Extension State": "state", "Extension Rules": "rules", "Extension Scripts": "scripts"}


def test_the_state_rules_and_scripts_stores_split_the_extension_id_and_the_name_at_the_first_dot(tmp_path: Path, chrome: Path) -> None:
    for directory in STATE_STORES:
        _log(chrome, directory, _settings((f"{EXTENSION}.alarms", '[{"name":"a"}]'), (f"{OTHER}.declarative_rules.event.name", "[1]")))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert sorted((row["area"], row["extension_id"], row["key"], row["record_kind"]) for row in rows) == sorted(
        item
        for area in STATE_STORES.values()
        for item in (
            (area, EXTENSION, "alarms", "setting"),
            (area, OTHER, "declarative_rules.event.name", "setting"),
        )
    )
    assert {row["value"] for row in rows} == {'[{"name":"a"}]', "[1]"}


@pytest.mark.parametrize(
    "key",
    [
        "no-dot",
        f"{EXTENSION}",  # an id with no dot
        f"{EXTENSION[:-1]}.alarms",  # an id of 31 letters
        f"{EXTENSION}x.alarms",  # an id of 33 letters
        f"{'q' * 32}.alarms",  # letters outside a to p
        f"{EXTENSION.upper()}.alarms",
        f".{EXTENSION}",
        "",
    ],
)
def test_a_state_key_that_does_not_begin_with_an_extension_id_and_a_dot_is_other_with_no_extension(tmp_path: Path, chrome: Path, key: str) -> None:
    _log(chrome, "Extension State", ldb.batch(1, ("put", key.encode(), b"1")))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    (row,) = rows
    assert (row["area"], row["record_kind"], row["extension_id"], row["key"], row["raw_key"], row["value"]) == (
        "state",
        "other",
        None,
        None,
        key.encode().hex(),
        "1",
    )


def test_a_state_store_has_overwrites_and_deletes_and_a_key_that_is_not_utf8_is_other(tmp_path: Path, chrome: Path) -> None:
    name = f"{EXTENSION}.context_menus".encode()
    _log(
        chrome,
        "Extension State",
        ldb.batch(1, ("put", name, b"[1]")),
        ldb.batch(2, ("put", name, b"[2]")),
        ldb.batch(3, ("delete", name), ("put", b"\xff\xfe", b"{}")),
    )

    _, rows = _run(tmp_path, chrome)

    assert [(row["operation"], row["is_latest"], row["value"], row["record_kind"]) for row in rows] == [
        ("put", 0, "[1]", "setting"),
        ("put", 0, "[2]", "setting"),
        ("delete", 1, None, "setting"),
        ("put", 1, "{}", "other"),
    ]
    assert rows[3]["raw_key"] == "fffe"


def test_a_state_store_beside_the_area_directories_is_read_with_them(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, f"Local Extension Settings/{EXTENSION}", _settings(("k", "1")))
    _log(chrome, "Extension State", _settings((f"{EXTENSION}.alarms", "[]")))

    _, rows = _run(tmp_path, chrome)

    assert sorted((row["area"], row["extension_id"]) for row in rows) == [("local", EXTENSION), ("state", EXTENSION)]
