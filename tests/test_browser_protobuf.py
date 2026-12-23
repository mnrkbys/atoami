# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The protocol buffer reader of the browser runners (BRW-025, BRW-026; docs/design/14-quality-and-ops.md 14.27)."""

from __future__ import annotations

import pytest

from atoami.runners.browser import protobuf as pb
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import protobuf_messages as msg

KNOWN = {1: pb.VARINT, 2: pb.LENGTH_DELIMITED, 3: pb.FIXED64, 4: pb.FIXED32}


def test_the_four_wire_types_are_read_and_a_repeated_field_is_a_list() -> None:
    data = msg.varint_field(1, 300) + msg.bytes_field(2, b"abc") + msg.fixed64_field(3, b"12345678") + msg.fixed32_field(4, b"wxyz")
    data += msg.varint_field(1, 7)

    message = pb.parse(data, KNOWN)

    assert message is not None
    assert message.fields == {1: [300, 7], 2: [b"abc"], 3: [b"12345678"], 4: [b"wxyz"]}
    assert (message.last(1), message.last(5), message.all(2)) == (7, None, [b"abc"])
    assert message.unknown == {}


def test_a_field_that_is_not_known_is_kept_as_a_number_or_hexadecimal() -> None:
    data = msg.varint_field(9, 5) + msg.bytes_field(10, b"\x01\xff") + msg.fixed32_field(11, b"\x00\x00\x00\x01") + msg.fixed64_field(12, b"\x01" * 8)
    data += msg.varint_field(9, 6)

    message = pb.parse(data, KNOWN)

    assert message is not None
    assert message.fields == {}
    assert message.unknown == {9: [5, 6], 10: ["01ff"], 11: ["00000001"], 12: ["0101010101010101"]}


def test_a_varint_of_ten_bytes_is_a_negative_number_that_signed_reads_back() -> None:
    message = pb.parse(msg.varint_field(1, (1 << 64) - 1), KNOWN)

    assert message is not None
    assert (message.last(1), pb.signed(message.last(1)) if isinstance(message.last(1), int) else None) == ((1 << 64) - 1, -1)


@pytest.mark.parametrize(
    "data",
    [
        b"\x08",  # a tag with no value
        b"\x08\x80",  # a varint that is cut off
        b"\x12\x05ab",  # a length past the end
        b"\x19abc",  # a 64-bit field with too few bytes
        b"\x25ab",  # a 32-bit field with too few bytes
        msg.tag(1, 3) + b"\x00",  # a start-group wire type
        msg.tag(1, 4),  # an end-group wire type
        msg.tag(1, 6) + b"\x00",  # a wire type that is not defined
        msg.bytes_field(1, b"x"),  # a known varint field written as length-delimited
        msg.varint_field(2, 1),  # a known length-delimited field written as a varint
        b"\x00\x01",  # field number 0
        msg.varint_field(2**29, 1),  # a field number beyond the 29 bits a tag has
        msg.varint_field(2**60, 1),
        msg.varint_field(1, 5) + msg.varint_field(2**29, 1),  # a bad tag after a valid known field
        ldb.varint(1 << 3 | 0) + b"\xff" * 11,  # a varint longer than ten bytes
    ],
)
def test_bytes_that_are_not_a_message_are_none(data: bytes) -> None:
    assert pb.parse(data, KNOWN) is None


def test_an_empty_message_has_no_fields() -> None:
    message = pb.parse(b"", KNOWN)

    assert message is not None
    assert (message.fields, message.unknown) == ({}, {})


def test_the_largest_field_number_is_a_field_like_any_other() -> None:
    message = pb.parse(msg.varint_field(2**29 - 1, 4), KNOWN)

    assert message is not None
    assert message.unknown == {2**29 - 1: [4]}


def test_a_field_that_may_be_written_in_two_wire_types_takes_either_and_no_other() -> None:
    known = {1: frozenset({pb.VARINT, pb.LENGTH_DELIMITED})}

    message = pb.parse(msg.varint_field(1, 5) + msg.bytes_field(1, b"\x06\x07"), known)

    assert message is not None
    assert message.fields == {1: [5, b"\x06\x07"]}
    assert pb.parse(msg.fixed32_field(1, b"abcd"), known) is None
