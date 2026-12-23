# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Protocol buffer messages for tests/test_browser_protobuf.py and the Service Worker and notification tests.

They are written from the wire format (a tag is the field number shifted left three bits with the wire type, then the value) and
share no code with the reader under test.
"""

from __future__ import annotations

from tests.fixtures.browser.leveldb_files import varint


def tag(number: int, wire: int) -> bytes:
    return varint(number << 3 | wire)


def varint_field(number: int, value: int) -> bytes:
    return tag(number, 0) + varint(value)


def bytes_field(number: int, value: bytes) -> bytes:
    return tag(number, 2) + varint(len(value)) + value


def string_field(number: int, text: str) -> bytes:
    return bytes_field(number, text.encode("utf-8"))


def fixed64_field(number: int, value: bytes) -> bytes:
    return tag(number, 1) + value


def fixed32_field(number: int, value: bytes) -> bytes:
    return tag(number, 5) + value
