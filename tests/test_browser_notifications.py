# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The notification capability through the browser runner (BRW-026; docs/design/14-quality-and-ops.md 14.27).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py, the protocol buffers by protobuf_messages.py and the
serialized ``data`` by v8_serialization.py; every key and value is made up here.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import protobuf_messages as pm
from tests.fixtures.browser import synthetic as fx
from tests.fixtures.browser import v8_serialization as v8s

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_notifications"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
CREATED, SHOWN_AT, TRIGGER = 13363303391354559, 13363303400000000, 13363303500000000
CREATED_ISO, SHOWN_AT_ISO, TRIGGER_ISO = "2024-06-19T20:43:11.354559Z", "2024-06-19T20:43:20.000000Z", "2024-06-19T20:45:00.000000Z"
DATA_KEY = b"DATA:https_a.test_0\x00n-1"
RESOURCES_KEY = b"RESOURCES:https_a.test_0\x00n-1"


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


def _log(root: Path, *operations: tuple[str, ...]) -> None:
    path = root / PROFILE / "Platform Notifications/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, *operations)))


def _row(tmp_path: Path, chrome: Path, kind: str = "data") -> dict[str, Any]:
    """The one row of a kind (a record with times has a row for each time; they share every other column)."""
    context, rows = _run(tmp_path, chrome)
    assert context.warnings == []
    return next(row for row in rows if row["record_kind"] == kind)


def _notification_data(**extra: bytes) -> bytes:
    return (
        pm.string_field(1, "Title")
        + pm.varint_field(2, 1)
        + pm.string_field(3, "ja")
        + pm.string_field(4, "Body text")
        + pm.string_field(5, "tag-1")
        + pm.string_field(6, "https://a.test/icon.png")
        + b"".join(extra.values())
    )


def _record(data: bytes, **extra: bytes) -> bytes:
    return (
        pm.varint_field(1, 5)
        + pm.string_field(2, "https://a.test/")
        + pm.varint_field(3, 77)
        + pm.bytes_field(4, data)
        + pm.string_field(5, "n-1")
        + pm.varint_field(6, 1)
        + pm.varint_field(7, 2)
        + pm.varint_field(8, 1)
        + pm.varint_field(9, CREATED)
        + pm.varint_field(10, 1500)
        + pm.varint_field(11, 4000)
        + pm.varint_field(12, 9000)
        + pm.varint_field(13, 1)
        + b"".join(extra.values())
    )


def test_a_data_record_has_its_columns_and_its_times_as_the_microseconds_since_1601_they_are(tmp_path: Path, chrome: Path) -> None:
    serialized = v8s.envelope(21, trailer=(0, 0)) + v8s.v8(
        v8s.obj(v8s.utf8("url"), v8s.utf8("/inbox"), v8s.utf8("count"), b"I" + v8s.zigzag(3)), version=16
    )
    data = _notification_data(
        image=pm.string_field(15, "https://a.test/image.png"),
        badge=pm.string_field(14, "https://a.test/badge.png"),
        vibration=pm.bytes_field(9, ldb.varint(100) + ldb.varint(50)),
        timestamp=pm.varint_field(12, SHOWN_AT),
        renotify=pm.varint_field(13, 1),
        silent=pm.varint_field(7, 0),
        require=pm.varint_field(11, 1),
        payload=pm.bytes_field(8, serialized),
        action_one=pm.bytes_field(
            10, pm.string_field(1, "open") + pm.string_field(2, "Open") + pm.string_field(3, "https://a.test/o.png") + pm.varint_field(4, 0)
        ),
        action_two=pm.bytes_field(
            10, pm.string_field(1, "reply") + pm.string_field(2, "Reply") + pm.varint_field(4, 1) + pm.string_field(5, "type here")
        ),
        trigger=pm.varint_field(16, TRIGGER),
    )
    metadata = pm.bytes_field(16, pm.string_field(1, "kind") + pm.string_field(2, '{"a":1}')) + pm.bytes_field(
        16, pm.string_field(1, "x") + pm.string_field(2, "y")
    )
    _log(chrome, ("put", DATA_KEY, _record(data, triggered=pm.varint_field(14, 0), browser=pm.varint_field(15, 1), metadata=metadata)))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {
        ("creation_time", CREATED_ISO),
        ("notification_time", SHOWN_AT_ISO),
        ("show_trigger_time", TRIGGER_ISO),
    }
    row = rows[0]
    assert (row["record_kind"], row["origin"], row["notification_id"]) == ("data", "https://a.test", "n-1")
    assert [row[name] for name in ("persistent_notification_id", "service_worker_registration_id", "replaced_existing_notification", "num_clicks", "num_action_button_clicks")] == [
        5, 77, 1, 2, 1
    ]  # fmt: skip
    assert [row[name] for name in ("time_until_first_click_millis", "time_until_last_click_millis", "time_until_close_millis", "closed_reason")] == [
        1500,
        4000,
        9000,
        1,
    ]
    assert [row[name] for name in ("title", "body", "lang", "tag", "direction", "image", "icon", "badge")] == [
        "Title", "Body text", "ja", "tag-1", 1, "https://a.test/image.png", "https://a.test/icon.png", "https://a.test/badge.png"
    ]  # fmt: skip
    assert [row[name] for name in ("renotify", "silent", "require_interaction", "has_triggered", "is_shown_by_browser")] == [1, 0, 1, 0, 1]
    assert row["vibration_pattern"] == [100, 50]
    assert row["actions"] == [
        {"action": "open", "title": "Open", "icon": "https://a.test/o.png", "type": 0},
        {"action": "reply", "title": "Reply", "type": 1, "placeholder": "type here"},
    ]
    assert row["serialized_metadata"] == {"kind": '{"a":1}', "x": "y"}
    assert json.loads(row["data"]) == {"url": "/inbox", "count": 3}
    assert row["details"] == {}


def test_a_notification_that_was_asked_to_show_later_has_a_trigger_time_and_has_not_triggered(tmp_path: Path, chrome: Path) -> None:
    data = _notification_data(trigger=pm.varint_field(16, TRIGGER))
    _log(chrome, ("put", DATA_KEY, pm.bytes_field(4, data) + pm.varint_field(9, CREATED) + pm.varint_field(14, 0)))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {("creation_time", CREATED_ISO), ("show_trigger_time", TRIGGER_ISO)}
    assert {row["has_triggered"] for row in rows} == {0}


def test_a_zero_time_is_no_time_and_a_record_with_no_notification_data_has_only_what_it_holds(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, ("put", DATA_KEY, pm.varint_field(9, 0) + pm.varint_field(7, 3)))

    row = _row(tmp_path, chrome)

    assert (row["timestamp"], row["time_kind"], row["num_clicks"], row["title"], row["data"]) == (None, None, 3, None, None)


def test_a_resources_record_has_its_images_as_hexadecimal(tmp_path: Path, chrome: Path) -> None:
    value = (
        pm.bytes_field(1, b"\x89PNG")
        + pm.bytes_field(2, b"\x01\x02")
        + pm.bytes_field(3, b"")
        + pm.bytes_field(4, b"\xaa")
        + pm.bytes_field(4, b"\xbb\xcc")
    )
    _log(chrome, ("put", RESOURCES_KEY, value))

    row = _row(tmp_path, chrome, "resources")

    assert (row["origin"], row["notification_id"]) == ("https://a.test", "n-1")
    assert (row["resource_image"], row["resource_icon"], row["resource_badge"], row["resource_action_icons"]) == (
        "89504e47",
        "0102",
        "",
        ["aa", "bbcc"],
    )


def test_unknown_fields_are_kept_under_the_path_of_their_numbers(tmp_path: Path, chrome: Path) -> None:
    data = _notification_data(extra=pm.varint_field(99, 5), action=pm.bytes_field(10, pm.string_field(1, "a") + pm.varint_field(77, 1)))
    metadata = pm.bytes_field(16, pm.string_field(1, "k") + pm.string_field(2, "v") + pm.varint_field(9, 4))
    _log(
        chrome, ("put", DATA_KEY, _record(data, extra=pm.varint_field(300, 2), metadata=metadata)), ("put", RESOURCES_KEY, pm.bytes_field(9, b"\x01"))
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    data_row = next(row for row in rows if row["record_kind"] == "data")
    assert data_row["details"] == {"unknown_fields": {"4.10.77": [1], "4.99": [5], "16.9": [4], "300": [2]}}
    assert next(row for row in rows if row["record_kind"] == "resources")["details"] == {"unknown_fields": {"9": ["01"]}}


@pytest.mark.parametrize(
    "value",
    [
        b"\x08",  # cut off
        pm.bytes_field(1, b"x"),  # a number written as a string
        pm.bytes_field(4, pm.bytes_field(1, b"\xff")),  # a title that is not UTF-8
        pm.bytes_field(4, b"\x08"),  # notification data that is cut off
        pm.bytes_field(4, pm.bytes_field(10, b"\x0a")),  # an action that is cut off
        pm.bytes_field(4, pm.bytes_field(9, b"\x80")),  # a packed vibration pattern that is cut off
        pm.bytes_field(16, b"\x0a\x05"),  # a metadata entry that is cut off
    ],
)
def test_a_data_record_that_cannot_be_read_is_hexadecimal_with_the_value_columns_null_and_no_warning(
    tmp_path: Path, chrome: Path, value: bytes
) -> None:
    _log(chrome, ("put", DATA_KEY, pm.varint_field(7, 9) + value))

    row = _row(tmp_path, chrome)

    assert row["details"] == {"unparsed_value": (pm.varint_field(7, 9) + value).hex()}
    assert [row[name] for name in ("num_clicks", "title", "timestamp", "data")] == [None] * 4


@pytest.mark.parametrize(
    "serialized",
    [b"\x00\x01", v8s.v8(b"o"), v8s.v8(b"T") + b"x", v8s.envelope(18) + b"T"],
)
def test_a_data_that_cannot_be_read_leaves_the_rest_of_the_row_and_its_bytes_in_details_without_a_warning(
    tmp_path: Path, chrome: Path, serialized: bytes
) -> None:
    _log(chrome, ("put", DATA_KEY, _record(_notification_data(payload=pm.bytes_field(8, serialized)))))

    row = _row(tmp_path, chrome)

    assert row["data"] is None
    assert row["details"] == {"unparsed_data": serialized.hex()}
    assert (row["title"], row["num_clicks"]) == ("Title", 2)


def test_an_empty_data_is_no_data_and_a_data_that_is_a_json_null_is_the_text_null(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        ("put", DATA_KEY, _record(_notification_data(payload=pm.bytes_field(8, b"")))),
        ("put", b"DATA:https_a.test_0\x00n-2", _record(_notification_data(payload=pm.bytes_field(8, v8s.v8(b"0"))))),
    )

    _, rows = _run(tmp_path, chrome)

    by_id = {row["notification_id"]: row for row in rows if row["record_kind"] == "data"}
    assert (by_id["n-1"]["data"], by_id["n-1"]["details"]) == (None, {})
    assert by_id["n-2"]["data"] == "null"


def test_a_notification_data_written_twice_is_one_message_and_the_later_scalar_wins(tmp_path: Path, chrome: Path) -> None:
    first = pm.bytes_field(4, pm.string_field(1, "First") + pm.string_field(4, "kept"))
    second = pm.bytes_field(4, pm.string_field(1, "Second"))
    _log(chrome, ("put", DATA_KEY, first + second))

    row = _row(tmp_path, chrome)

    assert (row["title"], row["body"]) == ("Second", "kept")


@pytest.mark.parametrize(
    "key",
    [
        b"DATA:https_a.test_0",  # no notification id
        b"DATA:\xff\x00n",  # an origin that is not UTF-8
        b"RESOURCES:https_a.test_0\x00\xff",  # an id that is not UTF-8
        b"OTHER:https_a.test_0\x00n",
        b"DATA",
        b"",
    ],
)
def test_a_key_of_no_known_shape_is_other_with_its_bytes(tmp_path: Path, chrome: Path, key: bytes) -> None:
    _log(chrome, ("put", key, pm.varint_field(7, 1)))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    (row,) = rows
    assert (row["record_kind"], row["raw_key"], row["origin"], row["notification_id"], row["num_clicks"]) == ("other", key.hex(), None, None, None)


def test_an_origin_identifier_gives_the_origin_the_way_indexeddb_does(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        ("put", b"DATA:https_b.test_8080\x00n", pm.varint_field(7, 1)),
        ("put", b"DATA:file__0\x00n", pm.varint_field(7, 1)),
        ("put", b"DATA:nonsense\x00n", pm.varint_field(7, 1)),
    )

    _, rows = _run(tmp_path, chrome)

    assert sorted((row["origin"] is None, row["origin"] or "") for row in rows) == [(False, "file://"), (False, "https://b.test:8080"), (True, "")]


def test_writes_and_deletes_are_rows_and_the_newest_of_a_key_is_latest(tmp_path: Path, chrome: Path) -> None:
    path = chrome / PROFILE / "Platform Notifications/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        ldb.log(
            ldb.batch(1, ("put", DATA_KEY, pm.varint_field(7, 1))),
            ldb.batch(2, ("put", DATA_KEY, pm.varint_field(7, 2))),
            ldb.batch(3, ("delete", DATA_KEY)),
        )
    )

    _, rows = _run(tmp_path, chrome)

    assert [(row["operation"], row["is_latest"], row["num_clicks"]) for row in sorted(rows, key=lambda row: row["sequence"])] == [
        ("put", 0, 1),
        ("put", 0, 2),
        ("delete", 1, None),
    ]


def test_the_data_bytes_written_twice_are_the_last_ones_and_an_empty_last_one_clears_them(tmp_path: Path, chrome: Path) -> None:
    true, false = v8s.v8(b"T"), v8s.v8(b"F")
    inner = lambda *payloads: _notification_data(**{f"p{index}": pm.bytes_field(8, payload) for index, payload in enumerate(payloads)})  # noqa: E731
    outer_split = pm.bytes_field(4, pm.string_field(1, "T") + pm.bytes_field(8, true)) + pm.bytes_field(4, pm.bytes_field(8, false))
    _log(
        chrome,
        ("put", b"DATA:https_a.test_0\x00replaced", pm.bytes_field(4, inner(true, false))),
        ("put", b"DATA:https_a.test_0\x00cleared", pm.bytes_field(4, inner(true, b""))),
        ("put", b"DATA:https_a.test_0\x00split", outer_split),
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    by_id = {row["notification_id"]: row for row in rows}
    assert (by_id["replaced"]["data"], by_id["replaced"]["details"]) == ("false", {})
    assert (by_id["cleared"]["data"], by_id["cleared"]["details"]) == (None, {})
    assert (by_id["split"]["data"], by_id["split"]["details"]) == ("false", {})
