# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Service Worker capability through the browser runner (BRW-025; docs/design/14-quality-and-ops.md 14.27).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py and the protocol buffers by protobuf_messages.py; every
key and value is made up here.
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

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_service_workers"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
SITE = "https://a.test"
CHECKED, RESPONSE = 13363303391354559, 13363303400000000
CHECKED_ISO, RESPONSE_ISO = "2024-06-19T20:43:11.354559Z", "2024-06-19T20:43:20.000000Z"


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    runner = BrowserChildTableRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserChildTableRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _log(root: Path, *operations: tuple[str, ...]) -> None:
    path = root / PROFILE / "Service Worker/Database/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, *operations)))


def _pick(rows: list[dict[str, Any]], **match: object) -> dict[str, Any]:
    (row,) = (row for row in rows if all(row[name] == value for name, value in match.items()))
    return row


def _registration(**extra: bytes) -> bytes:
    """A registration with every required field and the extra fields (keyed by name, written in the order given)."""
    return (
        pm.varint_field(1, 7)
        + pm.string_field(2, f"{SITE}/")
        + pm.string_field(3, f"{SITE}/sw.js")
        + pm.varint_field(4, 12)
        + pm.varint_field(5, 1)
        + pm.varint_field(6, 0)
        + pm.varint_field(7, CHECKED)
        + b"".join(extra.values())
    )


def test_every_kind_of_key_has_its_columns_and_the_storage_key_is_split(tmp_path: Path, chrome: Path) -> None:
    partitioned = f"{SITE}/^0https://top.test"
    operations = [
        ("put", b"INITDATA_DB_VERSION", b"2"),
        ("put", b"INITDATA_NEXT_REGISTRATION_ID", b"8"),
        ("put", b"INITDATA_NEXT_RESOURCE_ID", b"21"),
        ("put", b"INITDATA_NEXT_VERSION_ID", b"13"),
        ("put", b"INITDATA_UNIQUE_ORIGIN:" + SITE.encode() + b"/", b""),
        ("put", b"REG:" + SITE.encode() + b"/\x007", _registration()),
        ("put", b"REG:" + partitioned.encode() + b"\x009", _registration()),
        ("put", b"REGID_TO_ORIGIN:7", partitioned.encode()),
        (
            "put",
            b"RES:12\x0020",
            pm.varint_field(1, 20) + pm.string_field(2, f"{SITE}/sw.js") + pm.varint_field(3, 4096) + pm.string_field(4, "abc123"),
        ),
        ("put", b"REG_USER_DATA:7\x00push:state", b"\x01\xff"),
        ("put", b"REG_HAS_USER_DATA:push:state\x007", b""),
        ("put", b"URES:30", b""),
        ("put", b"PRES:31", b""),
    ]
    _log(chrome, *operations)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    kinds = [row["record_kind"] for row in rows]
    assert sorted(kinds) == sorted(
        [
            "db_version", "next_registration_id", "next_resource_id", "next_version_id", "unique_origin", "registration", "registration",
            "registration_origin", "resource", "user_data", "has_user_data", "uncommitted_resource", "purgeable_resource",
        ]
    )  # fmt: skip
    assert [_pick(rows, record_kind=name)["value"] for name in ("db_version", "next_registration_id", "next_resource_id", "next_version_id")] == [
        "2", "8", "21", "13"
    ]  # fmt: skip
    unique = _pick(rows, record_kind="unique_origin")
    assert (unique["storage_key"], unique["origin"], unique["top_level_site"]) == (f"{SITE}/", f"{SITE}/", None)
    first = _pick(rows, record_kind="registration", registration_id=7)
    assert (first["origin"], first["top_level_site"]) == (f"{SITE}/", None)
    second = _pick(rows, record_kind="registration", registration_id=9)
    assert (second["storage_key"], second["origin"], second["top_level_site"]) == (partitioned, SITE, "https://top.test")
    assert _pick(rows, record_kind="registration_origin")["value"] == partitioned
    resource = _pick(rows, record_kind="resource")
    assert (resource["version_id"], resource["resource_id"], resource["url"], resource["size_bytes"], resource["sha256_checksum"]) == (
        12, 20, f"{SITE}/sw.js", 4096, "abc123"
    )  # fmt: skip
    data = _pick(rows, record_kind="user_data")
    assert (data["registration_id"], data["user_data_name"], data["value"]) == (7, "push:state", "01ff")
    assert (_pick(rows, record_kind="has_user_data")["registration_id"], _pick(rows, record_kind="has_user_data")["user_data_name"]) == (
        7,
        "push:state",
    )
    assert (_pick(rows, record_kind="uncommitted_resource")["resource_id"], _pick(rows, record_kind="purgeable_resource")["resource_id"]) == (30, 31)


def test_a_registration_has_its_columns_its_times_as_child_rows_and_the_rest_in_fields(tmp_path: Path, chrome: Path) -> None:
    trial = pm.string_field(1, "Feature") + pm.string_field(2, "token-1") + pm.string_field(2, "token-2")
    value = _registration(
        size=pm.varint_field(8, 5000),
        trials=pm.bytes_field(11, pm.bytes_field(1, trial)),
        preload=pm.bytes_field(12, pm.varint_field(1, 1) + pm.string_field(2, "true")),
        features=pm.varint_field(13, 3) + pm.varint_field(13, 70000),
        via=pm.varint_field(14, 2),
        script_type=pm.varint_field(15, 1),
        response=pm.varint_field(16, RESPONSE),
        coep=pm.varint_field(17, 1) + pm.string_field(18, "endpoint") + pm.varint_field(19, 2) + pm.string_field(20, "report-endpoint"),
        frame=pm.varint_field(21, 1) + pm.varint_field(22, 2),
        policies=pm.bytes_field(23, pm.varint_field(1, 6) + pm.varint_field(2, 8) + pm.varint_field(3, 3)),
        rules=pm.bytes_field(24, b"\x0a\x01\x02"),
        hid=pm.varint_field(25, 1) + pm.varint_field(26, 0),
    )
    _log(chrome, ("put", b"REG:" + SITE.encode() + b"/\x007", value))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    registration = [row for row in rows if row["record_kind"] == "registration"]
    assert {row["registration_id"] for row in registration} == {7}
    assert {(row["time_kind"], row["timestamp"]) for row in registration if row.get("time_kind")} == {
        ("last_update_check_time", CHECKED_ISO),
        ("script_response_time", RESPONSE_ISO),
    }
    main = registration[0]
    assert (main["scope_url"], main["script_url"], main["version_id"], main["is_active"], main["has_fetch_handler"], main["resources_total_size_bytes"]) == (
        f"{SITE}/", f"{SITE}/sw.js", 12, 1, 0, 5000
    )  # fmt: skip
    assert main["fields"] == {
        "fetch_handler_skippable_type": 2,
        "origin_trial_tokens": [{"name": "Feature", "tokens": ["token-1", "token-2"]}],
        "navigation_preload_state": {"enabled": True, "header": "true"},
        "used_features": [3, 70000],
        "update_via_cache": 2,
        "script_type": 1,
        "cross_origin_embedder_policy_value": 1,
        "cross_origin_embedder_policy_reporting_endpoint": "endpoint",
        "cross_origin_embedder_policy_report_only_value": 2,
        "cross_origin_embedder_policy_report_only_reporting_endpoint": "report-endpoint",
        "ancestor_frame_type": 1,
        "policy_container_policies": {"referrer_policy": 6, "sandbox_flags": 8, "ip_address_space": 3},
        "router_rules": "0a0102",
        "has_hid_event_handlers": True,
        "has_usb_event_handlers": False,
    }
    assert main["details"] == {}


def test_a_registration_without_its_required_fields_keeps_what_it_has_and_a_zero_time_is_no_time(tmp_path: Path, chrome: Path) -> None:
    value = pm.string_field(3, f"{SITE}/sw.js") + pm.varint_field(7, 0) + pm.varint_field(5, 0)
    _log(chrome, ("put", b"REG:" + SITE.encode() + b"/\x007", value))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    (row,) = rows
    assert (row["script_url"], row["scope_url"], row["version_id"], row["is_active"], row["has_fetch_handler"]) == (
        f"{SITE}/sw.js",
        None,
        None,
        0,
        None,
    )
    assert (row["timestamp"], row["time_kind"], row["fields"], row["details"]) == (None, None, None, {})


def test_a_field_of_an_unknown_number_goes_to_details_by_its_number(tmp_path: Path, chrome: Path) -> None:
    resource = pm.string_field(2, f"{SITE}/a.js") + pm.varint_field(40, 5) + pm.bytes_field(41, b"\x01\xff") + pm.varint_field(40, 6)
    _log(
        chrome,
        ("put", b"REG:" + SITE.encode() + b"/\x007", _registration(extra=pm.varint_field(99, 1) + pm.fixed32_field(100, b"\x00\x00\x00\x01"))),
        ("put", b"RES:1\x002", resource),
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    registration = next(row for row in rows if row["record_kind"] == "registration")
    assert registration["details"] == {"unknown_fields": {"99": [1], "100": ["00000001"]}}
    assert _pick(rows, record_kind="resource")["details"] == {"unknown_fields": {"40": [5, 6], "41": ["01ff"]}}


@pytest.mark.parametrize(
    "value",
    [
        b"\x08",  # cut off
        pm.bytes_field(1, b"x"),  # a number written as a string
        _registration() + pm.varint_field(2, 1),  # the scope as a number
        pm.string_field(2, "a") + b"\x1b",  # a group
        pm.bytes_field(3, b"\xff\xfe"),  # a script that is not UTF-8
        pm.varint_field(4, 2**63),  # a version SQLite's INTEGER cannot hold
        pm.bytes_field(12, b"\x08"),  # a navigation preload state that is cut off
        pm.bytes_field(11, pm.bytes_field(1, b"\x0a")),  # origin trials that are cut off
    ],
)
def test_a_registration_that_cannot_be_read_is_hexadecimal_with_the_value_columns_null_and_no_warning(
    tmp_path: Path, chrome: Path, value: bytes
) -> None:
    _log(chrome, ("put", b"REG:" + SITE.encode() + b"/\x007", value), ("put", b"INITDATA_NEXT_VERSION_ID", b"3"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = _pick(rows, record_kind="registration")
    assert row["details"] == {"unparsed_value": value.hex()}
    assert [row[name] for name in ("scope_url", "script_url", "version_id", "is_active", "fields", "timestamp")] == [None] * 6
    assert row["registration_id"] == 7
    assert _pick(rows, record_kind="next_version_id")["value"] == "3"


def test_a_resource_that_cannot_be_read_is_hexadecimal_and_a_user_data_value_is_always_hexadecimal(tmp_path: Path, chrome: Path) -> None:
    bad = pm.bytes_field(2, b"\xff")
    _log(chrome, ("put", b"RES:1\x002", bad), ("put", b"RES:1\x003", pm.varint_field(3, 2**63)), ("put", b"REG_USER_DATA:7\x00\xff", b""))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [row["details"] for row in rows if row["record_kind"] == "resource"] == [
        {"unparsed_value": bad.hex()},
        {"unparsed_value": pm.varint_field(3, 2**63).hex()},
    ]
    data = _pick(rows, record_kind="user_data")
    assert (data["user_data_name"], data["value"], data["details"]) == (None, "", {"undecodable_columns": {"user_data_name": "ff"}})


@pytest.mark.parametrize(
    "key",
    [
        b"INITDATA_DISKCACHE_MIGRATION_NOT_NEEDED",
        b"INITDATA_OLD_DISKCACHE_DELETION_NOT_NEEDED",
        b"INITDATA_FOREIGN_FETCH_ORIGIN:https://a.test/",
        b"REG:" + SITE.encode(),  # no registration number
        b"REG:" + SITE.encode() + b"\x00abc",  # a number that is not decimal
        b"REG:" + SITE.encode() + b"\x009223372036854775808",  # a number beyond a signed 64-bit integer
        b"REG:" + SITE.encode() + b"\x00-1",
        b"REGID_TO_ORIGIN:x",
        b"RES:1",
        b"RES:1\x00x",
        b"RES:\x002",
        b"REG_USER_DATA:7",
        b"REG_USER_DATA:x\x00n",
        b"REG_HAS_USER_DATA:n",
        b"URES:",
        b"PRES:1.5",
        b"INITDATA_DB_VERSION2",
        b"something else",
        b"",
    ],
)
def test_a_key_of_no_known_shape_is_other_with_its_bytes(tmp_path: Path, chrome: Path, key: bytes) -> None:
    _log(chrome, ("put", key, b"value"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    (row,) = rows
    assert (row["record_kind"], row["raw_key"], row["value"], row["registration_id"], row["origin"]) == ("other", key.hex(), None, None, None)


def test_writes_and_deletes_are_rows_and_the_newest_of_a_key_is_latest(tmp_path: Path, chrome: Path) -> None:
    key = b"REG:" + SITE.encode() + b"/\x007"
    path = chrome / PROFILE / "Service Worker/Database/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, ("put", key, _registration())), ldb.batch(2, ("put", key, _registration())), ldb.batch(3, ("delete", key))))

    _, rows = _run(tmp_path, chrome)

    by_sequence = {row["sequence"]: row for row in rows if row["record_kind"] == "registration"}  # a put has a row for each of its times
    assert [(row["operation"], row["is_latest"], row["scope_url"]) for _, row in sorted(by_sequence.items())] == [
        ("put", 0, f"{SITE}/"),
        ("put", 0, f"{SITE}/"),
        ("delete", 1, None),
    ]


def test_a_storage_key_that_is_not_utf8_is_null_and_kept_as_its_bytes(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, ("put", b"INITDATA_UNIQUE_ORIGIN:\xff\xfe", b""))

    _, rows = _run(tmp_path, chrome)

    (row,) = rows
    assert (row["record_kind"], row["storage_key"], row["details"]) == ("unique_origin", None, {"undecodable_columns": {"storage_key": "fffe"}})


def _only_registration(tmp_path: Path, chrome: Path, value: bytes) -> dict[str, Any]:
    _log(chrome, ("put", b"REG:" + SITE.encode() + b"/\x007", value))
    context, rows = _run(tmp_path, chrome)
    assert context.warnings == []
    return next(row for row in rows if row["record_kind"] == "registration")


def test_unknown_fields_of_the_nested_messages_are_kept_under_the_path_of_their_numbers(tmp_path: Path, chrome: Path) -> None:
    trial = pm.string_field(1, "F") + pm.varint_field(77, 1)
    value = _registration(
        preload=pm.bytes_field(12, pm.varint_field(1, 1) + pm.varint_field(99, 5)),
        trials=pm.bytes_field(11, pm.bytes_field(1, trial) + pm.varint_field(88, 2)),
        policies=pm.bytes_field(23, pm.varint_field(1, 6) + pm.bytes_field(50, b"\x01")),
        root=pm.varint_field(200, 9),
    )

    row = _only_registration(tmp_path, chrome, value)

    assert row["details"] == {"unknown_fields": {"11.1.77": [1], "11.88": [2], "12.99": [5], "23.50": ["01"], "200": [9]}}
    assert row["fields"]["navigation_preload_state"] == {"enabled": True}


def test_an_embedded_message_written_twice_is_one_message_with_the_later_scalar_winning_and_repeated_values_added(
    tmp_path: Path, chrome: Path
) -> None:
    feature = lambda name, *tokens: pm.bytes_field(1, pm.string_field(1, name) + b"".join(pm.string_field(2, token) for token in tokens))  # noqa: E731
    value = _registration(
        first_preload=pm.bytes_field(12, pm.varint_field(1, 1)),
        second_preload=pm.bytes_field(12, pm.string_field(2, "custom")),
        third_preload=pm.bytes_field(12, pm.varint_field(1, 0)),
        first_trials=pm.bytes_field(11, feature("A", "a1")),
        second_trials=pm.bytes_field(11, feature("B", "b1", "b2")),
        first_policy=pm.bytes_field(23, pm.varint_field(1, 3) + pm.varint_field(2, 4)),
        second_policy=pm.bytes_field(23, pm.varint_field(1, 6)),
    )

    row = _only_registration(tmp_path, chrome, value)

    assert row["fields"]["navigation_preload_state"] == {"enabled": False, "header": "custom"}
    assert row["fields"]["origin_trial_tokens"] == [{"name": "A", "tokens": ["a1"]}, {"name": "B", "tokens": ["b1", "b2"]}]
    assert row["fields"]["policy_container_policies"] == {"referrer_policy": 6, "sandbox_flags": 4}


def test_used_features_may_be_written_one_by_one_packed_or_both_and_keep_their_order(tmp_path: Path, chrome: Path) -> None:
    packed = pm.bytes_field(13, ldb.varint(3) + ldb.varint(70000))

    assert _only_registration(tmp_path / "packed", chrome, _registration(features=packed))["fields"]["used_features"] == [3, 70000]
    mixed = pm.varint_field(13, 1) + packed + pm.varint_field(13, 2)
    assert _only_registration(tmp_path / "mixed", chrome, _registration(features=mixed))["fields"]["used_features"] == [1, 3, 70000, 2]
    empty = _only_registration(tmp_path / "empty", chrome, _registration(features=pm.bytes_field(13, b"")))
    assert empty["fields"]["used_features"] == []


def test_a_packed_run_of_used_features_that_is_cut_off_makes_the_registration_unreadable(tmp_path: Path, chrome: Path) -> None:
    value = _registration(features=pm.bytes_field(13, ldb.varint(3) + b"\x80"))

    row = _only_registration(tmp_path, chrome, value)

    assert row["details"] == {"unparsed_value": value.hex()}
    assert (row["scope_url"], row["fields"]) == (None, None)


def test_a_singular_string_written_twice_is_the_last_one_while_embedded_messages_merge(tmp_path: Path, chrome: Path) -> None:
    value = _registration(
        first=pm.string_field(18, "old"),
        second=pm.string_field(18, "new"),
        report_first=pm.string_field(20, "before"),
        report_second=pm.string_field(20, "after"),
    )

    row = _only_registration(tmp_path, chrome, value)

    assert row["fields"]["cross_origin_embedder_policy_reporting_endpoint"] == "new"
    assert row["fields"]["cross_origin_embedder_policy_report_only_reporting_endpoint"] == "after"
