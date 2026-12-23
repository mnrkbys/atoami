# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A small reader for the protocol buffers Chromium stores in LevelDB (ADR-0098).

A message is a run of fields, each a number and a wire type (varint, 64-bit, length-delimited or 32-bit) and its value. The caller
names the fields it knows and the wire type each is written in; every other number is kept apart as an unknown field. No ``.proto``
is compiled in, no field is required, and a repeated field is a list: what is readable is kept.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのService Worker」.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from atoami.runners.browser import leveldb

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

VARINT, FIXED64, LENGTH_DELIMITED, FIXED32 = 0, 1, 2, 5
_UINT64_MASK = (1 << 64) - 1
_MAX_TAG = (1 << 32) - 1  # a tag is 32 bits: the field number (1 to 2**29 - 1) and three bits of wire type
_SIGNED_LIMIT = 1 << 63
_FIXED_SIZE = {FIXED64: 8, FIXED32: 4}


@dataclass(slots=True)
class Message:
    """The fields of one message: the known ones by number, and the unknown ones as the values they hold."""

    #: Known field number to its values, in the order written (a varint is a number, anything else its bytes).
    fields: dict[int, list[int | bytes]] = field(default_factory=dict)
    #: Unknown field number to its values: a varint as a number, anything else as lowercase hexadecimal.
    unknown: dict[int, list[int | str]] = field(default_factory=dict)
    #: The numbers of the known fields in the order they were written (one entry per occurrence), for a ``oneof``.
    order: list[int] = field(default_factory=list)

    def resolve_oneof(self, members: Sequence[int]) -> None:
        """Keep only the member of a ``oneof`` that was written last, and of it only the occurrences since it was selected.

        Writing another member of the group clears the one before it, so a message of the first that came before is gone
        and a later one of the same member merges only with the ones that followed the last switch.
        """
        seen = dict.fromkeys(members, 0)
        current: int | None = None
        kept: list[int | bytes] = []
        for number in self.order:
            if number not in seen:
                continue
            index, seen[number] = seen[number], seen[number] + 1
            if number != current:
                current, kept = number, []
            kept.append(self.fields[number][index])
        for number in members:
            self.fields.pop(number, None)
        if current is not None:
            self.fields[current] = kept

    def number(self, number: int) -> int | None:
        """The last value of a varint field, None when it is not written."""
        value = self.last(number)
        return value if isinstance(value, int) else None

    def payload(self, number: int) -> bytes | None:
        """The last value of a length-delimited, 64-bit or 32-bit field, None when it is not written."""
        value = self.last(number)
        return value if isinstance(value, bytes) else None

    def numbers(self, number: int) -> list[int]:
        return [value for value in self.all(number) if isinstance(value, int)]

    def payloads(self, number: int) -> list[bytes]:
        return [value for value in self.all(number) if isinstance(value, bytes)]

    def last(self, number: int) -> int | bytes | None:
        """The value a singular field has when it is written more than once: the last one."""
        values = self.fields.get(number)
        return values[-1] if values else None

    def all(self, number: int) -> list[int | bytes]:
        return self.fields.get(number, [])


def signed(number: int) -> int:
    """A varint read as a signed 64-bit integer (``int64``, ``int32`` and enums are written sign-extended)."""
    return number - (1 << 64) if number >= _SIGNED_LIMIT else number


def parse(data: bytes, known: Mapping[int, int | frozenset[int]], oneofs: Sequence[Sequence[int]] = ()) -> Message | None:
    """The fields of ``data``; ``known`` maps a field number to the wire type it is written in (a set of them for a field that
    may be written in more than one, as a repeated number is packed or not).

    None when the bytes are not a message: a field cut off, a field number of 0 or beyond 2**29 - 1, a wire type of a group or one that is not defined, or a known field
    written in another wire type than the one it has.
    """
    message = Message()
    position = 0
    while position < len(data):
        tag = leveldb.varint(data, position)
        if tag is None or tag[0] > _MAX_TAG:
            return None
        number, wire = tag[0] >> 3, tag[0] & 7
        read = _value(data, tag[1], wire)
        if read is None or number == 0:
            return None
        value, position = read
        if number in known:
            expected = known[number]
            if wire not in (expected if isinstance(expected, frozenset) else {expected}):
                return None
            message.fields.setdefault(number, []).append(value)
            message.order.append(number)
        else:
            message.unknown.setdefault(number, []).append(value if isinstance(value, int) else value.hex())
    for members in oneofs:
        message.resolve_oneof(members)
    return message


def _value(data: bytes, position: int, wire: int) -> tuple[int | bytes, int] | None:
    if wire == VARINT:
        found = leveldb.varint(data, position)
        return None if found is None else (found[0] & _UINT64_MASK, found[1])
    if wire == LENGTH_DELIMITED:
        length = leveldb.varint(data, position)
        if length is None or length[1] + length[0] > len(data):
            return None
        return data[length[1] : length[1] + length[0]], length[1] + length[0]
    if wire in _FIXED_SIZE:
        end = position + _FIXED_SIZE[wire]
        return (data[position:end], end) if end <= len(data) else None
    return None


# ----------------------------------------------------------------------
# What every reader of a message needs
# ----------------------------------------------------------------------


class Unreadable(Exception):  # noqa: N818 -- the value is not a message the reader takes
    """A message that is well-formed on the wire but not what the reader can take (a string that is not UTF-8, a number too large)."""


def utf8(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def text(raw: bytes) -> str:
    """A protocol buffer ``string``, which is UTF-8; anything else makes the value unreadable."""
    decoded = utf8(raw)
    if decoded is None:
        raise Unreadable
    return decoded


def integer(number: int | None) -> int | None:
    """A number a column of INTEGER holds; one it cannot hold makes the value unreadable."""
    if number is not None and number >= _SIGNED_LIMIT:
        raise Unreadable
    return number


def present(**values: object) -> dict[str, object]:
    """The members that are written (not None)."""
    return {name: value for name, value in values.items() if value is not None}


def merged(message: Message, number: int) -> bytes | None:
    """The embedded message of a field written more than once: the occurrences are one message, concatenated (the wire merge)."""
    payloads = message.payloads(number)
    return b"".join(payloads) if payloads else None


class Unknowns:
    """The unknown fields of every message read, by the path of field numbers that leads to it (``12.99`` is field 99 inside 12)."""

    def __init__(self) -> None:
        self.found: dict[str, list[int | str]] = {}

    def add(self, message: Message, path: str = "") -> None:
        for number, values in message.unknown.items():
            self.found.setdefault(f"{path}{number}", []).extend(values)

    def nested(self, raw: bytes, known: Mapping[int, int | frozenset[int]], path: str) -> Message:
        """Parse an embedded message, keeping its unknown fields under ``path``; unreadable bytes raise ``Unreadable``."""
        message = parse(raw, known)
        if message is None:
            raise Unreadable
        self.add(message, path)
        return message

    def as_details(self) -> dict[str, list[int | str]]:
        return dict(sorted(self.found.items(), key=lambda item: [int(part) for part in item[0].split(".")]))
