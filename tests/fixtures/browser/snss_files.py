# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic Chromium session files (SNSS) for tests/test_browser_snss.py (docs/design/14-quality-and-ops.md 14.27).

The files are written the way Chromium writes them (``components/sessions/core/``, ``base/pickle.cc``): an 8-byte header, then
commands of a 16-bit size, an 8-bit id and a payload that is a C struct or a ``base::Pickle``. Every value is made up here.
"""

from __future__ import annotations

import struct

#: A WebKit microsecond time, 2024-06-19T20:43:11.354559Z.
TIME = 13363303391354559
SESSION_ID = 17


class Pickle:
    """A ``base::Pickle``: a 32-bit payload size, then values each padded to 4 bytes."""

    def __init__(self) -> None:
        self.body = bytearray()

    def _pad(self) -> None:
        self.body += b"\0" * (-len(self.body) % 4)

    def int32(self, value: int) -> Pickle:
        self.body += struct.pack("<i", value)
        return self

    def uint32(self, value: int) -> Pickle:
        self.body += struct.pack("<I", value)
        return self

    def int64(self, value: int) -> Pickle:
        self.body += struct.pack("<q", value)
        return self

    def uint64(self, value: int) -> Pickle:
        self.body += struct.pack("<Q", value)
        return self

    def double(self, value: float) -> Pickle:
        self.body += struct.pack("<d", value)
        return self

    def boolean(self, value: bool) -> Pickle:  # noqa: FBT001
        self.body += struct.pack("<B", int(value))
        self._pad()
        return self

    def string(self, value: str | bytes) -> Pickle:
        raw = value.encode() if isinstance(value, str) else value
        self.body += struct.pack("<i", len(raw)) + raw
        self._pad()
        return self

    def string16(self, value: str | bytes) -> Pickle:
        raw = value.encode("utf-16-le") if isinstance(value, str) else value
        self.body += struct.pack("<i", len(raw) // 2) + raw
        self._pad()
        return self

    def token(self, high: int, low: int) -> Pickle:
        return self.uint64(high).uint64(low)

    def bytes(self) -> bytes:
        return struct.pack("<I", len(self.body)) + bytes(self.body)


def command(command_id: int, payload: bytes | Pickle = b"") -> bytes:
    """One command: the size covers the id byte and the payload."""
    raw = payload.bytes() if isinstance(payload, Pickle) else payload
    return struct.pack("<HB", len(raw) + 1, command_id) + raw


def marker() -> bytes:
    return command(255)


def snss(*commands: bytes, version: int = 3) -> bytes:
    return b"SNSS" + struct.pack("<i", version) + b"".join(commands)


NAVIGATION_STAGES = (
    "transition",
    "type_mask",
    "referrer_url",
    "obsolete_referrer_policy",
    "original_request_url",
    "is_overriding_user_agent",
    "navigation_time",
    "search_terms",
    "http_status_code",
    "referrer_policy",
    "extended_info",
    "task_id",
    "parent_task_id",
    "root_task_id",
    "children_task_ids",
)


def navigation_pickle(  # noqa: PLR0913
    tab_id: int = SESSION_ID,
    index: int = 0,
    url: str | bytes = "https://example.test/a",
    title: str | bytes = "Title A",
    *,
    last: str = "children_task_ids",
    page_state: bytes = b"\x01\x02\xff",
    children: tuple[int, ...] = (),
    extended: tuple[tuple[str, str], ...] = (("k", "v"),),
    time: int = TIME,
    search_terms: str | bytes = "",
) -> Pickle:
    """A navigation pickle (SerializedNavigationEntry::WriteToPickle) that ends after the value named by ``last``.

    ``last`` is one of ``NAVIGATION_STAGES``; the pickles of an older Chromium end earlier.
    """
    pickle = Pickle().int32(tab_id).int32(index).string(url).string16(title).string(page_state).int32(0x08000001)
    values = {
        "type_mask": lambda: pickle.int32(1),
        "referrer_url": lambda: pickle.string("https://example.test/ref"),
        "obsolete_referrer_policy": lambda: pickle.int32(2),
        "original_request_url": lambda: pickle.string("https://example.test/orig"),
        "is_overriding_user_agent": lambda: pickle.boolean(value=True),
        "navigation_time": lambda: pickle.int64(time),
        "search_terms": lambda: pickle.string16(search_terms),
        "http_status_code": lambda: pickle.int32(200),
        "referrer_policy": lambda: pickle.int32(3),
        "extended_info": lambda: _extended(pickle, extended),
        "task_id": lambda: pickle.int64(5),
        "parent_task_id": lambda: pickle.int64(4),
        "root_task_id": lambda: pickle.int64(3),
        "children_task_ids": lambda: _children(pickle, children),
    }
    for stage in NAVIGATION_STAGES[1:]:
        if last == NAVIGATION_STAGES[NAVIGATION_STAGES.index(stage) - 1]:
            break
        values[stage]()
    return pickle


def _extended(pickle: Pickle, extended: tuple[tuple[str, str], ...]) -> None:
    pickle.int32(len(extended))
    for key, value in extended:
        pickle.string(key).string(value)


def _children(pickle: Pickle, children: tuple[int, ...]) -> None:
    pickle.int32(len(children))
    for child in children:
        pickle.int64(child)


def closed(command_id: int, ident: int, close_time: int = TIME) -> bytes:
    """ClosedPayload { int id; int64 close_time } (16 bytes, 4 of padding)."""
    return command(command_id, struct.pack("<i4xq", ident, close_time))


def id_and_index(command_id: int, ident: int, index: int) -> bytes:
    return command(command_id, struct.pack("<ii", ident, index))
