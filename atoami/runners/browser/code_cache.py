# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The code cache capability of the browser runners: one row per entry of ``Code Cache/js``, ``wasm`` and ``webui_js`` (ADR-0119).

The caches are simple-format (:mod:`simple_cache`). The key and stream 0 are those of ``content/browser/code_cache/generated_code_cache.cc``,
commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``. The compiled data is not stored: ``streams`` gives its place so ``read_evidence_file``
reaches the bytes.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのコードキャッシュ」.
"""

from __future__ import annotations

import json
import re
import struct
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import blockfile, simple_cache
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator

_RESOURCE_PREFIX, _DIGEST_PREFIX = b"_key", b"_digest"
_SEPARATOR = " \n"
_CHECKSUM_KEY = re.compile(rb"[0-9A-F]{64}")
_HEADER = struct.Struct("<qI")  # response time (webkit_us), data size
_INLINE_DATA_LIMIT = 4096


def _key_fields(key: bytes, fields: Fields) -> str:
    """The kind of record an entry's key is; the URL and the context it holds go to ``fields``."""
    try:
        text = key.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if key.startswith(_DIGEST_PREFIX):
        fields.values["raw_key"] = key.hex()  # the digest is bytes
        kind = "digest"
    elif text is None:
        fields.values["raw_key"] = key.hex()
        return "other"
    elif key.startswith(_RESOURCE_PREFIX):
        url, *context = text[len(_RESOURCE_PREFIX) :].split(_SEPARATOR, 2)
        fields.values["url"] = url
        for name, value in zip(("origin_lock", "isolation_key"), context, strict=False):
            fields.values[name] = value
        kind = "resource"
    else:
        kind = "checksum" if _CHECKSUM_KEY.fullmatch(key) else "other"
    if text is not None:
        fields.values["cache_key"] = text
    return kind


def _stream0(cache: blockfile.Cache, entry: simple_cache.SimpleEntry) -> bytes:
    stream = next((stream for stream in entry.streams if stream.number == 0), None)
    if stream is None:
        return b""
    name = stream.file.rsplit("/", 1)[1]
    return cache.read(name, stream.offset, stream.size) or b""


def _header(read: Read, data: bytes, fields: Fields) -> None:
    """The response time, and what stream 0 holds of the data; a stream that fits none of the three shapes goes to ``details``."""
    if len(data) >= _HEADER.size:
        response_time, data_size = _HEADER.unpack_from(data)
        fill_time(fields, next(column for column in read.capability.columns if column.name == "response_time"), response_time)
        rest = data[_HEADER.size :]
        kind = None
        if data_size <= _INLINE_DATA_LIMIT:
            kind = "inline" if len(rest) == data_size else None
        elif not rest:
            kind = "dedicated"
        elif _CHECKSUM_KEY.fullmatch(rest):
            kind = "checksum"
            fields.values["data_checksum"] = rest.decode("ascii")
        if kind is not None:
            fields.values["data_size"], fields.values["data_kind"] = data_size, kind
            return
    # The bytes after the header may be bytecode: only the fixed header is kept.
    fields.details["unparsed_header"] = data[: _HEADER.size].hex()
    fields.details["stream0_size"] = len(data)


def _entry_fields(read: Read, cache: blockfile.Cache, entry: simple_cache.SimpleEntry, cache_type: str) -> Fields:
    fields = Fields()
    kind = _key_fields(entry.key, fields)
    fields.values.update(record_kind=kind, cache_type=cache_type, entry_hash=entry.entry_hash, key_hash=entry.key_hash)
    if entry.last_used is not None:
        fill_time(fields, next(column for column in read.capability.columns if column.name == "last_used"), entry.last_used)
    if entry.streams:
        fields.values["streams"] = json.dumps(
            [{"stream": s.number, "size": s.size, "file": s.file, "offset": s.offset, "sha256": s.sha256} for s in entry.streams],
            separators=(",", ":"),
        )
    if kind == "resource":
        _header(read, _stream0(cache, entry), fields)
    return fields


def code_cache_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the entries of the code cache directory ``read.source``."""
    cache_type = read.source.path.name
    with simple_cache.open_cache(read) as (file_read, cache):
        if not simple_cache.is_simple(cache):
            return
        for row_id, entry in enumerate(simple_cache.entries(cache)):
            yield shape(file_read, row_id, None, _entry_fields(file_read, cache, entry, cache_type))
