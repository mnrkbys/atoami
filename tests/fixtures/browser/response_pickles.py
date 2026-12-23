# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""``HttpResponseInfo`` pickles for tests/test_browser_cache_response.py (docs/design/14-quality-and-ops.md 14.27).

They are written from ``net/http/http_response_info.cc`` and ``base/pickle.cc`` (commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``): a
4-byte payload size, then each value padded to four bytes. They share no code with the reader under test; every value is made up.
"""

from __future__ import annotations

import struct

VERSION = 3
HAS_CERT, HAS_SECURITY_BITS, HAS_CERT_STATUS, HAS_VARY = 1 << 8, 1 << 9, 1 << 10, 1 << 11
TRUNCATED, WAS_SPDY, WAS_ALPN = 1 << 12, 1 << 13, 1 << 14
HAS_SSL_STATUS, HAS_ALPN, HAS_CONNECTION_INFO, HAS_SCTS = 1 << 16, 1 << 17, 1 << 18, 1 << 20
HAS_KEY_EXCHANGE, HAS_STALENESS, HAS_PEER_SIGNATURE, HAS_DNS_ALIASES = 1 << 22, 1 << 24, 1 << 25, 1 << 27
BROWSER_RUN_ID, HAS_EXTRA = 1 << 30, 1 << 31
EXTRA_PROXY, EXTRA_ORIGINAL, EXTRA_ENCODED, EXTRA_ZSTD = 1 << 1, 1 << 2, 1 << 3, 1 << 4
REQUESTED, RESPONDED, ORIGINAL = 13363303391354559, 13363303391999999, 13363303300000000


class Pickle:
    """A ``base::Pickle`` being written."""

    def __init__(self) -> None:
        self.payload = bytearray()

    def _pad(self, raw: bytes) -> Pickle:
        self.payload += raw + b"\0" * (-len(raw) % 4)
        return self

    def int(self, value: int) -> Pickle:
        return self._pad(struct.pack("<I", value & 0xFFFFFFFF))

    def uint32(self, value: int) -> Pickle:
        return self._pad(struct.pack("<I", value))

    def uint16(self, value: int) -> Pickle:
        return self._pad(struct.pack("<H", value))

    def int64(self, value: int) -> Pickle:
        return self._pad(struct.pack("<q", value))

    def string(self, value: bytes | str) -> Pickle:
        raw = value.encode() if isinstance(value, str) else value
        return self.int(len(raw))._pad(raw)  # noqa: SLF001 -- the same module's builder

    def bytes(self, raw: bytes) -> Pickle:
        return self._pad(raw)

    def build(self) -> bytes:
        return struct.pack("<I", len(self.payload)) + bytes(self.payload)


def headers(status: str = "HTTP/1.1 200 OK", *lines: str) -> bytes:
    """The raw headers: the lines separated by NUL and ended by two NULs, as ``HttpResponseHeaders`` keeps them."""
    return ("\0".join([status, *lines]) + "\0\0").encode()
