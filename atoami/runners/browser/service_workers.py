# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Service Worker capability of the browser runners: one row per LevelDB record of ``Service Worker/Database`` (ADR-0098).

The keys are the prefixed text keys of ``components/services/storage/service_worker/service_worker_database.cc`` and the values of
registrations and resources are its protocol buffers (``service_worker_database.proto``), commit
``c395e00902199ca565d42f97edfb8fd7dfc41dd6``. The protocol buffers are read by :mod:`protobuf`, which keeps what it can read.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのService Worker」.
"""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import leveldb
from atoami.runners.browser import protobuf as pb
from atoami.runners.browser.dom_storage import Scan, decimal_number, directory_files, storage_key_fields
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.browser.leveldb import Record

_SIGNED_LIMIT = 1 << 63
_PACKABLE = frozenset({pb.VARINT, pb.LENGTH_DELIMITED})  # a repeated number may be written one by one or packed
_UINT32_MASK = 0xFFFFFFFF
_SEPARATOR = b"\0"

#: Keys that are the whole key, and the kind of record they are (the value is a decimal number as text).
_SINGLE = {
    b"INITDATA_DB_VERSION": "db_version",
    b"INITDATA_NEXT_REGISTRATION_ID": "next_registration_id",
    b"INITDATA_NEXT_RESOURCE_ID": "next_resource_id",
    b"INITDATA_NEXT_VERSION_ID": "next_version_id",
}

_REGISTRATION: dict[int, int | frozenset[int]] = {
    1: pb.VARINT,
    2: pb.LENGTH_DELIMITED,
    3: pb.LENGTH_DELIMITED,
    4: pb.VARINT,
    5: pb.VARINT,
    6: pb.VARINT,
    7: pb.VARINT,
    8: pb.VARINT,
    11: pb.LENGTH_DELIMITED,
    12: pb.LENGTH_DELIMITED,
    13: _PACKABLE,
    14: pb.VARINT,
    15: pb.VARINT,
    16: pb.VARINT,
    17: pb.VARINT,
    18: pb.LENGTH_DELIMITED,
    19: pb.VARINT,
    20: pb.LENGTH_DELIMITED,
    21: pb.VARINT,
    22: pb.VARINT,
    23: pb.LENGTH_DELIMITED,
    24: pb.LENGTH_DELIMITED,
    25: pb.VARINT,
    26: pb.VARINT,
}
_RESOURCE = {1: pb.VARINT, 2: pb.LENGTH_DELIMITED, 3: pb.VARINT, 4: pb.LENGTH_DELIMITED}
_ORIGIN_TRIAL_INFO = {1: pb.LENGTH_DELIMITED}
_ORIGIN_TRIAL_FEATURE = {1: pb.LENGTH_DELIMITED, 2: pb.LENGTH_DELIMITED}
_NAVIGATION_PRELOAD = {1: pb.VARINT, 2: pb.LENGTH_DELIMITED}
_POLICIES = {1: pb.VARINT, 2: pb.VARINT, 3: pb.VARINT}

_ORIGIN_TRIALS, _NAVIGATION_PRELOAD_STATE, _USED_FEATURES, _POLICY_CONTAINER, _ROUTER_RULES = 11, 12, 13, 23, 24
_BOOLEAN_FIELDS = frozenset({25, 26})
_STRING_FIELDS = frozenset({18, 20})
#: The ``fields`` keys of a registration: ``(protobuf field number, name)``, in the order the design lists them.
_FIELDS = (
    (22, "fetch_handler_skippable_type"),
    (_ORIGIN_TRIALS, "origin_trial_tokens"),
    (_NAVIGATION_PRELOAD_STATE, "navigation_preload_state"),
    (_USED_FEATURES, "used_features"),
    (14, "update_via_cache"),
    (15, "script_type"),
    (17, "cross_origin_embedder_policy_value"),
    (18, "cross_origin_embedder_policy_reporting_endpoint"),
    (19, "cross_origin_embedder_policy_report_only_value"),
    (20, "cross_origin_embedder_policy_report_only_reporting_endpoint"),
    (21, "ancestor_frame_type"),
    (_POLICY_CONTAINER, "policy_container_policies"),
    (_ROUTER_RULES, "router_rules"),
    (25, "has_hid_event_handlers"),
    (26, "has_usb_event_handlers"),
)


# ----------------------------------------------------------------------
# Registrations and resources
# ----------------------------------------------------------------------


def _origin_trials(raw: bytes, unknowns: pb.Unknowns) -> list[dict[str, Any]]:
    features = []
    for feature_raw in unknowns.nested(raw, _ORIGIN_TRIAL_INFO, f"{_ORIGIN_TRIALS}.").payloads(1):
        feature = unknowns.nested(feature_raw, _ORIGIN_TRIAL_FEATURE, f"{_ORIGIN_TRIALS}.1.")
        name = feature.payload(1)
        features.append({"name": None if name is None else pb.text(name), "tokens": [pb.text(token) for token in feature.payloads(2)]})
    return features


def _nested_field(number: int, payload: bytes, unknowns: pb.Unknowns) -> object:
    """A message-valued field that has no column of its own, as JSON."""
    path = f"{number}."
    if number == _ORIGIN_TRIALS:
        return _origin_trials(payload, unknowns)
    if number == _NAVIGATION_PRELOAD_STATE:
        state = unknowns.nested(payload, _NAVIGATION_PRELOAD, path)
        enabled, header = state.number(1), state.payload(2)
        return pb.present(enabled=None if enabled is None else bool(enabled), header=None if header is None else pb.text(header))
    if number == _POLICY_CONTAINER:
        policies = unknowns.nested(payload, _POLICIES, path)
        names = (("referrer_policy", 1), ("sandbox_flags", 2), ("ip_address_space", 3))
        return {name: pb.signed(value) for name, field in names if (value := policies.number(field)) is not None}
    return payload.hex()  # the router rules, nested too deeply to be worth columns


def _used_features(message: pb.Message) -> list[int]:
    """The numbers of ``used_features`` in the order written, whether each was written alone or in a packed run."""
    features: list[int] = []
    for value in message.all(_USED_FEATURES):
        if isinstance(value, int):
            features.append(value & _UINT32_MASK)
            continue
        position = 0
        while position < len(value):
            found = leveldb.varint(value, position)
            if found is None:
                raise pb.Unreadable  # a packed run that is cut off
            features.append(found[0] & _UINT32_MASK)
            position = found[1]
    return features


def _extra_field(message: pb.Message, number: int, unknowns: pb.Unknowns) -> object:
    """One of the registration's fields that has no column of its own, as the JSON of ``fields``."""
    if number == _USED_FEATURES:
        return _used_features(message)
    if number in _STRING_FIELDS:  # a singular string is the last one written; only embedded messages merge
        text = message.payload(number)
        if text is not None:
            return pb.text(text)
    payload, count = pb.merged(message, number), message.number(number)
    if payload is not None:
        return _nested_field(number, payload, unknowns)
    if count is None:
        raise pb.Unreadable
    return bool(count) if number in _BOOLEAN_FIELDS else pb.signed(count)


def _registration(read: Read, fields: Fields, value: bytes) -> None:
    """The columns and ``fields`` of a ``registration`` value; a value that cannot be read is only kept as hexadecimal."""
    message = pb.parse(value, _REGISTRATION)
    if message is None:
        fields.details["unparsed_value"] = value.hex()
        return
    unknowns = pb.Unknowns()
    try:
        values = _registration_values(message)
        extras = {name: _extra_field(message, number, unknowns) for number, name in _FIELDS if number in message.fields}
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    fields.values.update(values)
    columns = {column.name: column for column in read.capability.columns}
    for number, name in ((7, "last_update_check_time"), (16, "script_response_time")):
        stamp = message.number(number)
        if stamp is not None:
            fill_time(fields, columns[name], pb.signed(stamp))
    if extras:
        fields.values["fields"] = json.dumps(extras, ensure_ascii=False, separators=(",", ":"))
    unknowns.add(message)
    _unknown(fields, unknowns)


def _registration_values(message: pb.Message) -> dict[str, object]:
    scope, script = message.payload(2), message.payload(3)
    active, handler = message.number(5), message.number(6)
    version, size = pb.integer(message.number(4)), pb.integer(message.number(8))
    return pb.present(
        scope_url=None if scope is None else pb.text(scope),
        script_url=None if script is None else pb.text(script),
        version_id=version,
        is_active=None if active is None else int(bool(active)),
        has_fetch_handler=None if handler is None else int(bool(handler)),
        resources_total_size_bytes=size,
    )


def _resource(fields: Fields, value: bytes) -> None:
    message = pb.parse(value, _RESOURCE)
    if message is None:
        fields.details["unparsed_value"] = value.hex()
        return
    url, size, checksum = message.payload(2), message.number(3), message.payload(4)
    try:
        values = pb.present(
            url=None if url is None else pb.text(url), size_bytes=pb.integer(size), sha256_checksum=None if checksum is None else pb.text(checksum)
        )
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    fields.values.update(values)
    unknowns = pb.Unknowns()
    unknowns.add(message)
    _unknown(fields, unknowns)


def _unknown(fields: Fields, unknowns: pb.Unknowns) -> None:
    if unknowns.found:
        fields.details["unknown_fields"] = unknowns.as_details()


# ----------------------------------------------------------------------
# Keys
# ----------------------------------------------------------------------


def _numbers(fields: Fields, key: str, *raw: bytes) -> bool:
    """Put the decimal numbers of a key into the columns named by ``key``'s letters (r: registration, v: version, s: resource)."""
    names = {"r": "registration_id", "v": "version_id", "s": "resource_id"}
    parsed = [decimal_number(part) for part in raw]
    if any(number is None for number in parsed):
        return False
    for letter, number in zip(key, parsed, strict=True):
        fields.values[names[letter]] = number
    return True


def _name(fields: Fields, raw: bytes) -> None:
    text = pb.utf8(raw)
    if text is None:
        fields.note("undecodable_columns", "user_data_name", raw.hex())
    else:
        fields.values["user_data_name"] = text


def _unique_origin(fields: Fields, rest: bytes) -> str | None:
    storage_key_fields(fields, rest)
    return "unique_origin"


def _registration_key(fields: Fields, rest: bytes) -> str | None:
    storage, separator, number = rest.rpartition(_SEPARATOR)
    if not (separator and _numbers(fields, "r", number)):
        return None
    storage_key_fields(fields, storage)
    return "registration"


def _registration_origin_key(fields: Fields, rest: bytes) -> str | None:
    return "registration_origin" if _numbers(fields, "r", rest) else None


def _resource_key(fields: Fields, rest: bytes) -> str | None:
    version, separator, resource = rest.partition(_SEPARATOR)
    return "resource" if separator and _numbers(fields, "vs", version, resource) else None


def _user_data_key(fields: Fields, rest: bytes) -> str | None:
    number, separator, name = rest.partition(_SEPARATOR)
    if not (separator and _numbers(fields, "r", number)):
        return None
    _name(fields, name)
    return "user_data"


def _has_user_data_key(fields: Fields, rest: bytes) -> str | None:
    name, separator, number = rest.rpartition(_SEPARATOR)
    if not (separator and _numbers(fields, "r", number)):
        return None
    _name(fields, name)
    return "has_user_data"


def _uncommitted_key(fields: Fields, rest: bytes) -> str | None:
    return "uncommitted_resource" if _numbers(fields, "s", rest) else None


def _purgeable_key(fields: Fields, rest: bytes) -> str | None:
    return "purgeable_resource" if _numbers(fields, "s", rest) else None


#: The keys that are a prefix and a rest, by prefix; each reads the rest and gives the kind, or None when the rest does not fit.
_PREFIXED = {
    b"INITDATA_UNIQUE_ORIGIN:": _unique_origin,
    b"REG:": _registration_key,
    b"REGID_TO_ORIGIN:": _registration_origin_key,
    b"RES:": _resource_key,
    b"REG_USER_DATA:": _user_data_key,
    b"REG_HAS_USER_DATA:": _has_user_data_key,
    b"URES:": _uncommitted_key,
    b"PRES:": _purgeable_key,
}


def _key_kind(fields: Fields, key: bytes) -> str:
    """The kind of record a key is, with the columns the key gives; ``other`` for a key of no known shape."""
    if key in _SINGLE:
        return _SINGLE[key]
    head, colon, rest = key.partition(b":")
    handler = _PREFIXED.get(head + colon)
    kind = handler(fields, rest) if handler is not None else None
    if kind is None:
        fields.values["raw_key"] = key.hex()
        return "other"
    return kind


def _record_fields(read: Read, record: Record) -> Fields:
    fields = Fields()
    kind = _key_kind(fields, record.key)
    fields.values["record_kind"] = kind
    value = record.value
    if value is None:
        return fields
    if kind in _SINGLE.values() or kind == "registration_origin":
        text = pb.utf8(value)
        if text is None:
            fields.note("undecodable_columns", "value", value.hex())
        else:
            fields.values["value"] = text
    elif kind == "user_data":
        fields.values["value"] = value.hex()
    elif kind == "registration":
        _registration(read, fields, value)
    elif kind == "resource":
        _resource(fields, value)
    return fields


def service_worker_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the Service Worker database ``read.source``."""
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
