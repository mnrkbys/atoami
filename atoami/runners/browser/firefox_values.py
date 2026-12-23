# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Firefox's IndexedDB values read into JSON: Snappy and SpiderMonkey's structured clone, without SpiderMonkey (ADR-0103).

A value is a structured clone (``js/src/vm/StructuredClone.cpp``, mozilla-firefox/firefox commit
``89415c1695a2dce8bac4ede24d1e095ec49a725d``): 8-byte little-endian words, each a tag (the high 32 bits) and data (the low 32 bits), or a
double. The reader follows ``JSStructuredCloneReader`` -- the same tags, the same checks and the same object numbers (``allObjs``) -- so
a ``$ref`` names the object SpiderMonkey would have found. The tags from ``0xFFFF8000`` up are the DOM's (``StructuredCloneTags.h``)
and are read as ``IndexedDatabase.cpp`` and the classes' ``ReadStructuredClone`` read them.

Docs: docs/design/10-normalized-schema.md 10.11「FirefoxのIndexedDB」.
"""

from __future__ import annotations

import base64
import math
import struct
from typing import TYPE_CHECKING

from atoami.runners.browser.indexeddb_keys import iso_milliseconds, json_number
from atoami.runners.browser.leveldb import snappy_expand
from atoami.runners.browser.v8_values import MAX_DEPTH, Unparsed, decimal

if TYPE_CHECKING:
    from collections.abc import Callable

#: Expanded data larger than this is not read (a corrupt length would otherwise allocate it).
MAX_EXPANDED = 1 << 30
_WORD = 8
_UINT32 = (1 << 32) - 1
_UINT64 = (1 << 64) - 1
_INT32_MIN, _INT32_MAX = -(1 << 31), (1 << 31) - 1
_MAX_TIME = 8.64e15

# ----------------------------------------------------------------------
# Snappy
# ----------------------------------------------------------------------

_FRAME_BLOCK = 1 << 16  # ``snappy::kBlockSize``
_FRAME_HEADER = 4
_STREAM_IDENTIFIER, _COMPRESSED_CHUNK = 0xFF, 0x00
_STREAM_NAME = b"sNaPpY"
_CRC_MASK = 0xA282EAD8


def expand_raw(data: bytes) -> bytes:
    """``snappy::RawUncompress`` of the BLOB in ``object_data.data``."""
    declared = _declared_length(data)
    if declared > MAX_EXPANDED:
        msg = "the compressed value expands to more than the reader takes"
        raise Unparsed(msg)
    expanded = snappy_expand(data)
    if expanded is None:
        msg = "the value cannot be decompressed"
        raise Unparsed(msg)
    return expanded


def _declared_length(data: bytes) -> int:
    value = shift = 0
    for byte in data[:5]:
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value
    msg = "the value cannot be decompressed"
    raise Unparsed(msg)


def expand_framed(data: bytes) -> bytes:
    """The file of an external value: ``SnappyUncompressInputStream``'s framing (``SnappyFrameUtils``).

    A stream identifier first, then compressed chunks; any other kind of chunk is an error there, as is a chunk whose CRC does not match.
    """
    output = bytearray()
    position = 0
    first = True
    while position < len(data):
        if position + _FRAME_HEADER > len(data):
            msg = "the file ends inside a chunk header"
            raise Unparsed(msg)
        kind, length = data[position], int.from_bytes(data[position + 1 : position + _FRAME_HEADER], "little")
        body = data[position + _FRAME_HEADER : position + _FRAME_HEADER + length]
        if len(body) != length:
            msg = "the file ends inside a chunk"
            raise Unparsed(msg)
        position += _FRAME_HEADER + length
        if first and kind != _STREAM_IDENTIFIER:
            msg = "the file does not start with a stream identifier"
            raise Unparsed(msg)
        first = False
        if kind == _STREAM_IDENTIFIER:
            if body != _STREAM_NAME:
                msg = "the stream identifier is not sNaPpY"
                raise Unparsed(msg)
        elif kind == _COMPRESSED_CHUNK:
            output += _chunk(body)
        else:
            msg = f"the chunk type {kind:#04x} is not one Firefox reads"
            raise Unparsed(msg)
        if len(output) > MAX_EXPANDED:
            msg = "the compressed value expands to more than the reader takes"
            raise Unparsed(msg)
    return bytes(output)


def _chunk(body: bytes) -> bytes:
    if len(body) < 4:  # noqa: PLR2004 -- the CRC
        msg = "a chunk is shorter than its CRC"
        raise Unparsed(msg)
    crc, compressed = int.from_bytes(body[:4], "little"), body[4:]
    if _declared_length(compressed) > _FRAME_BLOCK:
        msg = "a chunk expands to more than one block"
        raise Unparsed(msg)
    expanded = snappy_expand(compressed)
    if expanded is None:
        msg = "a chunk cannot be decompressed"
        raise Unparsed(msg)
    if crc != _masked_crc(expanded):
        msg = "the CRC of a chunk does not match"
        raise Unparsed(msg)
    return expanded


_CRC32C_TABLE = [0] * 256
for _index in range(256):
    _state = _index
    for _ in range(8):
        _state = (_state >> 1) ^ (0x82F63B78 if _state & 1 else 0)
    _CRC32C_TABLE[_index] = _state


def _crc32c(data: bytes) -> int:
    """``ComputeCrc32c(~0, ...)``: CRC-32C from an all-ones state, without the final inversion (a file of Firefox 59 says so)."""
    state = _UINT32
    for byte in data:
        state = _CRC32C_TABLE[(state ^ byte) & 0xFF] ^ (state >> 8)
    return state


def _masked_crc(data: bytes) -> int:
    crc = _crc32c(data)
    return ((((crc >> 15) | (crc << 17)) & _UINT32) + _CRC_MASK) & _UINT32


# ----------------------------------------------------------------------
# Tags
# ----------------------------------------------------------------------

_FLOAT_MAX = 0xFFF00000
_HEADER = 0xFFF10000
(
    _NULL, _UNDEFINED, _BOOLEAN, _INT32, _STRING, _DATE, _REGEXP, _ARRAY, _OBJECT, _ARRAY_BUFFER_V2, _BOOLEAN_OBJECT, _STRING_OBJECT,
    _NUMBER_OBJECT, _BACK_REFERENCE, _DO_NOT_USE_1, _DO_NOT_USE_2, _TYPED_ARRAY_V2, _MAP, _SET, _END_OF_KEYS, _DO_NOT_USE_3,
    _DATA_VIEW_V2, _SAVED_FRAME,
) = range(0xFFFF0000, 0xFFFF0000 + 23)  # fmt: skip
_SHARED_ARRAY_BUFFER, _SHARED_WASM_MEMORY = 0xFFFF0000 + 27, 0xFFFF0000 + 28
(_BIGINT, _BIGINT_OBJECT, _ARRAY_BUFFER, _TYPED_ARRAY, _DATA_VIEW, _ERROR, _RESIZABLE_ARRAY_BUFFER, _GROWABLE_SHARED_ARRAY_BUFFER,
 _IMMUTABLE_ARRAY_BUFFER) = range(0xFFFF0000 + 29, 0xFFFF0000 + 38)  # fmt: skip
_TYPED_ARRAY_V1_MIN, _TYPED_ARRAY_V1_MAX = 0xFFFF0100, 0xFFFF0108

#: SpiderMonkey's ``Scalar::Type`` to the name of its typed array and the width of an element.
_VIEWS = {
    0: ("Int8Array", 1), 1: ("Uint8Array", 1), 2: ("Int16Array", 2), 3: ("Uint16Array", 2), 4: ("Int32Array", 4), 5: ("Uint32Array", 4),
    6: ("Float32Array", 4), 7: ("Float64Array", 8), 8: ("Uint8ClampedArray", 1), 9: ("BigInt64Array", 8), 10: ("BigUint64Array", 8),
    11: ("Float16Array", 2),
}  # fmt: skip
_V1_LAST, _UINT8_CLAMPED = 8, 8

# The DOM's tags (``StructuredCloneTags.h``).
_DOM_BLOB, _DOM_FILE_WITHOUT_LASTMODIFIEDDATE, _DOM_FILELIST, _DOM_MUTABLEFILE, _DOM_FILE, _DOM_WASM_MODULE = range(0xFFFF8001, 0xFFFF8007)
_DOM_IMAGEDATA, _DOM_DOMPOINT, _DOM_DOMPOINTREADONLY = 0xFFFF8007, 0xFFFF8008, 0xFFFF8009
_DOM_DOMQUAD, _DOM_RTCCERTIFICATE, _DOM_DOMRECT, _DOM_DOMRECTREADONLY = 0xFFFF800E, 0xFFFF800F, 0xFFFF8010, 0xFFFF8011
_DOM_DOMMATRIX, _DOM_URLSEARCHPARAMS, _DOM_DOMMATRIXREADONLY, _DOM_DOMEXCEPTION = 0xFFFF8013, 0xFFFF8014, 0xFFFF8015, 0xFFFF8016
_DOM_CRYPTOKEY = 0xFFFF800A
_DOM_NULL_PRINCIPAL, _DOM_SYSTEM_PRINCIPAL, _DOM_CONTENT_PRINCIPAL, _DOM_EXPANDED_PRINCIPAL = 0xFFFF800B, 0xFFFF800C, 0xFFFF800D, 0xFFFF8012
_DOM_QUOTAEXCEEDEDERROR = 0xFFFF8017
_DOM_FILESYSTEMHANDLE, _DOM_FILESYSTEMFILEHANDLE, _DOM_FILESYSTEMDIRECTORYHANDLE = 0xFFFF8019, 0xFFFF801A, 0xFFFF801B
_JSPRINCIPALS, _NULL_JSPRINCIPALS, _RECONSTRUCTED_SYSTEM, _RECONSTRUCTED_NOT_SYSTEM = range(0xFFFF0000 + 23, 0xFFFF0000 + 27)
_PRINCIPALS = {
    _DOM_NULL_PRINCIPAL: "NullPrincipal",
    _DOM_SYSTEM_PRINCIPAL: "SystemPrincipal",
    _DOM_CONTENT_PRINCIPAL: "ContentPrincipal",
    _DOM_EXPANDED_PRINCIPAL: "ExpandedPrincipal",
}
_HANDLE_KINDS = {0: _DOM_FILESYSTEMFILEHANDLE, 1: _DOM_FILESYSTEMDIRECTORYHANDLE}  # ``FileSystemHandleKind``: file, directory
_HANDLE_NAMES = {_DOM_FILESYSTEMFILEHANDLE: "FileSystemFileHandle", _DOM_FILESYSTEMDIRECTORYHANDLE: "FileSystemDirectoryHandle"}
_RTCCERTIFICATE_VERSION = 1
_AGGREGATE_ERROR = 2
_CRYPTOKEY_VERSION = _KEY_ALGORITHM_VERSION = 1
#: ``KeyAlgorithmProxy::KeyAlgorithmType``: AES, HMAC, RSA, EC, KDF, OKP, MLKEM.
_AES, _HMAC, _RSA, _EC, _KDF, _OKP, _MLKEM = range(7)
_COLOR_SPACES = 1  # ``MaxContiguousEnumValue<PredefinedColorSpace>``: srgb and display-p3

# RegExp flags: SpiderMonkey's bits (``js/public/RegExpFlags.h``) and V8's, flag by flag.
_REGEXP_FLAGS = {0x01: 0x02, 0x02: 0x01, 0x04: 0x04, 0x08: 0x08, 0x10: 0x10, 0x20: 0x20, 0x40: 0x80, 0x80: 0x100}
_REGEXP_ALL, _REGEXP_UNICODE, _REGEXP_UNICODE_SETS = 0xFF, 0x10, 0x80

_HOLE = {"$type": "hole"}
_UNDEFINED_VALUE = {"$type": "undefined"}
_LAST_INDEX = _UINT32 - 1


def _is_index(name: str) -> bool:
    return name.isascii() and name.isdigit() and (name == "0" or name[0] != "0") and int(name) <= _LAST_INDEX


def _utf8(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


# ----------------------------------------------------------------------
# The reader
# ----------------------------------------------------------------------


class CloneReader:
    """One structured clone, read from ``data``; ``file_count`` is the number of items in the row's ``file_ids``."""

    def __init__(self, data: bytes, file_count: int) -> None:
        self.data = data
        self.position = 0
        self.file_count = file_count
        #: One entry per ``allObjs`` slot: the bytes of an ArrayBuffer, or None for any other object.
        self.objects: list[bytes | None] = []
        #: One entry per ``allObjs`` slot: what the object is, and ``pending`` while a typed array or a DOM object is being read (its slot is not an object yet).
        self.kinds: list[str] = []

    # -- primitives ------------------------------------------------------

    def need(self, length: int) -> None:
        if length < 0 or self.position + length > len(self.data):
            msg = "the value is cut off"
            raise Unparsed(msg)

    def pair(self) -> tuple[int, int]:
        self.need(_WORD)
        word = int.from_bytes(self.data[self.position : self.position + _WORD], "little")
        self.position += _WORD
        return word >> 32, word & _UINT32

    def peek_tag(self) -> int:
        self.need(_WORD)
        return int.from_bytes(self.data[self.position + 4 : self.position + _WORD], "little")

    def double(self) -> float:
        self.need(_WORD)
        self.position += _WORD
        return struct.unpack_from("<d", self.data, self.position - _WORD)[0]

    def uint64(self) -> int:
        self.need(_WORD)
        self.position += _WORD
        return int.from_bytes(self.data[self.position - _WORD : self.position], "little")

    def raw(self, length: int) -> bytes:
        """``length`` bytes, then the padding to the next word (``SCInput::readArray``)."""
        self.need(length)
        start = self.position
        self.position = min(len(self.data), start + ((length + _WORD - 1) // _WORD) * _WORD)
        return self.data[start : start + length]

    def new_id(self, kind: str = "object") -> int:
        self.objects.append(None)
        self.kinds.append(kind)
        return len(self.objects) - 1

    def is_kind(self, value: object, kind: str, types: tuple[str, ...]) -> bool:
        """Whether ``value`` is an object of the ``kind`` (one of the ``types`` of JSON), or a reference to one."""
        if isinstance(value, dict) and "$ref" in value and len(value) == 1:
            return self.kinds[value["$ref"]] == kind
        return (isinstance(value, list) and "array" in types) or (isinstance(value, dict) and value.get("$type") in types)

    def string(self, data: int) -> str:
        """``readString``: the low 30 bits count the characters, the top bit says Latin-1."""
        count, latin1, has_buffer = data & ((1 << 30) - 1), bool(data >> 31), bool(data & (1 << 30))
        if has_buffer:
            msg = "a string is a pointer to a buffer, which a file does not hold"
            raise Unparsed(msg)
        if latin1:
            return self.raw(count).decode("latin-1")
        return self.raw(2 * count).decode("utf-16-le", errors="surrogatepass")

    # -- the whole value -------------------------------------------------

    def read(self) -> object:
        """``JSStructuredCloneReader::read``: the header, the value, and nothing after it."""
        if len(self.data) % _WORD:
            msg = "the length of the clone is not a multiple of 8"
            raise Unparsed(msg)
        self.need(_WORD)
        if self.peek_tag() == _HEADER:
            _, scope = self.pair()
            if scope not in (0, 2, 3):  # 0 is the scope that old IndexedDB clones wrote wrongly
                msg = "the structured clone scope is not one IndexedDB stores"
                raise Unparsed(msg)
        value = self.value(0)
        if self.position != len(self.data):
            msg = "there is data after the value"
            raise Unparsed(msg)
        return value

    # -- values ----------------------------------------------------------

    def value(self, depth: int) -> object:
        if depth > MAX_DEPTH:
            msg = "values are nested too deeply"
            raise Unparsed(msg)
        tag, data = self.pair()
        return self._read(tag, data, depth)

    def _read(self, tag: int, data: int, depth: int) -> object:
        simple = self._simple(tag, data)
        if simple is not _NOT_SIMPLE:
            return simple
        if tag in _CONTAINERS:
            return getattr(self, _CONTAINERS[tag])(tag, data, depth)
        binary = self._binary(tag, data)
        if binary is not _NOT_SIMPLE:
            return binary
        if tag <= _FLOAT_MAX:
            return json_number(struct.unpack("<d", (tag << 32 | data).to_bytes(_WORD, "little"))[0])
        if tag in _UNSUPPORTED:
            msg = f"{_UNSUPPORTED[tag]} is not stored in IndexedDB"
            raise Unparsed(msg)
        return self._dom(tag, data)

    def _binary(self, tag: int, data: int) -> object:
        """A back reference, an ArrayBuffer, or a view of one."""
        if tag == _BACK_REFERENCE:
            if data >= len(self.objects) or self.kinds[data] == "pending":
                msg = "a back reference names an object that was not read"
                raise Unparsed(msg)
            return {"$ref": data}
        if tag in _BUFFER_TAGS:
            return self._array_buffer(tag, data)[0]
        if tag in (_TYPED_ARRAY, _TYPED_ARRAY_V2) or _TYPED_ARRAY_V1_MIN <= tag <= _TYPED_ARRAY_V1_MAX:
            return self._typed_array(tag, data)
        if tag in (_DATA_VIEW, _DATA_VIEW_V2):
            return self._data_view(tag, data)
        return _NOT_SIMPLE

    def _simple(self, tag: int, data: int) -> object:
        """The values that are not objects, and the wrappers of them (which are)."""
        constants = {_NULL: None, _UNDEFINED: _UNDEFINED_VALUE}
        if tag in constants:
            return constants[tag]
        if tag in (_INT32, _BOOLEAN, _STRING):
            return {
                _INT32: lambda: data - (1 << 32) if data > _INT32_MAX else data,
                _BOOLEAN: lambda: bool(data),
                _STRING: lambda: self.string(data),
            }[tag]()
        if tag == _BIGINT:
            return {"$type": "bigint", "value": decimal(self._bigint(data))}
        if tag in _WRAPPERS:
            self.new_id()
            return {"$type": _WRAPPERS[tag], "value": self._wrapped(tag, data)}
        return _NOT_SIMPLE

    def _wrapped(self, tag: int, data: int) -> object:
        if tag == _BOOLEAN_OBJECT:
            return bool(data)
        if tag == _STRING_OBJECT:
            return self.string(data)
        if tag == _NUMBER_OBJECT:
            return json_number(self.double())
        return decimal(self._bigint(data))

    def _bigint(self, data: int) -> int:
        """``readBigInt``: the low 31 bits count the 64-bit digits, the top bit is the sign."""
        magnitude = int.from_bytes(self.raw_words(data & ((1 << 31) - 1)), "little")
        return -magnitude if data >> 31 else magnitude

    def raw_words(self, count: int) -> bytes:
        return self.raw(_WORD * count)

    # -- containers ------------------------------------------------------

    def _key(self) -> str | None:
        """The key of a property: a string, or an integer (a number that is an int32 is one). None is the end of a legacy object."""
        tag, data = self.pair()
        if tag == _NULL:
            return None
        if tag == _STRING:
            return self.string(data)
        if tag == _INT32:
            return str(data - (1 << 32) if data > _INT32_MAX else data)
        if tag <= _FLOAT_MAX:
            number = struct.unpack("<d", (tag << 32 | data).to_bytes(_WORD, "little"))[0]
            if math.isfinite(number) and number == int(number) and _INT32_MIN <= number <= _INT32_MAX and (number or math.copysign(1, number) > 0):
                return str(int(number))
        msg = "a property key was expected"
        raise Unparsed(msg)

    def _properties(self, depth: int) -> dict[str, object]:
        """Key and value pairs up to the end of the keys (or the null that old data used)."""
        properties: dict[str, object] = {}
        while self.peek_tag() != _END_OF_KEYS:
            key = self._key()
            if key is None:
                return properties
            properties[key] = self.value(depth + 1)
        self.pair()
        return properties

    def _object(self, tag: int, data: int, depth: int) -> object:  # noqa: ARG002
        self.new_id()
        properties = self._properties(depth)
        if "$type" in properties or "$ref" in properties:
            return {"$type": "object", "properties": properties}
        return properties

    def _array(self, tag: int, data: int, depth: int) -> object:  # noqa: ARG002
        self.new_id("array")
        properties = self._properties(depth)
        elements = {int(name): value for name, value in properties.items() if _is_index(name)}
        others = {name: value for name, value in properties.items() if not _is_index(name)}
        length = max(data, max(elements, default=-1) + 1)
        if length > len(self.data) // _WORD:
            return {"$type": "sparse_array", "length": length, "properties": properties}
        items = [elements.get(index, _HOLE) for index in range(length)]
        return {"$type": "array", "items": items, "properties": others} if others else items

    def _map(self, tag: int, data: int, depth: int) -> object:  # noqa: ARG002
        self.new_id()
        entries: list[list[object]] = []
        while self.peek_tag() != _END_OF_KEYS:
            entries.append([self.value(depth + 1), self.value(depth + 1)])
        self.pair()
        return {"$type": "map", "entries": entries}

    def _set(self, tag: int, data: int, depth: int) -> object:  # noqa: ARG002
        self.new_id()
        values: list[object] = []
        while self.peek_tag() != _END_OF_KEYS:
            values.append(self.value(depth + 1))
        self.pair()
        return {"$type": "set", "values": values}

    def _date(self, tag: int, data: int, depth: int) -> object:  # noqa: ARG002
        milliseconds = self.double()
        if not math.isnan(milliseconds) and (
            not math.isfinite(milliseconds)
            or abs(milliseconds) > _MAX_TIME
            or milliseconds != int(milliseconds)
            or (milliseconds == 0 and math.copysign(1, milliseconds) < 0)
        ):
            msg = "a date is not a time value"
            raise Unparsed(msg)
        self.new_id()
        return {"$type": "date", "value": iso_milliseconds(milliseconds)}

    def _regexp(self, tag: int, data: int, depth: int) -> object:  # noqa: ARG002
        if data & _REGEXP_ALL != data or (data & _REGEXP_UNICODE and data & _REGEXP_UNICODE_SETS):
            msg = "a regular expression has flags that do not exist"
            raise Unparsed(msg)
        string_tag, string_data = self.pair()
        if string_tag != _STRING:
            msg = "the source of a regular expression is not a string"
            raise Unparsed(msg)
        pattern = self.string(string_data)
        self.new_id()
        flags = sum(v8 for spidermonkey, v8 in _REGEXP_FLAGS.items() if data & spidermonkey)
        return {"$type": "regexp", "pattern": pattern, "flags": flags}

    # -- binary data -----------------------------------------------------

    def _array_buffer(self, tag: int, data: int) -> tuple[object, bytes]:
        maximum = None
        if tag == _ARRAY_BUFFER_V2:
            length = data
        else:
            length = self.uint64()
            if tag == _RESIZABLE_ARRAY_BUFFER:
                maximum = self.uint64()
        if maximum is not None and length > maximum:
            msg = "a resizable ArrayBuffer is longer than its maximum"
            raise Unparsed(msg)
        contents = self.raw(length)
        number = self.new_id()
        self.objects[number] = contents
        return {"$type": "ArrayBuffer", "base64": base64.b64encode(contents).decode("ascii")}, contents

    def _buffer(self) -> tuple[object, bytes]:
        """The ArrayBuffer a view is over: read here, or one that came before."""
        tag, data = self.pair()
        if tag == _BACK_REFERENCE:
            if data < len(self.objects) and (contents := self.objects[data]) is not None:
                return {"$ref": data}, contents
        elif tag in _BUFFER_TAGS:
            return self._array_buffer(tag, data)
        msg = "a view is not over an ArrayBuffer"
        raise Unparsed(msg)

    def _typed_array(self, tag: int, data: int) -> object:
        v1 = _TYPED_ARRAY_V1_MIN <= tag <= _TYPED_ARRAY_V1_MAX
        if tag == _TYPED_ARRAY_V2:
            kind, count = self.uint64(), data
        elif tag == _TYPED_ARRAY:
            kind, count = data, self.uint64()
        else:
            kind, count = tag - _TYPED_ARRAY_V1_MIN, data
        if kind not in _VIEWS or (v1 and kind > _V1_LAST):
            msg = "a typed array is of a kind that is unknown"
            raise Unparsed(msg)
        name, width = _VIEWS[kind]
        number = self.new_id("pending")
        if v1:
            contents = self.raw(count * width)
            backing: object = {"$type": "ArrayBuffer", "base64": base64.b64encode(contents).decode("ascii")}
            offset = 0
        else:
            backing, contents = self._buffer()
            offset = self.uint64()
        auto = count == _UINT64
        length = (len(contents) - offset) // width * width if auto else count * width
        if offset > len(contents) or length > len(contents) - offset or offset % width:
            msg = "a typed array reaches beyond its ArrayBuffer"
            raise Unparsed(msg)
        self.kinds[number] = "object"
        return {"$type": name, "buffer": backing, "byte_offset": offset, "byte_length": length}

    def _data_view(self, tag: int, data: int) -> object:
        length = data if tag == _DATA_VIEW_V2 else self.uint64()
        number = self.new_id("pending")
        backing, contents = self._buffer()
        offset = self.uint64()
        if length == _UINT64:
            length = max(0, len(contents) - offset)
        if offset > len(contents) or length > len(contents) - offset:
            msg = "a DataView reaches beyond its ArrayBuffer"
            raise Unparsed(msg)
        self.kinds[number] = "object"
        return {"$type": "DataView", "buffer": backing, "byte_offset": offset, "byte_length": length}

    # -- the DOM's objects -----------------------------------------------

    def _dom(self, tag: int, data: int) -> object:
        readers: dict[int, Callable[[int, int], object]] = {
            _DOM_BLOB: self._blob,
            _DOM_FILE: self._blob,
            _DOM_FILE_WITHOUT_LASTMODIFIEDDATE: self._blob,
            _DOM_MUTABLEFILE: self._mutable_file,
            _DOM_FILELIST: self._file_list,
            _DOM_WASM_MODULE: self._wasm_module,
            _DOM_URLSEARCHPARAMS: self._url_search_params,
            _DOM_DOMPOINT: lambda t, _d: self._point("DOMPoint", t),
            _DOM_DOMPOINTREADONLY: lambda t, _d: self._point("DOMPointReadOnly", t),
            _DOM_DOMRECT: lambda t, _d: self._rect("DOMRect", t),
            _DOM_DOMRECTREADONLY: lambda t, _d: self._rect("DOMRectReadOnly", t),
            _DOM_DOMQUAD: lambda t, _d: self._quad(t),
            _DOM_DOMMATRIX: lambda t, _d: self._matrix("DOMMatrix", t),
            _DOM_DOMMATRIXREADONLY: lambda t, _d: self._matrix("DOMMatrixReadOnly", t),
            _DOM_IMAGEDATA: lambda t, _d: self._image_data(t),
            _DOM_DOMEXCEPTION: lambda t, _d: self._dom_exception(t),
            _DOM_RTCCERTIFICATE: lambda t, _d: self._rtc_certificate(t),
            _DOM_CRYPTOKEY: lambda t, _d: self._crypto_key(t),
            _DOM_QUOTAEXCEEDEDERROR: lambda t, _d: self._quota_exceeded(t),
            _DOM_FILESYSTEMHANDLE: lambda t, _d: self._file_system_handle(t),
            _DOM_FILESYSTEMFILEHANDLE: lambda t, _d: self._file_system_handle(t),
            _DOM_FILESYSTEMDIRECTORYHANDLE: lambda t, _d: self._file_system_handle(t),
            **{principal: lambda t, _d: self._principal(t) for principal in _PRINCIPALS},
        }
        if tag not in readers:
            msg = f"the tag {tag:#010x} is not one IndexedDB stores"
            raise Unparsed(msg)
        number = self.new_id("pending")  # ``callbacks->read`` is given its slot of ``allObjs`` before it reads
        result = readers[tag](tag, data)
        self.kinds[number] = "object"
        return result

    def _index(self, index: int) -> int:
        if index >= self.file_count:
            msg = "a Blob or File names a file that is not in file_ids"
            raise Unparsed(msg)
        return index

    def _byte_string(self) -> str:
        """``StructuredCloneReadString``: a 32-bit length in a word of its own, then the UTF-8 bytes."""
        return _utf8(self.raw(int.from_bytes(self.raw(4), "little")))

    def _blob(self, tag: int, index: int) -> object:
        self._index(index)
        size = int.from_bytes(self.raw(_WORD), "little")
        blob: dict[str, object] = {"$type": "Blob" if tag == _DOM_BLOB else "File", "index": index, "size": size, "type": self._byte_string()}
        if tag != _DOM_BLOB:
            modified = int.from_bytes(self.raw(_WORD), "little", signed=True) if tag == _DOM_FILE else None
            blob["name"] = self._byte_string()
            if modified is not None:
                blob["last_modified_ms"] = modified
        return blob

    def _mutable_file(self, tag: int, index: int) -> object:  # noqa: ARG002
        self._index(index)
        file_type = self._byte_string()
        return {"$type": "MutableFile", "index": index, "type": file_type, "name": self._byte_string()}

    def _file_list(self, tag: int, count: int) -> object:  # noqa: ARG002
        if count > self.file_count:
            msg = "a FileList is longer than file_ids"
            raise Unparsed(msg)
        files: list[object] = []
        for _ in range(count):
            file_tag, index = self.pair()
            if file_tag != _DOM_FILE:
                msg = "a FileList holds something that is not a File"
                raise Unparsed(msg)
            files.append(self._blob(file_tag, index))
        return {"$type": "FileList", "files": files}

    def _wasm_module(self, tag: int, flags: int) -> object:  # noqa: ARG002
        bytecode, compiled = self.pair()
        if bytecode >= self.file_count or compiled >= self.file_count:
            msg = "a WebAssembly module names a file that is not in file_ids"
            raise Unparsed(msg)
        return {"$type": "WebAssemblyModule", "bytecode_index": bytecode, "compiled_index": compiled}

    def _dom_string(self) -> str:
        """``StructuredCloneHolder::ReadString``: the length in a word, then that many UTF-16 characters."""
        length, _ = self.pair()
        return self.raw(2 * length).decode("utf-16-le", errors="surrogatepass")

    def _url_search_params(self, tag: int, data: int) -> object:  # noqa: ARG002
        count, _ = self.pair()
        params = []
        for _ in range(count):
            key = self._dom_string()
            params.append([key, self._dom_string()])
        return {"$type": "URLSearchParams", "params": params}

    def _doubles(self, names: tuple[str, ...]) -> dict[str, object]:
        return {name: json_number(self.double()) for name in names}

    def _point(self, kind: str, tag: int) -> object:  # noqa: ARG002
        return {"$type": kind, **self._doubles(("x", "y", "z", "w"))}

    def _rect(self, kind: str, tag: int) -> object:  # noqa: ARG002
        return {"$type": kind, **self._doubles(("x", "y", "width", "height"))}

    def _quad(self, tag: int) -> object:  # noqa: ARG002
        return {"$type": "DOMQuad", **{name: self._doubles(("x", "y", "z", "w")) for name in ("p1", "p2", "p3", "p4")}}

    def _matrix(self, kind: str, tag: int) -> object:  # noqa: ARG002
        is_2d = self.raw(1)[0]
        return {"$type": kind, "values": [json_number(self.double()) for _ in range(6 if is_2d == 1 else 16)]}

    def _image_data(self, tag: int) -> object:  # noqa: ARG002
        width, height = self.pair()
        color_space, _ = self.pair()
        array_tag, array_data = self.pair()
        if not (array_tag in (_TYPED_ARRAY, _TYPED_ARRAY_V2) or _TYPED_ARRAY_V1_MIN <= array_tag <= _TYPED_ARRAY_V1_MAX):
            msg = "an ImageData does not hold a typed array"
            raise Unparsed(msg)
        pixels = self._typed_array(array_tag, array_data)
        if color_space > _COLOR_SPACES or not isinstance(pixels, dict) or pixels["$type"] != "Uint8ClampedArray":
            msg = "an ImageData has a colour space or pixels that it cannot have"
            raise Unparsed(msg)
        if pixels["byte_length"] != width * height * 4:
            msg = "the pixels of an ImageData are not the size of its image"
            raise Unparsed(msg)
        return {"$type": "ImageData", "width": width, "height": height, "color_space": color_space, "data": pixels}

    def _dom_exception(self, tag: int) -> object:  # noqa: ARG002
        self.raw(4)  # reserved
        result = int.from_bytes(self.raw(4), "little")
        message = self._js_string()
        name = self._js_string()
        code = int.from_bytes(self.raw(2), "little")
        return {"$type": "DOMException", "name": name, "message": message, "code": code, "result": result}

    def _js_string(self) -> str:
        """``JS_ReadString`` of a byte string: the characters are the bytes of a UTF-8 text."""
        tag, data = self.pair()
        if tag != _STRING:
            msg = "a string was expected"
            raise Unparsed(msg)
        text = self.string(data)
        try:
            return _utf8(text.encode("latin-1"))
        except UnicodeEncodeError:
            return text

    def _rtc_certificate(self, tag: int) -> object:  # noqa: ARG002
        version, auth_type = self.pair()
        if version != _RTCCERTIFICATE_VERSION:
            msg = "an RTCCertificate is of a version that is unknown"
            raise Unparsed(msg)
        high, low = self.pair()
        private_key = self._dom_string()
        length, zero = self.pair()
        if zero or length == 0:
            msg = "an RTCCertificate has no certificate"
            raise Unparsed(msg)
        certificate = base64.b64encode(self.raw(length)).decode("ascii")
        return {
            "$type": "RTCCertificate",
            "auth_type": auth_type,
            "expires": high << 32 | low,
            "private_key": private_key,
            "certificate": certificate,
        }

    def _principal(self, tag: int) -> dict[str, object]:
        """``ReadPrincipalInfo`` after the tag: the strings of a principal, and for an expanded one the principals it holds."""
        name = _PRINCIPALS[tag]
        if tag == _DOM_SYSTEM_PRINCIPAL:
            return {"$type": name}
        if tag == _DOM_EXPANDED_PRINCIPAL:
            count, _ = self.pair()
            self.need(count * _WORD)
            allowlist = []
            for _ in range(count):
                inner, _ = self.pair()
                if inner not in _PRINCIPALS:
                    msg = "an expanded principal holds something that is not a principal"
                    raise Unparsed(msg)
                allowlist.append(self._principal(inner))
            return {"$type": name, "allowlist": allowlist}
        suffix_length, spec_length = self.pair()
        suffix, spec = _utf8(self.raw(suffix_length)), _utf8(self.raw(spec_length))
        origin_length, reserved = self.pair()
        origin = _utf8(self.raw(origin_length))
        is_void, base_length = self.pair()
        if reserved or is_void > 1 or (is_void and base_length):
            msg = "a principal is not written the way Firefox writes it"
            raise Unparsed(msg)
        base_domain = None if is_void else _utf8(self.raw(base_length))
        return {"$type": name, "origin_attributes_suffix": suffix, "spec": spec, "origin_no_suffix": origin, "base_domain": base_domain}

    def _file_system_handle(self, tag: int) -> object:
        kind = _HANDLE_KINDS.get(int.from_bytes(self.raw(4), "little"))
        if kind is None or tag not in (_DOM_FILESYSTEMHANDLE, kind):
            msg = "a file system handle is not of the kind its tag says"
            raise Unparsed(msg)
        entry_id = self.raw(32).hex()
        name = self._dom_string()
        principal_tag, _ = self.pair()
        if principal_tag not in _PRINCIPALS:
            msg = "a file system handle has no principal"
            raise Unparsed(msg)
        return {"$type": _HANDLE_NAMES[kind], "entry_id": entry_id, "name": name, "storage_key": self._principal(principal_tag)}

    def _crypto_buffer(self) -> bytes:
        """``ReadBuffer``: the length in a word whose other half is 0, then the bytes."""
        length, zero = self.pair()
        if zero:
            msg = "a buffer of a CryptoKey is not written the way Firefox writes it"
            raise Unparsed(msg)
        return self.raw(length)

    def _crypto_key(self, tag: int) -> object:  # noqa: ARG002
        attributes, version = self.pair()
        if version != _CRYPTOKEY_VERSION:
            msg = "a CryptoKey is of a version that is unknown"
            raise Unparsed(msg)
        buffers = {name: self._crypto_buffer() for name in ("symmetric_key", "private_key", "public_key")}
        key: dict[str, object] = {"$type": "CryptoKey", "attributes": attributes}
        key.update({name: base64.b64encode(raw).decode("ascii") for name, raw in buffers.items() if raw})
        key["algorithm"] = self._key_algorithm()
        return key

    def _key_algorithm(self) -> dict[str, object]:
        """``KeyAlgorithmProxy::ReadStructuredClone``."""
        algorithm: dict[str, object] = {"name": self._dom_string()}
        kind, version = self.pair()
        if version != _KEY_ALGORITHM_VERSION or kind > _MLKEM:
            msg = "a key algorithm is of a version or a kind that is unknown"
            raise Unparsed(msg)
        algorithm["type"] = kind
        if kind == _AES:
            algorithm["length"] = self.pair()[0]
        elif kind == _HMAC:
            algorithm["length"] = self.pair()[0]
            algorithm["hash"] = self._dom_string()
        elif kind == _RSA:
            algorithm["modulus_length"] = self.pair()[0]
            algorithm["public_exponent"] = base64.b64encode(self._crypto_buffer()).decode("ascii")
            algorithm["hash"] = self._dom_string()
        elif kind == _EC:
            algorithm["named_curve"] = self._dom_string()
        return algorithm

    def _quota_exceeded(self, tag: int) -> object:  # noqa: ARG002
        self.raw(4)  # reserved
        result = int.from_bytes(self.raw(4), "little")
        message = self._js_string()
        has_quota, has_requested = self.pair()
        quota, requested = json_number(self.double()), json_number(self.double())
        return {
            "$type": "QuotaExceededError",
            "message": message,
            "result": result,
            "quota": quota if has_quota else None,
            "requested": requested if has_requested else None,
        }

    # -- Error and SavedFrame --------------------------------------------

    def _expect(self, kind: type | tuple[type, ...], what: str) -> object:
        value = self.value(1)
        if not isinstance(value, kind) or (isinstance(value, bool) and kind is int):
            msg = f"{what} is not what an Error or a SavedFrame holds there"
            raise Unparsed(msg)
        return value

    def _uint32(self, what: str) -> int:
        number = self._expect(int, what)
        if not _INT32_MIN <= number <= _INT32_MAX:  # type: ignore[operator]
            msg = f"{what} is not an int32"
            raise Unparsed(msg)
        return int(number) & _UINT32  # type: ignore[call-overload]

    def _error(self, tag: int, kind: int, depth: int) -> object:  # noqa: ARG002
        """``readErrorHeader`` and ``readErrorFields``: the message, whether there is a cause, the file and the position; then cause, errors and stack."""
        if kind not in _ERROR_NAMES:
            msg = "an Error is of a type that is invalid"
            raise Unparsed(msg)
        message = self.value(1)
        if message is not None and not isinstance(message, str):
            msg = "the message of an Error is not a string"
            raise Unparsed(msg)
        has_cause = self._expect(bool, "hasCause")
        file_name = self._expect(str, "the file name of an Error")
        line, column = self._uint32("the line of an Error"), self._uint32("the column of an Error")
        self.new_id()
        cause, errors, stack = self.value(depth + 1), self.value(depth + 1), self.value(depth + 1)
        end, _ = self.pair()
        if end != _END_OF_KEYS:
            msg = "an Error has a child that it cannot have"
            raise Unparsed(msg)
        aggregate = kind == _AGGREGATE_ERROR
        if (
            (not has_cause and cause is not None)
            or (not aggregate and errors is not None)
            or (aggregate and not self.is_kind(errors, "array", ("array", "sparse_array")))
        ):
            msg = "an Error has a field that its type cannot have"
            raise Unparsed(msg)
        if stack is not None and not self.is_kind(stack, "saved_frame", ("SavedFrame",)):
            msg = "the stack of an Error is not a SavedFrame"
            raise Unparsed(msg)
        error: dict[str, object] = {"$type": "error", "prototype": _ERROR_NAMES[kind]}
        if message is not None:
            error["message"] = message
        error.update(file_name=file_name, line_number=line, column_number=column)
        if has_cause:
            error["cause"] = cause
        if aggregate:
            error["errors"] = errors
        if stack is not None:
            error["stack"] = stack
        return error

    def _frame_principals(self, tag: int) -> object:
        if tag == _JSPRINCIPALS:
            principal, _ = self.pair()
            if principal not in _PRINCIPALS:
                msg = "a SavedFrame has principals that are not a principal"
                raise Unparsed(msg)
            return self._principal(principal)
        names = {_NULL_JSPRINCIPALS: None, _RECONSTRUCTED_SYSTEM: "system", _RECONSTRUCTED_NOT_SYSTEM: "not_system"}
        if tag not in names:
            msg = "a SavedFrame has principals that are invalid"
            raise Unparsed(msg)
        return names[tag]

    def _frame(self, principals_tag: int) -> dict[str, object]:
        """``readSavedFrameHeader``."""
        principals = self._frame_principals(principals_tag)
        first = self.value(1)
        if isinstance(first, bool):
            muted, source = first, self._expect(str, "the source of a SavedFrame")
        elif isinstance(first, str):
            muted, source = True, first  # older data has no mutedErrors
        else:
            msg = "a SavedFrame has no source"
            raise Unparsed(msg)
        line, column = self._uint32("the line of a SavedFrame"), self._uint32("the column of a SavedFrame")
        name, cause = self.value(1), self.value(1)
        if not (name is None or isinstance(name, str)) or not (cause is None or isinstance(cause, str)):
            msg = "the name or the cause of a SavedFrame is not a string"
            raise Unparsed(msg)
        return {
            "source": source,
            "line": line,
            "column": column,
            "function_display_name": name,
            "async_cause": cause,
            "muted_errors": muted,
            "principals": principals,
        }

    def _saved_frame(self, tag: int, principals_tag: int, depth: int) -> object:  # noqa: ARG002
        """A SavedFrame and its parents: each header, then the null that ends the chain, then the end of the keys of each frame."""
        frames: list[object] = []
        while True:
            frames.append(self._frame(principals_tag))
            self.new_id("saved_frame")
            parent_tag, parent_data = self.pair()
            if parent_tag == _SAVED_FRAME:
                principals_tag = parent_data
                if len(frames) > len(self.data) // _WORD:
                    msg = "a SavedFrame chain is longer than the value"
                    raise Unparsed(msg)
                continue
            if parent_tag == _BACK_REFERENCE and parent_data < len(self.objects) and self.kinds[parent_data] == "saved_frame":
                frames.append({"$ref": parent_data})
            elif parent_tag != _NULL:
                msg = "the parent of a SavedFrame is not a SavedFrame"
                raise Unparsed(msg)
            break
        for _ in range(len(frames) - (1 if isinstance(frames[-1], dict) and "$ref" in frames[-1] else 0)):
            end, _ = self.pair()
            if end != _END_OF_KEYS:
                msg = "a SavedFrame has a child that it cannot have"
                raise Unparsed(msg)
        return {"$type": "SavedFrame", "frames": frames}


_NOT_SIMPLE = object()
_WRAPPERS = {_BOOLEAN_OBJECT: "Boolean", _STRING_OBJECT: "String", _NUMBER_OBJECT: "Number", _BIGINT_OBJECT: "BigInt"}
_BUFFER_TAGS = (_ARRAY_BUFFER_V2, _ARRAY_BUFFER, _RESIZABLE_ARRAY_BUFFER, _IMMUTABLE_ARRAY_BUFFER)
_CONTAINERS = {
    _ERROR: "_error",
    _SAVED_FRAME: "_saved_frame",
    _OBJECT: "_object", _ARRAY: "_array", _MAP: "_map", _SET: "_set", _DATE: "_date", _REGEXP: "_regexp",
}  # fmt: skip
_ERROR_NAMES = {
    0: "Error",
    2: "AggregateError",
    3: "EvalError",
    4: "RangeError",
    5: "ReferenceError",
    7: "SyntaxError",
    8: "TypeError",
    9: "URIError",
}  # fmt: skip
_UNSUPPORTED = {
    _SHARED_ARRAY_BUFFER: "a SharedArrayBuffer",
    _GROWABLE_SHARED_ARRAY_BUFFER: "a growable SharedArrayBuffer",
    _SHARED_WASM_MEMORY: "a shared WebAssembly memory",
}


def decode_value(data: bytes, file_count: int) -> object:
    """The JSON-ready form of the structured clone ``data``; raises ``Unparsed`` with the reason when it cannot be read."""
    try:
        return CloneReader(data, file_count).read()
    except (struct.error, OverflowError, ValueError) as error:
        msg = f"the value is not a structured clone ({error})"
        raise Unparsed(msg) from None


__all__ = ["MAX_EXPANDED", "CloneReader", "Unparsed", "decode_value", "expand_framed", "expand_raw"]
