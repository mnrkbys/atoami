# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Chromium's page state (``page_state`` of a session navigation) read into frames, and the form state (``document_state``) into controls (ADR-0124).

The format is read from the Chromium source at commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``:

- ``third_party/blink/common/page_state/page_state_serialization.cc`` (the Pickle of versions -1 and 11 to 25, and the Pickle that holds one
  mojo data field from version 26);
- ``third_party/blink/public/mojom/page_state/page_state.mojom`` and the base mojoms it uses (``String16`` is a struct of ``array<uint16>``,
  ``Time`` a struct of one ``int64``, ``Point`` and ``PointF`` structs of two ``int32``/``float``);
- ``mojo/public/tools/mojom/mojom/generate/pack.py`` for where each field of a mojo struct lies;
- ``third_party/blink/renderer/core/html/forms/form_controller.cc`` for the form state.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのセッションのページの状態」.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import snss

if TYPE_CHECKING:
    from collections.abc import Sequence

#: ``kMinVersion`` and ``kCurrentVersion``, and the first version whose frames are a mojo ``PageState``.
MIN_VERSION, CURRENT_VERSION, FIRST_MOJO_VERSION = 11, 33, 26
URL_ONLY_VERSION = -1
_MAX_DEPTH = 200
_INT_MAX = (1 << 31) - 1
#: ``HTTPBodyElementType`` of the Pickle, and the tags of ``mojom.Element``.
_ELEMENT_DATA, _ELEMENT_FILE, _ELEMENT_BLOB = 0, 1, 2
_TAG_BLOB_UUID, _TAG_BYTES, _TAG_FILE = 0, 1, 2
_REAL_SIZE = 8


class PageStateError(Exception):
    """The ``page_state`` cannot be read; the message is a reason that holds no bytes of the evidence."""


# ----------------------------------------------------------------------
# What a page state holds
# ----------------------------------------------------------------------


@dataclass(slots=True)
class HttpBody:
    """The POST body of a frame: ``elements`` as JSON-ready values (10.11), and the marks Chromium keeps beside it."""

    elements: list[dict[str, Any]] = field(default_factory=list)
    identifier: int | None = None
    contains_sensitive_info: bool | None = None


@dataclass(slots=True)
class Frame:
    """One frame's saved state. A string is the raw UTF-16LE bytes (``None`` when null); the row builder decodes it."""

    url_string: bytes | None = None
    referrer: bytes | None = None
    target: bytes | None = None
    state_object: bytes | None = None
    initiator_origin: str | None = None
    initiator_base_url_string: bytes | None = None
    document_state: list[bytes | None] = field(default_factory=list)
    scroll_restoration_type: int | None = None
    did_save_scroll_or_scale_state: bool | None = False
    scroll_x: int | None = None
    scroll_y: int | None = None
    visual_viewport_x: float | None = None
    visual_viewport_y: float | None = None
    page_scale_factor: float | None = None
    scroll_anchor_selector: bytes | None = None
    scroll_anchor_offset: tuple[float, float] | None = None
    scroll_anchor_simhash: int | None = None
    item_sequence_number: int | None = None
    document_sequence_number: int | None = None
    referrer_policy: int | None = None
    http_content_type: bytes | None = None
    http_body: HttpBody | None = None
    contains_passwords: bool | None = None
    navigation_api_key: bytes | None = None
    navigation_api_id: bytes | None = None
    navigation_api_state: bytes | None = None
    protect_url_in_navigation_api: bool | None = None
    children: list[Frame] = field(default_factory=list)


@dataclass(slots=True)
class PageState:
    version: int
    referenced_files: list[bytes | None]
    top: Frame


# ----------------------------------------------------------------------
# The Pickle
# ----------------------------------------------------------------------


class _Pickle(snss.Pickle):
    """A ``base::Pickle`` read as ``PickleIterator`` does, with the page state's strings and data."""

    def data(self) -> bytes | None:
        """``ReadData``: a 32-bit length and that many bytes."""
        length = self.int32()
        return None if length is None else self._take(length)

    def utf16(self) -> bytes | None:
        """``ReadString`` of page_state_serialization.cc: the length in *bytes* (negative: null) and the UTF-16LE bytes."""
        length = self.int32()
        if length is None or length < 0:
            return None
        raw = self._take(length)
        return None if raw is None else raw[: len(raw) & ~1]

    def utf8(self) -> bytes | None:
        """``ReadString`` of ``base::PickleIterator``: a length and that many bytes."""
        return self.data()

    def real(self) -> float | None:
        raw = self.data()
        if raw is None or len(raw) != _REAL_SIZE:
            self.failed = True
            return None
        return struct.unpack("<d", raw)[0]

    def vector_size(self) -> int:
        """``ReadAndValidateVectorSize``: a count that the rest of the pickle can plausibly hold."""
        count = self.int32()
        if count is None or count < 0 or count >= _INT_MAX // 8 or len(self.remaining) < count:
            self.failed = True
            return 0
        return count

    def utf16_vector(self) -> list[bytes | None]:
        return [self.utf16() for _ in range(self.vector_size())]


def _legacy_http_body(pickle: _Pickle, version: int, frame: Frame) -> None:
    """``ReadHttpBody`` and the content type that follows it even without a body."""
    if pickle.boolean():
        body = HttpBody()
        for _ in range(max(pickle.int32() or 0, 0)):
            if pickle.failed:
                break
            kind = pickle.int32()
            if kind == _ELEMENT_DATA:
                raw = pickle.data()
                if raw is not None:
                    body.elements.append(_data_element(raw))
            elif kind == _ELEMENT_FILE:
                path, offset, length, modified = pickle.utf16(), pickle.int64(), pickle.int64(), pickle.real()
                body.elements.append(_file_element(path, offset, length, modified))
            elif kind == _ELEMENT_BLOB:
                uuid = pickle.utf8()  # a URL spec before version 16, a string after; both are read as a string
                body.elements.append({"blob_uuid": None if uuid is None else uuid.decode("utf-8", "replace")})
        body.identifier = pickle.int64()
        frame.http_body = body
        if version >= 12:  # noqa: PLR2004 -- the version that added the mark
            frame.contains_passwords = pickle.boolean()
    frame.http_content_type = pickle.utf16()


def _legacy_head(pickle: _Pickle, version: int, frame: Frame, *, top: bool) -> None:
    """The leading values of a legacy frame, up to the scroll position, with the obsolete ones that older versions carry."""
    if version < 14 and not top:  # noqa: PLR2004 -- redundant version field
        pickle.int32()
    frame.url_string = pickle.utf16()
    if version < 19:  # noqa: PLR2004 -- obsolete original url
        pickle.utf16()
    frame.target = pickle.utf16()
    if version < 15:  # noqa: PLR2004 -- obsolete parent, title, alternate title, visited time
        for _ in range(3):
            pickle.utf16()
        pickle.real()
    frame.did_save_scroll_or_scale_state = pickle.boolean() if version >= 24 else True  # noqa: PLR2004 -- the version that added the flag
    if frame.did_save_scroll_or_scale_state:
        frame.scroll_x, frame.scroll_y = pickle.int32(), pickle.int32()
    if version < 15:  # noqa: PLR2004 -- obsolete target item flag and visit count
        pickle.boolean()
        pickle.int32()


def _legacy_middle(pickle: _Pickle, version: int, frame: Frame) -> None:
    """The referrer, the form state, the scale and the sequence numbers of a legacy frame."""
    frame.referrer = pickle.utf16()
    frame.document_state = pickle.utf16_vector()
    if frame.did_save_scroll_or_scale_state:
        frame.page_scale_factor = pickle.real()
    frame.item_sequence_number, frame.document_sequence_number = pickle.int64(), pickle.int64()
    if 21 <= version < 23:  # noqa: PLR2004 -- obsolete frame sequence number
        pickle.int64()
    if 17 <= version < 19:  # noqa: PLR2004 -- obsolete target frame id
        pickle.int64()


def _legacy_tail(pickle: _Pickle, version: int, frame: Frame) -> None:
    """The policy, the viewport, the restoration type, the state object and the body of a legacy frame."""
    if version >= 18:  # noqa: PLR2004 -- the version that added the policy
        frame.referrer_policy = pickle.int32()
    if version >= 20 and frame.did_save_scroll_or_scale_state:  # noqa: PLR2004 -- the version that added the visual viewport
        frame.visual_viewport_x, frame.visual_viewport_y = pickle.real(), pickle.real()
    if version >= 22:  # noqa: PLR2004 -- the version that added the restoration type
        frame.scroll_restoration_type = pickle.int32()
    if pickle.boolean():
        frame.state_object = pickle.utf16()
    _legacy_http_body(pickle, version, frame)
    if version < 14:  # noqa: PLR2004 -- unused referrer string
        pickle.utf16()


def _legacy_frame(pickle: _Pickle, version: int, *, top: bool, depth: int) -> Frame:
    """``ReadLegacyFrameState``: a frame of versions 11 to 25 and, after it, its children."""
    if depth > _MAX_DEPTH:
        msg = "the frames are nested too deeply"
        raise PageStateError(msg)
    frame = Frame()
    _legacy_head(pickle, version, frame, top=top)
    _legacy_middle(pickle, version, frame)
    _legacy_tail(pickle, version, frame)
    frame.children = [_legacy_frame(pickle, version, top=False, depth=depth + 1) for _ in range(pickle.vector_size())]
    return frame


# ----------------------------------------------------------------------
# The mojo PageState (versions 26 to 33)
# ----------------------------------------------------------------------

#: ``(size, alignment)`` of a field by kind: ``b`` bool, ``i4`` 32-bit, ``i8`` 64-bit, ``p`` pointer.
_KINDS = {"b": (1, 1), "i4": (4, 4), "i8": (8, 8), "p": (8, 8)}
_HEADER = 8
_POINTER_ALIGNMENT = 8
_UNION_SIZE = 16

#: A struct as ``(name, kind, MinVersion)`` in ordinal order (page_state.mojom and the base mojoms).
_FRAME_STATE = (
    ("url_string", "p", 0),
    ("referrer", "p", 0),
    ("target", "p", 0),
    ("state_object", "p", 0),
    ("document_state", "p", 0),
    ("scroll_restoration_type", "i4", 0),
    ("view_state", "p", 0),
    ("item_sequence_number", "i8", 0),
    ("document_sequence_number", "i8", 0),
    ("referrer_policy", "i4", 0),
    ("http_body", "p", 0),
    ("children", "p", 0),
    ("initiator_origin", "p", 2),
    ("navigation_api_key", "p", 3),
    ("navigation_api_id", "p", 3),
    ("navigation_api_state", "p", 4),
    ("protect_url_in_navigation_api", "b", 5),
    ("initiator_base_url_string", "p", 6),
)
_VIEW_STATE = (
    ("visual_viewport_scroll_offset", "p", 0),
    ("scroll_offset", "p", 0),
    ("page_scale_factor", "i8", 0),
    ("scroll_anchor_selector", "p", 1),
    ("scroll_anchor_offset", "p", 1),
    ("scroll_anchor_simhash", "i8", 1),
)
_HTTP_BODY = (("http_content_type", "p", 0), ("request_body", "p", 0), ("contains_passwords", "b", 0))
_REQUEST_BODY = (("elements", "p", 0), ("identifier", "i8", 0), ("contains_sensitive_info", "b", 0))
_FILE = (("path", "p", 0), ("offset", "i8", 0), ("length", "i8", 0), ("modification_time", "p", 0))
_PAGE_STATE = (("referenced_files", "p", 0), ("top", "p", 0))
_STRING16 = (("data", "p", 0),)
_TIME = (("internal_value", "i8", 0),)
_POINT = (("x", "i4", 0), ("y", "i4", 0))


def _pack(fields: Sequence[tuple[str, str, int]]) -> dict[str, tuple[int, int, int]]:
    """The place of each field of a struct, ``name -> (offset from the struct's start, bit, MinVersion)`` (pack.py's ``PackedStruct``).

    Fields are taken in ordinal order and each goes into the first gap, between two placed fields or after the last, where it fits.
    """
    placed: list[tuple[str, str, int, int, int]] = []  # name, kind, offset, bit, min version

    def after(kind: str, last: tuple[str, str, int, int, int]) -> tuple[int, int]:
        alignment = _KINDS[kind][1]
        if kind == "b" and last[1] == "b" and last[3] < 7:  # noqa: PLR2004 -- a byte holds eight bits
            return last[2], last[3] + 1
        offset = last[2] + _KINDS[last[1]][0]
        return offset + (alignment - offset % alignment) % alignment, 0

    for name, kind, min_version in fields:
        if not placed:
            placed.append((name, kind, 0, 0, min_version))
            continue
        last = placed[0]
        for index in range(1, len(placed)):
            offset, bit = after(kind, last)
            if offset + _KINDS[kind][0] <= placed[index][2]:
                placed.insert(index, (name, kind, offset, bit, min_version))
                break
            last = placed[index]
        else:
            offset, bit = after(kind, last)
            placed.append((name, kind, offset, bit, min_version))
    return {name: (_HEADER + offset, bit, min_version) for name, _, offset, bit, min_version in placed}


def _version_sizes(spec: Sequence[tuple[str, str, int]]) -> list[tuple[int, int]]:
    """``(version, num_bytes)`` for each version a struct has, as the generated ``kVersionSizes`` table (the end of the fields up to it, to 8 bytes)."""
    layout = _pack(spec)
    sizes: list[tuple[int, int]] = []
    for version in sorted({min_version for _, _, min_version in spec}):
        end = max(layout[name][0] + _KINDS[kind][0] for name, kind, min_version in spec if min_version <= version)
        sizes.append((version, end + (-end % 8)))
    return sizes


_SPECS = (_FRAME_STATE, _VIEW_STATE, _HTTP_BODY, _REQUEST_BODY, _FILE, _PAGE_STATE, _STRING16, _TIME, _POINT)
_LAYOUTS = {id(spec): _pack(spec) for spec in _SPECS}
_VERSION_SIZES = {id(spec): _version_sizes(spec) for spec in _SPECS}


class _Struct:
    """A mojo struct in a buffer: its header and the fields it has (a field newer than its version, or beyond its size, is absent)."""

    def __init__(self, buf: bytes, position: int, spec: Sequence[tuple[str, str, int]]) -> None:
        if position < 0 or position % _POINTER_ALIGNMENT or position + _HEADER > len(buf):
            msg = "a struct lies outside the data"
            raise PageStateError(msg)
        self.buf, self.position = buf, position
        self.num_bytes, self.version = struct.unpack_from("<II", buf, position)
        if self.num_bytes < _HEADER or position + self.num_bytes > len(buf):
            msg = "a struct is larger than the data"
            raise PageStateError(msg)
        self._validate_size(_VERSION_SIZES[id(spec)])
        self.layout = _LAYOUTS[id(spec)]
        self.kinds = {name: kind for name, kind, _ in spec}

    def _validate_size(self, sizes: list[tuple[int, int]]) -> None:
        """``ValidateStructHeaderAndVersionSizeAndClaimMemory``: a version the struct knows has exactly that version's size, a newer one at least the latest's."""
        if self.version > sizes[-1][0]:
            valid = self.num_bytes >= sizes[-1][1]
        else:
            known = next(size for version, size in reversed(sizes) if self.version >= version)
            valid = self.num_bytes == known
        if not valid:
            msg = "a struct's size does not match its version"
            raise PageStateError(msg)

    def _place(self, name: str) -> int | None:
        offset, _, min_version = self.layout[name]
        size = _KINDS[self.kinds[name]][0]
        if min_version > self.version or offset + size > self.num_bytes:
            return None
        return self.position + offset

    def number(self, name: str, fmt: str) -> int | float | None:
        place = self._place(name)
        return None if place is None else struct.unpack_from(fmt, self.buf, place)[0]

    def boolean(self, name: str) -> bool | None:
        place = self._place(name)
        return None if place is None else bool((self.buf[place] >> self.layout[name][1]) & 1)

    def pointer(self, name: str) -> int | None:
        """The place a pointer field points to; ``None`` for a null or absent pointer."""
        place = self._place(name)
        if place is None:
            return None
        (offset,) = struct.unpack_from("<Q", self.buf, place)
        if offset == 0:
            return None
        target = place + offset
        if offset % _POINTER_ALIGNMENT or target >= len(self.buf):
            msg = "a pointer leads outside the data"
            raise PageStateError(msg)
        return target


def _array(buf: bytes, position: int, element_size: int) -> tuple[int, int]:
    """The place of the first element and the number of elements of the array at ``position``."""
    if position % _POINTER_ALIGNMENT or position + _HEADER > len(buf):
        msg = "an array lies outside the data"
        raise PageStateError(msg)
    num_bytes, count = struct.unpack_from("<II", buf, position)
    if num_bytes < _HEADER + count * element_size or position + num_bytes > len(buf):
        msg = "an array is larger than the data"
        raise PageStateError(msg)
    return position + _HEADER, count


def _string16(buf: bytes, position: int | None) -> bytes | None:
    """A ``String16?``: the UTF-16LE bytes of its ``array<uint16>``; ``None`` for a null."""
    if position is None:
        return None
    target = _Struct(buf, position, _STRING16).pointer("data")
    if target is None:
        return None
    start, count = _array(buf, target, 2)
    return buf[start : start + count * 2]


def _string16_array(buf: bytes, position: int | None) -> list[bytes | None]:
    if position is None:
        return []
    start, count = _array(buf, position, 8)
    items: list[bytes | None] = []
    for index in range(count):
        place = start + index * 8
        (offset,) = struct.unpack_from("<Q", buf, place)
        items.append(None if offset == 0 else _string16(buf, place + offset))
    return items


def _point(buf: bytes, position: int | None, kind: str) -> tuple[float, float] | None:
    """A ``Point`` (``kind`` ``i``) or ``PointF`` (``f``): a struct of two 32-bit values, checked like every struct."""
    if position is None:
        return None
    point = _Struct(buf, position, _POINT)
    return point.number("x", f"<{kind}"), point.number("y", f"<{kind}")  # type: ignore[return-value]


def _data_element(raw: bytes) -> dict[str, Any]:
    try:
        text: str | None = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    return {"bytes": raw.hex(), "text": text}


def _file_element(path: bytes | None, offset: int | None, length: int | None, modified: float | None) -> dict[str, Any]:
    """A file of the body; a path that is not UTF-16 text is kept as ``path_hex`` with ``path`` null."""
    element: dict[str, Any] = {"path": None, "offset": offset, "length": length, "modification_time": modified}
    if path is not None:
        try:
            element["path"] = path.decode("utf-16-le")
        except UnicodeDecodeError:
            element["path_hex"] = path.hex()
    return {"file": element}


def _mojo_elements(buf: bytes, position: int | None) -> list[dict[str, Any]]:
    """``array<Element>``: unions of 16 bytes (size, tag, a value or a pointer) one after another."""
    if position is None:
        return []
    start, count = _array(buf, position, _UNION_SIZE)
    elements: list[dict[str, Any]] = []
    for index in range(count):
        place = start + index * _UNION_SIZE
        size, tag, value = struct.unpack_from("<IIQ", buf, place)
        if size == 0:
            continue
        target = place + 8 + value if value else None
        if tag == _TAG_BLOB_UUID:
            elements.append({"blob_uuid": _utf8_string(buf, target)})
        elif tag == _TAG_FILE and target is not None:
            body = _Struct(buf, target, _FILE)
            time = body.pointer("modification_time")
            modified = None if time is None else _Struct(buf, time, _TIME).number("internal_value", "<q")
            elements.append(_file_element(_string16(buf, body.pointer("path")), body.number("offset", "<Q"), body.number("length", "<Q"), modified))  # type: ignore[arg-type]
        elif tag == _TAG_BYTES and target is not None:
            first, length = _array(buf, target, 1)
            elements.append(_data_element(buf[first : first + length]))
        else:
            elements.append({"unsupported_element": tag})
    return elements


def _utf8_string(buf: bytes, position: int | None) -> str | None:
    if position is None:
        return None
    start, count = _array(buf, position, 1)
    return buf[start : start + count].decode("utf-8", "replace")


def _mojo_http_body(buf: bytes, position: int | None, frame: Frame) -> None:
    if position is None:
        return
    http = _Struct(buf, position, _HTTP_BODY)
    frame.http_content_type = _string16(buf, http.pointer("http_content_type"))
    frame.contains_passwords = bool(http.boolean("contains_passwords"))
    request = http.pointer("request_body")
    if request is not None:
        body = _Struct(buf, request, _REQUEST_BODY)
        frame.http_body = HttpBody(
            elements=_mojo_elements(buf, body.pointer("elements")),
            identifier=body.number("identifier", "<q"),  # type: ignore[arg-type]
            contains_sensitive_info=body.boolean("contains_sensitive_info"),
        )


def _mojo_frame(buf: bytes, position: int, depth: int) -> Frame:
    """A ``FrameState`` and, after it, its children."""
    if depth > _MAX_DEPTH:
        msg = "the frames are nested too deeply"
        raise PageStateError(msg)
    state = _Struct(buf, position, _FRAME_STATE)
    frame = Frame(
        url_string=_string16(buf, state.pointer("url_string")),
        referrer=_string16(buf, state.pointer("referrer")),
        target=_string16(buf, state.pointer("target")),
        state_object=_string16(buf, state.pointer("state_object")),
        document_state=_string16_array(buf, state.pointer("document_state")),
        scroll_restoration_type=state.number("scroll_restoration_type", "<i"),  # type: ignore[arg-type]
        item_sequence_number=state.number("item_sequence_number", "<q"),  # type: ignore[arg-type]
        document_sequence_number=state.number("document_sequence_number", "<q"),  # type: ignore[arg-type]
        referrer_policy=state.number("referrer_policy", "<i"),  # type: ignore[arg-type]
        navigation_api_key=_string16(buf, state.pointer("navigation_api_key")),
        navigation_api_id=_string16(buf, state.pointer("navigation_api_id")),
        navigation_api_state=_string16(buf, state.pointer("navigation_api_state")),
        protect_url_in_navigation_api=state.boolean("protect_url_in_navigation_api"),
        initiator_base_url_string=_string16(buf, state.pointer("initiator_base_url_string")),
    )
    frame.initiator_origin = _utf8_string(buf, state.pointer("initiator_origin"))
    view = state.pointer("view_state")
    if view is not None:
        _mojo_view_state(buf, view, frame)
    _mojo_http_body(buf, state.pointer("http_body"), frame)
    children = state.pointer("children")
    if children is not None:
        start, count = _array(buf, children, 8)
        for index in range(count):
            place = start + index * 8
            (offset,) = struct.unpack_from("<Q", buf, place)
            if offset:
                frame.children.append(_mojo_frame(buf, place + offset, depth + 1))
    return frame


def _mojo_view_state(buf: bytes, position: int, frame: Frame) -> None:
    view = _Struct(buf, position, _VIEW_STATE)
    frame.did_save_scroll_or_scale_state = True
    viewport = _point(buf, view.pointer("visual_viewport_scroll_offset"), "f")
    scroll = _point(buf, view.pointer("scroll_offset"), "i")
    if viewport is not None:
        frame.visual_viewport_x, frame.visual_viewport_y = viewport
    if scroll is not None:
        frame.scroll_x, frame.scroll_y = int(scroll[0]), int(scroll[1])
    frame.page_scale_factor = view.number("page_scale_factor", "<d")
    frame.scroll_anchor_selector = _string16(buf, view.pointer("scroll_anchor_selector"))
    frame.scroll_anchor_offset = _point(buf, view.pointer("scroll_anchor_offset"), "f")
    frame.scroll_anchor_simhash = view.number("scroll_anchor_simhash", "<Q")  # type: ignore[assignment]


def _mojo_page_state(data: bytes) -> tuple[list[bytes | None], Frame]:
    page = _Struct(data, 0, _PAGE_STATE)
    top = page.pointer("top")
    if top is None:
        msg = "the page state has no top frame"
        raise PageStateError(msg)
    return _string16_array(data, page.pointer("referenced_files")), _mojo_frame(data, top, 0)


# ----------------------------------------------------------------------
# The whole page state
# ----------------------------------------------------------------------


def decode(raw: bytes) -> PageState:
    """``ReadPageState``: the version and the frames of ``raw``; a value that cannot be read is a :class:`PageStateError`."""
    pickle = _Pickle(raw)
    version = pickle.int32()
    if version is None:
        msg = "the page state is not a pickle"
        raise PageStateError(msg)
    if version == URL_ONLY_VERSION:
        url = pickle.utf8()
        if url is None:
            msg = "version -1 ends before its URL"
            raise PageStateError(msg)
        return PageState(version, [], Frame(url_string=url.decode("utf-8", "replace").encode("utf-16-le")))
    if not MIN_VERSION <= version <= CURRENT_VERSION:
        msg = f"version {version} is not one that is read"
        raise PageStateError(msg)
    try:
        if version >= FIRST_MOJO_VERSION:
            data = pickle.data()
            if data is None:
                msg = f"version {version} ends before its data"
                raise PageStateError(msg)
            referenced, top = _mojo_page_state(data)
        else:
            referenced = pickle.utf16_vector() if version >= 14 else []  # noqa: PLR2004 -- the version that added the list
            top = _legacy_frame(pickle, version, top=True, depth=0)
            if version < 14:  # noqa: PLR2004 -- derived before the list existed
                referenced = _derived_files(top)
    except (struct.error, IndexError, ValueError) as error:
        msg = f"version {version} is malformed ({type(error).__name__})"
        raise PageStateError(msg) from None
    if pickle.failed:
        msg = f"version {version} ends early or is malformed"
        raise PageStateError(msg)
    return PageState(version, _unique(referenced), top)


def _unique(files: list[bytes | None]) -> list[bytes | None]:
    """``std::unique``: a repeat of the one just before is dropped."""
    return [item for index, item in enumerate(files) if index == 0 or item != files[index - 1]]


def _derived_files(frame: Frame) -> list[bytes | None]:
    """The files a version before 14 does not list: those of the POST bodies and file controls of every frame (``RecursivelyAppendReferencedFiles``)."""
    files: list[bytes | None] = []
    for element in frame.http_body.elements if frame.http_body else []:
        if "file" in element:
            path = element["file"]["path"]
            files.append(None if path is None else path.encode("utf-16-le", "surrogatepass"))
    controls = parse_document_state(frame.document_state)
    for control in controls or []:
        files.extend(item.encode("utf-16-le", "surrogatepass") for item in control.files)
    for child in frame.children:
        files.extend(_derived_files(child))
    return files


# ----------------------------------------------------------------------
# The form state (document_state)
# ----------------------------------------------------------------------

_SIGNATURES = tuple(f"\n\r?% Blink serialized form state version {version} \n\r=&" for version in (9, 10))
_TYPE_CHARACTERS = re.compile(r"[a-z-]*")
_LEADING_DIGITS = re.compile(r"\s*([0-9]+)")
_FILE_TYPE = "file"
_FILE_FIELDS = 3
_MAX_COUNT_DIGITS = 10
_UINT32_MAX = (1 << 32) - 1


@dataclass(slots=True)
class Control:
    """The saved state of one form control."""

    form_key: str
    name: str
    type: str
    values: list[str]

    @property
    def files(self) -> list[str]:
        """The paths a ``file`` control lists: three values per file (path, name, relative path), or a path and a name in the oldest form."""
        if self.type != _FILE_TYPE:
            return []
        if len(self.values) == 2:  # noqa: PLR2004 -- a path and a display name
            return self.values[:1]
        if len(self.values) > 2 and len(self.values) % _FILE_FIELDS == 0:  # noqa: PLR2004 -- more than one file
            return self.values[::_FILE_FIELDS]
        return []


def _count(text: str | None) -> int:
    """``StringToUintLoose``: the leading digits of the string, 0 when there are none."""
    match = _LEADING_DIGITS.match(text or "")
    # A number that does not fit 32 bits is no number to ``StringToUintLoose``, and a very long one is not converted at all.
    return int(match[1]) if match and len(match[1]) <= _MAX_COUNT_DIGITS and int(match[1]) <= _UINT32_MAX else 0


#: Names that look valid and are reserved by the HTML specification (``IsHyphenatedSpecElementName``).
_RESERVED_ELEMENT_NAMES = frozenset(
    {"annotation-xml", "color-profile", "font-face", "font-face-src", "font-face-uri", "font-face-format", "font-face-name", "missing-glyph"}
)
#: What a valid element local name that starts with an ASCII letter may not contain (``ParseElementLocalName``): U+0000, ASCII whitespace, ``/`` and ``>``.
_NOT_IN_LOCAL_NAME = frozenset("\0\t\n\f\r />")


def _valid_custom_element_name(name: str) -> bool:
    """``CustomElement::IsValidName``: a hyphen after the first character, an ASCII lower-case letter first, a valid element local name, no ASCII capital, not reserved."""
    return (
        "-" in name[1:]
        and "a" <= name[0] <= "z"
        and not any(char in _NOT_IN_LOCAL_NAME for char in name)
        and not any("A" <= char <= "Z" for char in name)
        and name not in _RESERVED_ELEMENT_NAMES
    )


def _valid_type(control_type: str) -> bool:
    """A control type is a lower-case word (``text``, ``select-one``) or a valid custom element name (``SavedFormState::Deserialize``)."""
    return bool(control_type) and (_TYPE_CHARACTERS.fullmatch(control_type) is not None or _valid_custom_element_name(control_type))


def _form(vector: list[str], index: int, form_key: str) -> tuple[list[Control], int] | None:
    """``SavedFormState::Deserialize`` from ``index`` (the count of its controls): the controls and the index after them, ``None`` if malformed."""
    item_count = _count(vector[index])
    index += 1
    if not item_count:
        return None
    controls: list[Control] = []
    for _ in range(item_count):
        if index + 1 >= len(vector):
            return None
        name, control_type = vector[index], vector[index + 1]
        index += 2
        if index >= len(vector):
            return None
        value_count = _count(vector[index])
        index += 1
        if index + value_count > len(vector) or not _valid_type(control_type):
            return None
        controls.append(Control(form_key, name, control_type, vector[index : index + value_count]))
        index += value_count
    return controls, index


def parse_document_state(raw: Sequence[bytes | None]) -> list[Control] | None:
    """The controls of a frame's ``document_state`` in the order written; ``None`` when it is not one Chromium reads.

    An empty vector holds no controls. A vector with another signature, or whose forms and controls do not use up exactly its strings, is not read
    (``FormController::ControlStatesFromStateVector``).
    """
    if not raw:
        return []
    vector = ["" if item is None else item.decode("utf-16-le", "surrogatepass") for item in raw]
    if raw[0] is None or vector[0] not in _SIGNATURES:
        return None
    controls: list[Control] = []
    index = 1
    while index + 1 < len(vector):
        form = _form(vector, index + 1, vector[index])
        if form is None:
            return None
        controls.extend(form[0])
        index = form[1]
    return controls if index == len(vector) else None


def flatten(frame: Frame) -> list[tuple[Frame, int | None, int]]:
    """The frames in pre-order as ``(frame, index of its parent, depth)``; the position in the list is the frame's index."""
    flat: list[tuple[Frame, int | None, int]] = []
    stack: list[tuple[Frame, int | None, int]] = [(frame, None, 0)]
    while stack:
        current, parent, depth = stack.pop()
        position = len(flat)
        flat.append((current, parent, depth))
        stack.extend((child, position, depth + 1) for child in reversed(current.children))
    return flat
