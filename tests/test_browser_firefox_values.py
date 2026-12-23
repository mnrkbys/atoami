# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Firefox's IndexedDB values: Snappy and the structured clone read into JSON (BRW-033; docs/design/14-quality-and-ops.md 14.27).

The clones are written word by word in tests/fixtures/browser/firefox_idb_files.py; nothing is shared with the reader under test.
"""

from __future__ import annotations

import struct
from typing import Any

import pytest

from atoami.runners.browser.firefox_values import decode_value, expand_framed, expand_raw
from atoami.runners.browser.v8_values import Unparsed
from tests.fixtures.browser import firefox_idb_files as fi

HOLE = {"$type": "hole"}


def read(*words: bytes, files: int = 0, scope: int = 2) -> Any:  # noqa: ANN401 -- the tests index into whatever the JSON is
    return decode_value(fi.clone(*words, scope=scope), files)


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ([fi.pair(fi.NULL_TAG)], None),
        ([fi.pair(fi.UNDEFINED_TAG)], {"$type": "undefined"}),
        ([fi.pair(fi.BOOLEAN_TAG, 1)], True),
        ([fi.pair(fi.BOOLEAN_TAG, 0)], False),
        ([fi.i32(7)], 7),
        ([fi.i32(-7)], -7),
        ([fi.clone_double(1.5)], 1.5),
        ([fi.clone_double(3.0)], 3),
        ([fi.clone_double(-0.0)], 0),
        ([fi.clone_double(float("nan"))], {"$type": "number", "value": "NaN"}),
        ([fi.clone_double(float("-inf"))], {"$type": "number", "value": "-Infinity"}),
        ([fi.clone_double(2.0**60)], 2.0**60),
        ([fi.clone_string("abc")], "abc"),
        ([fi.clone_string("")], ""),
        ([fi.clone_string("é")], "é"),
        ([fi.clone_string("日本語")], "日本語"),
        ([fi.clone_string("a\ud800b")], "a\ud800b"),
        ([fi.pair(fi.BIGINT_TAG, 1) + struct.pack("<Q", 5)], {"$type": "bigint", "value": "5"}),
        ([fi.pair(fi.BIGINT_TAG, (1 << 31) | 2) + struct.pack("<QQ", 0, 1)], {"$type": "bigint", "value": str(-(1 << 64))}),
        ([fi.pair(fi.BIGINT_TAG, 0)], {"$type": "bigint", "value": "0"}),
        ([fi.pair(fi.BOOLEAN_OBJECT_TAG, 1)], {"$type": "Boolean", "value": True}),
        ([fi.pair(fi.STRING_OBJECT_TAG, (1 << 31) | 2) + fi.padded(b"hi")], {"$type": "String", "value": "hi"}),
        ([fi.pair(fi.NUMBER_OBJECT_TAG) + fi.clone_double(2.5)], {"$type": "Number", "value": 2.5}),
        ([fi.pair(fi.BIGINT_OBJECT_TAG, 1) + struct.pack("<Q", 9)], {"$type": "BigInt", "value": "9"}),
        ([fi.clone_date(1_700_000_000_123)], {"$type": "date", "value": "2023-11-14T22:13:20.123Z"}),
        ([fi.clone_date(float("nan"))], {"$type": "date", "value": None}),
        ([fi.clone_date(-86_400_000)], {"$type": "date", "value": "1969-12-31T00:00:00.000Z"}),
    ],
)
def test_the_values_that_are_not_objects_are_read_as_javascript_reads_them(words: list[bytes], expected: object) -> None:
    assert read(*words) == expected


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        (0x01, 0x02),
        (0x02, 0x01),
        (0x03, 0x03),
        (0x04, 0x04),
        (0x08, 0x08),
        (0x10, 0x10),
        (0x20, 0x20),
        (0x40, 0x80),
        (0x80, 0x100),
        (0x4F, 0x8F),
        (0, 0),
    ],
)
def test_the_flags_of_a_regular_expression_become_the_bits_of_v8(flags: int, expected: int) -> None:
    value = read(fi.pair(fi.REGEXP_TAG, flags), fi.clone_string("a+b"))

    assert value == {"$type": "regexp", "pattern": "a+b", "flags": expected}


@pytest.mark.parametrize(
    "words",
    [
        [fi.pair(fi.REGEXP_TAG, 0x90), fi.clone_string("x")],  # /u and /v together
        [fi.pair(fi.REGEXP_TAG, 0), fi.i32(1)],  # the source is not a string
        [fi.clone_date(1.5)],  # not a time value
        [fi.clone_date(float("inf"))],
        [fi.clone_date(8.64e15 + 1)],
        [fi.pair(fi.UNDEFINED_TAG + 100)],  # a tag nobody defined
        [fi.pair(fi.END_OF_KEYS_TAG)],
        [fi.pair(fi.BACK_REFERENCE_TAG, 0)],
        [fi.pair(fi.STRING_TAG, (1 << 31) | 5) + b"ab"],  # cut off
        [fi.pair(fi.STRING_TAG, (1 << 30) | 3)],  # a pointer to a buffer
        [fi.pair(fi.NULL_TAG), fi.pair(fi.NULL_TAG)],  # data after the value
        [fi.pair(0xFFFF0000 + 27)],  # SharedArrayBuffer
    ],
)
def test_a_value_that_javascript_would_not_read_is_unparsed(words: list[bytes]) -> None:
    with pytest.raises(Unparsed):
        read(*words)


@pytest.mark.parametrize("scope", [1, 4, 9])
def test_a_scope_that_indexeddb_does_not_store_is_unparsed(scope: int) -> None:
    with pytest.raises(Unparsed):
        read(fi.pair(fi.NULL_TAG), scope=scope)


@pytest.mark.parametrize("scope", [0, 2, 3])
def test_the_scopes_that_firefox_wrote_are_read(scope: int) -> None:
    assert read(fi.pair(fi.NULL_TAG), scope=scope) is None


def test_a_clone_without_a_header_is_read() -> None:
    assert decode_value(fi.pair(fi.INT32_TAG, 3), 0) == 3


def test_an_empty_input_and_a_truncated_header_are_unparsed() -> None:
    for data in (b"", b"\x00\x00\x00"):
        with pytest.raises(Unparsed):
            decode_value(data, 0)


# ----------------------------------------------------------------------
# Containers
# ----------------------------------------------------------------------


def test_an_object_keeps_its_properties_in_the_order_written_and_numbers_become_decimal_keys() -> None:
    value = read(fi.obj(fi.clone_string("b"), fi.i32(1), fi.i32(7), fi.clone_string("x"), fi.clone_string("a"), fi.clone_string("y")))

    assert list(value.items()) == [("b", 1), ("7", "x"), ("a", "y")]


def test_a_property_written_twice_keeps_the_last_value() -> None:
    value = read(fi.obj(fi.clone_string("a"), fi.i32(1), fi.clone_string("a"), fi.i32(2)))

    assert value == {"a": 2}


def test_a_null_key_ends_an_object_as_old_data_did() -> None:
    value = read(fi.pair(fi.OBJECT_TAG), fi.clone_string("a"), fi.i32(1), fi.pair(fi.NULL_TAG))

    assert value == {"a": 1}


def test_an_object_with_a_property_named_type_or_ref_is_wrapped() -> None:
    assert read(fi.obj(fi.clone_string("$type"), fi.i32(1))) == {"$type": "object", "properties": {"$type": 1}}
    assert read(fi.obj(fi.clone_string("$ref"), fi.i32(1))) == {"$type": "object", "properties": {"$ref": 1}}


@pytest.mark.parametrize("key", [fi.pair(fi.NULL_TAG + 1), fi.pair(fi.BOOLEAN_TAG, 1), fi.clone_double(1.5), fi.clone_date(0)])
def test_a_key_that_is_neither_a_string_nor_an_integer_is_unparsed(key: bytes) -> None:
    with pytest.raises(Unparsed):
        read(fi.obj(key, fi.i32(1)))


def test_a_number_that_is_an_int32_is_a_key_as_javascript_makes_it() -> None:
    assert read(fi.obj(fi.clone_double(5.0), fi.i32(1))) == {"5": 1}


def test_a_dense_array_has_holes_where_nothing_was_written() -> None:
    value = read(fi.clone_array(4, fi.i32(0), fi.clone_string("a"), fi.i32(2), fi.clone_string("c")))

    assert value == ["a", HOLE, "c", HOLE]


def test_a_string_key_that_is_an_index_is_an_element_and_another_key_a_property() -> None:
    value = read(fi.clone_array(2, fi.clone_string("1"), fi.i32(5), fi.clone_string("name"), fi.i32(6)))

    assert value == {"$type": "array", "items": [HOLE, 5], "properties": {"name": 6}}


def test_an_element_beyond_the_length_makes_the_array_longer() -> None:
    assert read(fi.clone_array(1, fi.i32(2), fi.i32(9))) == [HOLE, HOLE, 9]


def test_an_array_whose_length_is_more_than_the_value_could_hold_is_sparse() -> None:
    value = read(fi.clone_array(4_000_000_000, fi.i32(3), fi.i32(1)))

    assert value == {"$type": "sparse_array", "length": 4_000_000_000, "properties": {"3": 1}}


def test_a_map_and_a_set_keep_their_entries_in_order() -> None:
    value = read(fi.pair(fi.MAP_TAG), fi.clone_string("k"), fi.i32(1), fi.pair(fi.NULL_TAG), fi.i32(2), fi.end())

    assert value == {"$type": "map", "entries": [["k", 1], [None, 2]]}
    assert read(fi.pair(fi.SET_TAG), fi.i32(1), fi.clone_string("a"), fi.end()) == {"$type": "set", "values": [1, "a"]}


def test_a_back_reference_names_the_object_by_the_order_it_was_read() -> None:
    # [ {} (0), date (1), the date again, {} again ]
    value = read(fi.clone_array(4, fi.i32(0), fi.obj(), fi.i32(1), fi.clone_date(0), fi.i32(2), fi.ref(1), fi.i32(3), fi.ref(0)))

    assert value == [{}, {"$type": "date", "value": "1970-01-01T00:00:00.000Z"}, {"$ref": 1}, {"$ref": 0}]


def test_the_array_that_holds_an_object_is_numbered_before_its_contents() -> None:
    value = read(fi.obj(fi.clone_string("a"), fi.obj(), fi.clone_string("b"), fi.ref(0), fi.clone_string("c"), fi.ref(1)))

    assert value == {"a": {}, "b": {"$ref": 0}, "c": {"$ref": 1}}


def test_a_reference_to_an_object_that_is_not_there_yet_is_unparsed() -> None:
    with pytest.raises(Unparsed):
        read(fi.obj(fi.clone_string("a"), fi.ref(1)))


def test_values_nested_too_deeply_are_unparsed_and_not_a_crash() -> None:
    words = [fi.pair(fi.ARRAY_TAG, 1) + fi.i32(0)] * 150
    with pytest.raises(Unparsed):
        read(*words, fi.pair(fi.NULL_TAG), *([fi.end()] * 150))


# ----------------------------------------------------------------------
# Binary data
# ----------------------------------------------------------------------


def test_an_array_buffer_is_base64_and_a_typed_array_names_it() -> None:
    buffer = fi.array_buffer(b"\x01\x02\x03\x04\x05")
    value = read(fi.typed_array(1, 3, buffer, offset=1))

    assert value == {
        "$type": "Uint8Array",
        "buffer": {"$type": "ArrayBuffer", "base64": "AQIDBAU="},
        "byte_offset": 1,
        "byte_length": 3,
    }


def test_the_typed_array_takes_its_number_before_its_buffer_and_a_second_view_can_name_the_buffer() -> None:
    # an array (0) of a Uint8Array (1) over an ArrayBuffer (2), a Uint16Array (3) over the ArrayBuffer by reference, and the ArrayBuffer again
    first = fi.typed_array(1, 4, fi.array_buffer(b"\0\1\2\3"))
    second = fi.typed_array(3, 2, fi.ref(2))
    value = read(fi.clone_array(3, fi.i32(0), first, fi.i32(1), second, fi.i32(2), fi.ref(2)))

    assert value[0]["buffer"] == {"$type": "ArrayBuffer", "base64": "AAECAw=="}
    assert value[1] == {"$type": "Uint16Array", "buffer": {"$ref": 2}, "byte_offset": 0, "byte_length": 4}
    assert value[2] == {"$ref": 2}


@pytest.mark.parametrize(
    ("kind", "name"),
    [(0, "Int8Array"), (1, "Uint8Array"), (2, "Int16Array"), (3, "Uint16Array"), (4, "Int32Array"), (5, "Uint32Array"), (6, "Float32Array"),
     (7, "Float64Array"), (8, "Uint8ClampedArray"), (9, "BigInt64Array"), (10, "BigUint64Array"), (11, "Float16Array")],
)  # fmt: skip
def test_every_kind_of_typed_array_has_its_name(kind: int, name: str) -> None:
    value = read(fi.typed_array(kind, 0, fi.array_buffer(b"")))

    assert value["$type"] == name


@pytest.mark.parametrize(
    "words",
    [
        [fi.typed_array(12, 0, fi.array_buffer(b""))],  # a kind that does not exist
        [fi.typed_array(1, 9, fi.array_buffer(b"\0" * 8))],  # beyond the buffer
        [fi.typed_array(3, 1, fi.array_buffer(b"\0" * 8), offset=1)],  # not aligned
        [fi.typed_array(1, 1, fi.i32(1))],  # not over a buffer
        [fi.typed_array(1, 1, fi.obj())],
    ],
)
def test_a_typed_array_that_cannot_be_made_is_unparsed(words: list[bytes]) -> None:
    with pytest.raises(Unparsed):
        read(*words)


def test_a_typed_array_of_the_first_format_carries_its_own_elements() -> None:
    value = read(fi.pair(0xFFFF0100 + 2, 2) + fi.padded(b"\x01\x00\x02\x00"))

    assert value == {"$type": "Int16Array", "buffer": {"$type": "ArrayBuffer", "base64": "AQACAA=="}, "byte_offset": 0, "byte_length": 4}


def test_a_typed_array_of_the_second_format_has_its_kind_in_the_next_word() -> None:
    buffer = fi.array_buffer(b"\1\2")
    value = read(fi.pair(0xFFFF0000 + 16, 2) + struct.pack("<Q", 1) + buffer + struct.pack("<Q", 0))

    assert value["$type"] == "Uint8Array"


def test_a_data_view_and_an_array_buffer_of_the_second_format() -> None:
    view = read(fi.pair(fi.DATA_VIEW_TAG) + struct.pack("<Q", 2) + fi.array_buffer(b"abcd") + struct.pack("<Q", 1))
    old = read(fi.pair(fi.ARRAY_BUFFER_V2_TAG, 3) + fi.padded(b"xyz"))

    assert view == {"$type": "DataView", "buffer": {"$type": "ArrayBuffer", "base64": "YWJjZA=="}, "byte_offset": 1, "byte_length": 2}
    assert old == {"$type": "ArrayBuffer", "base64": "eHl6"}


def test_a_view_of_the_length_all_ones_takes_the_rest_of_the_buffer() -> None:
    value = read(fi.typed_array(3, (1 << 64) - 1, fi.array_buffer(b"\0" * 7), offset=2))

    assert value["byte_length"] == 4


def test_a_resizable_buffer_longer_than_its_maximum_is_unparsed() -> None:
    with pytest.raises(Unparsed):
        read(fi.pair(0xFFFF0000 + 35) + struct.pack("<QQ", 4, 2) + fi.padded(b"abcd"))


# ----------------------------------------------------------------------
# The DOM's objects
# ----------------------------------------------------------------------


def test_a_blob_and_a_file_name_the_file_of_file_ids_they_are() -> None:
    blob = read(fi.pair(0xFFFF8001, 0) + struct.pack("<Q", 12) + fi.byte_string("text/plain"), files=1)
    file = read(
        fi.pair(0xFFFF8005, 1) + struct.pack("<Q", 3) + fi.byte_string("image/png") + struct.pack("<q", 1_700_000_000_000) + fi.byte_string("a.png"),
        files=2,
    )

    assert blob == {"$type": "Blob", "index": 0, "size": 12, "type": "text/plain"}
    assert file == {"$type": "File", "index": 1, "size": 3, "type": "image/png", "name": "a.png", "last_modified_ms": 1_700_000_000_000}


def test_a_file_without_a_modification_time_is_the_older_tag() -> None:
    value = read(fi.pair(0xFFFF8002, 0) + struct.pack("<Q", 1) + fi.byte_string("") + fi.byte_string("n"), files=1)

    assert value == {"$type": "File", "index": 0, "size": 1, "type": "", "name": "n"}


def test_a_blob_that_names_a_file_beyond_file_ids_is_unparsed() -> None:
    with pytest.raises(Unparsed):
        read(fi.pair(0xFFFF8001, 1) + struct.pack("<Q", 12) + fi.byte_string("t"), files=1)


def test_a_file_list_holds_the_files_that_follow_it() -> None:
    entry = fi.pair(0xFFFF8005, 0) + struct.pack("<Q", 2) + fi.byte_string("t") + struct.pack("<q", 5) + fi.byte_string("f")
    value = read(fi.pair(0xFFFF8003, 1), entry, files=1)

    assert value == {"$type": "FileList", "files": [{"$type": "File", "index": 0, "size": 2, "type": "t", "name": "f", "last_modified_ms": 5}]}
    with pytest.raises(Unparsed):
        read(fi.pair(0xFFFF8003, 2), entry, entry, files=1)


def test_a_mutable_file_and_a_wasm_module_name_their_files() -> None:
    mutable = read(fi.pair(0xFFFF8004, 0) + fi.byte_string("t") + fi.byte_string("n"), files=1)
    module = read(fi.pair(0xFFFF8006, 0) + fi.pair(0, 1), files=2)

    assert mutable == {"$type": "MutableFile", "index": 0, "type": "t", "name": "n"}
    assert module == {"$type": "WebAssemblyModule", "bytecode_index": 0, "compiled_index": 1}


def test_the_geometry_objects_are_their_numbers() -> None:
    doubles = b"".join(fi.clone_double(x) for x in (1.0, 2.5, 3.0, 4.0))
    assert read(fi.pair(0xFFFF8008) + doubles) == {"$type": "DOMPoint", "x": 1, "y": 2.5, "z": 3, "w": 4}
    assert read(fi.pair(0xFFFF8009) + doubles)["$type"] == "DOMPointReadOnly"
    assert read(fi.pair(0xFFFF8010) + doubles) == {"$type": "DOMRect", "x": 1, "y": 2.5, "width": 3, "height": 4}
    assert read(fi.pair(0xFFFF8011) + doubles)["$type"] == "DOMRectReadOnly"
    quad = read(fi.pair(0xFFFF800E) + doubles * 4)
    assert quad["p4"] == {"x": 1, "y": 2.5, "z": 3, "w": 4}
    assert set(quad) == {"$type", "p1", "p2", "p3", "p4"}


def test_a_matrix_is_six_numbers_when_it_is_flat_and_sixteen_otherwise() -> None:
    flat = read(fi.pair(0xFFFF8013) + fi.padded(b"\x01") + b"".join(fi.clone_double(float(n)) for n in range(6)))
    full = read(fi.pair(0xFFFF8015) + fi.padded(b"\x00") + b"".join(fi.clone_double(float(n)) for n in range(16)))

    assert flat == {"$type": "DOMMatrix", "values": [0, 1, 2, 3, 4, 5]}
    assert full == {"$type": "DOMMatrixReadOnly", "values": list(range(16))}


def test_image_data_holds_its_pixels_as_a_typed_array_numbered_after_it() -> None:
    pixels = fi.typed_array(8, 16, fi.array_buffer(bytes(range(16))))
    value = read(fi.clone_array(2, fi.i32(0), fi.pair(0xFFFF8007) + fi.pair(2, 2) + fi.pair(0, 0) + pixels, fi.i32(1), fi.ref(3)))

    assert value[0]["$type"] == "ImageData"
    assert (value[0]["width"], value[0]["height"], value[0]["color_space"]) == (2, 2, 0)
    assert value[0]["data"]["$type"] == "Uint8ClampedArray"
    assert value[1] == {"$ref": 3}  # array 0, ImageData 1, typed array 2, buffer 3


@pytest.mark.parametrize(
    "image",
    [
        fi.pair(0xFFFF8007) + fi.pair(2, 2) + fi.pair(5, 0) + fi.typed_array(8, 16, fi.array_buffer(bytes(16))),  # a colour space that does not exist
        fi.pair(0xFFFF8007) + fi.pair(2, 2) + fi.pair(0, 0) + fi.typed_array(8, 4, fi.array_buffer(bytes(4))),  # not 2 * 2 * 4 bytes
        fi.pair(0xFFFF8007) + fi.pair(1, 1) + fi.pair(0, 0) + fi.typed_array(1, 4, fi.array_buffer(bytes(4))),  # not a Uint8ClampedArray
        fi.pair(0xFFFF8007) + fi.pair(1, 1) + fi.pair(0, 0) + fi.i32(1),
    ],
)
def test_image_data_that_firefox_would_refuse_is_unparsed(image: bytes) -> None:
    with pytest.raises(Unparsed):
        read(image)


def test_a_dom_exception_is_its_name_message_code_and_result() -> None:
    value = read(
        fi.pair(0xFFFF8016)
        + fi.padded(bytes(4))
        + fi.padded(struct.pack("<I", 0x80530011))
        + fi.clone_string("msg")
        + fi.clone_string("SecurityError")
        + fi.padded(struct.pack("<H", 18))
    )

    assert value == {"$type": "DOMException", "name": "SecurityError", "message": "msg", "code": 18, "result": 0x80530011}


def test_a_quota_exceeded_error_keeps_the_quota_only_when_it_has_one() -> None:
    body = (
        fi.padded(bytes(4))
        + fi.padded(struct.pack("<I", 0x80530016))
        + fi.clone_string("full")
        + fi.pair(1, 0)
        + fi.clone_double(10.0)
        + fi.clone_double(0.0)
    )

    assert read(fi.pair(0xFFFF8017) + body) == {
        "$type": "QuotaExceededError",
        "message": "full",
        "result": 0x80530016,
        "quota": 10,
        "requested": None,
    }


def test_url_search_params_are_pairs_of_utf16_strings() -> None:
    value = read(fi.pair(0xFFFF8014) + fi.pair(2, 0) + fi.dom_string("a") + fi.dom_string("1") + fi.dom_string("日") + fi.dom_string(""))

    assert value == {"$type": "URLSearchParams", "params": [["a", "1"], ["日", ""]]}


def test_a_crypto_key_is_its_attributes_buffers_and_algorithm() -> None:
    def buffer(raw: bytes) -> bytes:
        return fi.pair(len(raw), 0) + (fi.padded(raw) if raw else b"")

    aes = (
        fi.pair(0xFFFF800A)
        + fi.pair(0x10101, 1)
        + buffer(b"\x01\x02")
        + buffer(b"")
        + buffer(b"")
        + fi.dom_string("AES-GCM")
        + fi.pair(0, 1)
        + fi.pair(256, 0)
    )
    rsa = (
        fi.pair(0xFFFF800A) + fi.pair(0x201, 1) + buffer(b"") + buffer(b"pk") + buffer(b"pub") + fi.dom_string("RSA-OAEP")
        + fi.pair(2, 1) + fi.pair(2048, 0) + buffer(b"\x01\x00\x01") + fi.dom_string("SHA-256")
    )  # fmt: skip

    assert read(aes) == {
        "$type": "CryptoKey",
        "attributes": 0x10101,
        "symmetric_key": "AQI=",
        "algorithm": {"name": "AES-GCM", "type": 0, "length": 256},
    }
    assert read(rsa) == {
        "$type": "CryptoKey",
        "attributes": 0x201,
        "private_key": "cGs=",
        "public_key": "cHVi",
        "algorithm": {"name": "RSA-OAEP", "type": 2, "modulus_length": 2048, "public_exponent": "AQAB", "hash": "SHA-256"},
    }


def test_a_crypto_key_of_a_version_or_algorithm_that_is_unknown_is_unparsed() -> None:
    with pytest.raises(Unparsed):
        read(fi.pair(0xFFFF800A) + fi.pair(1, 9) + fi.pair(0, 0) * 3)
    with pytest.raises(Unparsed):
        read(fi.pair(0xFFFF800A) + fi.pair(1, 1) + fi.pair(0, 0) * 3 + fi.dom_string("X") + fi.pair(9, 1))


def test_an_rtc_certificate_is_read_whatever_its_expiry() -> None:
    value = read(fi.pair(0xFFFF800F) + fi.pair(1, 3) + fi.pair(0, 1000) + fi.dom_string('{"kty":"EC"}') + fi.pair(3, 0) + fi.padded(b"der"))

    assert value == {"$type": "RTCCertificate", "auth_type": 3, "expires": 1000, "private_key": '{"kty":"EC"}', "certificate": "ZGVy"}


def test_the_principals_are_their_strings() -> None:
    content = read(fi.principal(0xFFFF800D, suffix="^userContextId=1"))
    expanded = read(fi.pair(0xFFFF8012) + fi.pair(2, 0) + fi.principal(0xFFFF800D) + fi.pair(0xFFFF800C))
    null = read(fi.principal(0xFFFF800B, spec="moz-nullprincipal:{x}", origin="moz-nullprincipal:{x}", base=None))

    assert content == {
        "$type": "ContentPrincipal",
        "origin_attributes_suffix": "^userContextId=1",
        "spec": "https://a.test/",
        "origin_no_suffix": "https://a.test",
        "base_domain": "a.test",
    }
    assert expanded["allowlist"][1] == {"$type": "SystemPrincipal"}
    assert expanded["allowlist"][0]["$type"] == "ContentPrincipal"
    assert null["base_domain"] is None


def test_a_file_system_handle_is_its_entry_name_and_storage_key() -> None:
    body = fi.padded(struct.pack("<I", 1)) + bytes(range(32)) + fi.dom_string("docs") + fi.principal(0xFFFF800D)
    value = read(fi.pair(0xFFFF801B) + body)

    assert value["$type"] == "FileSystemDirectoryHandle"
    assert (value["entry_id"], value["name"]) == (bytes(range(32)).hex(), "docs")
    assert value["storage_key"]["$type"] == "ContentPrincipal"
    assert read(fi.pair(0xFFFF8019) + fi.padded(struct.pack("<I", 0)) + body[8:])["$type"] == "FileSystemFileHandle"
    with pytest.raises(Unparsed):
        read(fi.pair(0xFFFF801A) + body)  # a directory under the tag of a file


@pytest.mark.parametrize("tag", [0xFFFF8018, 0xFFFF8020, 0xFFFF9000])
def test_a_dom_tag_that_indexeddb_does_not_store_is_unparsed(tag: int) -> None:
    with pytest.raises(Unparsed):
        read(fi.pair(tag))


def test_the_dom_object_takes_its_number_before_what_it_reads() -> None:
    value = read(fi.clone_array(2, fi.i32(0), fi.pair(0xFFFF8008) + fi.clone_double(0.0) * 4, fi.i32(1), fi.ref(1)))

    assert value[0] == {"$type": "DOMPoint", "x": 0, "y": 0, "z": 0, "w": 0}
    assert value[1] == {"$ref": 1}


# ----------------------------------------------------------------------
# Error and SavedFrame
# ----------------------------------------------------------------------


def error(kind: int, message: str | None, *, cause: bytes | None, errors: bytes, stack: bytes) -> bytes:
    return (
        fi.pair(0xFFFF0000 + 34, kind)
        + (fi.pair(fi.NULL_TAG) if message is None else fi.clone_string(message))
        + fi.pair(fi.BOOLEAN_TAG, int(cause is not None))
        + fi.clone_string("file.js")
        + fi.i32(12)
        + fi.i32(3)
        + (cause if cause is not None else fi.pair(fi.NULL_TAG))
        + errors
        + stack
        + fi.end()
    )


def frame(source: str, line: int, name: str | None) -> bytes:
    return (
        fi.pair(0xFFFF0000 + 22, 0xFFFF0000 + 24)
        + fi.pair(fi.BOOLEAN_TAG, 0)
        + fi.clone_string(source)
        + fi.i32(line)
        + fi.i32(1)
        + (fi.pair(fi.NULL_TAG) if name is None else fi.clone_string(name))
        + fi.pair(fi.NULL_TAG)
    )


@pytest.mark.parametrize(
    ("kind", "name"),
    [(0, "Error"), (3, "EvalError"), (4, "RangeError"), (5, "ReferenceError"), (7, "SyntaxError"), (8, "TypeError"), (9, "URIError")],
)
def test_an_error_names_its_prototype(kind: int, name: str) -> None:
    value = read(error(kind, "boom", cause=None, errors=fi.pair(fi.NULL_TAG), stack=fi.pair(fi.NULL_TAG)))

    assert value == {"$type": "error", "prototype": name, "message": "boom", "file_name": "file.js", "line_number": 12, "column_number": 3}


def test_an_error_has_its_cause_and_its_stack_of_frames() -> None:
    stack = frame("a.js", 5, "f") + frame("b.js", 9, None) + fi.pair(fi.NULL_TAG) + fi.end() + fi.end()
    value = read(error(0, None, cause=fi.clone_string("why"), errors=fi.pair(fi.NULL_TAG), stack=stack))

    assert "message" not in value
    assert value["cause"] == "why"
    frames = value["stack"]["frames"]
    assert [(f["source"], f["line"], f["function_display_name"]) for f in frames] == [("a.js", 5, "f"), ("b.js", 9, None)]
    assert frames[0]["principals"] is None
    assert frames[0]["muted_errors"] is False


def test_an_aggregate_error_holds_an_array_of_errors_and_only_it() -> None:
    inner = error(0, "x", cause=None, errors=fi.pair(fi.NULL_TAG), stack=fi.pair(fi.NULL_TAG))
    value = read(error(2, "all", cause=None, errors=fi.clone_array(1, fi.i32(0), inner), stack=fi.pair(fi.NULL_TAG)))

    assert value["errors"][0]["message"] == "x"
    with pytest.raises(Unparsed):
        read(error(2, "all", cause=None, errors=fi.pair(fi.NULL_TAG), stack=fi.pair(fi.NULL_TAG)))
    with pytest.raises(Unparsed):
        read(error(0, "all", cause=None, errors=fi.clone_array(0), stack=fi.pair(fi.NULL_TAG)))


@pytest.mark.parametrize("kind", [1, 6, 10, 99])
def test_an_error_of_a_type_firefox_does_not_clone_is_unparsed(kind: int) -> None:
    with pytest.raises(Unparsed):
        read(error(kind, "x", cause=None, errors=fi.pair(fi.NULL_TAG), stack=fi.pair(fi.NULL_TAG)))


# ----------------------------------------------------------------------
# Snappy
# ----------------------------------------------------------------------


def test_raw_snappy_is_expanded_and_a_bad_one_is_refused() -> None:
    assert expand_raw(fi.snappy_literal(b"hello world" * 10)) == b"hello world" * 10
    for data in (b"", b"\x05abc", b"\xff\xff\xff\xff\xff\xff"):
        with pytest.raises(Unparsed):
            expand_raw(data)


def test_a_declared_length_beyond_what_the_reader_takes_is_refused_before_it_is_expanded() -> None:
    with pytest.raises(Unparsed):
        expand_raw(b"\xff\xff\xff\xff\x0f\x00")


def test_framed_snappy_is_expanded_chunk_by_chunk() -> None:
    data = bytes(range(256)) * 600  # 153,600 bytes: three blocks

    assert expand_framed(fi.snappy_framed(data)) == data


def test_a_framed_stream_that_is_not_the_one_firefox_reads_is_refused() -> None:
    good = fi.snappy_framed(b"payload")
    body = good[10:]
    cases = {
        "no identifier": body,
        "bad name": bytes([0xFF, 6, 0, 0]) + b"sNaPpZ" + body,
        "bad crc": good[:14] + bytes([good[14] ^ 1]) + good[15:],
        "truncated chunk": good[:-2],
        "truncated header": good[:12],
        "uncompressed chunk": good[:10] + bytes([0x01]) + good[11:],
        "padding chunk": good + bytes([0xFE, 1, 0, 0, 0]),
        "reserved chunk": good + bytes([0x02, 0, 0, 0]),
    }
    for name, data in cases.items():
        refused = False
        try:
            expand_framed(data)
        except Unparsed:
            refused = True
        assert refused, name


def test_a_chunk_that_expands_beyond_one_block_is_refused() -> None:
    body = fi.snappy_framed(b"x" * 70_000, block=70_000)

    with pytest.raises(Unparsed):
        expand_framed(body)


def _stack(*, shared: bool) -> bytes:
    """An outer array whose element 0 is an object (slot 1) or a frame (slot 1), then an error whose stack names slot 1."""
    first = fi.obj() if not shared else frame("a.js", 1, None) + fi.pair(fi.NULL_TAG) + fi.end()
    return fi.clone_array(2, fi.i32(0), first, fi.i32(1), error(0, "x", cause=None, errors=fi.pair(fi.NULL_TAG), stack=fi.ref(1)))


def test_the_stack_of_an_error_may_be_a_reference_to_a_saved_frame_and_to_nothing_else() -> None:
    value = read(_stack(shared=True))

    assert value[1]["stack"] == {"$ref": 1}
    with pytest.raises(Unparsed):
        read(_stack(shared=False))


def test_the_errors_of_an_aggregate_error_may_be_a_reference_to_an_array_and_to_nothing_else() -> None:
    def outer(first: bytes) -> bytes:
        return fi.clone_array(2, fi.i32(0), first, fi.i32(1), error(2, "x", cause=None, errors=fi.ref(1), stack=fi.pair(fi.NULL_TAG)))

    assert read(outer(fi.clone_array(0)))[1]["errors"] == {"$ref": 1}
    with pytest.raises(Unparsed):
        read(outer(fi.obj()))


def test_the_parent_of_a_saved_frame_may_be_a_reference_to_a_saved_frame_and_to_nothing_else() -> None:
    def chain(first: bytes) -> bytes:
        child = frame("b.js", 2, None) + fi.ref(1) + fi.end()
        return fi.clone_array(2, fi.i32(0), first, fi.i32(1), error(0, "x", cause=None, errors=fi.pair(fi.NULL_TAG), stack=child))

    good = read(chain(frame("a.js", 1, None) + fi.pair(fi.NULL_TAG) + fi.end()))

    assert good[1]["stack"]["frames"][1] == {"$ref": 1}
    with pytest.raises(Unparsed):
        read(chain(fi.obj()))


def test_a_reference_to_a_typed_array_or_dom_object_that_is_still_being_read_is_unparsed() -> None:
    inside = fi.typed_array(1, 1, fi.array_buffer(b"\0"))
    # the view is slot 0 and its buffer slot 1; the buffer names slot 0 before the view is done
    with pytest.raises(Unparsed):
        read(fi.pair(fi.TYPED_ARRAY_TAG, 1) + struct.pack("<Q", 1) + fi.ref(0) + struct.pack("<Q", 0))
    assert read(inside)["$type"] == "Uint8Array"
