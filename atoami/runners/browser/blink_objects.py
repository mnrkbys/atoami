# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Blink's host objects inside a V8-serialized value, read into JSON (ADR-0097).

A host object is what Blink's ``V8ScriptValueDeserializer::ReadDOMObject`` and ``V8ScriptValueDeserializerForModules::ReadDOMObject``
read after V8's host-object tag (``serialization_tag.h``, commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``). Each object is a
``$type`` and the fields Blink wrote, in the order it wrote them, named after the variables of that code in snake_case. A number that
names a kind or a flag (an algorithm, a usage mask) stays a number; bytes are base64.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのIndexedDB」「JSONの形」.
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING

from atoami.runners.browser.indexeddb_keys import json_number
from atoami.runners.browser.v8_values import Unparsed

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.runners.browser.v8_values import V8Reader

_FILE_BLOB_VERSION, _FILE_NAME_VERSION, _INDEX_VERSION, _USER_VISIBLE_VERSION, _MILLISECONDS_VERSION, _IMAGE_TAGS_VERSION = 3, 4, 6, 7, 8, 18
_IMAGE_END, _IMAGE_COLOR_SPACE, _IMAGE_PIXEL_FORMAT = 0, 1, 3
_MATRIX_SIZE, _MATRIX_2D_SIZE = 16, 6


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _utf8(reader: V8Reader) -> str:
    """``ReadUTF8String``: a length and that many bytes of UTF-8, which must be valid."""
    raw = reader.raw(reader.varint())
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        msg = "a host object has text that is not UTF-8"
        raise Unparsed(msg) from None


def _doubles(reader: V8Reader, names: tuple[str, ...]) -> dict[str, object]:
    return {name: json_number(reader.double()) for name in names}


class BlinkObjects:
    """The reader of Blink's host objects for a value of Blink wire format ``version``."""

    def __init__(self, version: int) -> None:
        self.version = version

    def __call__(self, reader: V8Reader) -> object:
        tag = chr(reader.byte())
        readers: dict[str, Callable[[V8Reader], object]] = {
            "b": self._blob,
            "i": lambda r: self._index("Blob", r),
            "f": self._file,
            "e": lambda r: self._index("File", r),
            "l": lambda r: self._file_list(r, indexed=False),
            "L": lambda r: self._file_list(r, indexed=True),
            "#": self._image_data,
            "Q": lambda r: self._point("DOMPoint", r),
            "W": lambda r: self._point("DOMPointReadOnly", r),
            "E": lambda r: self._rect("DOMRect", r),
            "R": lambda r: self._rect("DOMRectReadOnly", r),
            "T": self._quad,
            "Y": lambda r: self._matrix("DOMMatrix", r, _MATRIX_SIZE),
            "U": lambda r: self._matrix("DOMMatrixReadOnly", r, _MATRIX_SIZE),
            "I": lambda r: self._matrix("DOMMatrix", r, _MATRIX_2D_SIZE),
            "O": lambda r: self._matrix("DOMMatrixReadOnly", r, _MATRIX_2D_SIZE),
            "x": self._dom_exception,
            "q": self._quota_exceeded,
            "K": self._crypto_key,
            "d": self._file_system,
            "n": lambda r: self._handle("FileSystemFileHandle", r),
            "N": lambda r: self._handle("FileSystemDirectoryHandle", r),
            "k": self._rtc_certificate,
        }
        if tag not in readers:
            msg = f"the host object tag {tag!r} is not one IndexedDB stores"
            raise Unparsed(msg)
        return readers[tag](reader)

    # ------------------------------------------------------------------
    # Blobs and files
    # ------------------------------------------------------------------

    def _blob(self, reader: V8Reader) -> object:
        if self.version < _FILE_BLOB_VERSION:
            msg = "a Blob is not readable before version 3"
            raise Unparsed(msg)
        blob_index_string, kind = _utf8(reader), _utf8(reader)
        return {"$type": "Blob", "blob_index_string": blob_index_string, "type": kind, "size": reader.varint64()}

    def _index(self, kind: str, reader: V8Reader) -> object:
        """A Blob or File that is only its position among the record's external objects."""
        if self.version < _INDEX_VERSION:
            msg = f"a {kind} index is not readable before version 6"
            raise Unparsed(msg)
        return {"$type": kind, "index": reader.varint()}

    def _file(self, reader: V8Reader) -> dict[str, object]:
        if self.version < _FILE_BLOB_VERSION:
            msg = "a File is not readable before version 3"
            raise Unparsed(msg)
        file: dict[str, object] = {"$type": "File", "path": _utf8(reader)}
        if self.version >= _FILE_NAME_VERSION:
            file["name"] = _utf8(reader)
            file["relative_path"] = _utf8(reader)
        file["blob_index_string"], file["type"] = _utf8(reader), _utf8(reader)
        has_snapshot = reader.varint() if self.version >= _FILE_NAME_VERSION else 0
        if self.version >= _FILE_NAME_VERSION:
            file["has_snapshot"] = has_snapshot
        if has_snapshot:
            file["size"] = reader.varint64()
            milliseconds = reader.double()
            file["last_modified_ms"] = json_number(milliseconds if self.version >= _MILLISECONDS_VERSION else milliseconds * 1000)
        if self.version >= _USER_VISIBLE_VERSION:
            file["is_user_visible"] = reader.varint()
        return file

    def _file_list(self, reader: V8Reader, *, indexed: bool) -> object:
        length = reader.varint()
        files: list[object] = []
        for _ in range(length):
            files.append(self._index("File", reader) if indexed else self._file(reader))
            if len(files) > len(reader.data):
                msg = "a FileList is longer than the value"
                raise Unparsed(msg)
        return {"$type": "FileList", "files": files}

    # ------------------------------------------------------------------
    # Images and geometry
    # ------------------------------------------------------------------

    def _image_data(self, reader: V8Reader) -> object:
        image: dict[str, object] = {"$type": "ImageData"}
        if self.version >= _IMAGE_TAGS_VERSION:
            while (tag := reader.varint()) != _IMAGE_END:
                if tag == _IMAGE_COLOR_SPACE:
                    image["predefined_color_space"] = reader.varint()
                elif tag == _IMAGE_PIXEL_FORMAT:
                    image["image_data_pixel_format"] = reader.varint()
                else:
                    msg = "an ImageData has an image tag that is not its own"
                    raise Unparsed(msg)
        image["width"], image["height"] = reader.varint(), reader.varint()
        image["pixel_data"] = _b64(reader.raw(reader.varint64()))
        return image

    @staticmethod
    def _point(kind: str, reader: V8Reader) -> object:
        return {"$type": kind, **_doubles(reader, ("x", "y", "z", "w"))}

    @staticmethod
    def _rect(kind: str, reader: V8Reader) -> object:
        return {"$type": kind, **_doubles(reader, ("x", "y", "width", "height"))}

    @staticmethod
    def _quad(reader: V8Reader) -> object:
        return {"$type": "DOMQuad", **{name: _doubles(reader, ("x", "y", "z", "w")) for name in ("p1", "p2", "p3", "p4")}}

    @staticmethod
    def _matrix(kind: str, reader: V8Reader, size: int) -> object:
        return {"$type": kind, "values": [json_number(reader.double()) for _ in range(size)]}

    # ------------------------------------------------------------------
    # Errors
    # ------------------------------------------------------------------

    @staticmethod
    def _dom_exception(reader: V8Reader) -> object:
        name, message = _utf8(reader), _utf8(reader)
        return {"$type": "DOMException", "name": name, "message": message, "stack": _utf8(reader)}

    @staticmethod
    def _quota_exceeded(reader: V8Reader) -> object:
        message, stack = _utf8(reader), _utf8(reader)
        error: dict[str, object] = {"$type": "QuotaExceededError", "message": message, "stack": stack}
        error["has_quota"] = reader.varint()
        error["quota"] = json_number(reader.double())
        error["has_requested"] = reader.varint()
        error["requested"] = json_number(reader.double())
        return error

    # ------------------------------------------------------------------
    # Web Crypto, file system, WebRTC
    # ------------------------------------------------------------------

    @staticmethod
    def _crypto_key(reader: V8Reader) -> object:
        """``ReadCryptoKey``: the sub tag says which properties follow; the usages and the key bytes close every form."""
        sub_tag = reader.byte()
        key: dict[str, object] = {"$type": "CryptoKey", "sub_tag": sub_tag}
        properties: dict[int, tuple[str, ...]] = {
            1: ("algorithm_id", "length_bytes"),
            2: ("length_bytes", "hash_id"),
            4: ("algorithm_id", "key_type", "modulus_length_bits", "public_exponent", "hash_id"),
            5: ("algorithm_id", "key_type", "named_curve"),
            6: ("algorithm_id",),
            7: ("algorithm_id", "key_type"),
            8: ("algorithm_id", "key_type"),
            9: ("algorithm_id", "key_type"),
        }
        if sub_tag not in properties:
            msg = "a CryptoKey has a sub tag that is unknown"
            raise Unparsed(msg)
        for name in properties[sub_tag]:
            if name == "public_exponent":
                key[name] = _b64(reader.raw(reader.varint()))
            else:
                key[name] = reader.varint()
        key["usages"] = reader.varint()
        key["key_data"] = _b64(reader.raw(reader.varint()))
        return key

    @staticmethod
    def _file_system(reader: V8Reader) -> object:
        raw_type, name = reader.varint(), _utf8(reader)
        return {"$type": "DOMFileSystem", "type": raw_type, "name": name, "root_url": _utf8(reader)}

    @staticmethod
    def _handle(kind: str, reader: V8Reader) -> object:
        name = _utf8(reader)
        return {"$type": kind, "name": name, "token_index": reader.varint()}

    @staticmethod
    def _rtc_certificate(reader: V8Reader) -> object:
        private_key = _utf8(reader)
        return {"$type": "RTCCertificate", "pem_private_key": private_key, "pem_certificate": _utf8(reader)}
