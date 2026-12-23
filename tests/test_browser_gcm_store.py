# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The GCM store capability through the browser runner (BRW-029; docs/design/14-quality-and-ops.md 14.27).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py; every key and value is made up here.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_gcm_store"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
STAMP = 13363303391354559
STAMP_ISO = "2024-06-19T20:43:11.354559Z"


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    db_path = BrowserChildTableRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserChildTableRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _log(root: Path, *operations: tuple[str, ...], directory: str = "GCM Store") -> None:
    path = root / PROFILE / directory / "000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, *operations)))


def _rows_of(rows: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [row for row in rows if row["record_kind"] == kind]


def test_every_kind_of_key_has_its_columns_and_the_value_as_written(tmp_path: Path, chrome: Path) -> None:
    operations = [
        ("put", b"device_aid_key", b"4242"),
        ("put", b"device_token_key", b"\x01\xfe\xff"),
        ("put", b"reg1-wp:https://a.test/#1", b"123,456=reg-id-1#" + str(STAMP).encode()),
        ("put", b"reg1-iid-app,entity,scope", b"token-1#" + str(STAMP).encode()),
        ("put", b"iid1-app", b"instance-data"),
        ("put", b"incoming1-msg-1", b"msg-1|" + str(STAMP).encode()),
        ("put", b"outgoing1-out-1", b"\x02\x08\x01"),
        ("put", b"gservice1-setting_a", b"value-a"),
        ("put", b"gservices_digest", b"digest"),
        ("put", b"last_checkin_time", str(STAMP).encode()),
        ("put", b"heartbeat1-scope-1", b"60000"),
        ("put", b"last_checkin_accounts_count", b"2"),
        ("put", b"last_token_fetch_time", str(STAMP).encode()),
        ("put", b"account1-user@example.com", b"token"),
    ]
    _log(chrome, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    kinds = {row["record_kind"] for row in rows}
    assert kinds == {
        "device_android_id", "device_security_token", "registration", "instance_id_token", "instance_id", "incoming_message", "outgoing_message",
        "gservice_setting", "gservices_digest", "last_checkin_time", "heartbeat", "last_checkin_accounts_count", "last_token_fetch_time", "account",
    }  # fmt: skip
    assert _rows_of(rows, "device_android_id")[0]["value"] == "4242"
    assert _rows_of(rows, "device_security_token")[0]["value"] == "01feff"
    registration = _rows_of(rows, "registration")[0]
    assert (registration["app_id"], registration["sender_ids"], registration["registration_id"], registration["value"]) == (
        "wp:https://a.test/#1", "123,456", "reg-id-1", f"123,456=reg-id-1#{STAMP}"
    )  # fmt: skip
    token = _rows_of(rows, "instance_id_token")[0]
    assert (token["app_id"], token["authorized_entity"], token["scope"], token["registration_id"]) == ("app", "entity", "scope", "token-1")
    assert _rows_of(rows, "instance_id")[0]["app_id"] == "app"
    assert (_rows_of(rows, "incoming_message")[0]["persistent_id"], _rows_of(rows, "incoming_message")[0]["value"]) == ("msg-1", f"msg-1|{STAMP}")
    assert (_rows_of(rows, "outgoing_message")[0]["persistent_id"], _rows_of(rows, "outgoing_message")[0]["value"]) == ("out-1", "020801")
    assert (_rows_of(rows, "gservice_setting")[0]["name"], _rows_of(rows, "gservice_setting")[0]["value"]) == ("setting_a", "value-a")
    assert _rows_of(rows, "gservices_digest")[0]["value"] == "digest"
    assert (_rows_of(rows, "heartbeat")[0]["scope"], _rows_of(rows, "heartbeat")[0]["value"]) == ("scope-1", "60000")
    assert (_rows_of(rows, "account")[0]["name"], _rows_of(rows, "last_checkin_accounts_count")[0]["value"]) == ("user@example.com", "2")


def test_the_times_are_child_rows_in_microseconds_since_1601(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        ("put", b"reg1-app", b"1=r#" + str(STAMP).encode()),
        ("put", b"reg1-iid-a,b,c", b"t#" + str(STAMP).encode()),
        ("put", b"incoming1-m", b"m|" + str(STAMP).encode()),
        ("put", b"last_checkin_time", str(STAMP).encode()),
        ("put", b"last_token_fetch_time", str(STAMP).encode()),
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {(row["record_kind"], row["time_kind"], row["timestamp"]) for row in rows} == {
        ("registration", "last_validated", STAMP_ISO),
        ("instance_id_token", "last_validated", STAMP_ISO),
        ("incoming_message", "expiration_time", STAMP_ISO),
        ("last_checkin_time", "last_checkin_time", STAMP_ISO),
        ("last_token_fetch_time", "last_token_fetch_time", STAMP_ISO),
    }


def test_a_registration_or_token_without_a_hash_is_the_old_form_and_only_its_time_is_null(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, ("put", b"reg1-app", b"1,2=reg-id"), ("put", b"reg1-iid-a,b,c", b"token-only"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    registration = _rows_of(rows, "registration")[0]
    assert (registration["sender_ids"], registration["registration_id"], registration["timestamp"], registration["details"]) == (
        "1,2",
        "reg-id",
        None,
        {},
    )
    token = _rows_of(rows, "instance_id_token")[0]
    assert (token["registration_id"], token["timestamp"]) == ("token-only", None)


@pytest.mark.parametrize(
    ("key", "value", "columns"),
    [
        (b"reg1-app", b"no equals sign", {"sender_ids": None, "registration_id": None}),
        (b"reg1-app", b"1=r#notanumber", {"sender_ids": "1", "registration_id": "r", "timestamp": None}),
        (b"reg1-app", b"1=r#9223372036854775808", {"registration_id": "r", "timestamp": None}),
        (b"reg1-app", b"1=r#-5", {"registration_id": "r", "timestamp": None}),
        (b"incoming1-m", b"no bar", {"persistent_id": "m", "timestamp": None}),
        (b"incoming1-m", b"m|x", {"persistent_id": "m", "timestamp": None}),
        (b"last_checkin_time", b"soon", {"timestamp": None}),
        (b"reg1-iid-a,b,c", b"t#abc", {"registration_id": "t", "timestamp": None}),
    ],
)
def test_a_value_that_does_not_split_leaves_the_columns_null_and_the_value_as_written_without_a_warning(
    tmp_path: Path, chrome: Path, key: bytes, value: bytes, columns: dict[str, object]
) -> None:
    _log(chrome, ("put", key, value))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    (row,) = rows
    assert row["value"] == value.decode()
    assert {name: row[name] for name in columns} == columns


@pytest.mark.parametrize(
    "key",
    [
        b"reg1-iid-onlyone",
        b"reg1-iid-a,b",
        b"reg1-iid-a,b,c,d",
        b"reg1-iid-a,,c",
        b"unknown_key",
        b"INITDATA_DB_VERSION",
        b"reg2-app",
        b"",
    ],
)
def test_a_key_of_no_known_shape_is_other_with_its_bytes_and_its_value_as_written(tmp_path: Path, chrome: Path, key: bytes) -> None:
    _log(chrome, ("put", key, b"v"))

    _, rows = _run(tmp_path, chrome)

    (row,) = rows
    assert (row["record_kind"], row["raw_key"], row["app_id"], row["value"]) == ("other", key.hex(), None, "v")


def test_a_value_that_is_not_utf8_is_hexadecimal_and_a_key_that_is_not_utf8_keeps_its_bytes(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, ("put", b"gservice1-s", b"\xff\xfe"), ("put", b"gservice1-\xff", b"x"))

    _, rows = _run(tmp_path, chrome)

    first, second = rows
    assert (first["value"], first["name"]) == ("fffe", "s")
    assert (second["name"], second["details"]) == (None, {"undecodable_columns": {"name": "ff"}})


def test_the_encryption_store_has_the_app_id_and_the_authorized_entity_and_its_value_as_hexadecimal(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        ("put", b"wp:https://a.test/#1", b"\x0a\x04\x01\x02\x03\x04"),
        ("put", b"app,entity", b"\xff"),
        ("put", b"\xff\xfe", b"x"),
        directory="GCM Store/Encryption",
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    by_kind = sorted((row["record_kind"], row["app_id"], row["authorized_entity"], row["value"]) for row in rows)
    assert by_kind == [
        ("encryption_key", "app", "entity", "ff"),
        ("encryption_key", "wp:https://a.test/#1", None, "0a0401020304"),
        ("other", None, None, "x"),
    ]


def test_both_stores_are_read_together_and_writes_and_deletes_are_rows(tmp_path: Path, chrome: Path) -> None:
    path = chrome / PROFILE / "GCM Store/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        ldb.log(ldb.batch(1, ("put", b"gservice1-a", b"1")), ldb.batch(2, ("put", b"gservice1-a", b"2")), ldb.batch(3, ("delete", b"gservice1-a")))
    )
    _log(chrome, ("put", b"app", b"\x01"), directory="GCM Store/Encryption")

    _, rows = _run(tmp_path, chrome)

    settings = [
        (row["operation"], row["is_latest"], row["value"]) for row in sorted(_rows_of(rows, "gservice_setting"), key=lambda row: row["sequence"])
    ]
    assert settings == [("put", 0, "1"), ("put", 0, "2"), ("delete", 1, None)]
    assert len(_rows_of(rows, "encryption_key")) == 1


def test_an_unknown_key_keeps_a_text_or_binary_value_and_a_deleted_one_has_none(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, ("put", b"new-prefix-app", b"evidence"), ("put", b"new-prefix-bin", b"\xff\x01"), ("delete", b"new-prefix-gone"))

    _, rows = _run(tmp_path, chrome)

    assert [(row["record_kind"], row["value"]) for row in rows] == [("other", "evidence"), ("other", "ff01"), ("other", None)]


def test_an_instance_id_token_key_that_is_not_utf8_is_other_and_the_neighbours_stay(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, ("put", b"reg1-iid-\xff", b"token#1"), ("put", b"gservices_digest", b"d"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    broken = next(row for row in rows if row["record_kind"] == "other")
    assert (broken["raw_key"], broken["value"], broken["app_id"]) == (b"reg1-iid-\xff".hex(), "token#1", None)
    assert next(row for row in rows if row["record_kind"] == "gservices_digest")["value"] == "d"
