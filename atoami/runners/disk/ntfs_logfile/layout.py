# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The layout of a FILE record at an LSN, rebuilt from a copy of it and the operations that moved its attributes.

A copy (the image of a ``0x02``, the image a ``0x03`` carries, or the record in the collected ``$MFT``) shows the record as it
stood once. The attributes after another move when it is made or dropped (``0x05``, ``0x06``) or changes size (``0x07``,
``0x09``), so the layout at another LSN is found by replaying those operations (docs/design/10-normalized-schema.md 10.6
「eventの語彙」).
"""

from __future__ import annotations

import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from atoami.runners.disk.mft_reader import MftSequenceReader

OP_CREATE_ATTRIBUTE = 0x05
OP_DELETE_ATTRIBUTE = 0x06
OP_UPDATE_RESIDENT_VALUE = 0x07
OP_UPDATE_MAPPING_PAIRS = 0x09

_ATTRIBUTE_HEADER = 0x18
_FILE_RECORD_FLAGS = 0x16
_FILE_RECORD_ATTRIBUTES = 0x14
_END_MARKER = 0xFFFFFFFF
_ATTRIBUTE_ALIGNMENT = 8
_ATTRIBUTE_LENGTH = 4
_VALUE_LENGTH = 0x10
_FILE_RECORD_LSN = 0x08


class LayoutOp(NamedTuple):
    """One operation that changes the layout of a FILE record, with what is needed to apply or undo it.

    ``0x05`` carries the attribute it creates in ``redo``, ``0x06`` the one it deletes in ``undo``; ``0x02`` and
    ``0x03`` rewrite the whole record, so they only mark where a generation starts or ends. The operations that
    resize an attribute need only the lengths their header declares.
    """

    lsn: int
    operation: int
    record_offset: int
    redo: bytes
    undo: bytes
    #: Whether the log holds all the data the operation declares (a header-only record, flags 0x2/0x4, holds none of it).
    complete: bool = True
    attribute_offset: int = 0
    redo_length: int = 0
    undo_length: int = 0


class AttributeHeader(NamedTuple):
    type_code: int
    resident: bool
    name_length: int
    value_offset: int


def attribute_at(image: bytes | bytearray, offset: int) -> AttributeHeader | None:
    if offset < _FILE_RECORD_FLAGS or offset + _ATTRIBUTE_HEADER > len(image):
        return None
    type_code, length = struct.unpack_from("<II", image, offset)
    if length < _ATTRIBUTE_HEADER or offset + length > len(image):
        return None
    resident = image[offset + 8] == 0
    (value_offset,) = struct.unpack_from("<H", image, offset + 0x14)
    return AttributeHeader(type_code, resident, image[offset + 9], value_offset)


def attribute_starting_at(image: bytes | bytearray, offset: int) -> AttributeHeader | None:
    """The header of the attribute that starts at ``offset``, found by walking the attributes from the first one by their lengths.

    Bytes that merely look like a header inside another attribute's value are not an attribute.
    """
    position = first_attribute_offset(image)
    while position <= offset and position + _ATTRIBUTE_HEADER <= len(image):
        type_code, length = struct.unpack_from("<II", image, position)
        if type_code == _END_MARKER or length < _ATTRIBUTE_HEADER or length % _ATTRIBUTE_ALIGNMENT:
            return None
        if position == offset:
            return attribute_at(image, offset)
        position += length
    return None


@dataclass
class _ForwardReplay:
    """A record rebuilt forwards from a copy: the operations before ``next_index`` are applied, unless one did not fit."""

    base: tuple[str, int]
    next_index: int
    image: bytearray
    fits: bool


def first_attribute_offset(image: bytes | bytearray) -> int:
    return struct.unpack_from("<H", image, _FILE_RECORD_ATTRIBUTES)[0]


def image_sequence(image: bytes) -> int:
    return struct.unpack_from("<H", image, 0x10)[0]


def image_lsn(image: bytes) -> int:
    """The LSN of the last operation written to the record, as its FILE header holds it."""
    return struct.unpack_from("<Q", image, _FILE_RECORD_LSN)[0]


class FileRecordCopies:
    """Copies of FILE records: the images ``0x02`` records write in the log, the ones releases carry, and the collected ``$MFT``.

    An image describes the record as it stood when it was written, and the attributes after the first move when one
    before them is made, dropped or resized, so the layout at another LSN is rebuilt by replaying those operations:
    forwards from a ``0x02`` image, backwards from the image a release carries, and either way from the ``$MFT``
    record, which shows the record at the LSN in its header (the ``$MFT`` is copied before the log, so it can lag
    behind). ``$STANDARD_INFORMATION`` is always the first attribute, so its position needs no replay.

    The writes to one record are asked about mostly in LSN order, and a file that is appended to gets many of them, so
    the record last rebuilt forwards is kept per entry and a later LSN continues from it instead of from the copy.
    """

    def __init__(
        self,
        mft: MftSequenceReader | None,
        layout_ops: dict[int, list[LayoutOp]],
        releases: dict[int, tuple[list[int], list[bytes]]],
        release_headers: dict[int, list[tuple[int, int, int]]],
        logged: dict[int, tuple[list[int], list[bytes]]],
    ) -> None:
        self._mft = mft
        self._layout_ops = layout_ops
        self._releases = releases
        self._release_headers = release_headers
        self._logged = logged
        self._mft_cache: dict[int, tuple[int, bytes] | None] = {}
        self._op_lsns = {entry: [op.lsn for op in operations] for entry, operations in layout_ops.items()}
        self._forward: dict[int, _ForwardReplay] = {}

    def find(self, entry: int, sequence: int, lsn: int) -> bytes | None:
        """An image of the file's FILE record from the same generation, as of some LSN (not necessarily ``lsn``)."""
        found = self._base(entry, sequence, lsn)
        return None if found is None else found[0]

    def first_attribute_offset(self, entry: int, sequence: int) -> int | None:
        """Where the first attribute starts, from the header the file's release carries (an image of the generation may be missing)."""
        for _lsn, header_sequence, offset in self._release_headers.get(entry, ()):
            if header_sequence == sequence:
                return offset
        return None

    def header_at(self, entry: int, sequence: int, lsn: int, offset: int) -> tuple[AttributeHeader, bytes] | None:
        """The attribute header at ``offset`` in the record as it stood at ``lsn``, with that rebuilt record; None when it cannot be told."""
        found = self._base(entry, sequence, lsn)
        if found is None:
            return None
        image, source, anchor = found
        if source == "logged" or (source == "mft" and anchor < lsn):
            rebuilt, ok = self._replay_forwards(entry, image, (source, anchor), lsn)
        else:
            lsns = self._op_lsns.get(entry, [])
            # Undo what was written after ``lsn``: up to the release, which is not part of the image it carries, or up to and including the $MFT's LSN.
            stop = bisect_left(lsns, anchor) if source == "release" else bisect_right(lsns, anchor)
            rebuilt = bytearray(image)
            ok = _replay(rebuilt, self._layout_ops.get(entry, [])[bisect_right(lsns, lsn) : stop], forward=False)
        header = attribute_starting_at(bytes(rebuilt), offset) if ok else None
        return None if header is None else (header, bytes(rebuilt))

    def _replay_forwards(self, entry: int, image: bytes, base: tuple[str, int], lsn: int) -> tuple[bytearray, bool]:
        """The record ``image`` (anchored at ``base``) with the operations after its LSN and before ``lsn`` applied."""
        lsns = self._op_lsns.get(entry, [])
        start = bisect_right(lsns, base[1])
        stop = max(start, bisect_left(lsns, lsn))
        replay = self._forward.get(entry)
        if replay is None or replay.base != base or replay.next_index > stop:
            replay = self._forward[entry] = _ForwardReplay(base, start, bytearray(image), fits=True)
        if replay.fits and stop > replay.next_index:
            replay.fits = _replay(replay.image, self._layout_ops[entry][replay.next_index : stop], forward=True)
        replay.next_index = stop
        return replay.image, replay.fits

    def _base(self, entry: int, sequence: int, lsn: int) -> tuple[bytes, str, int] | None:
        """``(image, where it came from, the LSN it is anchored at)`` for the generation ``sequence``."""
        history = self._logged.get(entry)
        if history is not None:
            lsns, images = history
            index = bisect_right(lsns, lsn)
            if index and image_sequence(images[index - 1]) == sequence:
                return images[index - 1], "logged", lsns[index - 1]
        released = self._releases.get(entry)
        if released is not None:
            lsns, images = released
            index = bisect_right(lsns, lsn)
            # The image the file is released with is the record as it stood then.
            if index < len(lsns) and image_sequence(images[index]) == sequence:
                return images[index], "release", lsns[index]
        if self._mft is None:
            return None
        if entry not in self._mft_cache:
            self._mft_cache[entry] = self._mft.record(entry)
        cached = self._mft_cache[entry]
        return (cached[1], "mft", image_lsn(cached[1])) if cached is not None and cached[0] == sequence else None


def _replay(image: bytearray, operations: list[LayoutOp], *, forward: bool) -> bool:
    """Apply the operations in order, or undo them latest first; False when anything else rewrote the record or an operation does not fit."""
    return all(_apply(image, op, forward=forward) for op in (operations if forward else reversed(operations)))


def _apply(image: bytearray, op: LayoutOp, *, forward: bool) -> bool:
    if op.operation in (OP_CREATE_ATTRIBUTE, OP_DELETE_ATTRIBUTE):
        if not op.complete:
            return False
        # Undoing a creation is a deletion of the same attribute, and the other way round.
        attribute = op.redo if op.operation == OP_CREATE_ATTRIBUTE else op.undo
        if (op.operation == OP_CREATE_ATTRIBUTE) == forward:
            if op.record_offset > len(image):
                return False
            image[op.record_offset : op.record_offset] = attribute
        else:
            if _type_at(image, op.record_offset) != _type_of(attribute) or op.record_offset + len(attribute) > len(image):
                return False
            del image[op.record_offset : op.record_offset + len(attribute)]
        return True
    if op.operation in (OP_UPDATE_RESIDENT_VALUE, OP_UPDATE_MAPPING_PAIRS):
        return _resize(image, op, forward=forward)
    return False


def _resize(image: bytearray, op: LayoutOp, *, forward: bool) -> bool:
    """Change the length of the attribute at ``record_offset`` as the operation did, or back.

    A ``0x07`` or ``0x09`` whose redo and undo differ in length leaves the value, or the mapping pairs, ending right after
    the bytes it writes. Only the positions of the attributes matter, so the bytes a resize adds are zeros.
    """
    header = attribute_starting_at(image, op.record_offset)
    if header is None:
        return False
    old_length = struct.unpack_from("<I", image, op.record_offset + _ATTRIBUTE_LENGTH)[0]
    written = op.redo_length if forward else op.undo_length
    value_length: int | None = None
    if op.operation == OP_UPDATE_RESIDENT_VALUE:
        if not header.resident:
            return False
        value_length = op.attribute_offset + written - header.value_offset
        new_length = _aligned(header.value_offset + value_length)
    else:
        if header.resident:
            return False
        new_length = _aligned(op.attribute_offset + written)
    if new_length < _ATTRIBUTE_HEADER or (value_length is not None and value_length < 0):
        return False
    end = op.record_offset + old_length
    if new_length > old_length:
        image[end:end] = bytes(new_length - old_length)
    else:
        del image[op.record_offset + new_length : end]
    struct.pack_into("<I", image, op.record_offset + _ATTRIBUTE_LENGTH, new_length)
    if value_length is not None:
        struct.pack_into("<I", image, op.record_offset + _VALUE_LENGTH, value_length)
    return True


def _aligned(length: int) -> int:
    return -(-length // _ATTRIBUTE_ALIGNMENT) * _ATTRIBUTE_ALIGNMENT


def _type_of(attribute: bytes) -> int | None:
    return struct.unpack_from("<I", attribute)[0] if len(attribute) >= 4 else None  # noqa: PLR2004 -- the type code is the first word


def _type_at(image: bytes | bytearray, offset: int) -> int | None:
    return struct.unpack_from("<I", image, offset)[0] if offset + 4 <= len(image) else None
