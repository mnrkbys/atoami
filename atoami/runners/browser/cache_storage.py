# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Cache Storage capability of the browser runners: one row per entry of a Cache API cache (ADR-0119).

Each cache directory is simple-format (:mod:`simple_cache`). Stream 0 of an entry is a ``CacheMetadata`` protocol buffer and the cache's
name, storage key and bucket come from the ``index.txt`` (a ``CacheStorageIndex``) beside the cache directories, as written by
``content/browser/cache_storage/cache_storage.proto`` and ``cache_storage_cache.cc``, commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``.
The response bodies and side data are not stored: ``streams`` gives their places.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのCache Storage」.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import blockfile, simple_cache
from atoami.runners.browser import protobuf as pb
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.browser.catalog import Column

_BODY_STREAM = 1
_LD, _VAR = pb.LENGTH_DELIMITED, pb.VARINT
_INDEX = {1: _LD, 2: _LD, 3: _LD, 4: _VAR}
_INDEX_CACHE = {1: _LD, 2: _LD, 7: _LD}
_HEADER = {1: _LD, 2: _LD}
_REQUEST = {1: _LD, 2: _LD, 3: _LD, 4: _VAR, 5: _VAR}
_RESPONSE = {
    1: _VAR,
    2: _LD,
    3: _VAR,
    4: _LD,
    5: _LD,
    6: _VAR,
    7: _LD,
    8: _LD,
    9: _VAR,
    10: _VAR,
    11: _LD,
    12: _VAR,
    13: _LD,
    14: _LD,
    15: _VAR,
    16: _VAR,
    17: _VAR,
    18: _VAR,
    19: _VAR,
}
_METADATA = {1: _LD, 2: _LD, 3: _VAR}
#: The fields of ``CacheRequest`` and ``CacheResponse`` that have no column (design 10.11): number, name in ``details`` and kind.
_REQUEST_DETAILS = ((3, "fragment", "text"), (4, "is_reload_navigation", "flag"), (5, "is_history_navigation", "flag"))
_RESPONSE_DETAILS = (
    (5, "url", "text"),
    (9, "loaded_with_credentials", "flag"),
    (12, "was_fetched_via_spdy", "flag"),
    (14, "request_method", "text"),
    (16, "side_data_padding", "number"),
    (17, "request_include_credentials", "flag"),
    (18, "timing_allow_passed", "flag"),
    (19, "has_range_requested", "flag"),
)


def _header_map(message: pb.Message, number: int, unknowns: pb.Unknowns, path: str) -> str:
    pairs = []
    for raw in message.payloads(number):
        header = unknowns.nested(raw, _HEADER, path)
        name, value = header.payload(1), header.payload(2)
        if name is None or value is None:
            raise pb.Unreadable  # both are required
        pairs.append([pb.text(name), pb.text(value)])
    return json.dumps(pairs, separators=(",", ":"))


def _value(message: pb.Message, number: int, *, text: bool) -> object:
    if text:
        raw = message.payload(number)
        return None if raw is None else pb.text(raw)
    value = message.number(number)
    return None if value is None else pb.signed(value)


def _metadata(raw: bytes) -> tuple[dict[str, object], dict[str, int], dict[str, object]]:
    """The columns, the times and the ``details`` of a ``CacheMetadata``; ``pb.Unreadable`` when it is not one the reader takes."""
    unknowns = pb.Unknowns()
    top = unknowns.nested(raw, _METADATA, "")
    # What the proto declares ``required`` has to be written; an empty string that is written is valid.
    raw_request, raw_response = top.payload(1), top.payload(2)
    if raw_request is None or raw_response is None:
        raise pb.Unreadable
    request = unknowns.nested(raw_request, _REQUEST, "1.")
    response = unknowns.nested(raw_response, _RESPONSE, "2.")
    if request.payload(1) is None or response.payload(2) is None or response.number(1) is None or response.number(3) is None:
        raise pb.Unreadable
    values: dict[str, object] = {
        "request_method": _value(request, 1, text=True),
        "request_headers": _header_map(request, 2, unknowns, "1.2."),
        "response_status_code": _value(response, 1, text=False),
        "response_status_text": _value(response, 2, text=True),
        "response_type": _value(response, 3, text=False),
        "response_headers": _header_map(response, 4, unknowns, "2.4."),
        "response_url_list": json.dumps([pb.text(url) for url in response.payloads(8)], separators=(",", ":")),
        "mime_type": _value(response, 13, text=True),
        "connection_info": _value(response, 10, text=False),
        "alpn_protocol": _value(response, 11, text=True),
        "padding": _value(response, 15, text=False),
    }
    stamps = {"response_time": _value(response, 6, text=False), "entry_time": _value(top, 3, text=False)}
    times = {name: stamp for name, stamp in stamps.items() if isinstance(stamp, int)}
    details: dict[str, object] = {}
    for prefix, message, names in (("request", request, _REQUEST_DETAILS), ("response", response, _RESPONSE_DETAILS)):
        for number, name, kind in names:
            found = _value(message, number, text=kind == "text")
            if found is not None:
                details[f"{prefix}_{name}"] = bool(found) if kind == "flag" else found
    exposed = [pb.text(name) for name in response.payloads(7)]
    if exposed:
        details["response_cors_exposed_header_names"] = exposed
    if unknowns.found:
        details["unknown_fields"] = unknowns.as_details()
    return values, times, details


def _cache_names(source_path: Path, relative: str, artifact: Path) -> pb.Message | None:
    """The ``CacheStorageIndex`` beside the cache directories; None when it is absent or not one."""
    with blockfile.Cache(source_path.parent, relative, artifact, lambda _: None) as parent:
        size = parent.size("index.txt")
        data = parent.read("index.txt", 0, size) if size else None
    return None if data is None else pb.parse(data, _INDEX)


def _cache_name(cache: pb.Message) -> tuple[str | None, str | None]:
    """A cache's name and, when it cannot be one, the bytes of it as hexadecimal.

    The UTF-16 name is the name whenever it is written (it exists to carry names with an unpaired surrogate, which are not text); the
    UTF-8 one is only for a cache written before it. A UTF-16 name that does not decode is not replaced by the other.
    """
    wide = cache.payload(7)
    if wide is None:
        return pb.text(cache.payload(1) or b""), None
    try:
        return wide.decode("utf-16-le"), None
    except UnicodeDecodeError:
        return None, wide.hex()


def _identity(read: Read) -> tuple[dict[str, object], dict[str, object]]:
    """The cache's name, directory, storage key and bucket from the ``index.txt`` and what of it was undecodable.

    The directory alone when no cache of the index is this one.
    """
    source = read.source
    identity: dict[str, object] = {"cache_dir": source.path.name}
    index = _cache_names(source.path, source.relative.rsplit("/", 1)[0], source.artifact)
    if index is None:
        return identity, {}
    for raw in index.payloads(1):
        cache = pb.parse(raw, _INDEX_CACHE)
        if cache is None or cache.payload(2) != source.path.name.encode():
            continue
        storage_key, bucket_id = index.payload(3) or index.payload(2), index.number(4)
        try:
            name, undecodable = _cache_name(cache)
            identity.update(
                cache_name=name,
                storage_key=None if storage_key is None else pb.text(storage_key),
                bucket_id=None if bucket_id is None else pb.integer(pb.signed(bucket_id)),
            )
        except pb.Unreadable:
            return {"cache_dir": source.path.name}, {}
        return identity, {} if undecodable is None else {"cache_name": undecodable}
    return identity, {}


def _stream0(cache: blockfile.Cache, entry: simple_cache.SimpleEntry) -> bytes:
    stream = next((stream for stream in entry.streams if stream.number == 0), None)
    if stream is None:
        return b""
    return cache.read(stream.file.rsplit("/", 1)[1], stream.offset, stream.size) or b""


def _entry_fields(
    read: Read, cache: blockfile.Cache, entry: simple_cache.SimpleEntry, identity: tuple[dict[str, object], dict[str, object]]
) -> Fields:
    fields = Fields()
    columns: dict[str, Column] = {column.name: column for column in read.capability.columns}
    fields.values.update(identity[0])
    for name, held in identity[1].items():
        fields.note("undecodable_columns", name, held)
    fields.values.update(entry_hash=entry.entry_hash, key_hash=entry.key_hash)
    try:
        fields.values["url"] = entry.key.decode("utf-8")
    except UnicodeDecodeError:
        fields.values["raw_key"] = entry.key.hex()
    if entry.last_used is not None:
        fill_time(fields, columns["last_used"], entry.last_used)
    if entry.streams:
        fields.values["streams"] = json.dumps(
            [{"stream": s.number, "size": s.size, "file": s.file, "offset": s.offset, "sha256": s.sha256} for s in entry.streams],
            separators=(",", ":"),
        )
    body = next((stream for stream in entry.streams if stream.number == _BODY_STREAM), None)
    if body is not None:
        fields.values["body_size"], fields.values["body_sha256"] = body.size, body.sha256
    data = _stream0(cache, entry)
    try:
        values, times, details = _metadata(data)
    except pb.Unreadable:
        fields.details["unparsed_metadata"] = data.hex()
        return fields
    fields.values.update({name: value for name, value in values.items() if value is not None})
    for name, stamp in times.items():
        fill_time(fields, columns[name], stamp)
    fields.details.update(details)
    return fields


def cache_storage_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the entries of the Cache Storage cache directory ``read.source``."""
    identity = _identity(read)
    with simple_cache.open_cache(read) as (file_read, cache):
        if not simple_cache.is_simple(cache):
            return
        for row_id, entry in enumerate(simple_cache.entries(cache, app_cache=True)):
            yield shape(file_read, row_id, None, _entry_fields(file_read, cache, entry, identity))
