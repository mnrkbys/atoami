# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic Firefox ``cache2`` files for tests/test_browser_firefox_cache.py (docs/design/14-quality-and-ops.md 14.27).

The files are written as ``netwerk/cache2/CacheFileMetadata.h`` and ``.cpp`` (mozilla-firefox/firefox commit
``89415c1695a2dce8bac4ede24d1e095ec49a725d``) lay them out: the data, the metadata (a hash, the hashes of the 256 KiB chunks, the header,
the key and the ``name\\0value\\0`` elements) and the trailer. They share no code with the reader under test; every key and body is made up.
"""

from __future__ import annotations

import hashlib
import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

CHUNK = 256 * 1024


def elements(**pairs: bytes | str) -> bytes:
    return b"".join(name.encode() + b"\0" + (value if isinstance(value, bytes) else value.encode()) + b"\0" for name, value in pairs.items())


def entry_file(
    key: bytes,
    data: bytes = b"",
    body_elements: bytes = b"",
    *,
    version: int = 4,
    fetch_count: int = 3,
    last_fetched: int = 1_718_829_791,
    last_modified: int = 1_718_829_000,
    frecency: int = 77,
    expiration: int = 1_718_900_000,
    flags: int = 0,
    encrypted: bool = False,
) -> bytes:
    """An entry file: the data, the metadata of the ``version`` and its trailer (two words from version 4, one before)."""
    chunks = -(-len(data) // CHUNK)
    header = [version, fetch_count, last_fetched, last_modified, frecency, expiration, len(key)] + ([flags] if version > 1 else [])
    metadata = struct.pack(">I", 0) + b"\0\0" * chunks + struct.pack(f">{len(header)}I", *header) + key + b"\0" + body_elements
    offset = len(data) | (0x80000000 if encrypted else 0)
    trailer = struct.pack(">II", 4, offset) if version >= 4 else struct.pack(">I", offset)  # noqa: PLR2004
    return data + metadata + trailer


def write(directory: Path, name: str, content: bytes) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def hash_name(key: bytes) -> str:
    """The name of the entry file of a key: its SHA-1 in capital hexadecimal."""
    return hashlib.sha1(key).hexdigest().upper()  # noqa: S324 -- the cache names its files so


# ----------------------------------------------------------------------
# The index
# ----------------------------------------------------------------------

REMOVED, DIRTY, FRESH = 0x20000000, 0x10000000, 0x08000000


def record(
    key: bytes, *, frecency: int = 5, last_fetched: int = 1_718_900_000, fetch_count: int = 9, content_type: int = 2, flags: int = 0x80000010
) -> bytes:
    """An index record: the key's SHA-1, frecency, the hash of the origin attributes, last fetched, fetch count, content type and flags."""
    return hashlib.sha1(key).digest() + struct.pack(">IQIIBI", frecency, 0, last_fetched, fetch_count, content_type, flags)  # noqa: S324


def index_file(*records: bytes, version: int = 0x0D, dirty: int = 0, encrypted: int = 0) -> bytes:
    """The index: the header (version, time, dirty flag, amount written, encryption flag), the records and a hash."""
    return struct.pack(">IIIII", version, 1_718_900_000, dirty, 7, encrypted) + b"".join(records) + b"\0\0\0\0"


def journal_file(*records: bytes) -> bytes:
    return b"".join(records) + b"\0\0\0\0"
