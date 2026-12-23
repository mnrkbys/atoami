# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The site characteristics capability of the browser runners: one row per LevelDB record of ``Site Characteristics Database`` (ADR-0099).

A record is a host (the lowercase hexadecimal MD5 of its name, so the name itself is not kept) and the ``SiteDataProto`` of
``components/performance_manager/persistence/site_data/site_data.proto``, commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``; the store's
version is the record ``database_metadata``. The times are seconds since 1970.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのサイトの特徴」.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import struct
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import protobuf as pb
from atoami.runners.browser.dom_storage import Scan, directory_files
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.browser.leveldb import Record

_HOST = re.compile(rb"[0-9a-f]{32}")
_DB_VERSION = b"database_metadata"
_V, _L, _F32 = pb.VARINT, pb.LENGTH_DELIMITED, pb.FIXED32
_SITE = {1: _V, 2: _L, 3: _L, 4: _L, 5: _L, 6: _L}
_FEATURE = {1: _V, 2: _V}
_ESTIMATES = {1: _F32, 2: _F32, 3: _F32}
_FLOAT = struct.Struct("<f")
#: ``(field of SiteDataProto, column prefix)`` of the four tracked features.
_FEATURES = (
    (2, "updates_favicon_in_background"),
    (3, "updates_title_in_background"),
    (4, "uses_audio_in_background"),
    (5, "uses_notifications_in_background"),
)
_ESTIMATE_NAMES = ((1, "avg_cpu_usage_us"), (2, "avg_footprint_kb"), (3, "avg_load_duration_us"))
_LAST_LOADED, _LOAD_TIME_ESTIMATES = 1, 6
_NON_FINITE = {"nan": "NaN", "inf": "Infinity", "-inf": "-Infinity"}


def _feature(fields: Fields, read: Read, unknowns: pb.Unknowns, which: tuple[int, str], payload: bytes) -> None:
    number, prefix = which
    feature = unknowns.nested(payload, _FEATURE, f"{number}.")
    duration, stamp = feature.number(1), feature.number(2)
    if duration is not None:
        fields.values[f"{prefix}_observed_s"] = pb.signed(duration)
    if stamp is not None:
        column = next(column for column in read.capability.columns if column.name == f"{prefix}_time")
        fill_time(fields, column, pb.signed(stamp))


def _estimates(unknowns: pb.Unknowns, payload: bytes) -> str:
    message = unknowns.nested(payload, _ESTIMATES, f"{_LOAD_TIME_ESTIMATES}.")
    values = {name: _FLOAT.unpack(raw)[0] for number, name in _ESTIMATE_NAMES if (raw := message.payload(number)) is not None}
    # JSON has no form for NaN or an infinity: that estimate alone is the string the design names.
    written = {name: number if math.isfinite(number) else _NON_FINITE[repr(number)] for name, number in values.items()}
    return json.dumps(written, separators=(",", ":"))


def _site(read: Read, fields: Fields, value: bytes) -> None:
    message = pb.parse(value, _SITE)
    if message is None:
        fields.details["unparsed_value"] = value.hex()
        return
    unknowns = pb.Unknowns()
    unknowns.add(message)
    staged = Fields()
    try:
        loaded = message.number(_LAST_LOADED)
        if loaded is not None:
            column = next(column for column in read.capability.columns if column.name == "last_loaded")
            fill_time(staged, column, pb.signed(loaded))
        for number, prefix in _FEATURES:
            payload = pb.merged(message, number)
            if payload is not None:
                _feature(staged, read, unknowns, (number, prefix), payload)
        estimates = pb.merged(message, _LOAD_TIME_ESTIMATES)
        if estimates is not None:
            staged.values["load_time_estimates"] = _estimates(unknowns, estimates)
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    fields.values.update(staged.values)
    fields.times.update(staged.times)
    fields.details.update(staged.details)
    if unknowns.found:
        fields.details["unknown_fields"] = unknowns.as_details()


def _record_fields(read: Read, record: Record) -> Fields:
    fields = Fields()
    key = record.key
    if _HOST.fullmatch(key):
        kind = "site"
        fields.values["host_md5"] = key.decode("ascii")
    elif key == _DB_VERSION:
        kind = "db_version"
    else:
        kind = "other"
        fields.values["raw_key"] = key.hex()
    fields.values["record_kind"] = kind
    if record.value is not None:
        if kind == "site":
            _site(read, fields, record.value)
        elif kind == "db_version":
            text = pb.utf8(record.value)
            if text is None:
                fields.note("undecodable_columns", "value", record.value.hex())
            else:
                fields.values["value"] = text
    return fields


def site_characteristics_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the site characteristics database ``read.source``."""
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
