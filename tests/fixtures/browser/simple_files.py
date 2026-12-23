# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic Chromium simple-format caches for tests/test_browser_simple_cache.py (docs/design/14-quality-and-ops.md 14.27).

The files are written as ``net/disk_cache/simple/simple_entry_format.h`` and ``simple_index_file.cc`` (commit
``c395e00902199ca565d42f97edfb8fd7dfc41dd6``) lay them out: ``<hash>_0`` (header, key, stream 1, end, stream 0, [key SHA-256], end), ``<hash>_1``
(header, key, stream 2, end), ``_s``, the ``index`` that only holds the magic number and ``index-dir/the-real-index``, a pickle. Nothing
here shares code with the reader under test, and every key and body is made up.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

ENTRY_MAGIC, EOF_MAGIC, INDEX_MAGIC = 0xFCFB6D1BA7725C30, 0xF4FA6F45970D41D8, 0x656E74657220796F
KEY_HASH = 0xAABBCCDD
FLAG_HAS_KEY_SHA256 = 2


def name(entry_hash: int, suffix: str = "0") -> str:
    return f"{entry_hash:016x}_{suffix}"


def _eof(flags: int, size: int, magic: int = EOF_MAGIC) -> bytes:
    return struct.pack("<QIIII", magic, flags, 0, size, 0)


def _header(key: bytes, magic: int = ENTRY_MAGIC, version: int = 5) -> bytes:
    return struct.pack("<QIIII", magic, version, len(key), KEY_HASH, 0) + key


def entry_file(
    key: bytes,
    stream0: bytes,
    stream1: bytes = b"",
    *,
    key_sha256: bool = False,
    magic: int = ENTRY_MAGIC,
    version: int = 5,
    eof_magic: int = EOF_MAGIC,
) -> bytes:
    """A ``<hash>_0`` file."""
    flags = FLAG_HAS_KEY_SHA256 if key_sha256 else 0
    return (
        _header(key, magic, version)
        + stream1
        + _eof(0, len(stream1), eof_magic)
        + stream0
        + (b"\x11" * 32 if key_sha256 else b"")
        + _eof(flags, len(stream0), eof_magic)
    )


def companion_file(key: bytes, stream2: bytes) -> bytes:
    """A ``<hash>_1`` file."""
    return _header(key) + stream2 + _eof(0, len(stream2))


def index_file(times: dict[int, int], *, version: int = 8, magic: int = INDEX_MAGIC) -> bytes:
    """``index-dir/the-real-index``: a pickle of the metadata and, per entry, its hash, time (or prefetch size) and packed size."""
    payload = struct.pack("<QIQQI", magic, version, len(times), 0, 0)
    payload += b"".join(struct.pack("<QqQ", entry_hash, time, 0) for entry_hash, time in times.items())
    return struct.pack("<II", len(payload), 0) + payload


def write(directory: Path, files: dict[str, bytes], *, index: bytes | None = None, real_index: bytes | None = None) -> Path:
    """The cache directory: its files, the ``index`` (the magic number by default) and, when given, the real index."""
    directory.mkdir(parents=True, exist_ok=True)
    for file_name, data in files.items():
        (directory / file_name).write_bytes(data)
    (directory / "index").write_bytes(index if index is not None else struct.pack("<QII", ENTRY_MAGIC, 9, 0))
    if real_index is not None:
        (directory / "index-dir").mkdir(exist_ok=True)
        (directory / "index-dir" / "the-real-index").write_bytes(real_index)
    return directory
