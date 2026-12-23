# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The value of an IndexedDB ``data`` record: Blink's wrapping, Blink's envelope, then V8's serialization (ADR-0097).

The layers are those of Blink's ``idb_value_wrapping.cc`` and ``serialized_script_value.cc`` (commit
``c395e00902199ca565d42f97edfb8fd7dfc41dd6``): a value may be compressed with Snappy or moved into a blob file, may have its bytes
swapped in pairs (written before April 2017), and from Blink wire format 16 on is led by an envelope that holds Blink's own
version (and, from 21, the place of a trailer) before V8's header.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのIndexedDB」「値の読み方(data)」.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from atoami.runners.browser.blink_objects import BlinkObjects
from atoami.runners.browser.leveldb import snappy_expand
from atoami.runners.browser.v8_values import LATEST_VERSION, Unparsed, V8Reader

_VERSION_TAG = 0xFF
_WRAPPER_VERSION = 0x11
_COMPRESSED, _BLOB = 2, 1
_WRAPPER_HEADER = 3
#: The first Blink wire format with an envelope of its own, and the first that records a trailer in it.
_ENVELOPE_VERSION, _TRAILER_VERSION = 16, 21
_TRAILER_TAG = 0xFE
_TRAILER_HEADER = 1 + 8 + 4
#: The tags a Blink wire format 0 value may start with, which no later format's version byte can be (``IsV0VersionTag``).
_V0_TAGS = frozenset(b"#@DINRSU[bfl{")
_MIN_UNSWAPPED_SIZE = 4
_MAX_VERSION_BYTES = 5


@dataclass(slots=True)
class Value:
    """What reading a ``data`` value gave: the JSON and the layers it came through, or the reason it could not be read."""

    value: object | None = None
    blink_version: int | None = None
    v8_version: int | None = None
    wrapping: str | None = None
    blob_path: str | None = None
    #: The value was moved to a blob file that cannot be read (or whose external objects cannot be found).
    blob_absent: bool = False
    reason: str | None = None


class BlobUnreadable(Exception):  # noqa: N818 -- a reason, not an error of the program
    """A blob file that is there but cannot be read: not a file Chromium deleted, so its value is unread rather than absent."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(reason)
        self.path = path


#: Reads a blob file by the number of the blob: its path relative to the artifact and its bytes, None when there is no such file; BlobUnreadable when it is there and cannot be read.
BlobReader = Callable[[int], "tuple[str, bytes | None]"]


def _varint32(data: bytes, position: int) -> tuple[int, int]:
    value = shift = 0
    for index in range(_MAX_VERSION_BYTES):
        if position + index >= len(data):
            break
        byte = data[position + index]
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, position + index + 1
    msg = "a version is cut off"
    raise Unparsed(msg)


def _expand(data: bytes) -> bytes:
    expanded = snappy_expand(data)
    if expanded is None:
        msg = "the value cannot be decompressed"
        raise Unparsed(msg)
    return expanded


def _blob(raw: bytes, result: Value, objects: Callable[[], list[dict[str, Any]] | None], read_blob: BlobReader) -> bytes | None:
    """``FF 11 01``, the size of the blob and its place among the external objects: the contents of the blob file, None when absent."""
    result.wrapping = "blob"
    size, position = _varint32(raw, _WRAPPER_HEADER)
    index, _ = _varint32(raw, position)
    items = objects()
    if items is None:
        result.blob_absent = True
        return None
    # Chromium keeps the wrapper blob last among the record's blobs (``IDBValueUnwrapper::Parse``).
    if index != len(items) - 1 or items[index]["object_type"] != 0:
        msg = "the blob of the value is not the last of its external objects"
        raise Unparsed(msg)
    try:
        result.blob_path, contents = read_blob(items[index]["blob_number"])
    except BlobUnreadable as error:
        result.blob_path = error.path
        raise Unparsed(str(error)) from None
    if contents is None:
        result.blob_absent = True
        return None
    if len(contents) != size:
        msg = "the blob file is not the size the value says"
        raise Unparsed(msg)
    if contents[:_WRAPPER_HEADER] == bytes([_VERSION_TAG, _WRAPPER_VERSION, _COMPRESSED]):
        result.wrapping = "blob_snappy"
        return _expand(contents[_WRAPPER_HEADER:])
    return contents


def _unwrap(raw: bytes, result: Value, objects: Callable[[], list[dict[str, Any]] | None], read_blob: BlobReader) -> bytes | None:
    """The wire data inside Blink's wrapper (``IDBValueUnwrapper``); the value itself when it is not wrapped."""
    header = raw[:_WRAPPER_HEADER]
    if header == bytes([_VERSION_TAG, _WRAPPER_VERSION, _COMPRESSED]):
        result.wrapping = "snappy"
        return _expand(raw[_WRAPPER_HEADER:])
    if header == bytes([_VERSION_TAG, _WRAPPER_VERSION, _BLOB]):
        return _blob(raw, result, objects, read_blob)
    return raw


def _unswap(data: bytes) -> bytes:
    """Undo the byte swap of pairs that Blink did before April 2017 (``SwapWiredDataByteOrderIfNeeded``)."""
    if len(data) % 2:
        return data
    if len(data) >= _MIN_UNSWAPPED_SIZE and data[0] == _VERSION_TAG and data[1] not in _V0_TAGS:
        return data
    swapped = bytearray(data)
    swapped[0::2], swapped[1::2] = data[1::2], data[0::2]
    return bytes(swapped)


def _envelope(data: bytes, result: Value) -> tuple[int, int | None]:
    """Where V8's header starts and where the trailer starts (None when there is none); Blink's version goes to ``result``."""
    if data[:1] != bytes([_VERSION_TAG]):
        msg = "the value is of version 0, which is not read"
        raise Unparsed(msg)
    version, position = _varint32(data, 1)
    if version < _ENVELOPE_VERSION:  # before the envelope there was V8's header alone, and its version was Blink's
        result.blink_version = version
        return 0, None
    result.blink_version = version
    if version < _TRAILER_VERSION:
        return position, None
    if data[position : position + 1] != bytes([_TRAILER_TAG]) or position + _TRAILER_HEADER >= len(data):
        msg = "the envelope has no trailer offset"
        raise Unparsed(msg)
    offset = int.from_bytes(data[position + 1 : position + 9], "big")
    # Blink writes the twelve bytes as zeros and fills them in only when it has a trailer to record (a value that needs none has none).
    return position + _TRAILER_HEADER, offset or None


def _v8_header(data: bytes, position: int, result: Value) -> tuple[int, int, int]:
    """V8's header at ``position``: where the value starts, V8's version and Blink's."""
    if data[position : position + 1] != bytes([_VERSION_TAG]):
        msg = "the value has no V8 header, so it is of version 0, which is not read"
        raise Unparsed(msg)
    version, position = _varint32(data, position + 1)
    if not 0 < version <= LATEST_VERSION:
        msg = f"V8 wire format version {version} is not one this reads (1 to {LATEST_VERSION})"
        raise Unparsed(msg)
    result.v8_version = version
    if result.blink_version is None or result.blink_version < _ENVELOPE_VERSION:
        result.blink_version = version
    return position, version, result.blink_version


def _read_ssv(data: bytes, result: Value) -> None:
    data = _unswap(data)
    after_envelope, trailer = _envelope(data, result) if data[:1] == bytes([_VERSION_TAG]) else (0, None)
    start, v8_version, blink_version = _v8_header(data, after_envelope, result)
    reader = V8Reader(data, start, v8_version, BlinkObjects(blink_version))
    value = reader.value()
    end = len(data) if trailer is None else trailer
    if trailer is not None and not reader.position <= trailer <= len(data):
        msg = "the trailer is not where the envelope says"
        raise Unparsed(msg)
    if any(data[reader.position : end]):
        msg = "there is data after the value"
        raise Unparsed(msg)
    result.value = value


def _guarded(result: Value, action: Callable[[], None]) -> Value:
    try:
        action()
    except Unparsed as error:
        result.value, result.reason = None, str(error)
    except RecursionError:
        result.value, result.reason = None, "values are nested too deeply"
    return result


def decode(raw: bytes, objects: Callable[[], list[dict[str, Any]] | None], read_blob: BlobReader) -> Value:
    """The value of a ``data`` record, ``raw`` being what follows the record's data version.

    ``objects`` gives the record's external objects (for a value moved to a blob file) and ``read_blob`` reads a blob file.
    """
    result = Value()

    def read() -> None:
        data = _unwrap(raw, result, objects, read_blob)
        if data is not None:
            _read_ssv(data, result)

    return _guarded(result, read)


def decode_serialized(raw: bytes) -> Value:
    """A Blink-serialized value with no wrapper around it (a notification's ``data``): the envelope and V8's serialization."""
    result = Value()
    return _guarded(result, lambda: _read_ssv(raw, result))
