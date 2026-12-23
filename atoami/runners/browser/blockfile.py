# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Chromium's blockfile disk cache read without Chromium: the ``index``, the block files and the external files (ADR-0101).

The layouts are those of ``net/disk_cache/blockfile/disk_format.h``, ``disk_format_base.h`` and ``addr.h``, commit
``c395e00902199ca565d42f97edfb8fd7dfc41dd6``. Only what the index's hash table and the ``next`` chains of its entries reach is read;
blocks no chain reaches are not searched. A block that cannot be read is reported through ``report`` and its entry or stream is left out.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのキャッシュ」.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, BinaryIO, Self

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

INDEX_MAGIC = 0xC103CAC3
BLOCK_MAGIC = 0xC104CAC3
VERSIONS = (0x20000, 0x20001, 0x30000)
BLOCK_HEADER_SIZE = 8192
INDEX_HEADER_SIZE = 368  # IndexHeader (256 bytes) and LruData (112 bytes); the hash table follows
DEFAULT_TABLE_LENGTH = 0x10000
ENTRY_BLOCK_SIZE = 256
ENTRY_KEY_OFFSET = 96
_INITIALIZED, _TYPE_MASK, _TYPE_SHIFT = 0x80000000, 0x70000000, 28
_BLOCKS_MASK, _BLOCKS_SHIFT = 0x03000000, 24
_FILE_MASK, _FILE_SHIFT, _START_MASK, _NAME_MASK = 0x00FF0000, 16, 0x0000FFFF, 0x0FFFFFFF
EXTERNAL, RANKINGS, BLOCK_256, BLOCK_1K, BLOCK_4K = 0, 1, 2, 3, 4
_BLOCK_SIZES = {RANKINGS: 36, BLOCK_256: 256, BLOCK_1K: 1024, BLOCK_4K: 4096}
_ENTRY = struct.Struct("<IIIiiiQiI4i4II")  # hash .. flags; the key starts at ENTRY_KEY_OFFSET
_RANKINGS = struct.Struct("<QQ")
_CHUNK = 1 << 20


@dataclass(frozen=True, slots=True)
class Addr:
    """A ``CacheAddr``: where a block, a run of blocks or an external file is."""

    value: int

    @property
    def initialized(self) -> bool:
        return bool(self.value & _INITIALIZED)

    @property
    def file_type(self) -> int:
        return (self.value & _TYPE_MASK) >> _TYPE_SHIFT

    @property
    def num_blocks(self) -> int:
        return ((self.value & _BLOCKS_MASK) >> _BLOCKS_SHIFT) + 1

    @property
    def file_number(self) -> int:
        return (self.value & _FILE_MASK) >> _FILE_SHIFT

    @property
    def start_block(self) -> int:
        return self.value & _START_MASK

    @property
    def block_size(self) -> int | None:
        return _BLOCK_SIZES.get(self.file_type)

    @property
    def file_name(self) -> str | None:
        """The file the address is in: ``f_<six hexadecimal digits>`` or ``data_<number>``; None for a type that is none of them."""
        if self.file_type == EXTERNAL:
            return f"f_{self.value & _NAME_MASK:06x}"
        return f"data_{self.file_number}" if self.file_type in _BLOCK_SIZES else None

    @property
    def offset(self) -> int:
        """Where the data starts in its file (0 for an external file)."""
        size = self.block_size
        return 0 if self.file_type == EXTERNAL or size is None else BLOCK_HEADER_SIZE + self.start_block * size

    def __str__(self) -> str:
        return f"{self.value:#010x}"


@dataclass(slots=True)
class Stream:
    """One of an entry's streams: where it is and what its bytes hash to; sha256 is None when the bytes are not there.

    ``number`` is 0 to 3 in a blockfile cache and 0 to 2 in a simple one, which also has ``"sparse"`` for the ``_s`` file.
    """

    number: int | str
    size: int
    file: str
    offset: int
    sha256: str | None


@dataclass(slots=True)
class Entry:
    """An ``EntryStore`` read from its blocks, with its key, its rankings node's times and its streams."""

    address: int
    key_hash: int
    reuse_count: int
    refetch_count: int
    state: int
    creation_time: int
    flags: int
    key: bytes
    last_used: int | None = None
    no_longer_used_last_modified: int | None = None
    streams: list[Stream] = field(default_factory=list)
    missing_files: list[str] = field(default_factory=list)


class Cache:
    """A cache directory: its files are opened for reading only and only when they are files of the artifact."""

    def __init__(self, directory: Path, relative: str, artifact: Path, report: Callable[[str], None]) -> None:
        self.directory = directory
        self.relative = relative
        self.artifact = artifact.resolve()
        self.report = report
        self._open: dict[str, BinaryIO | None] = {}
        #: Files that exist inside the artifact but could not be opened or read, as apart from files that are absent.
        self.failed: set[str] = set()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        for handle in self._open.values():
            if handle is not None:
                handle.close()

    def file(self, name: str) -> BinaryIO | None:
        """The named file of the cache opened for reading; None when it is absent, a link out of the artifact or cannot be opened."""
        if name not in self._open:
            handle = None
            try:
                path = self.directory / name
                if path.is_file() and path.resolve().is_relative_to(self.artifact):
                    handle = path.open("rb")
            except OSError:
                handle = None
                self.failed.add(name)
            self._open[name] = handle
        return self._open[name]

    def close(self, name: str) -> None:
        """Close the named file if it is open; it is opened again if asked for later. A reader that visits many files uses this to keep few open."""
        handle = self._open.pop(name, None)
        if handle is not None:
            handle.close()

    def size(self, name: str) -> int | None:
        handle = self.file(name)
        if handle is None:
            return None
        try:
            handle.seek(0, 2)
            return handle.tell()
        except OSError:
            self.failed.add(name)
            return None

    def read(self, name: str, offset: int, length: int) -> bytes | None:
        """``length`` bytes of the file at ``offset``; None when the file is absent or ends before them."""
        handle = self.file(name)
        if handle is None or offset < 0 or length < 0:
            return None
        try:
            handle.seek(offset)
            data = handle.read(length)
        except OSError:
            return None
        return data if len(data) == length else None

    def sha256(self, name: str, offset: int, length: int) -> str | None:
        """The SHA-256 of ``length`` bytes at ``offset`` as lowercase hexadecimal; None when they cannot all be read."""
        handle = self.file(name)
        if handle is None or offset < 0:
            return None
        digest, remaining = hashlib.sha256(), length
        try:
            handle.seek(offset)
            while remaining:
                chunk = handle.read(min(_CHUNK, remaining))
                if not chunk:
                    return None
                digest.update(chunk)
                remaining -= len(chunk)
        except OSError:
            return None
        return digest.hexdigest()

    def invalid(self, name: str | Addr, what: str) -> None:
        self.report(f"{self.relative}: {name} {what}")


# ----------------------------------------------------------------------
# The index and the entries it reaches
# ----------------------------------------------------------------------


def read_index(cache: Cache) -> list[int] | None:
    """The addresses of the index's hash table; None (reported) when the index cannot be read."""
    handle = cache.file("index")
    if handle is None:
        cache.invalid("index", "cannot be opened")
        return None
    header = cache.read("index", 0, INDEX_HEADER_SIZE)
    if header is None:
        cache.invalid("index", "is shorter than its header")
        return None
    magic, version = struct.unpack_from("<II", header)
    if magic != INDEX_MAGIC or version not in VERSIONS:
        cache.invalid("index", f"has the magic {magic:#x} and the version {version:#x}, which are not a blockfile index's")
        return None
    length = struct.unpack_from("<i", header, 28)[0] or DEFAULT_TABLE_LENGTH
    table = cache.read("index", INDEX_HEADER_SIZE, 4 * length) if length > 0 else None
    if table is None:
        cache.invalid("index", "is shorter than its hash table")
        return None
    return list(struct.unpack(f"<{length}I", table))


def _block(cache: Cache, address: Addr, length: int) -> bytes | None:
    name = address.file_name
    if not address.initialized or name is None or address.block_size is None:
        cache.invalid(address, "is not the address of a block")
        return None
    data = cache.read(name, address.offset, length)
    if data is None:
        cache.invalid(address, f"is outside {name} or {name} is absent")
    return data


def read_entry(cache: Cache, value: int) -> tuple[Entry | None, int] | None:
    """The entry at an address and the address of the next one in its chain.

    The entry is None (reported) when its key cannot be read but the header could, so the chain goes on; the whole result is None when
    not even the header could be read.
    """
    address = Addr(value)
    if address.file_type != BLOCK_256:
        cache.invalid(address, "is not the address of an entry's blocks")
        return None
    first = _block(cache, address, ENTRY_BLOCK_SIZE)
    if first is None:
        return None
    raw = first
    (key_hash, following, rankings, reuse, refetch, state, creation, key_length, long_key, *rest) = _ENTRY.unpack_from(raw)
    sizes, addresses, flags = rest[0:4], rest[4:8], rest[8]
    if address.num_blocks > 1:  # the blocks after the first hold only the key's continuation: without them the entry is skipped, its chain is not
        more = cache.read(address.file_name or "", address.offset + ENTRY_BLOCK_SIZE, ENTRY_BLOCK_SIZE * (address.num_blocks - 1))
        if more is None:
            cache.invalid(address, "has blocks beyond the end of its file")
            return None, following
        raw = first + more
    key = _key(cache, address, raw, key_length, Addr(long_key))
    if key is None:
        return None, following
    entry = Entry(value, key_hash, reuse, refetch, state, creation, flags, key)
    _rankings(cache, entry, Addr(rankings))
    for number in range(4):
        _stream(cache, entry, number, sizes[number], Addr(addresses[number]))
    return entry, following


def _key(cache: Cache, address: Addr, raw: bytes, length: int, long_key: Addr) -> bytes | None:
    if length < 0:
        cache.invalid(address, "has a negative key length")
        return None
    if long_key.initialized:
        name = long_key.file_name
        capacity = long_key.num_blocks * (long_key.block_size or 0)
        if long_key.file_type != EXTERNAL and length > capacity:
            cache.invalid(long_key, "(the long key of an entry) is longer than its blocks")
            return None
        data = cache.read(name, long_key.offset, length) if name is not None else None
        if data is None:
            cache.invalid(long_key, "(the long key of an entry) cannot be read")
        return data
    key = raw[ENTRY_KEY_OFFSET : ENTRY_KEY_OFFSET + length]
    if len(key) != length:
        cache.invalid(address, "has a key longer than its blocks")
        return None
    return key


def _rankings(cache: Cache, entry: Entry, address: Addr) -> None:
    if address.file_type != RANKINGS:
        cache.invalid(address, "(the rankings node of an entry) is not a rankings address")
        return
    raw = _block(cache, address, _RANKINGS.size)
    if raw is not None:
        entry.last_used, entry.no_longer_used_last_modified = _RANKINGS.unpack(raw)


def _external_stream(cache: Cache, entry: Entry, which: tuple[int, int], address: Addr) -> None:
    """A stream in an external file: only a file that is absent (or a link out of the artifact) is quietly without a hash."""
    number, size = which
    name = address.file_name or ""
    relative = f"{cache.relative}/{name}"
    total = cache.size(name)
    if total is None:
        if name in cache.failed:
            cache.invalid(address, f"(stream {number} of an entry) is in {name}, which cannot be read")
        else:
            entry.streams.append(Stream(number, size, relative, 0, None))
            entry.missing_files.append(name)
        return
    if total < size:
        cache.invalid(address, f"(stream {number} of an entry) is longer than {name}")
        return
    digest = cache.sha256(name, 0, size)
    if digest is None:
        cache.invalid(address, f"(stream {number} of an entry) cannot be read from {name}")
        return
    entry.streams.append(Stream(number, size, relative, 0, digest))


def _stream(cache: Cache, entry: Entry, number: int, size: int, address: Addr) -> None:
    if size <= 0:
        return
    name = address.file_name
    if not address.initialized or name is None:
        cache.invalid(address, f"(stream {number} of an entry) is not an address of data")
        return
    if address.file_type == EXTERNAL:
        _external_stream(cache, entry, (number, size), address)
        return
    capacity = address.num_blocks * (address.block_size or 0)
    digest = cache.sha256(name, address.offset, size) if size <= capacity else None
    if digest is None:
        cache.invalid(address, f"(stream {number} of an entry) is outside {name} or {name} is absent")
        return
    entry.streams.append(Stream(number, size, f"{cache.relative}/{name}", address.offset, digest))


def entries(cache: Cache) -> Iterator[Entry]:
    """The entries the index's hash table and the ``next`` chains reach, in table order; a chain stops at an address it has seen."""
    table = read_index(cache)
    if table is None:
        return
    seen: set[int] = set()
    for head in table:
        value = head
        while Addr(value).initialized and value not in seen:
            seen.add(value)
            found = read_entry(cache, value)
            if found is None:
                break
            entry, value = found
            if entry is not None:
                yield entry
