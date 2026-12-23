# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The notification capability of the browser runners: one row per LevelDB record of ``Platform Notifications`` (ADR-0098).

A notification has a ``DATA:`` record and may have a ``RESOURCES:`` record, each keyed by the origin identifier and the notification's
id (``content/browser/notifications/notification_database.cc``); their values are the protocol buffers of
``notification_database_data.proto`` and ``notification_database_resources.proto``, commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``.
``creation_time_millis`` is, despite its name, microseconds since 1601. The ``data`` the site attached is a Blink serialized value, decoded
by :mod:`idb_values` as IndexedDB's values are (with no wrapper around it).

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumの通知」.
"""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import idb_values, leveldb
from atoami.runners.browser import protobuf as pb
from atoami.runners.browser.dom_storage import Scan, directory_files
from atoami.runners.browser.indexeddb_keys import dumps, origin_of, readable
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.browser.catalog import Column
    from atoami.runners.browser.leveldb import Record

_SEPARATOR = b"\0"
_PACKABLE = frozenset({pb.VARINT, pb.LENGTH_DELIMITED})
_V, _L = pb.VARINT, pb.LENGTH_DELIMITED
_DATA = {1: _V, 2: _L, 3: _V, 4: _L, 5: _L, 6: _V, 7: _V, 8: _V, 9: _V, 10: _V, 11: _V, 12: _V, 13: _V, 14: _V, 15: _V, 16: _L}
_NOTIFICATION_DATA: dict[int, int | frozenset[int]] = {
    1: _L,
    2: _V,
    3: _L,
    4: _L,
    5: _L,
    6: _L,
    7: _V,
    8: _L,
    9: _PACKABLE,
    10: _L,
    11: _V,
    12: _V,
    13: _V,
    14: _L,
    15: _L,
    16: _V,
}
_ACTION = {1: _L, 2: _L, 3: _L, 4: _V, 5: _L}
_METADATA_ENTRY = {1: _L, 2: _L}
_RESOURCES = {1: _L, 2: _L, 3: _L, 4: _L}
_NOTIFICATION_DATA_FIELD, _ACTIONS_FIELD, _METADATA_FIELD = 4, 10, 16

#: ``(protobuf field number, column)`` of the varint fields of the record that become columns of their own.
_COUNTS = (
    (1, "persistent_notification_id"),
    (3, "service_worker_registration_id"),
    (7, "num_clicks"),
    (8, "num_action_button_clicks"),
    (10, "time_until_first_click_millis"),
    (11, "time_until_last_click_millis"),
    (12, "time_until_close_millis"),
    (13, "closed_reason"),
)
_FLAGS = ((6, "replaced_existing_notification"), (14, "has_triggered"), (15, "is_shown_by_browser"))
#: The same for the notification data: strings, flags and the one number.
_STRINGS = ((1, "title"), (3, "lang"), (4, "body"), (5, "tag"), (15, "image"), (6, "icon"), (14, "badge"))
_DATA_FLAGS = ((13, "renotify"), (7, "silent"), (11, "require_interaction"))
_TIMES = ((9, "creation_time"),)
_DATA_TIMES = ((12, "notification_time"), (16, "show_trigger_time"))


def _key(fields: Fields, key: bytes) -> str:
    """The kind of record a key is, with the origin and the notification's id; ``other`` for a key of no known shape."""
    for prefix, kind in ((b"DATA:", "data"), (b"RESOURCES:", "resources")):
        if key.startswith(prefix):
            identifier, separator, notification = key[len(prefix) :].partition(_SEPARATOR)
            identifier_text, notification_text = pb.utf8(identifier), pb.utf8(notification)
            if separator and identifier_text is not None and notification_text is not None:
                fields.values["origin"] = readable(origin_of(identifier_text))
                fields.values["notification_id"] = notification_text
                return kind
    fields.values["raw_key"] = key.hex()
    return "other"


def _actions(message: pb.Message, unknowns: pb.Unknowns) -> list[dict[str, object]]:
    actions = []
    for raw in message.payloads(_ACTIONS_FIELD):
        action = unknowns.nested(raw, _ACTION, f"{_NOTIFICATION_DATA_FIELD}.{_ACTIONS_FIELD}.")
        texts = {
            name: None if (payload := action.payload(number)) is None else pb.text(payload)
            for number, name in ((1, "action"), (2, "title"), (3, "icon"), (5, "placeholder"))
        }
        kind = action.number(4)
        actions.append(pb.present(**texts, type=None if kind is None else pb.signed(kind)))
    return actions


def _vibration(message: pb.Message) -> list[int]:
    """``vibration_pattern`` in the order written, whether each number was written alone or in a packed run."""
    pattern: list[int] = []
    for value in message.all(9):
        if isinstance(value, int):
            pattern.append(pb.signed(value))
            continue
        position = 0
        while position < len(value):
            found = leveldb.varint(value, position)
            if found is None:
                raise pb.Unreadable
            pattern.append(pb.signed(found[0] & ((1 << 64) - 1)))
            position = found[1]
    return pattern


def _metadata(message: pb.Message, unknowns: pb.Unknowns) -> dict[str, str]:
    entries: dict[str, str] = {}
    for raw in message.payloads(_METADATA_FIELD):
        entry = unknowns.nested(raw, _METADATA_ENTRY, f"{_METADATA_FIELD}.")
        key, value = entry.payload(1), entry.payload(2)
        entries[pb.text(key) if key is not None else ""] = pb.text(value) if value is not None else ""
    return entries


def _serialized_data(fields: Fields, raw: bytes) -> None:
    """The notification's ``data``: a Blink serialized value as JSON, or its bytes in ``details`` when it cannot be read."""
    if not raw:
        return
    decoded = idb_values.decode_serialized(raw)
    if decoded.reason is None:
        fields.values["data"] = dumps(decoded.value)
    else:
        fields.details["unparsed_data"] = raw.hex()


def _scalars(message: pb.Message, fields: Fields, columns: dict[str, Column], spec: tuple[tuple[int, str, str], ...]) -> None:
    """The scalar fields of ``spec`` (number, column, kind) that are written: strings, signed numbers, flags and times."""
    for number, name, kind in spec:
        if kind == "string":
            text = message.payload(number)
            if text is not None:
                fields.values[name] = pb.text(text)
            continue
        value = message.number(number)
        if value is None:
            continue
        if kind == "flag":
            fields.values[name] = int(bool(value))
        elif kind == "time":
            fill_time(fields, columns[name], pb.signed(value))
        else:
            fields.values[name] = pb.signed(value)


_DATA_SPEC = (
    *((number, name, "string") for number, name in _STRINGS),
    (2, "direction", "number"),
    *((number, name, "flag") for number, name in _DATA_FLAGS),
    *((number, name, "time") for number, name in _DATA_TIMES),
)
_RECORD_SPEC = (
    *((number, name, "number") for number, name in _COUNTS),
    *((number, name, "flag") for number, name in _FLAGS),
    *((number, name, "time") for number, name in _TIMES),
)


def _notification_data(fields: Fields, columns: dict[str, Column], message: pb.Message, unknowns: pb.Unknowns) -> None:
    payload = pb.merged(message, _NOTIFICATION_DATA_FIELD)
    if payload is None:
        return
    inner = unknowns.nested(payload, _NOTIFICATION_DATA, f"{_NOTIFICATION_DATA_FIELD}.")
    _scalars(inner, fields, columns, _DATA_SPEC)
    if inner.fields.get(9):
        fields.values["vibration_pattern"] = json.dumps(_vibration(inner))
    if inner.fields.get(_ACTIONS_FIELD):
        fields.values["actions"] = json.dumps(_actions(inner, unknowns), ensure_ascii=False, separators=(",", ":"))
    data = inner.payload(8)  # optional bytes: the last occurrence replaces the earlier ones (an empty one clears it)
    if data is not None:
        _serialized_data(fields, data)


def _data_record(read: Read, fields: Fields, value: bytes) -> None:
    message = pb.parse(value, _DATA)
    if message is None:
        fields.details["unparsed_value"] = value.hex()
        return
    unknowns = pb.Unknowns()
    unknowns.add(message)
    staged = Fields()
    columns = {column.name: column for column in read.capability.columns}
    try:
        _scalars(message, staged, columns, _RECORD_SPEC)
        _notification_data(staged, columns, message, unknowns)
        if message.fields.get(_METADATA_FIELD):
            staged.values["serialized_metadata"] = json.dumps(_metadata(message, unknowns), ensure_ascii=False, separators=(",", ":"))
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    fields.values.update(staged.values)
    fields.times.update(staged.times)
    fields.details.update(staged.details)
    if unknowns.found:
        fields.details["unknown_fields"] = unknowns.as_details()


def _resources_record(fields: Fields, value: bytes) -> None:
    message = pb.parse(value, _RESOURCES)
    if message is None:
        fields.details["unparsed_value"] = value.hex()
        return
    for number, name in ((1, "resource_image"), (2, "resource_icon"), (3, "resource_badge")):
        payload = message.payload(number)
        if payload is not None:
            fields.values[name] = payload.hex()
    icons = message.payloads(4)
    if icons:
        fields.values["resource_action_icons"] = json.dumps([icon.hex() for icon in icons], separators=(",", ":"))
    unknowns = pb.Unknowns()
    unknowns.add(message)
    if unknowns.found:
        fields.details["unknown_fields"] = unknowns.as_details()


def _record_fields(read: Read, record: Record) -> Fields:
    fields = Fields()
    kind = _key(fields, record.key)
    fields.values["record_kind"] = kind
    if record.value is not None:
        if kind == "data":
            _data_record(read, fields, record.value)
        elif kind == "resources":
            _resources_record(fields, record.value)
    return fields


def notification_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the notification database ``read.source``."""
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
