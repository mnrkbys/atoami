# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The sync data capabilities of the browser runners: ``Sync Data/LevelDB`` as records and as the navigations of synced tabs (ADR-0100).

The store keeps, for every synced data type, the local copy of each entity (``[A-]<type>-dt-<storage key>``), its ``EntityMetadata``
(``-md-``) and the type's state (``-GlobalMetadata``) (``components/sync/model/blocking_data_type_store_impl.cc``), commit
``c395e00902199ca565d42f97edfb8fd7dfc41dd6``. The values of ``device_info``, ``sessions``, the types of ``_TYPED`` (ADR-0123), ``EntityMetadata``
and ``DataTypeState`` are decoded (``components/sync/protocol/*.proto``); every other value is kept as hexadecimal. The times of
``device_info``, ``sessions`` and the metadata are milliseconds since 1970 as the device that created them wrote them; the times of the other
types are in the form the table of ``_TYPED`` gives.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumの同期データ」.
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import protobuf as pb
from atoami.runners.browser.dom_storage import Scan, directory_files
from atoami.runners.browser.proto_schema import Schema, decode, decode_message, parse_message
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.browser.leveldb import Record

_ENTITY = re.compile(rb"(A-)?([^-]+)-(dt|md)-(.*)", re.DOTALL)
_GLOBAL = re.compile(rb"(A-)?([^-]+)-GlobalMetadata")
_SCHEMA_DESCRIPTOR = b"_mts_schema_descriptor"

# ----------------------------------------------------------------------
# Schemas: a protobuf message as ``{field number: (name, kind)}`` (proto_schema.py)
# ----------------------------------------------------------------------

_ENTITY_METADATA: Schema = {
    1: ("client_tag_hash", "string"),
    2: ("server_id", "string"),
    3: ("is_deleted", "bool"),
    4: ("sequence_number", "number"),
    5: ("acked_sequence_number", "number"),
    6: ("server_version", "number"),
    7: ("creation_time", "number"),
    8: ("modification_time", "number"),
    9: ("specifics_hash", "string"),
    10: ("base_specifics_hash", "string"),
    11: ("unique_position", "hexmessage"),
    12: ("bookmark_favicon_hash", "fixed32"),
    13: ("possibly_trimmed_base_specifics", "hexmessage"),
    14: ("deleted_by_version", "string"),
    15: ("collaboration", "hexmessage"),
    16: ("deletion_origin", "hexmessage"),
    17: ("attachment_metadata", "hexmessage"),
}
_FEATURE_FIELDS: Schema = {
    1: ("send_tab_to_self_receiving_enabled", "bool"),
    2: ("send_tab_to_self_receiving_type", "number"),
    3: ("auto_sign_out_last_signin_timestamp_windows_epoch_micros", "number"),
    4: ("desktop_to_ios_promo_receiving_enabled", "bool"),
    5: ("desktop_to_ios_promo_receiving_types", "numbers"),
    7: ("glic_experimental_triggering_state", "number"),
    8: ("glic_experimental_triggering_version", "number"),
    9: ("glic_experimental_triggering_capabilities", "strings"),
}
_DEVICE_INFO: Schema = {
    0: ("oneof", (17, 18)),  # client_version_info
    1: ("cache_guid", "string"),
    2: ("client_name", "string"),
    3: ("device_type", "number"),
    4: ("sync_user_agent", "string"),
    5: ("chrome_version", "string"),
    6: ("deprecated_backup_timestamp", "number"),
    7: ("signin_scoped_device_id", "string"),
    8: ("last_updated_time", "number"),
    9: ("feature_fields", _FEATURE_FIELDS),
    10: ("sharing_fields", "hexmessage"),
    11: ("model", "string"),
    12: ("manufacturer", "string"),
    13: ("pulse_interval_in_minutes", "number"),
    14: ("invalidation_fields", {1: ("instance_id_token", "string"), 2: ("interested_data_type_ids", "numbers")}),
    15: ("paask_fields", "hexmessage"),
    16: ("full_hardware_class", "string"),
    17: ("chrome_version_info", {1: ("version_number", "string")}),
    18: ("google_play_services_version_info", {1: ("apk_version_name", "string")}),
    19: ("os_type", "number"),
    20: ("device_form_factor", "number"),
    21: ("android_os_build_fingerprint_prefix", "string"),
    22: ("server_determined_model_name", "string"),
    23: ("personal_context_fields", "hexmessage"),
}
_WINDOW: Schema = {
    1: ("window_id", "number"),
    2: ("selected_tab_index", "number"),
    3: ("browser_type", "number"),
    4: ("tab", "numbers"),
}
_HEADER: Schema = {
    2: ("window", ("repeat", _WINDOW)),
    3: ("client_name", "string"),
    4: ("device_type", "number"),
    5: ("device_form_factor", "number"),
    6: ("session_start_time", "number"),
}
_TAB: Schema = {
    1: ("tab_id", "number"),
    2: ("window_id", "number"),
    3: ("tab_visual_index", "number"),
    4: ("current_navigation_index", "number"),
    5: ("pinned", "bool"),
    6: ("extension_app_id", "string"),
    7: ("navigation", "skip"),
    8: ("favicon", "hex"),
    9: ("favicon_type", "number"),
    11: ("favicon_source", "string"),
    12: ("variation_id", "unsigneds"),
    13: ("browser_type", "number"),
    14: ("last_active_time", "number"),
}
_SESSION: Schema = {
    0: ("oneof", (2, 3, 5)),  # content: the header, a tab or a screenshot
    1: ("session_tag", "string"),
    2: ("header", _HEADER),
    3: ("tab", _TAB),
    4: ("tab_node_id", "number"),
    5: ("tab_screenshot", "hexmessage"),
}
_REPLACED: Schema = {1: ("first_committed_url", "string"), 2: ("first_timestamp_msec", "number"), 3: ("first_page_transition", "number")}
_NAVIGATION: Schema = {
    2: ("url", "string"),
    3: ("referrer", "string"),
    4: ("title", "string"),
    6: ("transition", "number"),
    7: ("redirect_type", "number"),
    8: ("unique_id", "number"),
    9: ("navigation_time", "number"),
    10: ("navigation_forward_back", "bool"),
    11: ("navigation_from_address_bar", "bool"),
    12: ("navigation_home_page", "bool"),
    13: ("navigation_chain_start", "bool"),
    14: ("navigation_chain_end", "bool"),
    15: ("global_id", "number"),
    16: ("search_terms", "string"),
    17: ("favicon_url", "string"),
    18: ("blocked_state", "number"),
    20: ("http_status_code", "number"),
    21: ("obsolete_referrer_policy", "number"),
    22: ("is_restored", "bool"),
    23: ("navigation_redirect", ("repeat", {1: ("url", "string")})),
    24: ("last_navigation_redirect_url", "string"),
    25: ("correct_referrer_policy", "number"),
    26: ("password_state", "number"),
    27: ("task_id", "number"),
    28: ("ancestor_task_id", "numbers"),
    29: ("replaced_navigation", _REPLACED),
    30: ("page_language", "string"),
}


# ----------------------------------------------------------------------
# The types other than device_info and sessions (ADR-0123): ``components/sync/protocol/*_specifics.proto`` and the others named below.
# A message is named only where the design names it; the others are kept as hexadecimal.
# ----------------------------------------------------------------------

_PREFERENCE: Schema = {1: ("name", "string"), 2: ("value", "string")}
_EXTENSION: Schema = {
    1: ("id", "string"),
    2: ("version", "string"),
    3: ("update_url", "string"),
    4: ("enabled", "bool"),
    5: ("incognito_enabled", "bool"),
    6: ("name", "string"),
    7: ("remote_install", "bool"),
    8: ("installed_by_custodian", "bool"),
    9: ("all_urls_enabled", "bool"),
    10: ("disable_reasons", "number"),
    11: ("disable_reasons_list", "numbers"),
    12: ("withhold_permissions", "bool"),
}
_APP: Schema = {
    1: ("extension", _EXTENSION),
    2: ("notification_settings", "hexmessage"),
    3: ("app_launch_ordinal", "string"),
    4: ("page_ordinal", "string"),
    5: ("launch_type", "number"),
    6: ("bookmark_app_url", "string"),
    7: ("bookmark_app_description", "string"),
    8: ("bookmark_app_icon_color", "string"),
    9: ("linked_app_icons", "hexmessages"),
    10: ("bookmark_app_scope", "string"),
    11: ("bookmark_app_theme_color", "number"),
}
_EXTENSION_SETTING: Schema = {1: ("extension_id", "string"), 2: ("key", "string"), 3: ("value", "string")}
_THEME: Schema = {
    0: ("oneof", (6, 7, 8)),  # color
    1: ("use_custom_theme", "bool"),
    2: ("use_system_theme_by_default", "bool"),
    3: ("custom_theme_name", "string"),
    4: ("custom_theme_id", "string"),
    5: ("custom_theme_update_url", "string"),
    6: ("autogenerated_color_theme", "hexmessage"),
    7: ("user_color_theme", "hexmessage"),
    8: ("grayscale_theme_enabled", "hexmessage"),
    9: ("browser_color_scheme", "number"),
    10: ("ntp_background", "hexmessage"),
}
_SEARCH_ENGINE: Schema = {
    1: ("short_name", "string"),
    2: ("keyword", "string"),
    3: ("favicon_url", "string"),
    4: ("url", "string"),
    5: ("safe_for_autoreplace", "bool"),
    6: ("originating_url", "string"),
    7: ("date_created", "number"),
    8: ("input_encodings", "string"),
    9: ("deprecated_show_in_default_list", "bool"),
    10: ("suggestions_url", "string"),
    11: ("prepopulate_id", "number"),
    12: ("autogenerate_keyword", "bool"),
    15: ("instant_url", "string"),
    17: ("last_modified", "number"),
    18: ("sync_guid", "string"),
    19: ("alternate_urls", "strings"),
    20: ("search_terms_replacement_key", "string"),
    21: ("image_url", "string"),
    22: ("search_url_post_params", "string"),
    23: ("suggestions_url_post_params", "string"),
    24: ("instant_url_post_params", "string"),
    25: ("image_url_post_params", "string"),
    26: ("new_tab_url", "string"),
    27: ("is_active", "number"),
    28: ("starter_pack_id", "number"),
}
_ENTITY_SPECIFICS_NUMBERS = {
    "preference": 37702,
    "priority_preference": 163425,
    "extension": 48119,
    "app": 48364,
    "extension_setting": 96159,
    "theme": 41210,
    "search_engine": 88610,
}


def _persisted(name: str, schema: Schema) -> Schema:
    """``PersistedEntityData`` (8: ``name``, 21: ``EntitySpecifics``) whose ``EntitySpecifics`` holds ``schema`` as field ``name``."""
    return {8: ("entity_name", "string"), 21: ("specifics", {_ENTITY_SPECIFICS_NUMBERS[name]: (name, schema)})}


_WEB_APP_SPECIFICS: Schema = {
    1: ("start_url", "string"),
    2: ("name", "string"),
    3: ("user_display_mode_default", "number"),
    4: ("theme_color", "number"),
    5: ("scope", "string"),
    6: ("icon_infos", "hexmessages"),
    7: ("user_page_ordinal", "string"),
    8: ("user_launch_ordinal", "string"),
    9: ("relative_manifest_id", "string"),
    10: ("user_display_mode_cros", "number"),
    11: ("trusted_icons", "hexmessages"),
    12: ("migrated_from_manifest_id", "string"),
}
#: ``chrome/browser/web_applications/proto/web_app.proto``'s ``WebApp``: Chromium's own record of each installed web app.
_WEB_APP: Schema = {
    1: ("sync_data", _WEB_APP_SPECIFICS),
    2: ("name", "string"),
    3: ("theme_color", "number"),
    4: ("description", "string"),
    5: ("display_mode", "number"),
    6: ("scope", "string"),
    7: ("sources", "hexmessage"),
    8: ("install_state", "number"),
    9: ("is_from_sync_and_pending_installation", "bool"),
    10: ("manifest_icons", "hexmessages"),
    11: ("downloaded_icon_sizes_purpose_any", "numbers"),
    12: ("file_handlers", "hexmessages"),
    13: ("additional_search_terms", "strings"),
    14: ("chromeos_data", "hexmessage"),
    15: ("last_launch_time", "number"),
    16: ("first_install_time", "number"),
    17: ("protocol_handlers", "hexmessages"),
    18: ("is_generated_icon", "bool"),
    19: ("shortcuts_menu_item_infos", "hexmessages"),
    20: ("downloaded_shortcuts_menu_icons_sizes", "hexmessages"),
    21: ("background_color", "number"),
    22: ("display_mode_override_deprecated", "numbers"),
    23: ("downloaded_icon_sizes_purpose_maskable", "numbers"),
    24: ("user_run_on_os_login_mode", "number"),
    25: ("share_target", "hexmessage"),
    26: ("launch_query_params", "string"),
    28: ("client_data", "hexmessage"),
    29: ("capture_links", "number"),
    30: ("manifest_url", "string"),
    31: ("last_badging_time", "number"),
    32: ("file_handler_permission_blocked", "bool"),
    33: ("downloaded_icon_sizes_purpose_monochrome", "numbers"),
    34: ("window_controls_overlay_enabled", "bool"),
    35: ("note_taking_new_note_url", "string"),
    37: ("allowed_launch_protocols", "strings"),
    38: ("launch_handler", "hexmessage"),
    39: ("manifest_update_time", "number"),
    40: ("disallowed_launch_protocols", "strings"),
    41: ("dark_mode_theme_color", "number"),
    42: ("file_handler_approval_state", "number"),
    43: ("parent_app_id", "string"),
    44: ("dark_mode_background_color", "number"),
    45: ("is_uninstalling", "bool"),
    47: ("handles_file_open_intents", "bool"),
    50: ("latest_install_source", "number"),
    52: ("management_to_external_config_info", "hexmessages"),
    54: ("app_size_in_bytes", "number"),
    55: ("data_size_in_bytes", "number"),
    56: ("lock_screen_start_url", "string"),
    57: ("tab_strip", "hexmessage"),
    58: ("always_show_toolbar_in_fullscreen", "bool"),
    59: ("current_os_integration_states", "hexmessage"),
    60: ("isolation_data", "hexmessage"),
    61: ("scope_extensions", "hexmessages"),
    62: ("scope_extensions_validated", "hexmessages"),
    63: ("user_link_capturing_preference", "number"),
    64: ("latest_install_time", "number"),
    65: ("generated_icon_fix", "hexmessage"),
    66: ("supported_links_offer_ignore_count", "number"),
    67: ("supported_links_offer_dismiss_count", "number"),
    68: ("is_diy_app", "bool"),
    69: ("was_shortcut_app", "bool"),
    70: ("related_applications", "hexmessages"),
    71: ("diy_app_icons_masked_on_mac", "bool"),
    73: ("pending_update_info", "hexmessage"),
    74: ("trusted_icons", "hexmessages"),
    75: ("stored_trusted_icon_sizes_any", "numbers"),
    76: ("stored_trusted_icon_sizes_maskable", "numbers"),
    78: ("installed_by", "hexmessages"),
    79: ("unvalidated_migration_sources", "hexmessages"),
    80: ("validated_migration_sources", "hexmessages"),
    81: ("pending_migration_info", "hexmessage"),
    82: ("display_overrides", "hexmessages"),
    83: ("origin_association_last_validation_check_time", "number"),
}
_SAVED_TAB_GROUP: Schema = {
    1: ("position", "number"),
    2: ("title", "string"),
    3: ("color", "number"),
    4: ("pinned_position", "number"),
    6: ("bookmark_node_id", "string"),
    7: ("projects_position", "number"),
}
_SAVED_TAB: Schema = {1: ("group_guid", "string"), 2: ("position", "number"), 3: ("url", "string"), 4: ("title", "string")}
_SAVED_TAB_GROUP_SPECIFICS: Schema = {
    0: ("oneof", (4, 5)),  # entity
    1: ("guid", "string"),
    2: ("creation_time_windows_epoch_micros", "number"),
    3: ("update_time_windows_epoch_micros", "number"),
    4: ("group", _SAVED_TAB_GROUP),
    5: ("tab", _SAVED_TAB),
    6: ("attribution_metadata", "hexmessage"),
    7: ("version", "number"),
}
#: ``components/saved_tab_groups/proto/saved_tab_group_data.proto``; its own ``version`` (1) is ``data_version`` beside the specifics' ``version``.
_SAVED_TAB_GROUP_DATA: Schema = {
    1: ("data_version", "number"),
    2: ("specifics", _SAVED_TAB_GROUP_SPECIFICS),
    3: ("local_tab_group_data", "hexmessage"),
}
_USER_CONSENT: Schema = {
    0: ("oneof", (7, 8, 9, 10, 13, 14, 15, 17, 19)),  # consent
    1: ("feature", "number"),
    2: ("description_grd_ids", "numbers"),
    3: ("confirmation_grd_id", "number"),
    4: ("locale", "string"),
    5: ("status", "number"),
    6: ("obfuscated_gaia_id", "string"),
    7: ("sync_consent", "hexmessage"),
    8: ("arc_backup_and_restore_consent", "hexmessage"),
    9: ("arc_location_service_consent", "hexmessage"),
    10: ("arc_play_terms_of_service_consent", "hexmessage"),
    12: ("client_consent_time_usec", "number"),
    13: ("unified_consent", "hexmessage"),
    14: ("assistant_activity_control_consent", "hexmessage"),
    15: ("account_passwords_consent", "hexmessage"),
    17: ("recorder_speaker_label_consent", "hexmessage"),
    18: ("session_id", "hexmessage"),
    19: ("wallet_private_pass_consent", "hexmessage"),
}
_USER_EVENT: Schema = {
    0: ("oneof", (8, 15, 16, 104)),  # event
    1: ("event_time_usec", "number"),
    2: ("navigation_id", "number"),
    3: ("session_id", "fixed64"),
    8: ("test_event", "hexmessage"),
    15: ("gaia_password_captured_event", "hexmessage"),
    16: ("floc_id_computed_event", "hexmessage"),
    104: ("gaia_password_reuse_event", "hexmessage"),
}
_ACCOUNT_SETTING: Schema = {
    0: ("oneof", (2, 3, 4)),  # Value
    1: ("name", "string"),
    2: ("bool_value", "bool"),
    3: ("string_value", "string"),
    4: ("int_value", "number"),
}
_DATA_TYPE_STATE: Schema = {
    1: ("progress_marker", "hexmessage"),
    2: ("type_context", "hexmessage"),
    3: ("encryption_key_name", "string"),
    5: ("cache_guid", "string"),
    6: ("authenticated_obfuscated_gaia_id", "string"),
    7: ("invalidations", "hexmessages"),
    8: ("notes_enabled_before_initial_sync_for_passwords", "bool"),
    9: ("initial_sync_state", "number"),
}


@dataclasses.dataclass(frozen=True, slots=True)
class _Typed:
    """How the value of a data type is read: the message, where its members are lifted from, and which go to columns.

    ``lift`` is the path (names in the decoded value) of the message whose members replace the wrapper's, so ``PersistedEntityData`` and
    ``EntitySpecifics`` leave only the type's own message and ``entity_name``. ``columns`` and ``times`` map a column to the path of its
    member, the first one present; the member leaves ``fields``.
    """

    schema: Schema
    lift: tuple[str, ...] = ()
    columns: dict[str, tuple[tuple[str, ...], ...]] = dataclasses.field(default_factory=dict)
    times: dict[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)


_PREFERENCE_COLUMNS: dict[str, tuple[tuple[str, ...], ...]] = {"pref_name": (("name",),), "pref_value": (("value",),)}
_TYPED = {
    "preferences": _Typed(_persisted("preference", _PREFERENCE), ("specifics", "preference"), _PREFERENCE_COLUMNS),
    "priority_preferences": _Typed(
        _persisted("priority_preference", {1: ("preference", _PREFERENCE)}), ("specifics", "priority_preference", "preference"), _PREFERENCE_COLUMNS
    ),
    "extensions": _Typed(_persisted("extension", _EXTENSION), ("specifics", "extension"), {"extension_id": (("id",),)}),
    "apps": _Typed(_persisted("app", _APP), ("specifics", "app"), {"extension_id": (("extension", "id"),)}),
    "extension_settings": _Typed(
        _persisted("extension_setting", _EXTENSION_SETTING),
        ("specifics", "extension_setting"),
        {"extension_id": (("extension_id",),), "setting_key": (("key",),), "setting_value": (("value",),)},
    ),
    "themes": _Typed(_persisted("theme", _THEME), ("specifics", "theme")),
    "search_engines": _Typed(
        _persisted("search_engine", _SEARCH_ENGINE),
        ("specifics", "search_engine"),
        {"title": (("short_name",),), "url": (("url",),)},
        {"date_created": ("date_created",), "last_modified": ("last_modified",)},
    ),
    "web_apps": _Typed(
        _WEB_APP,
        (),
        {"title": (("name",),), "url": (("sync_data", "start_url"),)},
        {
            "first_install_time": ("first_install_time",),
            "latest_install_time": ("latest_install_time",),
            "last_launch_time": ("last_launch_time",),
            "last_badging_time": ("last_badging_time",),
            "manifest_update_time": ("manifest_update_time",),
        },
    ),
    "saved_tab_group": _Typed(
        _SAVED_TAB_GROUP_DATA,
        ("specifics",),
        {"title": (("group", "title"), ("tab", "title")), "url": (("tab", "url"),)},
        {
            "tab_group_creation_time": ("creation_time_windows_epoch_micros",),
            "tab_group_update_time": ("update_time_windows_epoch_micros",),
        },
    ),
    "user_consent": _Typed(_USER_CONSENT, (), {}, {"client_consent_time": ("client_consent_time_usec",)}),
    "user_events": _Typed(_USER_EVENT, (), {}, {"event_time": ("event_time_usec",)}),
    "account_setting": _Typed(_ACCOUNT_SETTING, (), {"pref_name": (("name",),)}),
}
_GLOBAL_METADATA = _Typed(_DATA_TYPE_STATE)

# ----------------------------------------------------------------------
# Rows
# ----------------------------------------------------------------------


def _storage_key(fields: Fields, raw: bytes) -> None:
    text = pb.utf8(raw)
    if text is not None and all(ord(char) >= 0x20 and ord(char) != 0x7F for char in text):  # noqa: PLR2004 -- the controls
        fields.values["storage_key"] = text
    else:
        fields.values["raw_storage_key"] = raw.hex()


def _key(fields: Fields, key: bytes) -> str:
    """The kind of record a key is, with the type, whether it is account-bound and the storage key; ``other`` for no known shape."""
    entity = _ENTITY.fullmatch(key)
    if entity is not None and (data_type := pb.utf8(entity[2])) is not None:
        fields.values.update(data_type=data_type, account_storage=int(entity[1] is not None))
        _storage_key(fields, entity[4])
        return "data" if entity[3] == b"dt" else "metadata"
    state = _GLOBAL.fullmatch(key)
    if state is not None and (data_type := pb.utf8(state[2])) is not None:
        fields.values.update(data_type=data_type, account_storage=int(state[1] is not None))
        return "global_metadata"
    if key == _SCHEMA_DESCRIPTOR:
        return "schema_descriptor"
    fields.values["raw_key"] = key.hex()
    return "other"


def _times(fields: Fields, read: Read, decoded: dict[str, object], names: tuple[str, ...]) -> None:
    columns = {column.name: column for column in read.capability.columns}
    for name in names:
        stamp = decoded.pop(name, None)
        if isinstance(stamp, int):
            fill_time(fields, columns[name], stamp)


def _columns(fields: Fields, decoded: dict[str, object], names: tuple[str, ...]) -> None:
    for name in names:
        if name in decoded:
            value = decoded.pop(name)
            fields.values[name] = int(value) if isinstance(value, bool) else value


_METADATA_COLUMNS = ("client_tag_hash", "server_id", "is_deleted", "sequence_number", "acked_sequence_number", "server_version", "specifics_hash")
_DEVICE_COLUMNS = (
    "cache_guid", "client_name", "device_type", "sync_user_agent", "chrome_version", "signin_scoped_device_id",
    "model", "manufacturer", "full_hardware_class", "os_type", "device_form_factor",
)  # fmt: skip


def _finish(fields: Fields, decoded: dict[str, object], unknowns: pb.Unknowns) -> None:
    if decoded:
        fields.values["fields"] = json.dumps(decoded, ensure_ascii=False, separators=(",", ":"))
    if unknowns.found:
        fields.details["unknown_fields"] = unknowns.as_details()


def _metadata(read: Read, fields: Fields, value: bytes) -> None:
    unknowns = pb.Unknowns()
    staged = Fields()
    try:
        message = parse_message(value, _ENTITY_METADATA)
        if message is None:
            raise pb.Unreadable  # noqa: TRY301 -- the same exit as a field that cannot be read
        unknowns.add(message)
        decoded = decode(message, _ENTITY_METADATA, unknowns, "")
        _columns(staged, decoded, _METADATA_COLUMNS)
        _times(staged, read, decoded, ("creation_time", "modification_time"))
        _finish(staged, decoded, unknowns)
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    _merge(fields, staged)


def _merge(fields: Fields, staged: Fields) -> None:
    fields.values.update(staged.values)
    fields.times.update(staged.times)
    fields.details.update(staged.details)


def _device_info(read: Read, fields: Fields, value: bytes) -> None:
    unknowns = pb.Unknowns()
    staged = Fields()
    try:
        message = parse_message(value, _DEVICE_INFO)
        if message is None:
            raise pb.Unreadable  # noqa: TRY301
        unknowns.add(message)
        decoded = decode(message, _DEVICE_INFO, unknowns, "")
        _columns(staged, decoded, _DEVICE_COLUMNS)
        _times(staged, read, decoded, ("last_updated_time",))
        _finish(staged, decoded, unknowns)
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    _merge(fields, staged)


def _session(read: Read, fields: Fields, value: bytes) -> None:
    unknowns = pb.Unknowns()
    staged = Fields()
    try:
        message = parse_message(value, _SESSION)
        if message is None:
            raise pb.Unreadable  # noqa: TRY301
        unknowns.add(message)
        decoded = decode(message, _SESSION, unknowns, "")
        _columns(staged, decoded, ("session_tag", "tab_node_id"))
        header = decoded.get("header")
        if isinstance(header, dict):
            _times(staged, read, header, ("session_start_time",))
            _flatten(decoded, "header", header)
        tab = decoded.get("tab")
        _check_navigations(message)
        if isinstance(tab, dict):
            _columns(staged, tab, ("tab_id", "window_id"))
            _times(staged, read, tab, ("last_active_time",))
            _flatten(decoded, "tab", tab)
        _finish(staged, decoded, unknowns)
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    _merge(fields, staged)


def _check_navigations(session: pb.Message) -> None:
    """The navigations of the tab are not part of ``fields``, but one that cannot be read makes the whole record unreadable."""
    tab_raw = pb.merged(session, 3)
    tab = parse_message(tab_raw, _TAB) if tab_raw is not None else None
    for raw in tab.payloads(7) if tab is not None else []:
        decode_message(raw, _NAVIGATION, pb.Unknowns(), "")


def _flatten(decoded: dict[str, object], name: str, part: dict[str, object]) -> None:
    """The header's and tab's own members go straight into ``fields`` (the design lists them there by name), the rest of it too."""
    del decoded[name]
    decoded.update(part)


def _lift(decoded: dict[str, object], path: tuple[str, ...]) -> None:
    """Replace the members of ``decoded`` that wrap the message at ``path`` with that message's own members (``entity_name`` stays)."""
    inner: object = decoded
    for name in path:
        inner = inner.get(name) if isinstance(inner, dict) else None
    if not isinstance(inner, dict):
        return
    decoded.pop(path[0], None)
    decoded.update(inner)


def _take(decoded: dict[str, object], path: tuple[str, ...]) -> object:
    """The member at ``path`` removed from ``decoded``, and the messages it leaves empty with it; None when it is not written."""
    parent: object = decoded
    for name in path[:-1]:
        parent = parent.get(name) if isinstance(parent, dict) else None
    if not isinstance(parent, dict) or path[-1] not in parent:
        return None
    value = parent.pop(path[-1])
    if len(path) > 1 and not parent:
        _take(decoded, path[:-1])
    return value


def _typed(read: Read, fields: Fields, value: bytes, spec: _Typed) -> None:
    """Decode the value of a type of ``_TYPED`` (or ``DataTypeState``) into the columns and ``fields``; an unreadable one is kept as hexadecimal."""
    unknowns = pb.Unknowns()
    staged = Fields()
    columns = {column.name: column for column in read.capability.columns}
    try:
        decoded = decode_message(value, spec.schema, unknowns, "")
        if spec.lift:
            _lift(decoded, spec.lift)
        for name, paths in spec.columns.items():
            for path in paths:
                taken = _take(decoded, path)
                if taken is not None:
                    staged.values[name] = taken
                    break
        for name, path in spec.times.items():
            stamp = _take(decoded, path)
            if isinstance(stamp, int):
                fill_time(staged, columns[name], stamp)
        _finish(staged, decoded, unknowns)
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    _merge(fields, staged)


def _record_fields(read: Read, record: Record) -> Fields:
    fields = Fields()
    kind = _key(fields, record.key)
    fields.values["record_kind"] = kind
    value = record.value
    if value is None or kind == "other":
        return fields
    data_type = fields.values.get("data_type")
    if kind == "metadata":
        _metadata(read, fields, value)
    elif kind == "data" and data_type == "device_info":
        _device_info(read, fields, value)
    elif kind == "data" and data_type == "sessions":
        _session(read, fields, value)
    elif kind == "data" and data_type in _TYPED:
        _typed(read, fields, value, _TYPED[data_type])
    elif kind == "global_metadata":
        _typed(read, fields, value, _GLOBAL_METADATA)
    else:
        fields.values["value"] = value.hex()
    return fields


def sync_data_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of ``Sync Data/LevelDB`` for ``chromium_sync_data``."""
    scan = Scan(read, directory_files(read))
    scan.newest()
    reads: dict[Path, Read] = {}
    for path, record in scan.records():
        file_read = reads.get(path)
        if file_read is None:
            file_read = reads[path] = Read(read.capability, dataclasses.replace(read.source, path=path, relative=scan.relative[path]), read.notes)
        fields = _record_fields(file_read, record)
        fields.values.update(
            record_offset=record.offset,
            sequence=record.sequence,
            operation=record.operation,
            is_latest=int(scan.latest.get(record.key) == record.sequence),
        )
        yield shape(file_read, record.row_id, None, fields)


# ----------------------------------------------------------------------
# Navigations
# ----------------------------------------------------------------------

_NAVIGATION_COLUMNS = ("url", "referrer", "title", "transition", "redirect_type", "unique_id", "global_id", "http_status_code", "favicon_url")


def _tab_navigations(value: bytes) -> tuple[dict[str, object], dict[str, object], list[bytes]] | None:
    """The session's own members, the tab's and the navigations (raw) of a ``sessions`` record with a tab; None without one."""
    unknowns = pb.Unknowns()
    message = parse_message(value, _SESSION)
    if message is None:
        raise pb.Unreadable
    tab_raw = pb.merged(message, 3)
    if tab_raw is None:
        return None
    session = {name: found for name, found in decode(message, _SESSION, unknowns, "").items() if name in ("session_tag", "tab_node_id")}
    tab = parse_message(tab_raw, _TAB)
    if tab is None:
        raise pb.Unreadable
    return session, decode(tab, _TAB, unknowns, "3."), tab.payloads(7)


def _navigation_fields(read: Read, session: dict[str, object], tab: dict[str, object], raw: bytes) -> Fields:
    unknowns = pb.Unknowns()
    fields = Fields()
    decoded = decode_message(raw, _NAVIGATION, unknowns, "")
    fields.values.update({name: session[name] for name in ("session_tag", "tab_node_id") if name in session})
    fields.values.update({name: tab[name] for name in ("tab_id", "window_id") if name in tab})
    _columns(fields, decoded, _NAVIGATION_COLUMNS)
    _times(fields, read, decoded, ("navigation_time",))
    _finish(fields, decoded, unknowns)
    return fields


def _navigations(read: Read, record: Record) -> list[Fields] | None:
    """The navigations of one record as rows' fields; None when the record has none or cannot be read."""
    value = record.value
    key = _ENTITY.fullmatch(record.key)
    if value is None or key is None or key[3] != b"dt" or key[2] != b"sessions":
        return None
    try:
        found = _tab_navigations(value)
        if found is None:
            return None
        session, tab, navigations = found
        return [_navigation_fields(read, session, tab, raw) for raw in navigations]
    except pb.Unreadable:
        return None


def sync_navigation_rows(read: Read) -> Iterator[dict[str, Any]]:
    """One row per navigation of every ``sessions`` tab record of ``Sync Data/LevelDB`` for ``chromium_sync_navigations``."""
    scan = Scan(read, directory_files(read))
    scan.newest()
    reads: dict[Path, Read] = {}
    numbers: dict[Path, int] = {}
    for path, record in scan.records():
        file_read = reads.get(path)
        if file_read is None:
            file_read = reads[path] = Read(read.capability, dataclasses.replace(read.source, path=path, relative=scan.relative[path]), read.notes)
        for index, fields in enumerate(_navigations(file_read, record) or []):
            fields.values.update(
                record_offset=record.offset,
                sequence=record.sequence,
                is_latest=int(scan.latest.get(record.key) == record.sequence),
                nav_index=index,
            )
            row_id = numbers.get(path, 0)
            numbers[path] = row_id + 1
            yield shape(file_read, row_id, None, fields)
