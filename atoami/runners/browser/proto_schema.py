# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Protobuf messages read by a schema: ``{field number: (name, kind)}`` into a dictionary by field name (ADR-0100, ADR-0123, ADR-0125).

A kind is one of the strings below, a nested schema (an embedded message, merged when written twice) or ``("repeat", schema)`` (a repeated
message, each occurrence its own). The entry numbered 0 of a schema names a ``oneof``: ``("oneof", (numbers...))``.

======== ====================================================
number   a varint, signed 64-bit
bool     a varint, true when not 0
string   UTF-8 text
hex      bytes as lowercase hexadecimal
strings  a repeated string
numbers  a repeated varint, each written alone or packed
hexmessage / hexmessages  an embedded message (or each of a repeated one) kept as hexadecimal
fixed32 / fixed64  a fixed-size number
skip     a field that is read but not reported
======== ====================================================
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.runners.browser import leveldb
from atoami.runners.browser import protobuf as pb

if TYPE_CHECKING:
    from collections.abc import Callable

Schema = dict[int, tuple[str, Any]]
_PACKABLE = frozenset({pb.VARINT, pb.LENGTH_DELIMITED})
_UINT64_MASK = (1 << 64) - 1

_NUMBER_KINDS = frozenset({"number", "bool"})
_REPEATED_TEXT: dict[str, Callable[[bytes], str]] = {"strings": pb.text, "hexmessages": bytes.hex}


def _wire(kind: Any) -> int | frozenset[int]:  # noqa: ANN401 -- a kind is a string, a schema or a pair
    if kind in ("numbers", "unsigneds"):
        return _PACKABLE
    if kind == "fixed32":
        return pb.FIXED32
    if kind == "fixed64":
        return pb.FIXED64
    return pb.VARINT if isinstance(kind, str) and kind in _NUMBER_KINDS else pb.LENGTH_DELIMITED


def _known(schema: Schema) -> dict[int, int | frozenset[int]]:
    return {number: _wire(kind) for number, (_, kind) in schema.items() if number}


def parse_message(raw: bytes, schema: Schema) -> pb.Message | None:
    """``raw`` as a message of ``schema``, with the schema's ``oneof`` (the entry numbered 0) resolved."""
    group = schema.get(0)
    return pb.parse(raw, _known(schema), [group[1]] if group else [])


def _numbers(message: pb.Message, number: int, *, signed: bool = True) -> list[int]:
    """The numbers of a repeated field in the order written, each one written alone or in a packed run."""
    found: list[int] = []
    for value in message.all(number):
        if isinstance(value, int):
            found.append(pb.signed(value) if signed else value)
            continue
        position = 0
        while position < len(value):
            parsed = leveldb.varint(value, position)
            if parsed is None:
                raise pb.Unreadable  # a packed run that is cut off
            found.append(pb.signed(parsed[0] & _UINT64_MASK) if signed else parsed[0] & _UINT64_MASK)
            position = parsed[1]
    return found


def _scalar(message: pb.Message, number: int, kind: str) -> object:
    """A field that is not an embedded message: written once (the last one counts) or a list."""
    if kind in ("numbers", "unsigneds"):
        return _numbers(message, number, signed=kind == "numbers")
    if kind in _REPEATED_TEXT:  # a repeated string, or a repeated message kept as hexadecimal: each occurrence is its own
        return [_REPEATED_TEXT[kind](raw) for raw in message.payloads(number)]
    if kind == "hexmessage":  # an embedded message kept as hexadecimal still merges when written twice
        merged = pb.merged(message, number)
        return None if merged is None else merged.hex()
    raw, count = message.payload(number), message.number(number)
    if kind in _NUMBER_KINDS:
        return None if count is None else (bool(count) if kind == "bool" else pb.signed(count))
    if raw is None:
        return None
    readers: dict[str, Callable[[], object]] = {
        "hex": raw.hex,
        "fixed32": lambda: int.from_bytes(raw, "little"),
        "fixed64": lambda: int.from_bytes(raw, "little"),
        "string": lambda: pb.text(raw),
    }
    return readers[kind]()


def _field(message: pb.Message, number: int, kind: Any, unknowns: pb.Unknowns, path: str) -> object:  # noqa: ANN401 -- a kind is a string, a schema or a pair
    if isinstance(kind, str):
        return _scalar(message, number, kind)
    if isinstance(kind, tuple):  # a repeated message: each occurrence is its own
        return [decode_message(raw, kind[1], unknowns, path) for raw in message.payloads(number)]
    payload = pb.merged(message, number)  # an embedded message written twice is one message
    return None if payload is None else decode_message(payload, kind, unknowns, path)


def decode_message(raw: bytes, schema: Schema, unknowns: pb.Unknowns, path: str) -> dict[str, object]:
    message = parse_message(raw, schema)
    if message is None:
        raise pb.Unreadable
    unknowns.add(message, path)
    return decode(message, schema, unknowns, path)


def decode(message: pb.Message, schema: Schema, unknowns: pb.Unknowns, path: str) -> dict[str, object]:
    """The fields of ``message`` that are written, by name; ``skip`` fields and a message's nested ones are decoded under ``path``."""
    decoded: dict[str, object] = {}
    for number, (name, kind) in schema.items():
        if not number or kind == "skip" or number not in message.fields:
            continue
        value = _field(message, number, kind, unknowns, f"{path}{number}.")
        if value is not None:
            decoded[name] = value
    return decoded
