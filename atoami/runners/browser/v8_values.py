# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""V8's ``ValueDeserializer`` format read into JSON, without V8 (ADR-0097).

The format is that of ``src/objects/value-serializer.cc`` (V8 commit ``0bae090e3fe117f1e4a5bc4a2ca2bc2a3ceaac4f``, wire format
version 16 at most). A value is read the way ``ValueDeserializer::ReadObject`` reads it: the same tags, the same checks, and the
same object numbers (``next_id_``), so a ``$ref`` names the object V8 would have found. Host objects (tag ``\\``) are given to
the ``host`` callable, which is Blink's part (:mod:`blink_objects`).

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのIndexedDB」「JSONの形」.
"""

from __future__ import annotations

import base64
import math
import struct
from typing import TYPE_CHECKING, Any

from atoami.runners.browser.indexeddb_keys import iso_milliseconds, json_number

if TYPE_CHECKING:
    from collections.abc import Callable

#: The newest wire format this reader knows (V8's ``kLatestVersion``).
LATEST_VERSION = 16
#: How deep values nest before the reader gives up (V8 stops at its stack limit).
MAX_DEPTH = 100
_UINT32, _UINT64, _UINT8 = (1 << 32) - 1, (1 << 64) - 1, 0xFF
_MAX_VARINT_BYTES = 10
_UTF8_STRING_FROM, _FIRST_UNKNOWN_TAG_VERSION = 12, 13
_DENSE_UNDEFINED_VERSION = 11
_DENSE_FLAGS_VERSION = 14
_DOUBLE = struct.Struct("<d")
_JS_EXPONENT_SPLIT = "e"
_JS_INTEGER_LIMIT = 1e21


class Unparsed(Exception):  # noqa: N818 -- a reason, not an error of the program
    """A value that cannot be read; the message is the reason."""


_HOLE = {"$type": "hole"}
_UNDEFINED = {"$type": "undefined"}

_ERROR_PROTOTYPES = {
    ord("E"): "EvalError",
    ord("R"): "RangeError",
    ord("F"): "ReferenceError",
    ord("S"): "SyntaxError",
    ord("T"): "TypeError",
    ord("U"): "URIError",
}
_VIEW_TYPES = {
    ord("b"): ("Int8Array", 1),
    ord("B"): ("Uint8Array", 1),
    ord("C"): ("Uint8ClampedArray", 1),
    ord("w"): ("Int16Array", 2),
    ord("W"): ("Uint16Array", 2),
    ord("d"): ("Int32Array", 4),
    ord("D"): ("Uint32Array", 4),
    ord("h"): ("Float16Array", 2),
    ord("f"): ("Float32Array", 4),
    ord("F"): ("Float64Array", 8),
    ord("q"): ("BigInt64Array", 8),
    ord("Q"): ("BigUint64Array", 8),
    ord("?"): ("DataView", 1),
}
_NOT_IN_INDEXEDDB = {
    ord("u"): "a SharedArrayBuffer",
    ord("E"): "a shared immutable ArrayBuffer",
    ord("t"): "a transferred ArrayBuffer",
    ord("w"): "a WebAssembly module",
    ord("m"): "a WebAssembly memory",
    ord("p"): "a shared object",
}


def js_number_string(number: float) -> str:
    """A number as JavaScript's ``Number.prototype.toString`` writes it (the name of a numeric property key)."""
    if math.isnan(number):
        return "NaN"
    if math.isinf(number):
        return "Infinity" if number > 0 else "-Infinity"
    if number == int(number) and abs(number) < _JS_INTEGER_LIMIT:
        return str(int(number))
    mantissa, _, exponent = repr(number).partition(_JS_EXPONENT_SPLIT)
    return f"{mantissa}e{exponent[0]}{exponent[1:].lstrip('0')}" if exponent else mantissa


def decimal(number: int) -> str:
    """An integer as decimal text; a number with more digits than Python converts is a value that cannot be written."""
    try:
        return str(number)
    except ValueError:
        msg = "a BigInt has too many digits"
        raise Unparsed(msg) from None


class V8Reader:
    """One value of V8's serialization format, read from ``data`` at ``position``."""

    def __init__(self, data: bytes, position: int, version: int, host: Callable[[V8Reader], object]) -> None:
        self.data = data
        self.position = position
        self.version = version
        self.host = host
        #: One entry per object number: the bytes of an ArrayBuffer, or None for any other object.
        self.objects: list[bytes | None] = []

    # ------------------------------------------------------------------
    # Primitives
    # ------------------------------------------------------------------

    def need(self, length: int) -> None:
        if length < 0 or self.position + length > len(self.data):
            msg = "the value is cut off"
            raise Unparsed(msg)

    def byte(self) -> int:
        self.need(1)
        self.position += 1
        return self.data[self.position - 1]

    def varint(self, mask: int = _UINT32) -> int:
        value = shift = 0
        for _ in range(_MAX_VARINT_BYTES):
            byte = self.byte()
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value & mask
        msg = "a varint is longer than ten bytes"
        raise Unparsed(msg)

    def varint64(self) -> int:
        return self.varint(_UINT64)

    def zigzag(self) -> int:
        number = self.varint()
        return (number >> 1) ^ -(number & 1)

    def double(self) -> float:
        self.need(_DOUBLE.size)
        self.position += _DOUBLE.size
        return _DOUBLE.unpack_from(self.data, self.position - _DOUBLE.size)[0]

    def raw(self, length: int) -> bytes:
        self.need(length)
        self.position += length
        return self.data[self.position - length : self.position]

    def peek_tag(self) -> int | None:
        """The next tag, past the padding that aligns two-byte strings; None at the end."""
        position = self.position
        while position < len(self.data) and self.data[position] == 0:
            position += 1
        return self.data[position] if position < len(self.data) else None

    def tag(self) -> int:
        while self.position < len(self.data) and self.data[self.position] == 0:
            self.position += 1
        return self.byte()

    def new_id(self) -> int:
        self.objects.append(None)
        return len(self.objects) - 1

    # ------------------------------------------------------------------
    # Strings
    # ------------------------------------------------------------------

    def _string_of(self, tag: int) -> str | None:
        """The string a string tag introduces, or None when the tag is not one."""
        if tag == ord("S"):
            return self.raw(self.varint()).decode("utf-8", errors="replace")
        if tag == ord('"'):
            return self.raw(self.varint()).decode("latin-1")
        if tag == ord("c"):
            length = self.varint()
            if length % 2:
                msg = "a two-byte string has an odd length"
                raise Unparsed(msg)
            return self.raw(length).decode("utf-16-le", errors="surrogatepass")
        return None

    def string(self) -> str:
        """``ReadString``: before version 12 a bare UTF-8 string, after it a value that must be a string."""
        if self.version < _UTF8_STRING_FROM:
            return self.raw(self.varint()).decode("utf-8", errors="replace")
        text = self._string_of(self.tag())
        if text is None:
            msg = "a string was expected"
            raise Unparsed(msg)
        return text

    def _key(self) -> str:
        """A property key: a string or a number (``IsValidObjectKey``)."""
        tag = self.tag()
        while tag == ord("?"):  # the object count a serializer may write before any value
            self.varint()
            tag = self.tag()
        text = self._string_of(tag)
        if text is not None:
            return text
        if tag == ord("I"):
            return str(self.zigzag())
        if tag == ord("U"):
            return str(self.varint())
        if tag == ord("N"):
            return js_number_string(self.double())
        msg = "a property key is neither a string nor a number"
        raise Unparsed(msg)

    # ------------------------------------------------------------------
    # Values
    # ------------------------------------------------------------------

    def value(self, depth: int = 0) -> object:
        """``ReadObject``: one value, with the view that may follow an ArrayBuffer folded into it."""
        if depth > MAX_DEPTH:
            msg = "values are nested too deeply"
            raise Unparsed(msg)
        result, buffer = self._object(depth)
        if buffer is not None and self.peek_tag() == ord("V"):
            self.tag()
            return self._view(result, buffer)
        return result

    def _object(self, depth: int) -> tuple[object, bytes | None]:
        tag = self.tag()
        if tag == ord("?"):
            self.varint()
            return self._object(depth)
        simple = self._simple(tag)
        if simple is not _NOT_SIMPLE:
            return simple, None
        text = self._string_of(tag)
        if text is not None:
            return text, None
        container = self._container(tag, depth)
        if container is not _NOT_SIMPLE:
            return container, None
        if tag == ord("^"):
            number = self.varint()
            if number >= len(self.objects):
                msg = "a reference names an object that was not read"
                raise Unparsed(msg)
            return {"$ref": number}, self.objects[number]
        return self._buffer_or_host(tag)

    def _simple(self, tag: int) -> object:
        """The values that are not objects (no object number): constants, numbers and BigInts."""
        constants = {ord("_"): _UNDEFINED, ord("0"): None, ord("T"): True, ord("F"): False}
        if tag in constants:
            return constants[tag]
        if tag == ord("I"):
            return self.zigzag()
        if tag == ord("U"):
            return self.varint()
        if tag == ord("N"):
            return json_number(self.double())
        if tag == ord("Z"):
            return {"$type": "bigint", "value": decimal(self._bigint())}
        return _NOT_SIMPLE

    def _bigint(self) -> int:
        bitfield = self.varint()
        magnitude = int.from_bytes(self.raw(bitfield >> 1), "little")
        return -magnitude if bitfield & 1 else magnitude

    def _container(self, tag: int, depth: int) -> object:
        """The objects that hold other values, and the ones with a fixed form (dates, wrappers, regular expressions, errors)."""
        readers: dict[int, Callable[[], object]] = {
            ord("o"): lambda: self._plain_object(depth),
            ord("a"): lambda: self._sparse_array(depth),
            ord("A"): lambda: self._dense_array(depth),
            ord("D"): self._date,
            ord("R"): self._regexp,
            ord(";"): lambda: self._map(depth),
            ord("'"): lambda: self._set(depth),
            ord("r"): lambda: self._error(depth),
        }
        if tag in readers:
            return readers[tag]()
        if tag in (ord("y"), ord("x"), ord("n"), ord("z"), ord("s")):
            return self._wrapper(tag)
        return _NOT_SIMPLE

    def _buffer_or_host(self, tag: int) -> tuple[object, bytes | None]:
        if tag in (ord("B"), ord("~"), ord("C")):
            return self._array_buffer(resizable=tag == ord("~"))
        if tag in _NOT_IN_INDEXEDDB:
            msg = f"{_NOT_IN_INDEXEDDB[tag]} is not stored in IndexedDB"
            raise Unparsed(msg)
        if tag == ord("\\") or self.version < _FIRST_UNKNOWN_TAG_VERSION:
            if tag != ord("\\"):
                self.position -= 1  # before version 13 a tag V8 does not know starts a host object
            self.new_id()
            return self.host(self), None
        msg = f"the tag {tag:#04x} is unknown"
        raise Unparsed(msg)

    # ------------------------------------------------------------------
    # Containers
    # ------------------------------------------------------------------

    def _properties(self, end: str, depth: int) -> dict[str, object]:
        """``ReadJSObjectProperties``: key and value pairs up to the end tag, then the count that the serializer wrote."""
        properties: dict[str, object] = {}
        while True:
            tag = self.peek_tag()
            if tag is None:
                msg = "the value is cut off"
                raise Unparsed(msg)
            if tag == ord(end):
                self.tag()
                return properties
            key = self._key()
            if key in properties:
                msg = "an object has a property twice"
                raise Unparsed(msg)
            properties[key] = self.value(depth + 1)

    def _counted(self, properties: dict[str, object]) -> None:
        if self.varint() != len(properties):
            msg = "the number of properties is not the one written"
            raise Unparsed(msg)

    def _plain_object(self, depth: int) -> object:
        self.new_id()
        properties = self._properties("{", depth)
        self._counted(properties)
        if "$type" in properties or "$ref" in properties:
            return {"$type": "object", "properties": properties}
        return properties

    def _sparse_array(self, depth: int) -> object:
        length = self.varint()
        self.new_id()
        properties = self._properties("@", depth)
        self._counted(properties)
        if self.varint() != length:
            msg = "the length of an array is not the one written"
            raise Unparsed(msg)
        return {"$type": "sparse_array", "length": length, "properties": properties}

    def _dense_array(self, depth: int) -> object:
        length = self.varint()
        if length > len(self.data) - self.position:
            msg = "an array is longer than the value"
            raise Unparsed(msg)
        self.new_id()
        items: list[object] = []
        for _ in range(length):
            if self.peek_tag() == ord("-"):
                self.tag()
                items.append(_HOLE)
                continue
            item = self.value(depth + 1)
            items.append(_HOLE if self.version < _DENSE_UNDEFINED_VERSION and item == _UNDEFINED else item)
        properties = self._properties("$", depth)
        self._counted(properties)
        if self.varint() != length:
            msg = "the length of an array is not the one written"
            raise Unparsed(msg)
        return {"$type": "array", "items": items, "properties": properties} if properties else items

    def _map(self, depth: int) -> object:
        self.new_id()
        entries: list[list[object]] = []
        while self.peek_tag() != ord(":"):
            if self.peek_tag() is None:
                msg = "the value is cut off"
                raise Unparsed(msg)
            entries.append([self.value(depth + 1), self.value(depth + 1)])
        self.tag()
        if self.varint() != 2 * len(entries):
            msg = "the length of a Map is not the one written"
            raise Unparsed(msg)
        return {"$type": "map", "entries": entries}

    def _set(self, depth: int) -> object:
        self.new_id()
        values: list[object] = []
        while self.peek_tag() != ord(","):
            if self.peek_tag() is None:
                msg = "the value is cut off"
                raise Unparsed(msg)
            values.append(self.value(depth + 1))
        self.tag()
        if self.varint() != len(values):
            msg = "the length of a Set is not the one written"
            raise Unparsed(msg)
        return {"$type": "set", "values": values}

    # ------------------------------------------------------------------
    # Objects with a fixed form
    # ------------------------------------------------------------------

    def _date(self) -> object:
        milliseconds = self.double()
        self.new_id()
        return {"$type": "date", "value": iso_milliseconds(milliseconds)}

    def _wrapper(self, tag: int) -> object:
        self.new_id()
        if tag == ord("y"):
            return {"$type": "Boolean", "value": True}
        if tag == ord("x"):
            return {"$type": "Boolean", "value": False}
        if tag == ord("n"):
            return {"$type": "Number", "value": json_number(self.double())}
        if tag == ord("z"):
            return {"$type": "BigInt", "value": decimal(self._bigint())}
        return {"$type": "String", "value": self.string()}

    def _regexp(self) -> object:
        self.new_id()
        pattern = self.string()
        return {"$type": "regexp", "pattern": pattern, "flags": self.varint()}

    def _error(self, depth: int) -> object:
        self.new_id()
        tag = self.varint(_UINT8)
        error: dict[str, object] = {"$type": "error", "prototype": "Error"}
        if tag in _ERROR_PROTOTYPES:
            error["prototype"] = _ERROR_PROTOTYPES[tag]
            tag = self.varint(_UINT8)
        if tag == ord("m"):
            error["message"] = self.string()
            tag = self.varint(_UINT8)
        if tag == ord("s"):
            error["stack"] = self.string()
            tag = self.varint(_UINT8)
        if tag == ord("c"):
            error["cause"] = self.value(depth + 1)
            tag = self.varint(_UINT8)
        if tag != ord("."):
            msg = "an Error does not end where it should"
            raise Unparsed(msg)
        return error

    # ------------------------------------------------------------------
    # Binary data
    # ------------------------------------------------------------------

    def _array_buffer(self, *, resizable: bool) -> tuple[object, bytes]:
        number = self.new_id()
        length = self.varint64()
        if resizable and self.varint64() < length:
            msg = "a resizable ArrayBuffer is longer than its maximum"
            raise Unparsed(msg)
        contents = self.raw(length)
        self.objects[number] = contents
        return {"$type": "ArrayBuffer", "base64": base64.b64encode(contents).decode("ascii")}, contents

    def _view(self, backing: object, buffer: bytes) -> object:
        """``ReadJSArrayBufferView``: a typed array or DataView over ``buffer``, which stays whole in the JSON (or is its reference)."""
        kind = self.varint(_UINT8)
        offset, length = self.varint64(), self.varint64()
        if offset > len(buffer) or length > len(buffer) - offset:
            msg = "a view reaches beyond its ArrayBuffer"
            raise Unparsed(msg)
        if self.version >= _DENSE_FLAGS_VERSION:
            self.varint()
        self.new_id()
        if kind not in _VIEW_TYPES:
            msg = "a view is of a kind that is unknown"
            raise Unparsed(msg)
        name, width = _VIEW_TYPES[kind]
        if offset % width or length % width:
            msg = "a view is not aligned to its elements"
            raise Unparsed(msg)
        return {"$type": name, "buffer": backing, "byte_offset": offset, "byte_length": length}


_NOT_SIMPLE: Any = object()
