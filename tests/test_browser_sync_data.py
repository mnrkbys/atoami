# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The sync data capabilities through the browser runners (BRW-030; docs/design/14-quality-and-ops.md 14.27).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py and the protocol buffers by protobuf_messages.py; every key and
value is made up here.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import protobuf_messages as pm
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

DATA = "chromium_sync_data"
NAVIGATIONS = "chromium_sync_navigations"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
MS = 1_718_829_791_123
ISO = "2024-06-19T20:43:11.123000Z"
LATER_ISO = "2024-06-19T20:43:12.123000Z"


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=tmp_path / "out"
    )
    runner = BrowserChildTableRunner() if capability == DATA else BrowserRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _log(root: Path, *operations: tuple[str, ...]) -> None:
    path = root / PROFILE / "Sync Data/LevelDB/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, *operations)))


def _one(rows: list[dict[str, Any]], **match: object) -> dict[str, Any]:
    return next(row for row in rows if all(row[name] == value for name, value in match.items()))


def _navigation(url: str = "https://a.test/", *, extra: bytes = b"", stamp: int = MS) -> bytes:
    return (
        pm.string_field(2, url)
        + pm.string_field(3, "https://ref.test/")
        + pm.string_field(4, "Title")
        + pm.varint_field(6, 805306368)
        + pm.varint_field(9, stamp)
        + extra
    )


def _tab(*navigations: bytes, extra: bytes = b"") -> bytes:
    return pm.varint_field(1, 11) + pm.varint_field(2, 3) + pm.varint_field(14, MS) + b"".join(pm.bytes_field(7, nav) for nav in navigations) + extra


def _tab_record(tag: str, node: int, tab: bytes) -> bytes:
    return pm.string_field(1, tag) + pm.bytes_field(3, tab) + pm.varint_field(4, node)


# ----------------------------------------------------------------------
# chromium_sync_data
# ----------------------------------------------------------------------


def test_the_key_gives_the_kind_the_type_the_account_flag_and_the_storage_key(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        ("put", b"reading_list-dt-homepage", b"\x01\xff"),
        ("put", b"A-reading_list-md-homepage", pm.string_field(1, "tag")),
        ("put", b"reading_list-GlobalMetadata", b"\x0a\x00"),
        ("put", b"A-edge_hub_app_usage-GlobalMetadata", b"\x01"),
        ("put", b"_mts_schema_descriptor", b"\x08\x01"),
        ("put", b"sessions-dt-\x00\x01\xff", b""),
        ("put", b"reading_list-dt-a\x01b", b"x"),
        ("put", b"reading_list-dt-", b"y"),
    )

    context, rows = _run(tmp_path, chrome, DATA)

    assert context.warnings == []
    seen = [(row["record_kind"], row["data_type"], row["account_storage"], row["storage_key"], row["raw_storage_key"], row["value"]) for row in rows]
    assert ("data", "reading_list", 0, "homepage", None, "01ff") in seen
    assert ("global_metadata", "reading_list", 0, None, None, None) in seen
    assert ("global_metadata", "edge_hub_app_usage", 1, None, None, None) in seen
    assert ("schema_descriptor", None, None, None, None, "0801") in seen
    assert ("data", "reading_list", 0, None, b"a\x01b".hex(), "78") in seen
    assert ("data", "reading_list", 0, "", None, "79") in seen
    assert any(kind == "data" and data_type == "sessions" and raw == b"\x00\x01\xff".hex() for kind, data_type, _, _, raw, _ in seen)
    assert _one(rows, record_kind="metadata")["account_storage"] == 1


@pytest.mark.parametrize("key", [b"no-separator", b"", b"reading_list-xx-key", b"A--dt-key", b"-dt-key", b"reading_list-GlobalMetadatax"])
def test_a_key_of_no_known_shape_is_other_with_its_bytes_and_no_value(tmp_path: Path, chrome: Path, key: bytes) -> None:
    _log(chrome, ("put", key, b"v"))

    _, rows = _run(tmp_path, chrome, DATA)

    (row,) = rows
    assert (row["record_kind"], row["raw_key"], row["value"]) == ("other", key.hex(), None)


def test_entity_metadata_has_its_columns_two_times_and_the_rest_in_fields(tmp_path: Path, chrome: Path) -> None:
    value = (
        pm.string_field(1, "tag-hash")
        + pm.string_field(2, "server")
        + pm.varint_field(3, 1)
        + pm.varint_field(4, 5)
        + pm.varint_field(5, 4)
        + pm.varint_field(6, (1 << 64) - 1)
        + pm.varint_field(7, MS)
        + pm.varint_field(8, MS + 1000)
        + pm.string_field(9, "specifics")
        + pm.string_field(10, "base")
        + pm.bytes_field(11, b"\x01\x02")
        + pm.fixed32_field(12, b"\x01\x00\x00\x00")
        + pm.bytes_field(13, b"\xaa")
        + pm.string_field(14, "1.2.3")
    )
    _log(chrome, ("put", b"reading_list-md-key", value))

    context, rows = _run(tmp_path, chrome, DATA)

    assert context.warnings == []
    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {("creation_time", ISO), ("modification_time", LATER_ISO)}
    row = rows[0]
    assert [row[name] for name in ("client_tag_hash", "server_id", "is_deleted", "sequence_number", "acked_sequence_number", "server_version", "specifics_hash")] == [
        "tag-hash", "server", 1, 5, 4, -1, "specifics"
    ]  # fmt: skip
    assert row["fields"] == {
        "base_specifics_hash": "base", "unique_position": "0102", "bookmark_favicon_hash": 1, "possibly_trimmed_base_specifics": "aa", "deleted_by_version": "1.2.3"
    }  # fmt: skip
    assert row["value"] is None
    assert row["details"] == {}


def test_a_device_info_record_has_its_columns_its_time_and_the_rest_in_fields(tmp_path: Path, chrome: Path) -> None:
    feature = (
        pm.varint_field(1, 1)
        + pm.varint_field(2, 2)
        + pm.varint_field(3, 13363303391354559)
        + pm.bytes_field(5, b"\x01\x02")
        + pm.string_field(9, "cap")
    )
    value = (
        pm.string_field(1, "guid-1")
        + pm.string_field(2, "My Laptop")
        + pm.varint_field(3, 7)
        + pm.string_field(4, "Chrome/156")
        + pm.string_field(5, "156.0")
        + pm.varint_field(6, 99)
        + pm.string_field(7, "scoped")
        + pm.varint_field(8, MS)
        + pm.bytes_field(9, feature)
        + pm.bytes_field(10, b"\x20\x03")
        + pm.string_field(11, "Model X")
        + pm.string_field(12, "Maker")
        + pm.varint_field(13, 30)
        + pm.bytes_field(14, pm.string_field(1, "iid") + pm.bytes_field(2, b"\x05\x06"))
        + pm.string_field(16, "hwclass")
        + pm.bytes_field(17, pm.string_field(1, "156.0.1"))
        + pm.varint_field(19, 3)
        + pm.varint_field(20, 1)
    )
    _log(chrome, ("put", b"device_info-dt-guid-1", value))

    context, rows = _run(tmp_path, chrome, DATA)

    assert context.warnings == []
    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {("last_updated_time", ISO)}
    row = rows[0]
    assert [row[name] for name in ("cache_guid", "client_name", "device_type", "sync_user_agent", "chrome_version", "signin_scoped_device_id", "model", "manufacturer", "full_hardware_class", "os_type", "device_form_factor")] == [
        "guid-1", "My Laptop", 7, "Chrome/156", "156.0", "scoped", "Model X", "Maker", "hwclass", 3, 1
    ]  # fmt: skip
    assert row["fields"] == {
        "deprecated_backup_timestamp": 99,
        "feature_fields": {
            "send_tab_to_self_receiving_enabled": True,
            "send_tab_to_self_receiving_type": 2,
            "auto_sign_out_last_signin_timestamp_windows_epoch_micros": 13363303391354559,
            "desktop_to_ios_promo_receiving_types": [1, 2],
            "glic_experimental_triggering_capabilities": ["cap"],
        },
        "sharing_fields": "2003",
        "pulse_interval_in_minutes": 30,
        "invalidation_fields": {"instance_id_token": "iid", "interested_data_type_ids": [5, 6]},
        "chrome_version_info": {"version_number": "156.0.1"},
    }
    assert row["value"] is None


def test_a_sessions_header_and_tab_have_their_columns_and_their_windows_and_the_rest_in_fields(tmp_path: Path, chrome: Path) -> None:
    window = pm.varint_field(1, 3) + pm.varint_field(2, 0) + pm.varint_field(3, 1) + pm.bytes_field(4, b"\x0b\x0c")
    header = pm.varint_field(6, MS) + pm.bytes_field(2, window) + pm.string_field(3, "Desk") + pm.varint_field(5, 2) + pm.varint_field(4, 9)
    tab = _tab(
        _navigation(),
        extra=pm.varint_field(3, 4) + pm.varint_field(4, 0) + pm.varint_field(5, 1) + pm.string_field(6, "app") + pm.varint_field(13, 1),
    )
    _log(
        chrome,
        ("put", b"sessions-dt-\x00\x01", pm.string_field(1, "tag-1") + pm.bytes_field(2, header)),
        ("put", b"sessions-dt-\x00\x02", _tab_record("tag-1", 4, tab)),
    )

    context, rows = _run(tmp_path, chrome, DATA)

    assert context.warnings == []
    head = _one(rows, raw_storage_key="0001")
    assert (head["session_tag"], head["time_kind"], head["timestamp"], head["tab_node_id"]) == ("tag-1", "session_start_time", ISO, None)
    assert head["fields"] == {
        "window": [{"window_id": 3, "selected_tab_index": 0, "browser_type": 1, "tab": [11, 12]}],
        "client_name": "Desk",
        "device_form_factor": 2,
        "device_type": 9,
    }
    tab_row = _one(rows, raw_storage_key="0002")
    assert (tab_row["session_tag"], tab_row["tab_node_id"], tab_row["tab_id"], tab_row["window_id"]) == ("tag-1", 4, 11, 3)
    assert (tab_row["time_kind"], tab_row["timestamp"]) == ("last_active_time", ISO)
    assert tab_row["fields"] == {"tab_visual_index": 4, "current_navigation_index": 0, "pinned": True, "extension_app_id": "app", "browser_type": 1}


def test_unknown_fields_are_kept_by_their_path_and_edge_numbers_are_unknown_too(tmp_path: Path, chrome: Path) -> None:
    metadata = pm.string_field(1, "t") + pm.varint_field(1000, 5) + pm.varint_field(1014, 6)
    header = pm.string_field(3, "Desk") + pm.varint_field(77, 1)
    _log(
        chrome,
        ("put", b"reading_list-md-k", metadata),
        ("put", b"sessions-dt-\x01", pm.string_field(1, "t") + pm.bytes_field(2, header) + pm.varint_field(60, 2)),
    )

    _, rows = _run(tmp_path, chrome, DATA)

    assert _one(rows, record_kind="metadata")["details"] == {"unknown_fields": {"1000": [5], "1014": [6]}}
    assert _one(rows, record_kind="data")["details"] == {"unknown_fields": {"2.77": [1], "60": [2]}}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (b"reading_list-md-k", b"\x08"),
        (b"reading_list-md-k", pm.bytes_field(3, b"x")),
        (b"reading_list-md-k", pm.bytes_field(1, b"\xff")),
        (b"device_info-dt-k", pm.bytes_field(2, b"\xff")),
        (b"device_info-dt-k", pm.bytes_field(9, b"\x08")),
        (b"sessions-dt-\x01", pm.bytes_field(2, b"\x08")),
        (b"sessions-dt-\x01", pm.bytes_field(3, pm.bytes_field(7, b"\x0a"))[:-1]),
    ],
)
def test_a_record_that_cannot_be_read_is_hexadecimal_with_the_value_columns_null_and_no_warning(
    tmp_path: Path, chrome: Path, key: bytes, value: bytes
) -> None:
    _log(chrome, ("put", key, value), ("put", b"reading_list-dt-ok", b"\x01"))

    context, rows = _run(tmp_path, chrome, DATA)

    assert context.warnings == []
    broken = _one(rows, record_kind="metadata") if b"-md-" in key else next(row for row in rows if row["data_type"] != "reading_list")
    assert broken["details"] == {"unparsed_value": value.hex()}
    assert (broken["value"], broken["timestamp"], broken["fields"]) == (None, None, None)
    assert _one(rows, storage_key="ok")["value"] == "01"


def test_an_embedded_message_written_twice_is_merged_and_the_later_scalar_wins(tmp_path: Path, chrome: Path) -> None:
    value = (
        pm.string_field(1, "t")
        + pm.bytes_field(2, pm.string_field(3, "First") + pm.varint_field(5, 1))
        + pm.bytes_field(2, pm.string_field(3, "Second"))
    )
    _log(chrome, ("put", b"sessions-dt-\x01", value))

    _, rows = _run(tmp_path, chrome, DATA)

    assert _one(rows, record_kind="data")["fields"] == {"client_name": "Second", "device_form_factor": 1}


def test_writes_and_deletes_are_rows_and_the_newest_of_a_key_is_latest(tmp_path: Path, chrome: Path) -> None:
    path = chrome / PROFILE / "Sync Data/LevelDB/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, ("put", b"reading_list-dt-k", b"\x01")), ldb.batch(2, ("delete", b"reading_list-dt-k"))))

    _, rows = _run(tmp_path, chrome, DATA)

    assert sorted((row["operation"], row["is_latest"], row["value"]) for row in rows) == [("delete", 1, None), ("put", 0, "01")]


# ----------------------------------------------------------------------
# chromium_sync_navigations
# ----------------------------------------------------------------------


def test_every_navigation_of_a_tab_record_is_a_row_with_its_tab_and_session(tmp_path: Path, chrome: Path) -> None:
    extra = (
        pm.varint_field(7, 2) + pm.varint_field(8, 41) + pm.varint_field(10, 1) + pm.varint_field(11, 0) + pm.varint_field(12, 1) + pm.varint_field(15, 99) + pm.string_field(17, "https://a.test/f.ico")
        + pm.varint_field(20, 200) + pm.varint_field(25, 3) + pm.varint_field(26, 1)
    )  # fmt: skip
    first = _navigation("https://a.test/1", extra=extra)
    second = _navigation("https://a.test/2", stamp=MS + 1000)
    _log(chrome, ("put", b"sessions-dt-\x02", _tab_record("tag-1", 4, _tab(first, second))))

    context, rows = _run(tmp_path, chrome, NAVIGATIONS)

    assert context.warnings == []
    assert [(row["nav_index"], row["url"], row["row_id"]) for row in sorted(rows, key=lambda row: row["nav_index"])] == [
        (0, "https://a.test/1", 0),
        (1, "https://a.test/2", 1),
    ]
    row = _one(rows, nav_index=0)
    assert [row[name] for name in ("session_tag", "tab_node_id", "tab_id", "window_id", "referrer", "title", "transition", "redirect_type", "unique_id", "global_id", "http_status_code", "favicon_url")] == [
        "tag-1", 4, 11, 3, "https://ref.test/", "Title", 805306368, 2, 41, 99, 200, "https://a.test/f.ico"
    ]  # fmt: skip
    assert (row["navigation_time"], row["is_latest"]) == (ISO, 1)
    assert row["fields"] == {
        "navigation_forward_back": True, "navigation_from_address_bar": False, "navigation_home_page": True, "correct_referrer_policy": 3, "password_state": 1
    }  # fmt: skip
    assert _one(rows, nav_index=1)["navigation_time"] == LATER_ISO
    assert "operation" not in row
    assert "record_kind" not in row


def test_a_tab_record_written_again_repeats_its_navigations_and_only_the_newest_is_latest(tmp_path: Path, chrome: Path) -> None:
    path = chrome / PROFILE / "Sync Data/LevelDB/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        ldb.log(
            ldb.batch(1, ("put", b"sessions-dt-\x02", _tab_record("t", 1, _tab(_navigation("https://a.test/old"))))),
            ldb.batch(
                2, ("put", b"sessions-dt-\x02", _tab_record("t", 1, _tab(_navigation("https://a.test/old"), _navigation("https://a.test/new"))))
            ),
        )
    )

    _, rows = _run(tmp_path, chrome, NAVIGATIONS)

    ordered = sorted(rows, key=lambda row: row["row_id"])
    assert [(row["row_id"], row["url"], row["is_latest"]) for row in ordered] == [
        (0, "https://a.test/old", 0),
        (1, "https://a.test/old", 1),
        (2, "https://a.test/new", 1),
    ]


def test_a_delete_a_header_other_types_and_unreadable_tabs_give_no_navigation_rows(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        ("put", b"sessions-dt-\x01", pm.string_field(1, "t") + pm.bytes_field(2, pm.string_field(3, "Desk"))),
        ("put", b"sessions-dt-\x02", _tab_record("t", 1, _tab())),
        ("put", b"sessions-dt-\x03", _tab_record("t", 2, _tab(pm.bytes_field(2, b"\xff")))),
        ("put", b"sessions-dt-\x04", pm.bytes_field(3, b"\x08")),
        ("put", b"reading_list-dt-k", _tab_record("t", 3, _tab(_navigation()))),
        ("put", b"sessions-md-\x01", pm.string_field(1, "x")),
        ("delete", b"sessions-dt-\x05"),
        ("put", b"sessions-dt-\x06", _tab_record("t", 4, _tab(_navigation("https://a.test/ok")))),
    )

    _, rows = _run(tmp_path, chrome, NAVIGATIONS)

    assert [row["url"] for row in rows] == ["https://a.test/ok"]


def test_an_unknown_navigation_field_is_kept_in_details_and_edge_field_1001_is_unknown(tmp_path: Path, chrome: Path) -> None:
    navigation = _navigation(extra=pm.varint_field(1001, 1) + pm.string_field(16, "terms"))
    _log(chrome, ("put", b"sessions-dt-\x02", _tab_record("t", 1, _tab(navigation))))

    _, rows = _run(tmp_path, chrome, NAVIGATIONS)

    (row,) = rows
    assert row["details"] == {"unknown_fields": {"1001": [1]}}
    assert row["fields"] == {"search_terms": "terms"}


# ----------------------------------------------------------------------
# Reading rules of protobuf that both capabilities share
# ----------------------------------------------------------------------


@pytest.mark.parametrize("bad_navigation", [pm.bytes_field(2, b"\xff"), pm.bytes_field(4, b"abc")[:-1]])
def test_a_tab_with_a_navigation_that_cannot_be_read_is_unparsed_in_both_capabilities_and_a_neighbour_stays(
    tmp_path: Path, chrome: Path, bad_navigation: bytes
) -> None:
    broken = _tab_record("t", 1, _tab(_navigation("https://a.test/before"), bad_navigation))
    _log(chrome, ("put", b"sessions-dt-\x01", broken), ("put", b"sessions-dt-\x02", _tab_record("t", 2, _tab(_navigation("https://a.test/ok")))))

    _, data = _run(tmp_path / "data", chrome, DATA)
    _, navigations = _run(tmp_path / "navigations", chrome, NAVIGATIONS)

    row = _one(data, raw_storage_key="01")
    assert (row["details"], row["fields"], row["tab_id"], row["timestamp"]) == ({"unparsed_value": broken.hex()}, None, None, None)
    assert _one(data, raw_storage_key="02")["tab_id"] == 11
    assert [nav["url"] for nav in navigations] == ["https://a.test/ok"]


def test_the_last_member_of_a_oneof_that_was_written_is_the_one_that_counts(tmp_path: Path, chrome: Path) -> None:
    tab_one = pm.bytes_field(3, _tab(_navigation("https://a.test/one")))
    tab_two = pm.bytes_field(3, _tab(_navigation("https://a.test/two")))
    header = pm.bytes_field(2, pm.string_field(3, "Desk"))
    _log(
        chrome,
        ("put", b"sessions-dt-\x01", pm.string_field(1, "t") + tab_one + header),  # a header after the tab: the tab is gone
        ("put", b"sessions-dt-\x02", pm.string_field(1, "t") + tab_one + header + tab_two),  # a tab again: only the second
        (
            "put",
            b"sessions-dt-\x03",
            pm.string_field(1, "t") + pm.bytes_field(3, pm.varint_field(1, 11)) + pm.bytes_field(3, pm.varint_field(2, 3)),
        ),  # one tab, merged
        ("put", b"sessions-dt-\x04", pm.string_field(1, "t") + tab_one + pm.bytes_field(5, b"\x01")),  # a screenshot after the tab
    )

    _, data = _run(tmp_path / "data", chrome, DATA)
    _, navigations = _run(tmp_path / "navigations", chrome, NAVIGATIONS)

    first = _one(data, raw_storage_key="01")
    assert (first["tab_id"], first["fields"]) == (None, {"client_name": "Desk"})
    assert _one(data, raw_storage_key="02")["tab_id"] == 11
    merged = _one(data, raw_storage_key="03")
    assert (merged["tab_id"], merged["window_id"]) == (11, 3)
    assert _one(data, raw_storage_key="04")["fields"] == {"tab_screenshot": "01"}
    assert sorted(nav["url"] for nav in navigations) == ["https://a.test/two"]


def test_the_last_client_version_info_of_a_device_info_is_the_one_kept(tmp_path: Path, chrome: Path) -> None:
    value = pm.string_field(1, "g") + pm.bytes_field(17, pm.string_field(1, "156.0")) + pm.bytes_field(18, pm.string_field(1, "play-1.2"))
    _log(chrome, ("put", b"device_info-dt-g", value))

    _, rows = _run(tmp_path, chrome, DATA)

    assert rows[0]["fields"] == {"google_play_services_version_info": {"apk_version_name": "play-1.2"}}


def test_an_opaque_embedded_message_merges_when_written_twice_but_bytes_keep_the_last_value(tmp_path: Path, chrome: Path) -> None:
    value = pm.string_field(1, "g") + pm.bytes_field(10, pm.varint_field(4, 3)) + pm.bytes_field(10, pm.string_field(5, "token"))
    session = pm.string_field(1, "t") + pm.bytes_field(3, pm.bytes_field(8, b"\x01") + pm.bytes_field(8, b"\x02"))
    _log(chrome, ("put", b"device_info-dt-g", value), ("put", b"sessions-dt-\x01", session))

    _, rows = _run(tmp_path, chrome, DATA)

    assert _one(rows, data_type="device_info")["fields"] == {"sharing_fields": (pm.varint_field(4, 3) + pm.string_field(5, "token")).hex()}
    assert _one(rows, data_type="sessions")["fields"] == {"favicon": "02"}


@pytest.mark.parametrize("variation", [2**63 + 5, 2**64 - 1])
def test_a_uint64_variation_id_stays_unsigned_packed_or_not(tmp_path: Path, chrome: Path, variation: int) -> None:
    unpacked = pm.varint_field(12, variation) + pm.varint_field(12, 7)
    packed = pm.bytes_field(12, ldb.varint(variation) + ldb.varint(7))
    _log(
        chrome,
        ("put", b"sessions-dt-\x01", _tab_record("t", 1, _tab(extra=unpacked))),
        ("put", b"sessions-dt-\x02", _tab_record("t", 2, _tab(extra=packed))),
    )

    _, rows = _run(tmp_path, chrome, DATA)

    assert _one(rows, raw_storage_key="01")["fields"] == {"variation_id": [variation, 7]}
    assert _one(rows, raw_storage_key="02")["fields"] == {"variation_id": [variation, 7]}
