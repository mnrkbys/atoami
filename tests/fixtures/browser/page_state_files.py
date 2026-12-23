# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic ``page_state`` values for BRW-059 (docs/design/14-quality-and-ops.md 14.27, ADR-0124).

They are written the way Blink writes them (``page_state_serialization.cc``): a Pickle whose first int is the version, then for versions below
26 the frame tree as Pickle values, and from 26 one mojo-serialized ``PageState`` in a Pickle data field. The places of the mojo fields are
written out by hand below (what ``pack.py`` gives for each struct of ``page_state.mojom``), not computed by the code under test.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

FORM_SIGNATURE = "\n\r?% Blink serialized form state version {} \n\r=&"


def utf16(text: str | None) -> bytes | None:
    return None if text is None else text.encode("utf-16-le", "surrogatepass")


def form_state(forms: list[tuple[str, list[tuple[str, str, list[str]]]]], *, signature: int = 10) -> list[str | None]:
    """A ``document_state``: the signature, then for each form its key, its control count and each control's name, type, value count and values."""
    vector: list[str | None] = [FORM_SIGNATURE.format(signature)]
    for key, controls in forms:
        vector += [key, str(len(controls))]
        for name, kind, values in controls:
            vector += [name, kind, str(len(values)), *values]
    return vector


@dataclass
class Body:
    """A POST body: elements are ``("data", bytes)``, ``("file", path, offset, length, modified)`` or ``("blob", uuid)``."""

    elements: list[tuple] = field(default_factory=list)
    identifier: int = 0
    contains_passwords: bool = False
    sensitive: bool = False


@dataclass
class FrameSpec:
    url: str | None = "https://example.test/"
    referrer: str | None = None
    target: str | None = None
    state_object: bytes | None = None
    document_state: list[str | None] = field(default_factory=list)
    scroll: tuple[int, int] | None = None
    viewport: tuple[float, float] = (0.0, 0.0)
    scale: float = 1.0
    item_sequence: int = 1
    document_sequence: int = 2
    referrer_policy: int = 0
    restoration: int = 0
    body: Body | None = None
    content_type: str | None = None
    children: list[FrameSpec] = field(default_factory=list)
    # Only from version 26.
    initiator_origin: str | None = None
    initiator_base_url: str | None = None
    anchor: tuple[str, tuple[float, float], int] | None = None
    navigation_api: tuple[str | None, str | None, str | None] = (None, None, None)
    protect_url: bool = False


# ----------------------------------------------------------------------
# The Pickle
# ----------------------------------------------------------------------


class PickleWriter:
    """A ``base::Pickle``: a 32-bit payload size and values padded to 4 bytes."""

    def __init__(self) -> None:
        self.body = bytearray()

    def _pad(self) -> None:
        self.body += b"\0" * (-len(self.body) % 4)

    def int32(self, value: int) -> PickleWriter:
        self.body += struct.pack("<i", value)
        return self

    def int64(self, value: int) -> PickleWriter:
        self.body += struct.pack("<q", value)
        return self

    def boolean(self, value: bool) -> PickleWriter:  # noqa: FBT001
        return self.int32(int(value))

    def data(self, raw: bytes) -> PickleWriter:
        self.int32(len(raw))
        self.body += raw
        self._pad()
        return self

    def real(self, value: float) -> PickleWriter:
        return self.data(struct.pack("<d", value))

    def string(self, text: str | None) -> PickleWriter:
        """Blink's ``WriteString``: the length in bytes (-1 for null) and the UTF-16LE bytes."""
        if text is None:
            return self.int32(-1)
        return self.data(utf16(text))  # type: ignore[arg-type]

    def strings(self, items: list[str | None]) -> PickleWriter:
        self.int32(len(items))
        for item in items:
            self.string(item)
        return self

    def bytes(self) -> bytes:
        return struct.pack("<I", len(self.body)) + bytes(self.body)


def url_only(url: str) -> bytes:
    """Version -1: the URL as a UTF-8 string."""
    return PickleWriter().int32(-1).data(url.encode()).bytes()


def _legacy_body(pickle: PickleWriter, body: Body | None, version: int) -> None:
    pickle.boolean(body is not None)
    if body is None:
        return
    pickle.int32(len(body.elements))
    for element in body.elements:
        if element[0] == "data":
            pickle.int32(0).data(element[1])
        elif element[0] == "file":
            pickle.int32(1).string(element[1]).int64(element[2]).int64(element[3]).real(element[4])
        else:
            pickle.int32(2).data(element[1].encode())
    pickle.int64(body.identifier)
    if version >= 12:
        pickle.boolean(body.contains_passwords)


def _legacy_frame(pickle: PickleWriter, frame: FrameSpec, version: int, *, top: bool, did_save: bool) -> None:  # noqa: C901, PLR0912 -- one branch per version
    if version < 14 and not top:
        pickle.int32(version)
    pickle.string(frame.url)
    if version < 19:
        pickle.string(None)
    pickle.string(frame.target)
    if version < 15:
        pickle.string(None).string(None).string(None).real(0.0)
    if version >= 24:
        pickle.boolean(did_save)
    if did_save:
        pickle.int32(frame.scroll[0] if frame.scroll else 0).int32(frame.scroll[1] if frame.scroll else 0)
    if version < 15:
        pickle.int32(0).int32(0)
    pickle.string(frame.referrer).strings(frame.document_state)
    if did_save:
        pickle.real(frame.scale)
    pickle.int64(frame.item_sequence).int64(frame.document_sequence)
    if 21 <= version < 23:
        pickle.int64(0)
    if 17 <= version < 19:
        pickle.int64(0)
    if version >= 18:
        pickle.int32(frame.referrer_policy)
    if version >= 20 and did_save:
        pickle.real(frame.viewport[0]).real(frame.viewport[1])
    if version >= 22:
        pickle.int32(frame.restoration)
    pickle.boolean(frame.state_object is not None)
    if frame.state_object is not None:
        pickle.data(frame.state_object)
    _legacy_body(pickle, frame.body, version)
    pickle.string(frame.content_type)
    if version < 14:
        pickle.string(None)
    pickle.int32(len(frame.children))
    for child in frame.children:
        _legacy_frame(pickle, child, version, top=False, did_save=did_save)


def legacy(version: int, top: FrameSpec, *, referenced: list[str | None] | None = None, did_save: bool = True) -> bytes:
    """A page state of version 11 to 25."""
    pickle = PickleWriter().int32(version)
    if version >= 14:
        pickle.strings(referenced or [])
    _legacy_frame(pickle, top, version, top=True, did_save=did_save)
    return pickle.bytes()


# ----------------------------------------------------------------------
# The mojo PageState
# ----------------------------------------------------------------------

#: Where each field of a FrameState lies from the struct's start, and the size a struct of each version has (pack.py of page_state.mojom).
FRAME_OFFSETS = {
    "url": 8,
    "referrer": 16,
    "target": 24,
    "state_object": 32,
    "document_state": 40,
    "restoration": 48,
    "referrer_policy": 52,
    "view_state": 56,
    "item_sequence": 64,
    "document_sequence": 72,
    "http_body": 80,
    "children": 88,
    "initiator_origin": 96,
    "navigation_api_key": 104,
    "navigation_api_id": 112,
    "navigation_api_state": 120,
    "protect_url": 128,
    "initiator_base_url": 136,
}
FRAME_SIZES = {0: 96, 1: 96, 2: 104, 3: 120, 4: 128, 5: 136, 6: 144}
VIEW_OFFSETS = {"visual": 8, "scroll": 16, "scale": 24, "selector": 32, "anchor_offset": 40, "simhash": 48}
VIEW_SIZES = {0: 32, 1: 56}


class Mojo:
    """A mojo message buffer: structs and arrays at 8-byte aligned places, pointers as offsets from their own place."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def alloc(self, size: int, header: tuple[int, int] | None = None) -> int:
        self.buf += b"\0" * (-len(self.buf) % 8)
        position = len(self.buf)
        self.buf += b"\0" * size
        if header is not None:
            struct.pack_into("<II", self.buf, position, *header)
        return position

    def pointer(self, place: int, target: int | None) -> None:
        if target is not None:
            struct.pack_into("<Q", self.buf, place, target - place)

    def string16(self, text: str | None) -> int | None:
        """A ``String16?``: a struct of one pointer to an ``array<uint16>``. Every pointer leads forward, as mojo's validation requires."""
        if text is None:
            return None
        raw = utf16(text)  # type: ignore[assignment]
        outer = self.alloc(16, (16, 0))
        array = self.alloc(8 + len(raw) + (-len(raw) % 8), (8 + len(raw), len(raw) // 2))
        self.buf[array + 8 : array + 8 + len(raw)] = raw
        self.pointer(outer + 8, array)
        return outer

    def utf8(self, text: str | None) -> int | None:
        if text is None:
            return None
        raw = text.encode()
        array = self.alloc(8 + len(raw) + (-len(raw) % 8), (8 + len(raw), len(raw)))
        self.buf[array + 8 : array + 8 + len(raw)] = raw
        return array

    def string16_array(self, items: list[str | None]) -> int | None:
        if not items:
            return None
        array = self.alloc(8 + 8 * len(items), (8 + 8 * len(items), len(items)))
        for index, item in enumerate(items):
            self.pointer(array + 8 + 8 * index, self.string16(item))
        return array

    def point(self, fmt: str, x: float, y: float) -> int:
        place = self.alloc(16, (16, 0))
        struct.pack_into(fmt, self.buf, place + 8, x, y)
        return place

    def elements(self, items: list[tuple]) -> int:
        array = self.alloc(8 + 16 * len(items), (8 + 16 * len(items), len(items)))
        for index, item in enumerate(items):
            place = array + 8 + 16 * index
            tag = {"blob": 0, "data": 1, "file": 2}[item[0]]
            struct.pack_into("<II", self.buf, place, 16, tag)
            if item[0] == "data":
                data = self.alloc(8 + len(item[1]) + (-len(item[1]) % 8), (8 + len(item[1]), len(item[1])))
                self.buf[data + 8 : data + 8 + len(item[1])] = item[1]
                self.pointer(place + 8, data)
            elif item[0] == "file":
                body = self.alloc(40, (40, 0))
                struct.pack_into("<QQ", self.buf, body + 16, item[2], item[3])
                self.pointer(place + 8, body)
                self.pointer(body + 8, self.string16(item[1]))
                time = self.alloc(16, (16, 0))
                struct.pack_into("<q", self.buf, time + 8, item[4])
                self.pointer(body + 32, time)
            else:
                self.pointer(place + 8, self.utf8(item[1]))
        return array

    def http_body(self, frame: FrameSpec) -> int:
        body = self.alloc(32, (32, 0))
        self.pointer(body + 8, self.string16(frame.content_type))
        if frame.body is not None:
            request = self.alloc(32, (32, 0))
            self.pointer(body + 16, request)
            self.pointer(request + 8, self.elements(frame.body.elements))
            struct.pack_into("<q", self.buf, request + 16, frame.body.identifier)
            self.buf[request + 24] = int(frame.body.sensitive)
            self.buf[body + 24] = int(frame.body.contains_passwords)
        return body

    def view_state(self, frame: FrameSpec, version: int) -> int:
        view = self.alloc(VIEW_SIZES[version], (VIEW_SIZES[version], version))
        self.pointer(view + VIEW_OFFSETS["visual"], self.point("<ff", *frame.viewport))
        self.pointer(view + VIEW_OFFSETS["scroll"], self.point("<ii", *(frame.scroll or (0, 0))))
        struct.pack_into("<d", self.buf, view + VIEW_OFFSETS["scale"], frame.scale)
        if version >= 1 and frame.anchor is not None:
            selector, offset, simhash = frame.anchor
            self.pointer(view + VIEW_OFFSETS["selector"], self.string16(selector))
            self.pointer(view + VIEW_OFFSETS["anchor_offset"], self.point("<ff", *offset))
            struct.pack_into("<Q", self.buf, view + VIEW_OFFSETS["simhash"], simhash)
        return view

    def frame(self, frame: FrameSpec, version: int, view_version: int, *, did_save: bool) -> int:
        """A ``FrameState`` struct (allocated first, so that everything it points to lies after it) and what it points to."""
        offsets = FRAME_OFFSETS
        place = self.alloc(FRAME_SIZES[version], (FRAME_SIZES[version], version))
        struct.pack_into("<i", self.buf, place + offsets["restoration"], frame.restoration)
        struct.pack_into("<i", self.buf, place + offsets["referrer_policy"], frame.referrer_policy)
        struct.pack_into("<qq", self.buf, place + offsets["item_sequence"], frame.item_sequence, frame.document_sequence)
        if version >= 5:
            self.buf[place + offsets["protect_url"]] = int(frame.protect_url)
        state_object = None if frame.state_object is None else frame.state_object.decode("utf-16-le", "surrogatepass")
        self.pointer(place + offsets["url"], self.string16(frame.url))
        self.pointer(place + offsets["referrer"], self.string16(frame.referrer))
        self.pointer(place + offsets["target"], self.string16(frame.target))
        self.pointer(place + offsets["state_object"], self.string16(state_object))
        self.pointer(place + offsets["document_state"], self.string16_array(frame.document_state))
        if did_save:
            self.pointer(place + offsets["view_state"], self.view_state(frame, view_version))
        self.pointer(place + offsets["http_body"], self.http_body(frame))
        if version >= 2:
            self.pointer(place + offsets["initiator_origin"], self.utf8(frame.initiator_origin))
        if version >= 3:
            self.pointer(place + offsets["navigation_api_key"], self.string16(frame.navigation_api[0]))
            self.pointer(place + offsets["navigation_api_id"], self.string16(frame.navigation_api[1]))
        if version >= 4:
            self.pointer(place + offsets["navigation_api_state"], self.string16(frame.navigation_api[2]))
        if version >= 6:
            self.pointer(place + offsets["initiator_base_url"], self.string16(frame.initiator_base_url))
        if frame.children:
            array = self.alloc(8 + 8 * len(frame.children), (8 + 8 * len(frame.children), len(frame.children)))
            self.pointer(place + offsets["children"], array)
            for index, child in enumerate(frame.children):
                self.pointer(array + 8 + 8 * index, self.frame(child, version, view_version, did_save=did_save))
        return place


def mojo(top: FrameSpec, *, referenced: list[str | None] | None = None, version: int = 6, view_version: int = 1, did_save: bool = True) -> bytes:
    """A mojo ``PageState`` whose frames are structs of ``version`` and whose view states are of ``view_version``."""
    writer = Mojo()
    page = writer.alloc(24, (24, 0))  # the root struct is at 0
    writer.pointer(page + 8, writer.string16_array(referenced or []))
    writer.pointer(page + 16, writer.frame(top, version, view_version, did_save=did_save))
    return bytes(writer.buf)


def modern(page_version: int, top: FrameSpec, **kwargs: object) -> bytes:
    """A page state of version 26 to 33: the version and one data field holding the mojo message."""
    return PickleWriter().int32(page_version).data(mojo(top, **kwargs)).bytes()  # type: ignore[arg-type]
