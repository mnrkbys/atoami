# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The GCM store capability of the browser runners: one row per LevelDB record of ``GCM Store`` and ``GCM Store/Encryption`` (ADR-0099).

The keys and values are those of ``google_apis/gcm/engine/gcm_store_impl.cc``, ``components/gcm_driver/registration_info.cc`` and
``components/gcm_driver/crypto/gcm_key_store.cc``, commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``: prefixed text keys, values that
are text with ``=``, ``#`` and ``|`` separators, and a few protocol buffers. A time is a decimal number of microseconds since 1601. Every
value is kept as written as well as split into columns, and secrets (the device token, the push encryption keys) are stored as
hexadecimal, neither decrypted nor masked.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのGCMの保存領域」.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import protobuf as pb
from atoami.runners.browser.dom_storage import Scan, decimal_number, directory_files
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from atoami.runners.browser.leveldb import Record

#: Keys that are the whole key: the kind of record and whether its value is binary (hexadecimal) or text.
_SINGLE = {
    b"device_aid_key": ("device_android_id", False),
    b"device_token_key": ("device_security_token", True),
    b"gservices_digest": ("gservices_digest", False),
    b"last_checkin_time": ("last_checkin_time", False),
    b"last_checkin_accounts_count": ("last_checkin_accounts_count", False),
    b"last_token_fetch_time": ("last_token_fetch_time", False),
}
#: Key prefixes: the kind of record and whether its value is binary. ``reg1-iid-`` must be tried before ``reg1-``.
_PREFIXES = (
    (b"reg1-iid-", "instance_id_token", False),
    (b"reg1-", "registration", False),
    (b"iid1-", "instance_id", False),
    (b"incoming1-", "incoming_message", False),
    (b"outgoing1-", "outgoing_message", True),
    (b"gservice1-", "gservice_setting", False),
    (b"heartbeat1-", "heartbeat", False),
    (b"account1-", "account", False),
)
_IID_PARTS = ("app_id", "authorized_entity", "scope")
#: The column the rest of a prefixed key goes to.
_KEY_COLUMNS = {
    "registration": "app_id",
    "instance_id": "app_id",
    "incoming_message": "persistent_id",
    "outgoing_message": "persistent_id",
    "gservice_setting": "name",
    "heartbeat": "scope",
    "account": "name",
}
_BINARY_KINDS = frozenset({"device_security_token", "outgoing_message", "encryption_key"})


def _time(fields: Fields, read: Read, column: str, digits: str) -> None:
    """A time written as decimal microseconds since 1601 into ``column``; a number that is not one leaves the column null."""
    number = decimal_number(digits.encode("ascii", errors="replace")) if digits.isascii() else None
    if number is not None:
        fill_time(fields, next(c for c in read.capability.columns if c.name == column), number)


def _registration(read: Read, fields: Fields, value: str) -> None:
    """``<sender ids>=<registration id>`` and optionally ``#<time>``."""
    senders, equals, rest = value.partition("=")
    if not equals:
        return
    registration_id, hash_sign, stamp = rest.partition("#")
    fields.values["sender_ids"], fields.values["registration_id"] = senders, registration_id
    if hash_sign:
        _time(fields, read, "last_validated", stamp)


def _token(read: Read, fields: Fields, value: str) -> None:
    """``<token>`` and optionally ``#<time>``."""
    token, hash_sign, stamp = value.partition("#")
    fields.values["registration_id"] = token
    if hash_sign:
        _time(fields, read, "last_validated", stamp)


def _incoming(read: Read, fields: Fields, value: str) -> None:
    """``<message id>|<expiration time>``; the id is the key's, so only the time is read."""
    _, bar, stamp = value.partition("|")
    if bar:
        _time(fields, read, "expiration_time", stamp)


def _key(fields: Fields, key: bytes, *, encryption: bool) -> tuple[str, bool]:
    """The kind of record a key is (and whether its value is binary), with the columns the key gives."""
    if encryption:
        text = pb.utf8(key)
        if text is None:
            fields.values["raw_key"] = key.hex()
            return "other", False
        app_id, comma, entity = text.partition(",")
        fields.values["app_id"] = app_id
        if comma:
            fields.values["authorized_entity"] = entity
        return "encryption_key", True
    if key in _SINGLE:
        return _SINGLE[key]
    for prefix, kind, binary in _PREFIXES:
        if key.startswith(prefix):
            return _prefixed(fields, key, prefix, kind), binary
    fields.values["raw_key"] = key.hex()
    return "other", False


def _instance_id_key(fields: Fields, key: bytes, rest: bytes) -> str:
    """``<app id>,<authorized entity>,<scope>``: exactly three non-empty parts of UTF-8, otherwise the key is no token's."""
    text = pb.utf8(rest)
    parts = text.split(",") if text is not None else []
    if len(parts) != len(_IID_PARTS) or not all(parts):
        fields.values["raw_key"] = key.hex()
        return "other"
    fields.values.update(zip(_IID_PARTS, parts, strict=True))
    return "instance_id_token"


def _prefixed(fields: Fields, key: bytes, prefix: bytes, kind: str) -> str:
    rest = key[len(prefix) :]
    if kind == "instance_id_token":
        return _instance_id_key(fields, key, rest)
    column = _KEY_COLUMNS[kind]
    text = pb.utf8(rest)
    if text is None:
        fields.note("undecodable_columns", column, rest.hex())
    else:
        fields.values[column] = text
    return kind


_SPLITTERS: dict[str, Callable[[Read, Fields, str], None]] = {
    "registration": _registration,
    "instance_id_token": _token,
    "incoming_message": _incoming,
}
_TIME_VALUES = {"last_checkin_time": "last_checkin_time", "last_token_fetch_time": "last_token_fetch_time"}


def _record_fields(read: Read, record: Record, *, encryption: bool) -> Fields:
    fields = Fields()
    kind, binary = _key(fields, record.key, encryption=encryption)
    fields.values["record_kind"] = kind
    value = record.value
    if value is None:
        return fields
    if binary or kind in _BINARY_KINDS:
        fields.values["value"] = value.hex()
        return fields
    text = pb.utf8(value)
    if text is None:
        fields.values["value"] = value.hex()
        return fields
    fields.values["value"] = text
    if kind in _SPLITTERS:
        _SPLITTERS[kind](read, fields, text)
    elif kind in _TIME_VALUES:
        _time(fields, read, _TIME_VALUES[kind], text)
    return fields


def gcm_store_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the GCM store directory ``read.source`` (the store or its ``Encryption`` store)."""
    scan = Scan(read, directory_files(read))
    scan.newest()
    encryption = read.source.path.name == "Encryption"  # the store of the push encryption keys, a directory inside the GCM store
    reads: dict[Path, Read] = {}
    for path, record in scan.records():
        file_read = reads.get(path)
        if file_read is None:
            file_read = reads[path] = Read(read.capability, dataclasses.replace(read.source, path=path, relative=scan.relative[path]), read.notes)
        fields = _record_fields(file_read, record, encryption=encryption)
        fields.values.update(
            record_offset=record.offset,
            sequence=record.sequence,
            operation=record.operation,
            is_latest=int(scan.latest.get(record.key) == record.sequence),
        )
        yield shape(file_read, record.row_id, None, fields)
