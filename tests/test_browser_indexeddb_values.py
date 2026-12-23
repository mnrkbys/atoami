# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The values of IndexedDB ``data`` records through the browser runner (BRW-022; docs/design/14-quality-and-ops.md 14.27).

The records are written by tests/fixtures/browser/leveldb_files.py, indexeddb_files.py and v8_serialization.py; every name and value is
made up here. The V8 byte strings of ``NODE_VALUES`` are what Node's ``v8.serialize`` (V8 13, wire format 15) writes for the JavaScript
value named beside each; see the comment on the table.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.fixtures.browser import indexeddb_files as idb
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import synthetic as fx
from tests.fixtures.browser import v8_serialization as v8s
from tests.test_browser_indexeddb import BLOB_DIRECTORY, DIRECTORY, UNPARSED, _blob, _codes, _log, _pick, _run

if TYPE_CHECKING:
    from atoami.runners.base import RunContext

# Made with ``node -e 'process.stdout.write(require("v8").serialize(VALUE).toString("hex"))'`` for the JavaScript VALUE named in the
# first column (``2**40`` is the number 1099511627776; ``cycle`` is ``o = {}; o.self = o``; ``shared`` is ``{x: o, y: o}``;
# ``error`` is ``new RangeError("bad", {cause: "why"})`` with its ``stack`` set to "RangeError: bad"; ``dates and shared`` is
# ``d = new Date(0); [d, d, {k: d}]``). The expected JSON is the design's (10.11「JSONの形」).
NODE_VALUES = [
    ("42", "ff0f4954", "42"),
    ("-7", "ff0f490d", "-7"),
    ("1.5", "ff0f4e000000000000f83f", "1.5"),
    ("2**40", "ff0f4e0000000000007042", "1099511627776"),
    ("NaN", "ff0f4e000000000000f87f", '{"$type":"number","value":"NaN"}'),
    ("-Infinity", "ff0f4e000000000000f0ff", '{"$type":"number","value":"-Infinity"}'),
    ("héllo", "ff0f220568e96c6c6f", '"héllo"'),
    ("日本語", "ff0f630ce5652c679e8a20003dd842de", '"日本語 🙂"'),
    ("", "ff0f2200", '""'),
    ("true", "ff0f54", "true"),
    ("null", "ff0f30", "null"),
    ("undefined", "ff0f5f", '{"$type":"undefined"}'),
    ("bigint", "ff0f5a20d20a3f4eeee073c3f60fe98e01000000", '{"$type":"bigint","value":"123456789012345678901234567890"}'),
    ("-5n", "ff0f5a110500000000000000", '{"$type":"bigint","value":"-5"}'),
    (
        "object",
        "ff0f6f22016149022201624103490249046f2201632201787b01240003220524747970652201747b03",
        '{"$type":"object","properties":{"a":1,"b":[1,2,{"c":"x"}],"$type":"t"}}',
    ),
    ("shared", "ff0f6f2201786f22016e49027b012201795e017b02", '{"x":{"n":1},"y":{"$ref":1}}'),
    ("cycle", "ff0f6f220473656c665e007b01", '{"self":{"$ref":0}}'),
    ("sparse", "ff0f61e90749d00f22017a4001e907", '{"$type":"sparse_array","length":1001,"properties":{"1000":"z"}}'),
    ("date", "ff0f4400b08756febc7842", '{"$type":"date","value":"2023-11-14T22:13:20.123Z"}'),
    ("invalid date", "ff0f44000000000000f87f", '{"$type":"date","value":null}'),
    ("regexp", "ff0f522203612b6203", '{"$type":"regexp","pattern":"a+b","flags":3}'),
    ("map", "ff0f3b490222016122016b6f22017a49027b013a04", '{"$type":"map","entries":[[1,"a"],["k",{"z":1}]]}'),
    ("set", "ff0f274902220374776f410149062400012c03", '{"$type":"set","values":[1,"two",[3]]}'),
    ("buffer", "ff0f4204010203ff", '{"$type":"ArrayBuffer","base64":"AQID/w=="}'),
    (
        "boxed",
        "ff0f4104796e0000000000000840732201737a100500000000000000240004",
        '[{"$type":"Boolean","value":true},{"$type":"Number","value":3},{"$type":"String","value":"s"},{"$type":"BigInt","value":"5"}]',
    ),
    ("numeric keys", "ff0f6f49022201612203322e352201622201782201637b03", '{"1":"a","2.5":"b","x":"c"}'),
    (
        "error",
        "ff0f72526d220362616473220f52616e67654572726f723a206261646322037768792e",
        '{"$type":"error","prototype":"RangeError","message":"bad","stack":"RangeError: bad","cause":"why"}',
    ),
    (
        "dates and shared",
        "ff0f41034400000000000000005e016f22016b5e017b01240003",
        '[{"$type":"date","value":"1970-01-01T00:00:00.000Z"},{"$ref":1},{"k":{"$ref":1}}]',
    ),
]

KEY = idb.record_key(1, 1, 1, idb.key_string("k"))


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _data(
    tmp_path: Path, chrome: Path, value: bytes, *, version: int = 1, extra: list[tuple[str, ...]] | None = None
) -> tuple[RunContext, dict[str, Any]]:
    """Run over one data put of ``value`` (after its data version) and return the row of it."""
    _log(chrome, DIRECTORY, ("put", KEY, ldb.varint(version) + value), *(extra or []))
    context, rows = _run(tmp_path, chrome)
    return context, _pick(rows, record_kind="data")


def _json(row: dict[str, Any]) -> Any:  # noqa: ANN401 -- any JSON value
    return json.loads(row["value"])


def _read(tmp_path: Path, chrome: Path, value: bytes) -> Any:  # noqa: ANN401 -- any JSON value
    context, row = _data(tmp_path, chrome, value)
    assert context.warnings == [], context.warnings
    assert row["details"] is None
    return _json(row)


# ----------------------------------------------------------------------
# V8
# ----------------------------------------------------------------------


@pytest.mark.parametrize(("name", "hexadecimal", "expected"), NODE_VALUES, ids=[case[0] or "empty string" for case in NODE_VALUES])
def test_a_value_that_v8_serialized_becomes_the_json_of_the_design(tmp_path: Path, chrome: Path, name: str, hexadecimal: str, expected: str) -> None:
    del name
    context, row = _data(tmp_path, chrome, bytes.fromhex(hexadecimal))

    assert context.warnings == []
    assert (row["blink_version"], row["v8_version"], row["wrapping"], row["blob_path"]) == (15, 15, None, None)
    assert _json(row) == json.loads(expected)


def test_numbers_strings_and_keys_in_all_their_forms(tmp_path: Path, chrome: Path) -> None:
    value = v8s.v8(
        v8s.dense(
            b"I" + v8s.zigzag(-70000),
            b"U" + ldb.varint(4_000_000_000),
            b"N" + v8s.double(-0.0),
            b"N" + v8s.double(1e300),
            v8s.utf8("a\xe9"),
            v8s.one_byte("caf\xe9"),
            v8s.two_byte("日\ud800", padded=True),
            b"_",
            b"0",
        ),
    )

    assert _read(tmp_path, chrome, value) == [
        -70000,
        4_000_000_000,
        0,
        1e300,
        "aé",
        "café",
        "日\ud800",
        {"$type": "undefined"},
        None,
    ]


def test_an_unpaired_surrogate_stays_an_escape_in_the_json_text(tmp_path: Path, chrome: Path) -> None:
    _, row = _data(tmp_path, chrome, v8s.v8(v8s.two_byte("a\ud800b")))

    assert row["value"] == '"a\\ud800b"'


def test_property_keys_that_are_numbers_are_written_as_javascript_writes_them(tmp_path: Path, chrome: Path) -> None:
    keys = [
        b"I" + v8s.zigzag(-3),
        b"U" + ldb.varint(7),
        b"N" + v8s.double(0.5),
        b"N" + v8s.double(1e21),
        b"N" + v8s.double(1e-7),
        b"N" + v8s.double(float("nan")),
        v8s.utf8("s"),
    ]
    value = v8s.v8(v8s.obj(*(part for key in keys for part in (key, b"T"))))

    assert list(_read(tmp_path, chrome, value)) == ["-3", "7", "0.5", "1e+21", "1e-7", "NaN", "s"]


def test_an_object_with_a_type_or_ref_key_is_an_object_form_and_a_plain_one_stays_plain(tmp_path: Path, chrome: Path) -> None:
    value = v8s.v8(
        v8s.dense(
            v8s.obj(v8s.utf8("$ref"), b"I" + v8s.zigzag(3)),
            v8s.obj(v8s.utf8("a"), v8s.obj(v8s.utf8("$type"), v8s.utf8("date"), v8s.utf8("value"), b"0")),
            v8s.obj(),
        )
    )

    assert _read(tmp_path, chrome, value) == [
        {"$type": "object", "properties": {"$ref": 3}},
        {"a": {"$type": "object", "properties": {"$type": "date", "value": None}}},
        {},
    ]


def test_dense_arrays_have_holes_extra_properties_and_before_version_11_no_undefined(tmp_path: Path, chrome: Path) -> None:
    items = (b"I" + v8s.zigzag(1), b"-", b"_", v8s.utf8("x"))
    extra = (v8s.utf8("p"), b"T")

    assert _read(tmp_path, chrome, v8s.v8(v8s.dense(*items))) == [1, {"$type": "hole"}, {"$type": "undefined"}, "x"]
    assert _read(tmp_path, chrome, v8s.v8(v8s.dense(*items, extra=extra))) == {
        "$type": "array",
        "items": [1, {"$type": "hole"}, {"$type": "undefined"}, "x"],
        "properties": {"p": True},
    }
    assert _read(tmp_path, chrome, v8s.v8(v8s.dense(*items), version=10)) == [1, {"$type": "hole"}, {"$type": "hole"}, "x"]


def test_references_name_the_objects_in_the_order_v8_numbers_them(tmp_path: Path, chrome: Path) -> None:
    """Containers are numbered when they begin, dates, wrappers, regular expressions, buffers, views and errors when read; strings never are."""
    buffer = v8s.array_buffer(b"\x01\x02\x03\x04")
    value = v8s.v8(
        v8s.dense(  # 0
            v8s.utf8("not an object"),
            b"D" + v8s.double(0),  # 1
            b"x",  # 2
            b"R" + v8s.utf8("a") + ldb.varint(0),  # 3
            buffer,  # 4
            b"^" + ldb.varint(4) + v8s.view("B", 0, 2),  # 5: a view over the buffer the reference names
            v8s.error(message="m"),  # 6
            v8s.obj(v8s.utf8("k"), b"^" + ldb.varint(0)),  # 7
            b"^" + ldb.varint(7),
            b"^" + ldb.varint(5),
        )
    )

    result = _read(tmp_path, chrome, value)

    assert result[1] == {"$type": "date", "value": "1970-01-01T00:00:00.000Z"}
    assert result[5] == {"$type": "Uint8Array", "buffer": {"$ref": 4}, "byte_offset": 0, "byte_length": 2}
    assert result[4] == {"$type": "ArrayBuffer", "base64": "AQIDBA=="}
    assert result[7] == {"k": {"$ref": 0}}
    assert result[8:] == [{"$ref": 7}, {"$ref": 5}]


def test_a_view_keeps_the_whole_buffer_it_follows_or_the_reference_to_it(tmp_path: Path, chrome: Path) -> None:
    buffer = v8s.array_buffer(bytes(range(8)))
    value = v8s.v8(
        v8s.dense(
            buffer + v8s.view("B", 1, 3),
            b"^" + ldb.varint(1) + v8s.view("W", 2, 4),
            b"^" + ldb.varint(1) + v8s.view("?", 4, 4),
            b"^" + ldb.varint(1) + v8s.view("F", 0, 8),
            b"^" + ldb.varint(1),
        )
    )

    result = _read(tmp_path, chrome, value)

    whole = {"$type": "ArrayBuffer", "base64": "AAECAwQFBgc="}
    assert result[0] == {"$type": "Uint8Array", "buffer": whole, "byte_offset": 1, "byte_length": 3}
    assert result[1:4] == [
        {"$type": "Uint16Array", "buffer": {"$ref": 1}, "byte_offset": 2, "byte_length": 4},
        {"$type": "DataView", "buffer": {"$ref": 1}, "byte_offset": 4, "byte_length": 4},
        {"$type": "Float64Array", "buffer": {"$ref": 1}, "byte_offset": 0, "byte_length": 8},
    ]
    # A reference that no view follows is only the reference, and it names the buffer inside the first view.
    assert result[4] == {"$ref": 1}


# Made with ``node -e`` and ``new v8.Serializer()`` (which, unlike the default serializer, writes views as V8 does) for ``b = new
# Uint8Array([1,2,3,4,5]).buffer``: a view before the buffer it hides, and a DataView before it.
HIDDEN_BUFFER_VALUES = [
    ("a typed array", "ff0f41024205010203040556420102005e01240002", "Uint8Array", 1, 2),
    ("a DataView", "ff0f410242050102030405563f0103005e01240002", "DataView", 1, 3),
]


@pytest.mark.parametrize(("name", "hexadecimal", "kind", "offset", "length"), HIDDEN_BUFFER_VALUES, ids=[case[0] for case in HIDDEN_BUFFER_VALUES])
def test_a_buffer_that_only_a_view_introduced_stays_whole_for_the_reference_that_follows(
    tmp_path: Path, chrome: Path, name: str, hexadecimal: str, kind: str, offset: int, length: int
) -> None:
    del name

    result = _read(tmp_path, chrome, bytes.fromhex(hexadecimal))

    assert result == [
        {"$type": kind, "buffer": {"$type": "ArrayBuffer", "base64": "AQIDBAU="}, "byte_offset": offset, "byte_length": length},
        {"$ref": 1},
    ]


def test_a_view_before_version_14_has_no_flags(tmp_path: Path, chrome: Path) -> None:
    value = v8s.v8(v8s.array_buffer(b"\x01\x02") + v8s.view("B", 0, 2, flags=None), version=13)

    assert _read(tmp_path, chrome, value) == {
        "$type": "Uint8Array",
        "buffer": {"$type": "ArrayBuffer", "base64": "AQI="},
        "byte_offset": 0,
        "byte_length": 2,
    }


def test_errors_keep_their_prototype_message_stack_and_cause(tmp_path: Path, chrome: Path) -> None:
    inner = v8s.error(prototype=b"T", message="inner")
    value = v8s.v8(v8s.dense(v8s.error(), v8s.error(prototype=b"U", message="m", stack="s", cause=inner)))

    assert _read(tmp_path, chrome, value) == [
        {"$type": "error", "prototype": "Error"},
        {
            "$type": "error",
            "prototype": "URIError",
            "message": "m",
            "stack": "s",
            "cause": {"$type": "error", "prototype": "TypeError", "message": "inner"},
        },
    ]


def test_maps_sets_and_objects_may_reach_the_object_count_tag_and_padding(tmp_path: Path, chrome: Path) -> None:
    value = v8s.v8(b"\0?" + ldb.varint(3) + b"\0" + v8s.obj(v8s.utf8("a"), b"?" + ldb.varint(1) + b"I" + v8s.zigzag(5)))

    assert _read(tmp_path, chrome, value) == {"a": 5}


def test_a_regular_expression_and_a_string_wrapper_read_a_bare_utf8_string_before_version_12(tmp_path: Path, chrome: Path) -> None:
    pattern = ldb.varint(2) + b"a+"
    value = v8s.v8(v8s.dense(b"R" + pattern + ldb.varint(1), b"s" + pattern), version=9)

    assert _read(tmp_path, chrome, value) == [
        {"$type": "regexp", "pattern": "a+", "flags": 1},
        {"$type": "String", "value": "a+"},
    ]


# ----------------------------------------------------------------------
# Blink's objects
# ----------------------------------------------------------------------


def _blink(*body: bytes, version: int = 21) -> bytes:
    """A value with Blink's envelope of ``version`` (the trailer of version 21 and later is left empty) and V8's of version 15."""
    value = v8s.v8(*body)
    trailer = (0, 0) if version >= 21 else None  # noqa: PLR2004 -- Blink leaves the offset and size zero when a value has no trailer
    return v8s.envelope(version, trailer=trailer) + value


def test_blobs_and_files_that_are_only_an_index_among_the_external_objects(tmp_path: Path, chrome: Path) -> None:
    value = _blink(v8s.dense(v8s.host(b"i", ldb.varint(2)), v8s.host(b"e", ldb.varint(0))))

    context, row = _data(tmp_path, chrome, value)

    assert context.warnings == []
    assert _json(row) == [{"$type": "Blob", "index": 2}, {"$type": "File", "index": 0}]
    assert (row["blink_version"], row["v8_version"]) == (21, 15)


def test_a_blob_and_a_file_written_whole_have_the_fields_blink_wrote_by_its_version(tmp_path: Path, chrome: Path) -> None:
    whole_file = (
        v8s.blink_utf8("/p/a.txt") + v8s.blink_utf8("a.txt") + v8s.blink_utf8("rel/a.txt") + v8s.blink_utf8("uuid-1") + v8s.blink_utf8("text/plain")
    )
    value = _blink(
        v8s.dense(
            v8s.host(b"b", v8s.blink_utf8("uuid-0"), v8s.blink_utf8("image/png"), ldb.varint(70000)),
            v8s.host(b"f", whole_file, ldb.varint(1), ldb.varint(1234), v8s.double(1.7e12), ldb.varint(1)),
            v8s.host(b"f", whole_file, ldb.varint(0), ldb.varint(0)),
        ),
        version=19,
    )

    assert _read(tmp_path, chrome, value) == [
        {"$type": "Blob", "blob_index_string": "uuid-0", "type": "image/png", "size": 70000},
        {
            "$type": "File", "path": "/p/a.txt", "name": "a.txt", "relative_path": "rel/a.txt", "blob_index_string": "uuid-1", "type": "text/plain",
            "has_snapshot": 1, "size": 1234, "last_modified_ms": 1.7e12, "is_user_visible": 1,
        },
        {
            "$type": "File", "path": "/p/a.txt", "name": "a.txt", "relative_path": "rel/a.txt", "blob_index_string": "uuid-1", "type": "text/plain",
            "has_snapshot": 0, "is_user_visible": 0,
        },
    ]  # fmt: skip


def test_before_blink_version_4_a_file_has_no_name_and_before_version_8_its_time_is_in_seconds(tmp_path: Path, chrome: Path) -> None:
    body = v8s.blink_utf8("/p/a.txt") + v8s.blink_utf8("uuid-1") + v8s.blink_utf8("text/plain")
    # Without Blink's envelope Blink's version is V8's, and before V8 version 13 a host object has no tag of V8's in front of it.
    value = v8s.v8(b"f" + body, version=3)

    assert _read(tmp_path, chrome, value) == {"$type": "File", "path": "/p/a.txt", "blob_index_string": "uuid-1", "type": "text/plain"}

    snapshot = v8s.blink_utf8("/p") + v8s.blink_utf8("n") + v8s.blink_utf8("r") + v8s.blink_utf8("u") + v8s.blink_utf8("t")
    value = v8s.v8(b"f" + snapshot + ldb.varint(1) + ldb.varint(9) + v8s.double(1700) + ldb.varint(1), version=7)
    assert _read(tmp_path, chrome, value)["last_modified_ms"] == 1_700_000


def test_a_file_list_is_whole_files_or_indexes(tmp_path: Path, chrome: Path) -> None:
    file = (
        v8s.blink_utf8("/p") + v8s.blink_utf8("n") + v8s.blink_utf8("r") + v8s.blink_utf8("u") + v8s.blink_utf8("t") + ldb.varint(0) + ldb.varint(1)
    )
    value = _blink(v8s.dense(v8s.host(b"l", ldb.varint(1), file), v8s.host(b"L", ldb.varint(2), ldb.varint(0), ldb.varint(3))))

    result = _read(tmp_path, chrome, value)

    assert result[0]["files"][0]["name"] == "n"
    assert result[1] == {"$type": "FileList", "files": [{"$type": "File", "index": 0}, {"$type": "File", "index": 3}]}


def test_image_data_and_geometry_objects(tmp_path: Path, chrome: Path) -> None:
    doubles = lambda *numbers: b"".join(v8s.double(number) for number in numbers)  # noqa: E731
    value = _blink(
        v8s.dense(
            v8s.host(
                b"#",
                ldb.varint(1),
                ldb.varint(1),
                ldb.varint(3),
                ldb.varint(0),
                ldb.varint(0),
                ldb.varint(2),
                ldb.varint(1),
                ldb.varint(8),
                bytes(range(8)),
            ),
            v8s.host(b"Q", doubles(1, 2, 3, 1)),
            v8s.host(b"W", doubles(0.5, 0, 0, 1)),
            v8s.host(b"E", doubles(1, 2, 3, 4)),
            v8s.host(b"R", doubles(0, 0, 5, 6)),
            v8s.host(b"T", doubles(*range(16))),
            v8s.host(b"I", doubles(1, 0, 0, 1, 5, 6)),
            v8s.host(b"Y", doubles(*([0] * 16))),
        )
    )

    result = _read(tmp_path, chrome, value)

    assert result[0] == {
        "$type": "ImageData",
        "predefined_color_space": 1,
        "image_data_pixel_format": 0,
        "width": 2,
        "height": 1,
        "pixel_data": "AAECAwQFBgc=",
    }
    assert result[1:5] == [
        {"$type": "DOMPoint", "x": 1, "y": 2, "z": 3, "w": 1},
        {"$type": "DOMPointReadOnly", "x": 0.5, "y": 0, "z": 0, "w": 1},
        {"$type": "DOMRect", "x": 1, "y": 2, "width": 3, "height": 4},
        {"$type": "DOMRectReadOnly", "x": 0, "y": 0, "width": 5, "height": 6},
    ]
    assert result[5]["p4"] == {"x": 12, "y": 13, "z": 14, "w": 15}
    assert result[6] == {"$type": "DOMMatrix", "values": [1, 0, 0, 1, 5, 6]}
    assert result[7] == {"$type": "DOMMatrix", "values": [0] * 16}


def test_image_data_before_blink_version_18_has_no_tags(tmp_path: Path, chrome: Path) -> None:
    value = _blink(v8s.host(b"#", ldb.varint(1), ldb.varint(1), ldb.varint(4), b"\x01\x02\x03\x04"), version=17)

    assert _read(tmp_path, chrome, value) == {"$type": "ImageData", "width": 1, "height": 1, "pixel_data": "AQIDBA=="}


def test_errors_and_the_file_system_and_webrtc_objects(tmp_path: Path, chrome: Path) -> None:
    value = _blink(
        v8s.dense(
            v8s.host(b"x", v8s.blink_utf8("NotFoundError"), v8s.blink_utf8("gone"), v8s.blink_utf8("")),
            v8s.host(b"q", v8s.blink_utf8("full"), v8s.blink_utf8(""), ldb.varint(1), v8s.double(10), ldb.varint(0), v8s.double(0)),
            v8s.host(b"d", ldb.varint(1), v8s.blink_utf8("fs"), v8s.blink_utf8("filesystem:https://a.test/")),
            v8s.host(b"n", v8s.blink_utf8("f.txt"), ldb.varint(0)),
            v8s.host(b"N", v8s.blink_utf8("dir"), ldb.varint(2)),
            v8s.host(b"k", v8s.blink_utf8("PRIVATE"), v8s.blink_utf8("CERT")),
        )
    )

    assert _read(tmp_path, chrome, value) == [
        {"$type": "DOMException", "name": "NotFoundError", "message": "gone", "stack": ""},
        {"$type": "QuotaExceededError", "message": "full", "stack": "", "has_quota": 1, "quota": 10, "has_requested": 0, "requested": 0},
        {"$type": "DOMFileSystem", "type": 1, "name": "fs", "root_url": "filesystem:https://a.test/"},
        {"$type": "FileSystemFileHandle", "name": "f.txt", "token_index": 0},
        {"$type": "FileSystemDirectoryHandle", "name": "dir", "token_index": 2},
        {"$type": "RTCCertificate", "pem_private_key": "PRIVATE", "pem_certificate": "CERT"},
    ]


def test_a_crypto_key_keeps_its_numbers_as_numbers(tmp_path: Path, chrome: Path) -> None:
    def numbers(*values: int) -> bytes:
        return b"".join(ldb.varint(number) for number in values)

    aes = v8s.host(b"K", b"\x01", numbers(1, 32), numbers(0b110), ldb.varint(4), b"\xde\xad\xbe\xef")
    rsa = v8s.host(b"K", b"\x04", numbers(13, 1, 2048), ldb.varint(3), b"\x01\x00\x01", numbers(6), numbers(0b11001), ldb.varint(1), b"\xaa")
    ec = v8s.host(b"K", b"\x05", numbers(14, 2, 1), numbers(0b1001), ldb.varint(0))
    value = _blink(v8s.dense(aes, rsa, ec))

    assert _read(tmp_path, chrome, value) == [
        {"$type": "CryptoKey", "sub_tag": 1, "algorithm_id": 1, "length_bytes": 32, "usages": 6, "key_data": "3q2+7w=="},
        {
            "$type": "CryptoKey", "sub_tag": 4, "algorithm_id": 13, "key_type": 1, "modulus_length_bits": 2048, "public_exponent": "AQAB",
            "hash_id": 6, "usages": 25, "key_data": "qg==",
        },
        {"$type": "CryptoKey", "sub_tag": 5, "algorithm_id": 14, "key_type": 2, "named_curve": 1, "usages": 9, "key_data": ""},
    ]  # fmt: skip


# ----------------------------------------------------------------------
# The envelope, the wrapper and the layers of a value
# ----------------------------------------------------------------------


def test_the_envelopes_of_every_blink_version_give_both_versions(tmp_path: Path, chrome: Path) -> None:
    body = v8s.dense(b"T", v8s.utf8("x"))
    trailer = b"\xa0\x01\x02\x03\x04"
    head = v8s.envelope(21, trailer=(0, len(trailer)))
    padded = v8s.v8(body, version=16)
    offset = len(head) + len(padded) + 3
    cases = {
        "21 with a trailer": (v8s.envelope(21, trailer=(offset, len(trailer))) + padded + b"\0\0\0" + trailer, 21, 16),
        "18": (v8s.envelope(18) + v8s.v8(body, version=15) + b"\0\0", 18, 15),
        "16": (v8s.envelope(16) + v8s.v8(body, version=13), 16, 13),
        "none, version 13": (v8s.v8(body, version=13), 13, 13),
    }
    for name, (value, blink, v8_version) in cases.items():
        context, row = _data(tmp_path / name.replace(" ", "_"), chrome, value)
        assert context.warnings == [], name
        assert (row["blink_version"], row["v8_version"], _json(row)) == (blink, v8_version, [True, "x"]), name
        (chrome / "alice").joinpath("x").exists()
        for path in chrome.rglob("000003.log"):
            path.unlink()


def test_a_value_with_its_bytes_swapped_in_pairs_is_read_after_swapping_them_back(tmp_path: Path, chrome: Path) -> None:
    value = v8s.v8(v8s.dense(v8s.utf8("old"), b"T"), version=9)
    value += b"\0" * (len(value) % 2)

    context, row = _data(tmp_path, chrome, v8s.swapped(value))

    assert context.warnings == []
    assert (row["blink_version"], row["v8_version"], _json(row)) == (9, 9, ["old", True])


def test_a_value_compressed_with_snappy_says_so(tmp_path: Path, chrome: Path) -> None:
    value = v8s.v8(v8s.dense(*([v8s.utf8("repeated text")] * 5)))

    context, row = _data(tmp_path, chrome, v8s.compressed(value))

    assert context.warnings == []
    assert (row["wrapping"], row["blob_path"], row["v8_version"], _json(row)) == ("snappy", None, 15, ["repeated text"] * 5)


def test_a_value_that_cannot_be_decompressed_is_unparsed_and_still_says_it_was_compressed(tmp_path: Path, chrome: Path) -> None:
    raw = b"\xff\x11\x02\x05abc"

    context, row = _data(tmp_path, chrome, raw)

    assert (row["wrapping"], row["value"], row["details"]) == ("snappy", None, {"unparsed_value": raw.hex()})
    assert _codes(context) == [UNPARSED]
    assert "cannot be decompressed" in context.warnings[0]


def _blob_record(chrome: Path, contents: bytes, *, wrapper: bytes | None = None, objects: bytes | None = None, sequence: int = 1) -> bytes:
    """A data put whose value is in a blob file and the external-object put that names the file (in one batch, as Chromium writes them)."""
    raw = wrapper if wrapper is not None else v8s.moved_to_blob(len(contents), 0)
    external = objects if objects is not None else idb.external_blob(1, "application/x-ssv", len(contents))
    operations = [("put", KEY, ldb.varint(2) + raw), ("put", idb.record_key(1, 1, 3, idb.key_string("k")), external)]
    _log(chrome, DIRECTORY, *operations, sequence=sequence)
    return raw


def test_a_value_moved_to_a_blob_file_is_read_from_the_file(tmp_path: Path, chrome: Path) -> None:
    contents = v8s.v8(v8s.obj(v8s.utf8("big"), v8s.utf8("x" * 40)))
    _blob(chrome, "1/00/1", contents)
    _blob_record(chrome, contents)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = _pick(rows, record_kind="data")
    assert (row["wrapping"], row["blob_path"], row["record_version"], _json(row)) == (
        "blob",
        f"alice/{BLOB_DIRECTORY}/1/00/1",
        2,
        {"big": "x" * 40},
    )
    assert row["details"] is None


def test_a_value_moved_to_a_blob_file_after_compression_says_blob_snappy(tmp_path: Path, chrome: Path) -> None:
    contents = v8s.compressed(v8s.v8(v8s.utf8("squeezed " * 10)))
    _blob(chrome, "1/00/1", contents)
    _blob_record(chrome, contents)

    _, rows = _run(tmp_path, chrome)

    row = _pick(rows, record_kind="data")
    assert (row["wrapping"], _json(row)) == ("blob_snappy", "squeezed " * 10)


@pytest.mark.parametrize("case", ["no file", "no external objects", "a link out of the artifact"])
def test_a_value_whose_blob_cannot_be_found_is_null_with_blob_absent_and_no_warning(tmp_path: Path, chrome: Path, case: str) -> None:
    contents = v8s.v8(b"T")
    if case == "no external objects":
        _log(chrome, DIRECTORY, ("put", KEY, ldb.varint(2) + v8s.moved_to_blob(len(contents), 0)))
    else:
        _blob_record(chrome, contents)
    if case == "a link out of the artifact":
        outside = tmp_path / "outside"
        outside.write_bytes(contents)
        link = _blob(chrome, "1/00/1")
        link.unlink()
        link.symlink_to(outside)

    context, rows = _run(tmp_path, chrome)

    row = _pick(rows, record_kind="data")
    assert context.warnings == []
    assert (row["value"], row["details"], row["wrapping"]) == (None, {"blob_absent": True}, "blob")
    assert row["blob_path"] == (None if case == "no external objects" else f"alice/{BLOB_DIRECTORY}/1/00/1")


def test_each_value_takes_the_external_objects_written_after_it_and_before_the_next_put_of_its_record(tmp_path: Path, chrome: Path) -> None:
    first, second = v8s.v8(v8s.utf8("first")), v8s.v8(v8s.utf8("second"))
    _blob(chrome, "1/00/1", first)
    _blob(chrome, "1/00/2", second)
    external = idb.record_key(1, 1, 3, idb.key_string("k"))
    operations = [
        ("put", KEY, ldb.varint(1) + v8s.moved_to_blob(len(first), 0)),
        ("put", external, idb.external_blob(1, "t", len(first))),
        ("put", KEY, ldb.varint(2) + v8s.moved_to_blob(len(second), 0)),
        ("put", external, idb.external_blob(2, "t", len(second))),
        ("put", KEY, ldb.varint(3) + v8s.moved_to_blob(len(second), 0)),  # no external objects follow before the end
    ]
    _log(chrome, DIRECTORY, *operations)

    _, rows = _run(tmp_path, chrome)

    data = sorted((row for row in rows if row["record_kind"] == "data"), key=lambda row: row["sequence"])
    assert [row["value"] and _json(row) for row in data] == ["first", "second", None]
    assert [row["details"] for row in data] == [None, None, {"blob_absent": True}]


@pytest.mark.parametrize("case", ["wrong size", "not the last object", "not a blob"])
def test_a_blob_value_that_does_not_match_its_external_objects_is_unparsed(tmp_path: Path, chrome: Path, case: str) -> None:
    contents = v8s.v8(b"T")
    _blob(chrome, "1/00/1", contents)
    if case == "wrong size":
        _blob_record(chrome, contents, wrapper=v8s.moved_to_blob(len(contents) + 1, 0))
    elif case == "not the last object":
        _blob_record(chrome, contents, objects=idb.external_blob(1, "t", 1) + idb.external_blob(2, "t", 1))
    else:
        _blob_record(chrome, contents, objects=idb.external_file(1, "t", 1, "f", 0))

    context, rows = _run(tmp_path, chrome)

    row = _pick(rows, record_kind="data")
    assert row["value"] is None
    assert "unparsed_value" in row["details"]
    assert _codes(context) == [UNPARSED]


def _long_nesting(depth: int) -> bytes:
    body = b"T"
    for _ in range(depth):
        body = v8s.dense(body)
    return v8s.v8(body)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("blink version 0", b"\x00\x01"),
        ("no V8 header", v8s.envelope(18) + b"T"),
        ("V8 newer than 16", v8s.v8(b"T", version=17)),
        ("V8 version 0", b"\xff\x00T"),
        ("an unknown tag", v8s.v8(b"%")),
        ("cut off", v8s.v8(b"o")),
        ("the number of properties is wrong", v8s.v8(b"o{" + ldb.varint(2))),
        ("data after the value", v8s.v8(b"T") + b"x"),
        ("a property twice", v8s.v8(v8s.obj(v8s.utf8("a"), b"T", v8s.utf8("a"), b"F"))),
        ("a reference to nothing", v8s.v8(b"^" + ldb.varint(0))),
        ("a key that is not a string or a number", v8s.v8(v8s.obj(b"T", b"T"))),
        ("a host object that is not stored", v8s.v8(v8s.host(b"M", ldb.varint(0)))),
        ("a shared array buffer", v8s.v8(b"u" + ldb.varint(0))),
        ("a view past its buffer", v8s.v8(v8s.array_buffer(b"ab") + v8s.view("B", 1, 5))),
        ("a view that is not aligned", v8s.v8(v8s.array_buffer(b"abcd") + v8s.view("W", 1, 2))),
        ("an Error that does not end", v8s.v8(b"rm" + v8s.utf8("m") + b"x")),
        ("an array longer than the value", v8s.v8(b"A" + ldb.varint(1000))),
        ("a two-byte string of odd length", v8s.v8(b"c" + ldb.varint(3) + b"abc")),
        ("a BigInt of thousands of digits", v8s.v8(b"Z" + ldb.varint(2 * 2200) + b"\xff" * 2200)),
        ("nested too deeply", _long_nesting(150)),
        ("a trailer that is not where the envelope says", v8s.envelope(21, trailer=(10**6, 4)) + v8s.v8(b"T")),
        ("data between the value and its trailer", v8s.envelope(21, trailer=(17, 0)) + v8s.v8(b"T") + b"\0x"),
    ],
)
def test_a_value_that_cannot_be_read_is_null_with_its_hexadecimal_and_a_warning_while_the_other_rows_stay(
    tmp_path: Path, chrome: Path, name: str, value: bytes
) -> None:
    other = idb.record_key(1, 1, 1, idb.key_string("fine"))
    _log(chrome, DIRECTORY, ("put", KEY, ldb.varint(1) + value), ("put", other, ldb.varint(1) + v8s.v8(b"T")))

    context, rows = _run(tmp_path, chrome)

    row = _pick(rows, primary_key='"k"')
    assert (row["value"], row["details"]) == (None, {"unparsed_value": value.hex()}), name
    assert _codes(context) == [UNPARSED], name
    assert "000003.log offset=" in context.warnings[0]
    assert _json(_pick(rows, primary_key='"fine"')) is True


def test_a_value_that_is_a_json_null_is_the_text_null_and_one_that_was_not_read_is_a_null_column(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        DIRECTORY,
        ("put", KEY, ldb.varint(1) + v8s.v8(b"0")),
        ("put", idb.record_key(1, 1, 1, idb.key_string("bad")), ldb.varint(1) + b"\x00\x01"),
    )

    _, rows = _run(tmp_path, chrome)

    assert _pick(rows, primary_key='"k"')["value"] == "null"
    assert _pick(rows, primary_key='"bad"')["value"] is None


def test_the_data_version_is_the_start_of_the_value_and_a_cut_off_one_is_unparsed(tmp_path: Path, chrome: Path) -> None:
    _log(chrome, DIRECTORY, ("put", KEY, b"\x80"), ("delete", idb.record_key(1, 1, 1, idb.key_string("gone"))))

    context, rows = _run(tmp_path, chrome)

    row = _pick(rows, primary_key='"k"')
    assert (row["record_version"], row["value"], row["details"]) == (None, None, {"unparsed_value": "80"})
    assert _codes(context) == [UNPARSED]
    deleted = _pick(rows, primary_key='"gone"')
    assert (deleted["operation"], deleted["value"], deleted["blink_version"], deleted["wrapping"]) == ("delete", None, None, None)


def test_a_blink_21_value_without_a_trailer_has_zero_for_the_offset_and_size_also_when_wrapped(tmp_path: Path, chrome: Path) -> None:
    plain = v8s.envelope(21, trailer=(0, 0)) + v8s.v8(v8s.obj(), version=16)

    context, row = _data(tmp_path, chrome, plain)
    assert context.warnings == []
    assert (row["blink_version"], row["v8_version"], _json(row)) == (21, 16, {})

    _, row = _data(tmp_path, chrome, v8s.compressed(plain))
    assert (row["wrapping"], _json(row)) == ("snappy", {})


def test_a_blob_file_that_is_there_but_cannot_be_read_is_unparsed_not_absent(tmp_path: Path, chrome: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    contents = v8s.v8(b"T")
    _blob(chrome, "1/00/1", contents)
    raw = _blob_record(chrome, contents)
    original = Path.read_bytes

    def failing(self: Path) -> bytes:
        if self.name == "1" and self.parent.name == "00":
            raise OSError(5, "Input/output error")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", failing)

    context, rows = _run(tmp_path, chrome)

    row = _pick(rows, record_kind="data")
    assert (row["value"], row["wrapping"], row["blob_path"]) == (None, "blob", f"alice/{BLOB_DIRECTORY}/1/00/1")
    assert row["details"] == {"unparsed_value": (b"\x02" + raw).hex()[2:]}
    assert _codes(context) == [UNPARSED]
    assert "Input/output error" in context.warnings[0]


@pytest.mark.parametrize("failing", ["is_file", "resolve"])
def test_a_blob_file_that_cannot_be_checked_is_unparsed_for_its_value_and_not_there_for_its_external_row(
    tmp_path: Path, chrome: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    contents = v8s.v8(b"T")
    _blob(chrome, "1/00/1", contents)
    _blob_record(chrome, contents)
    original = getattr(Path, failing)

    def broken(self: Path, *args: Any) -> Any:  # noqa: ANN401 -- the signature of the method it replaces
        if self.name == "1" and self.parent.name == "00":
            raise OSError(5, "Input/output error during stat")
        return original(self, *args)

    monkeypatch.setattr(Path, failing, broken)

    context, rows = _run(tmp_path, chrome)

    data = _pick(rows, record_kind="data")
    assert (data["value"], data["wrapping"], data["blob_path"]) == (None, "blob", f"alice/{BLOB_DIRECTORY}/1/00/1")
    assert _codes(context) == [UNPARSED]
    assert "Input/output error" in context.warnings[0]
    (item,) = json.loads(_pick(rows, record_kind="external_object")["value"])
    assert item["exists"] is False
