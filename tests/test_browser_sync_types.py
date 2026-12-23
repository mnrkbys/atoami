# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The sync data types other than device_info and sessions (BRW-057, ADR-0123; docs/design/10-normalized-schema.md 10.11「Chromiumの同期データ」).

Every value is made here from the field numbers of Chromium's ``.proto`` files; no real profile's record is used.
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

DATA = "chromium_sync_data"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
WEBKIT = fx.WEBKIT_TRAP
WEBKIT_ISO = fx.WEBKIT_TRAP_ISO
MS = 1_718_829_791_123
MS_ISO = "2024-06-19T20:43:11.123000Z"
ENTITY_SPECIFICS = {
    "preference": 37702,
    "priority_preference": 163425,
    "extension": 48119,
    "app": 48364,
    "extension_setting": 96159,
    "theme": 41210,
    "search_engine": 88610,
}


def _entity(kind: str, message: bytes, name: str = "entity") -> bytes:
    """``PersistedEntityData``: the entity's name (8) and the ``EntitySpecifics`` (21) that holds ``message``."""
    return pm.string_field(8, name) + pm.bytes_field(21, pm.bytes_field(ENTITY_SPECIFICS[kind], message))


def _rows(tmp_path: Path, *records: tuple[str, bytes, bytes]) -> tuple[RunContext, list[dict[str, Any]]]:
    """Run ``chromium_sync_data`` over a profile whose log holds ``("put", key, value)`` for each of ``records``."""
    artifact = tmp_path / "artifact"
    fx.chromium_tree(artifact)
    path = artifact / PROFILE / "Sync Data/LevelDB/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, *(("put", key, value) for _, key, value in records))))
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=DATA, output_dir=tmp_path / "out"
    )
    runner = BrowserChildTableRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=DATA)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _one(tmp_path: Path, data_type: str, value: bytes) -> tuple[RunContext, list[dict[str, Any]]]:
    return _rows(tmp_path, (data_type, f"{data_type}-dt-key".encode(), value))


def _times(rows: list[dict[str, Any]]) -> dict[str, str]:
    return {row["time_kind"]: row["timestamp"] for row in rows if row["time_kind"]}


def test_a_preference_has_its_name_and_value_as_columns(tmp_path: Path) -> None:
    value = _entity("preference", pm.string_field(1, "homepage") + pm.string_field(2, '{"a":1}'), "homepage")

    context, rows = _one(tmp_path, "preferences", value)

    assert context.warnings == []
    assert len(rows) == 1
    row = rows[0]
    assert (row["pref_name"], row["pref_value"], row["value"], row["time_kind"]) == ("homepage", '{"a":1}', None, None)
    assert row["fields"] == {"entity_name": "homepage"}
    assert row["details"] == {}


def test_a_priority_preference_is_read_through_its_preference(tmp_path: Path) -> None:
    value = _entity("priority_preference", pm.bytes_field(1, pm.string_field(1, "theme") + pm.string_field(2, "dark")))

    _, rows = _one(tmp_path, "priority_preferences", value)

    assert (rows[0]["pref_name"], rows[0]["pref_value"]) == ("theme", "dark")


def test_an_extension_has_its_id_and_the_rest_in_fields(tmp_path: Path) -> None:
    message = (
        pm.string_field(1, "abcdefgh") + pm.string_field(2, "1.0") + pm.varint_field(4, 1) + pm.bytes_field(11, b"\x01\x02") + pm.varint_field(10, 3)
    )

    _, rows = _one(tmp_path, "extensions", _entity("extension", message))

    assert rows[0]["extension_id"] == "abcdefgh"
    assert rows[0]["fields"] == {"entity_name": "entity", "version": "1.0", "enabled": True, "disable_reasons": 3, "disable_reasons_list": [1, 2]}


def test_an_app_has_the_extension_id_of_its_extension(tmp_path: Path) -> None:
    extension = pm.string_field(1, "appid") + pm.string_field(2, "2.0")
    message = (
        pm.bytes_field(1, extension)
        + pm.string_field(3, "ord")
        + pm.varint_field(5, 3)
        + pm.bytes_field(9, b"\x0a\x00")
        + pm.bytes_field(9, b"\x0a\x01x")
    )

    _, rows = _one(tmp_path, "apps", _entity("app", message))

    assert rows[0]["extension_id"] == "appid"
    assert rows[0]["fields"] == {
        "entity_name": "entity",
        "extension": {"version": "2.0"},
        "app_launch_ordinal": "ord",
        "launch_type": 3,
        "linked_app_icons": ["0a00", "0a0178"],
    }


def test_an_extension_setting_has_its_id_key_and_json_value(tmp_path: Path) -> None:
    message = pm.string_field(1, "extid") + pm.string_field(2, "k") + pm.string_field(3, '{"x":[1,2]}')

    _, rows = _one(tmp_path, "extension_settings", _entity("extension_setting", message))

    assert [rows[0][name] for name in ("extension_id", "setting_key", "setting_value")] == ["extid", "k", '{"x":[1,2]}']
    assert rows[0]["fields"] == {"entity_name": "entity"}


def test_a_theme_keeps_its_members_and_its_color_message_as_hexadecimal(tmp_path: Path) -> None:
    message = pm.varint_field(1, 1) + pm.string_field(4, "themeid") + pm.bytes_field(6, pm.varint_field(1, 0xFF)) + pm.varint_field(9, 3)

    _, rows = _one(tmp_path, "themes", _entity("theme", message))

    assert rows[0]["fields"] == {
        "entity_name": "entity",
        "use_custom_theme": True,
        "custom_theme_id": "themeid",
        "autogenerated_color_theme": "08ff01",
        "browser_color_scheme": 3,
    }
    assert rows[0]["value"] is None


def test_a_search_engine_has_a_title_a_url_and_two_webkit_times(tmp_path: Path) -> None:
    message = (
        pm.string_field(1, "Example")
        + pm.string_field(2, "example.test")
        + pm.string_field(4, "https://example.test/?q={searchTerms}")
        + pm.varint_field(7, WEBKIT)
        + pm.varint_field(17, WEBKIT + 1_000_000)
        + pm.string_field(19, "https://a.test/")
        + pm.string_field(19, "https://b.test/")
        + pm.varint_field(27, 1)
    )

    _, rows = _one(tmp_path, "search_engines", _entity("search_engine", message))

    assert _times(rows) == {"date_created": WEBKIT_ISO, "last_modified": "2024-06-19T20:43:12.354559Z"}
    assert (rows[0]["title"], rows[0]["url"]) == ("Example", "https://example.test/?q={searchTerms}")
    assert rows[0]["fields"] == {
        "entity_name": "entity",
        "keyword": "example.test",
        "alternate_urls": ["https://a.test/", "https://b.test/"],
        "is_active": 1,
    }


def test_a_web_app_has_unix_millisecond_times_and_keeps_nested_messages_as_hexadecimal(tmp_path: Path) -> None:
    sync = pm.string_field(1, "https://app.test/") + pm.string_field(2, "Sync name") + pm.varint_field(3, 2) + pm.bytes_field(6, b"\x08\x10")
    message = (
        pm.bytes_field(1, sync)
        + pm.string_field(2, "App")
        + pm.bytes_field(7, b"\x08\x01")
        + pm.varint_field(8, 1)
        + pm.varint_field(15, MS)
        + pm.varint_field(16, MS - 1000)
        + pm.varint_field(31, 0)
        + pm.varint_field(39, MS + 1000)
        + pm.varint_field(64, MS - 500)
        + pm.varint_field(83, 1234)
        + pm.bytes_field(10, b"\x08\x30")
    )

    _, rows = _one(tmp_path, "web_apps", message)

    assert _times(rows) == {
        "last_launch_time": MS_ISO,
        "first_install_time": "2024-06-19T20:43:10.123000Z",
        "manifest_update_time": "2024-06-19T20:43:12.123000Z",
        "latest_install_time": "2024-06-19T20:43:10.623000Z",
    }
    assert (rows[0]["title"], rows[0]["url"], rows[0]["value"]) == ("App", "https://app.test/", None)
    assert rows[0]["fields"] == {
        "sync_data": {"name": "Sync name", "user_display_mode_default": 2, "icon_infos": ["0810"]},
        "sources": "0801",
        "install_state": 1,
        "manifest_icons": ["0830"],
        "origin_association_last_validation_check_time": 1234,
    }


def test_a_saved_tab_group_and_a_saved_tab_have_their_title_url_and_webkit_times(tmp_path: Path) -> None:
    group = pm.varint_field(1, 2) + pm.string_field(2, "Work") + pm.varint_field(3, 2)
    tab = pm.string_field(1, "guid-g") + pm.varint_field(2, 0) + pm.string_field(3, "https://tab.test/") + pm.string_field(4, "Tab title")
    base = pm.string_field(1, "guid-x") + pm.varint_field(2, WEBKIT) + pm.varint_field(3, WEBKIT + 1_000_000) + pm.varint_field(7, 5)
    records = (
        ("saved_tab_group", b"saved_tab_group-dt-g", pm.varint_field(1, 9) + pm.bytes_field(2, base + pm.bytes_field(4, group))),
        ("saved_tab_group", b"saved_tab_group-dt-t", pm.bytes_field(2, base + pm.bytes_field(5, tab)) + pm.bytes_field(3, b"\x01")),
    )

    _, rows = _rows(tmp_path, *records)

    grouped = [row for row in rows if row["storage_key"] == "g"]
    tabbed = [row for row in rows if row["storage_key"] == "t"]
    assert _times(grouped) == {"tab_group_creation_time": WEBKIT_ISO, "tab_group_update_time": "2024-06-19T20:43:12.354559Z"}
    assert (grouped[0]["title"], grouped[0]["url"]) == ("Work", None)
    assert grouped[0]["fields"] == {"data_version": 9, "guid": "guid-x", "version": 5, "group": {"position": 2, "color": 2}}
    assert (tabbed[0]["title"], tabbed[0]["url"]) == ("Tab title", "https://tab.test/")
    assert tabbed[0]["fields"] == {"guid": "guid-x", "version": 5, "tab": {"group_guid": "guid-g", "position": 0}, "local_tab_group_data": "01"}


def test_a_user_consent_and_a_user_event_have_their_webkit_times(tmp_path: Path) -> None:
    consent = pm.string_field(4, "en-US") + pm.varint_field(12, WEBKIT) + pm.bytes_field(7, b"\x08\x01") + pm.bytes_field(18, b"\x08\x02")
    event = pm.varint_field(1, WEBKIT) + pm.varint_field(2, 77) + pm.fixed64_field(3, (5).to_bytes(8, "little")) + pm.bytes_field(8, b"")
    records = (("user_consent", b"user_consent-dt-c", consent), ("user_events", b"user_events-dt-e", event))

    _, rows = _rows(tmp_path, *records)

    consent_rows = [row for row in rows if row["data_type"] == "user_consent"]
    event_rows = [row for row in rows if row["data_type"] == "user_events"]
    assert _times(consent_rows) == {"client_consent_time": WEBKIT_ISO}
    assert consent_rows[0]["fields"] == {"locale": "en-US", "sync_consent": "0801", "session_id": "0802"}
    assert _times(event_rows) == {"event_time": WEBKIT_ISO}
    assert event_rows[0]["fields"] == {"navigation_id": 77, "session_id": 5, "test_event": ""}


def test_an_account_setting_has_its_name_as_pref_name(tmp_path: Path) -> None:
    _, rows = _one(tmp_path, "account_setting", pm.string_field(1, "autofill") + pm.varint_field(2, 1))

    assert rows[0]["pref_name"] == "autofill"
    assert rows[0]["fields"] == {"bool_value": True}


@pytest.mark.parametrize("data_type", ["preferences", "edge_hub_app_usage"])
def test_the_global_metadata_of_any_type_is_data_type_state(tmp_path: Path, data_type: str) -> None:
    state = (
        pm.bytes_field(1, b"\x0a\x01x")
        + pm.string_field(3, "key-name")
        + pm.string_field(5, "cache-guid")
        + pm.varint_field(9, 3)
        + pm.bytes_field(7, b"\x08\x01")
        + pm.varint_field(8, 1)
    )

    context, rows = _rows(tmp_path, ("", f"{data_type}-GlobalMetadata".encode(), state))

    assert context.warnings == []
    assert rows[0]["record_kind"] == "global_metadata"
    assert rows[0]["value"] is None
    assert rows[0]["fields"] == {
        "progress_marker": "0a0178",
        "encryption_key_name": "key-name",
        "initial_sync_state": 3,
        "cache_guid": "cache-guid",
        "invalidations": ["0801"],
        "notes_enabled_before_initial_sync_for_passwords": True,
    }


def test_a_type_without_a_sample_and_an_edge_type_stay_hexadecimal(tmp_path: Path) -> None:
    records = (
        ("reading_list", b"reading_list-dt-k", b"\x0a\x01x"),
        ("edge_hub_app_usage", b"edge_hub_app_usage-dt-k", b"\x0a\x01y"),
    )

    _, rows = _rows(tmp_path, *records)

    assert {row["data_type"]: (row["value"], row["fields"]) for row in rows} == {
        "reading_list": ("0a0178", None),
        "edge_hub_app_usage": ("0a0179", None),
    }


def test_an_unknown_field_is_a_detail_and_an_unreadable_value_stays_hexadecimal_without_a_warning(tmp_path: Path) -> None:
    unknown = _entity("preference", pm.string_field(1, "n") + pm.string_field(2, "v") + pm.varint_field(9, 4))
    broken = b"\x0a\xff"
    records = (("preferences", b"preferences-dt-ok", unknown), ("preferences", b"preferences-dt-bad", broken))

    context, rows = _rows(tmp_path, *records)

    assert context.warnings == []
    good = next(row for row in rows if row["storage_key"] == "ok")
    bad = next(row for row in rows if row["storage_key"] == "bad")
    assert (good["pref_name"], good["pref_value"]) == ("n", "v")
    assert "unknown_fields" in good["details"]
    assert (bad["value"], bad["pref_name"], bad["fields"], bad["details"]) == (None, None, None, {"unparsed_value": broken.hex()})
