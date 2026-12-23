# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Chromium's simple-format disk cache read without Chromium: the ``<hash>_0`` entry files and the index's last-use times (ADR-0119).

The layouts are those of ``net/disk_cache/simple/simple_entry_format.h``, ``simple_backend_version.h``, ``simple_index_file.cc`` and
``simple_synchronous_entry.cc``, commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``. The code cache, Cache Storage, the service worker
script cache and the HTTP cache of Linux and Android all use it; what each writes into an entry's streams is up to its reader. The index
is not a list of what exists, so every ``_0`` file is an entry; the index supplies only the last-use time. A file that cannot be read is
reported through the cache's ``report`` and its entry is left out.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのsimple形式のキャッシュ」.
"""

from __future__ import annotations

import dataclasses
import re
import struct
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from atoami.runners.browser.blockfile import Cache, Stream
from atoami.runners.browser.rows import W_CACHE_INVALID, Read

if TYPE_CHECKING:
    from collections.abc import Iterator

ENTRY_MAGIC = 0xFCFB6D1BA7725C30
EOF_MAGIC = 0xF4FA6F45970D41D8
ENTRY_VERSION = 5
INDEX_MAGIC = 0x656E74657220796F
INDEX_VERSIONS = (8, 9)
PREFETCH_INDEX_VERSION = 9  # from this version on, the index of an APP_CACHE holds a prefetch size where the others hold a time
INDEX_FILE = "index-dir/the-real-index"
_HEADER = struct.Struct("<QIIII")  # magic, version, key length, key hash, padding
_EOF = struct.Struct("<QIIII")  # magic, flags, data CRC32, stream size, padding
_FLAG_HAS_KEY_SHA256 = 2
_KEY_SHA256_SIZE = 32
_INDEX_PREFIX = struct.Struct("<IIQIQQI")  # the pickle's payload size and CRC32, then magic, version, entry count, cache size, reason
_INDEX_ENTRY = struct.Struct("<QqQ")  # entry hash, last-use time (or the trailer prefetch size), packed size and memory mark
_ENTRY_NAME = re.compile(r"[0-9a-f]{16}_0")
_SPARSE = "sparse"


@dataclass(slots=True)
class SimpleEntry:
    """An entry read from its files: its key and the places of its streams; ``last_used`` is the index's time, None when it has none."""

    entry_hash: str
    key_hash: int
    key: bytes
    last_used: int | None = None
    streams: list[Stream] = field(default_factory=list)


@contextmanager
def open_cache(read: Read) -> Iterator[tuple[Read, Cache]]:
    """The cache directory ``read.source`` opened for reading, with the ``Read`` of its ``index`` that rows name as their source file."""
    source = read.source

    def report(what: str) -> None:
        read.notes.add(W_CACHE_INVALID, what, f"{source.relative}/index")

    index_source = dataclasses.replace(source, path=source.path / "index", relative=f"{source.relative}/index")
    with Cache(source.path, source.relative, source.artifact, report) as cache:
        yield Read(read.capability, index_source, read.notes), cache


def is_simple(cache: Cache) -> bool:
    """Whether the directory's ``index`` starts with the simple format's magic number."""
    head = cache.read("index", 0, 8)
    return head is not None and struct.unpack("<Q", head)[0] == ENTRY_MAGIC


def _index_times(cache: Cache, *, app_cache: bool) -> dict[int, int]:
    """The last-use time of each entry the index lists, by hash; empty when the index cannot be read or has none for this cache type.

    Version 9 writes the trailer prefetch size in place of the time for ``APP_CACHE`` (Cache Storage and the script cache), version 8
    writes the time for every type. An index that is absent or unreadable is not reported: Chromium rebuilds it from the files.
    """
    size = cache.size(INDEX_FILE)
    data = cache.read(INDEX_FILE, 0, size) if size else None
    if data is None or len(data) < _INDEX_PREFIX.size:
        return {}
    _, _, magic, version, count, _, _ = _INDEX_PREFIX.unpack_from(data)
    if magic != INDEX_MAGIC or version not in INDEX_VERSIONS or (version == PREFETCH_INDEX_VERSION and app_cache):
        return {}
    available = (len(data) - _INDEX_PREFIX.size) // _INDEX_ENTRY.size
    times = {}
    for number in range(min(count, available)):
        entry_hash, time, _ = _INDEX_ENTRY.unpack_from(data, _INDEX_PREFIX.size + number * _INDEX_ENTRY.size)
        times[entry_hash] = time
    return times


def _read_entry(cache: Cache, name: str) -> SimpleEntry | None:
    """The entry in ``<hash>_0`` and its ``_1`` and ``_s`` companions; None (reported) when the ``_0`` file cannot be read."""
    total = cache.size(name)
    header = cache.read(name, 0, _HEADER.size)
    if total is None or header is None:
        cache.invalid(name, "cannot be read" if total is None else "is shorter than its header")
        return None
    magic, version, key_length, key_hash, _ = _HEADER.unpack(header)
    if magic != ENTRY_MAGIC or version != ENTRY_VERSION:
        cache.invalid(name, f"has the magic {magic:#x} and the version {version}, which are not those of a simple cache entry")
        return None
    key_end = _HEADER.size + key_length
    key = cache.read(name, _HEADER.size, key_length) if total >= key_end + 2 * _EOF.size else None
    last = cache.read(name, total - _EOF.size, _EOF.size)
    if key is None or last is None:
        cache.invalid(name, "is shorter than its header, key and ends")
        return None
    eof_magic, flags, _, stream0_size, _ = _EOF.unpack(last)
    stream0_start = total - _EOF.size - (_KEY_SHA256_SIZE if flags & _FLAG_HAS_KEY_SHA256 else 0) - stream0_size
    stream1_end = stream0_start - _EOF.size
    middle = cache.read(name, stream1_end, _EOF.size) if stream1_end >= key_end else None
    if eof_magic != EOF_MAGIC or middle is None or _EOF.unpack(middle)[0] != EOF_MAGIC:
        cache.invalid(name, "has an end whose magic number is wrong or whose stream sizes do not fit the file")
        return None
    entry = SimpleEntry(name[:16], key_hash, key)
    relative = f"{cache.relative}/{name}"
    for number, offset, size in ((0, stream0_start, stream0_size), (1, key_end, stream1_end - key_end)):
        if size > 0:
            entry.streams.append(Stream(number, size, relative, offset, cache.sha256(name, offset, size)))
    entry.streams.sort(key=lambda stream: stream.number)
    _stream2(cache, entry, name[:-1] + "1", key)
    _sparse(cache, entry, name[:-1] + "s")
    return entry


def _stream2(cache: Cache, entry: SimpleEntry, name: str, key: bytes) -> None:
    """Stream 2 in ``<hash>_1`` (header, key, stream, end); a missing file is an empty stream, one that is not this entry's is reported."""
    total = cache.size(name)
    if total is None:
        return
    start = _HEADER.size + len(key)
    size = total - start - _EOF.size
    head = cache.read(name, 0, start) if size >= 0 else None
    tail = cache.read(name, total - _EOF.size, _EOF.size) if size >= 0 else None
    if head is None or tail is None or _HEADER.unpack_from(head)[:3] != (ENTRY_MAGIC, ENTRY_VERSION, len(key)) or head[_HEADER.size :] != key:
        cache.invalid(name, "is not the companion of its entry: its header, key or end do not match")
    elif _EOF.unpack(tail)[0] != EOF_MAGIC:
        cache.invalid(name, "has an end whose magic number is wrong")
    elif size > 0:
        entry.streams.append(Stream(2, size, f"{cache.relative}/{name}", start, cache.sha256(name, start, size)))


def _sparse(cache: Cache, entry: SimpleEntry, name: str) -> None:
    """The sparse data in ``<hash>_s`` as one stream of the whole file; its ranges are not read."""
    total = cache.size(name)
    if total:
        entry.streams.append(Stream(_SPARSE, total, f"{cache.relative}/{name}", 0, cache.sha256(name, 0, total)))


def entries(cache: Cache, *, app_cache: bool = False) -> Iterator[SimpleEntry]:
    """Every ``<hash>_0`` file of the directory as an entry, in file name order; ``app_cache`` is Cache Storage and the script cache."""
    names = sorted(path.name for path in cache.directory.iterdir() if _ENTRY_NAME.fullmatch(path.name))
    times = _index_times(cache, app_cache=app_cache)
    for name in names:
        entry = _read_entry(cache, name)
        if entry is not None:
            entry.last_used = times.get(int(entry.entry_hash, 16))
            yield entry
        # The consumer has read what it wants from the entry's files by the time it asks for the next one; a large cache would
        # otherwise hold every file open until the end.
        for suffix in "01s":
            cache.close(f"{name[:-1]}{suffix}")
