# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The HTTP cache capability of the browser runners: one row per entry of a blockfile cache's index (ADR-0101) or of a simple cache (ADR-0119).

The bodies are not stored: every stream gets its file, offset, size and SHA-256 in ``streams`` so ``read_evidence_file`` reaches the
bytes. The key is split as ``net/http/http_cache.cc`` builds it; stream 0, a pickled ``HttpResponseInfo``, is decoded by
:mod:`response_info`.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのキャッシュ」.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import blockfile, response_info, simple_cache
from atoami.runners.browser.dom_storage import decimal_number
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator

_PREFIX = re.compile(r"(?:[0-9]+/){0,2}")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_QUIC = "quicserverinfo:"
_DOUBLE_KEY, _SEPARATOR = "_dk_", " "
_BODY_STREAM = 1
_SCRIPT_CACHE = "ScriptCache"
_FILE_NAMES = ("data_0", "data_1", "data_2", "data_3")
_TIME_COLUMNS = ("creation_time", "last_used", "no_longer_used_last_modified")


def _split(key: str, fields: Fields) -> str:
    """The kind of record an entry's key is; the URL and the isolation key it holds go to ``fields``."""
    if key.startswith(_QUIC):
        fields.values["url"] = key[len(_QUIC) :]
        return "quic_server_info"
    # The credential mark and the upload number, each followed by a slash; Chromium in 2018 wrote only the upload number of a POST, and
    # before that the URL alone.
    rest = key[_PREFIX.match(key).end() :]  # type: ignore[union-attr]  # the pattern matches the empty string
    isolation = None
    if rest.startswith(_DOUBLE_KEY):
        cut = rest.rfind(_SEPARATOR)
        if cut < 0:
            return "other"  # the URL cannot be told from the isolation key
        isolation, rest = rest[len(_DOUBLE_KEY) : cut], rest[cut + len(_SEPARATOR) :]
    if not _SCHEME.match(rest):
        return "other"  # not a request URL: a sparse child entry (``Range_...``) and the like
    fields.values["url"] = rest
    if isolation is not None:
        fields.values["isolation_key"] = isolation
    return "http"


def _response_info(read: Read, cache: blockfile.Cache, entry: blockfile.Entry | simple_cache.SimpleEntry, fields: Fields) -> None:
    """Stream 0 of an HTTP entry as the columns of a response info; what was read before it stopped stays, the stream goes to details."""
    stream = next((stream for stream in entry.streams if stream.number == 0), None)
    if stream is None:
        return
    name = stream.file.rsplit("/", 1)[1]
    data = cache.read(name, stream.offset, stream.size)
    if data is None:
        return
    info = response_info.parse(data)
    columns = {column.name: column for column in read.capability.columns}
    for name, value in info.values.items():
        fields.values[name] = json.dumps(value, separators=(",", ":")) if isinstance(value, list) else value
    for name, stamp in info.times.items():
        fill_time(fields, columns[name], stamp)
    if not info.complete:
        fields.details["unparsed_response_info"] = data.hex()


def _key_fields(entry: blockfile.Entry | simple_cache.SimpleEntry, fields: Fields, *, script_cache: bool = False) -> None:
    """The kind, key and URL columns of an entry; a script cache entry's key is the service worker's resource id."""
    text = None
    try:
        text = entry.key.decode("utf-8")
    except UnicodeDecodeError:
        fields.values["raw_key"] = entry.key.hex()
    resource_id = decimal_number(entry.key) if script_cache else None
    if resource_id is not None:
        fields.values["record_kind"] = "service_worker_script"
        fields.values["service_worker_resource_id"] = resource_id
    else:
        fields.values["record_kind"] = "other" if text is None else _split(text, fields)
    if text is not None:
        fields.values["cache_key"] = text


def _entry_fields(read: Read, cache: blockfile.Cache, entry: blockfile.Entry) -> Fields:
    fields = Fields()
    _key_fields(entry, fields)
    fields.values.update(
        cache_format="blockfile",
        entry_address=entry.address,
        key_hash=entry.key_hash,
        reuse_count=entry.reuse_count,
        refetch_count=entry.refetch_count,
        entry_state=entry.state,
        entry_flags=entry.flags,
    )
    columns = {column.name: column for column in read.capability.columns}
    for name, value in zip(_TIME_COLUMNS, (entry.creation_time, entry.last_used, entry.no_longer_used_last_modified), strict=True):
        if value is not None:
            fill_time(fields, columns[name], value)
    _streams(fields, entry)
    if fields.values["record_kind"] == "http":
        _response_info(read, cache, entry, fields)
    return fields


def _simple_entry_fields(read: Read, cache: blockfile.Cache, entry: simple_cache.SimpleEntry, *, script_cache: bool) -> Fields:
    fields = Fields()
    _key_fields(entry, fields, script_cache=script_cache)
    fields.values.update(cache_format="simple", entry_hash=entry.entry_hash, key_hash=entry.key_hash)
    if entry.last_used is not None:
        fill_time(fields, next(column for column in read.capability.columns if column.name == "last_used"), entry.last_used)
    _streams(fields, entry)
    if fields.values["record_kind"] in ("http", "service_worker_script"):
        _response_info(read, cache, entry, fields)
    return fields


def _streams(fields: Fields, entry: blockfile.Entry | simple_cache.SimpleEntry) -> None:
    if entry.streams:
        fields.values["streams"] = json.dumps(
            [{"stream": s.number, "size": s.size, "file": s.file, "offset": s.offset, "sha256": s.sha256} for s in entry.streams],
            separators=(",", ":"),
        )
    body = next((stream for stream in entry.streams if stream.number == _BODY_STREAM), None)
    if body is not None:
        fields.values["body_size"], fields.values["body_sha256"] = body.size, body.sha256
    if isinstance(entry, blockfile.Entry) and entry.missing_files:
        fields.details["missing_files"] = entry.missing_files


def cache_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the entries of the cache directory ``read.source``, a simple cache or a blockfile one told apart by its ``index``."""
    source = read.source
    index = source.path / "index"
    if not index.exists() and not any((source.path / name).exists() for name in _FILE_NAMES):
        return  # a directory that only holds the cache (``Cache`` beside ``Cache/Cache_Data``), not a cache itself

    with simple_cache.open_cache(read) as (file_read, cache):
        if simple_cache.is_simple(cache):
            script_cache = source.path.name == _SCRIPT_CACHE
            for row_id, simple_entry in enumerate(simple_cache.entries(cache, app_cache=script_cache)):
                yield shape(file_read, row_id, None, _simple_entry_fields(file_read, cache, simple_entry, script_cache=script_cache))
            return
        for row_id, entry in enumerate(blockfile.entries(cache)):
            yield shape(file_read, row_id, None, _entry_fields(file_read, cache, entry))
