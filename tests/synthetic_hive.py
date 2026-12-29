# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A small writer of registry hives, for tests that need a key tree the real fixtures do not hold.

It follows the regf layout (a 4096-byte base block, then one hive bin of cells) and nothing the readers do not
need: no security keys, no value types beyond what a test passes in, one ``li`` subkey list per key. A hive built
here is read back by yarp, which is the independent check that the layout is right.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from yarp import RegistryUnicode
from yarp.RegistryFile import FILE_TYPE_LOG_NEW, Marvin32

REG_BINARY = 3
REG_DWORD = 4
_BASE_BLOCK = 4096
_HBIN_HEADER = 32
_NO_OFFSET = 0xFFFFFFFF
_ROOT_FLAGS = 0x2C
_ASCII_NAME = 0x20
_FILETIME_UNIX_EPOCH = 116_444_736_000_000_000


@dataclass(slots=True)
class Key:
    """One key: its values (name -> (type, data)) and its subkeys, in the order the test lists them."""

    name: str
    values: dict[str, tuple[int, bytes]] = field(default_factory=dict)
    subkeys: list[Key] = field(default_factory=list)
    #: Seconds since the Unix epoch.
    last_written: int = 1_700_000_000
    #: 100 ns ticks added to ``last_written`` in the key's FILETIME (a test of how a time is cut to microseconds).
    last_written_ticks: int = 0
    #: A key's class name (``classname()`` in yarp): arbitrary bytes some keys carry instead of, or beside, values.
    class_name: bytes | None = None

    def add(self, name: str, *, last_written: int | None = None) -> Key:
        """The child with this name: an existing one is reused, so a test adding to a parent twice writes into one key.

        The name is matched exactly, so a test can still hold two keys whose names differ only in case.
        """
        for child in self.subkeys:
            if child.name == name:
                return child
        child = Key(name, last_written=self.last_written if last_written is None else last_written)
        self.subkeys.append(child)
        return child

    def find(self, path: str) -> Key:
        key = self
        for part in path.split("\\"):
            key = next(child for child in key.subkeys if child.name == part)
        return key


class _Cells:
    def __init__(self) -> None:
        self.data = bytearray()

    def add(self, payload: bytes) -> int:
        """Append an allocated cell; return its offset from the start of the first hive bin."""
        size = (len(payload) + 4 + 7) & ~7
        offset = _HBIN_HEADER + len(self.data)
        self.data += struct.pack("<i", -size) + payload + bytes(size - 4 - len(payload))
        return offset


def _value_cell(cells: _Cells, name: str, value_type: int, data: bytes) -> int:
    ascii_name = name.isascii()
    encoded = name.encode("ascii" if ascii_name else "utf-16-le")
    if len(data) <= 4:  # noqa: PLR2004 -- data of up to 4 bytes is stored in the offset field itself
        length, pointer = 0x80000000 | len(data), int.from_bytes(data.ljust(4, b"\x00"), "little")
    else:
        length, pointer = len(data), cells.add(data)
    header = b"vk" + struct.pack("<HIIIHH", len(encoded), length, pointer, value_type, 1 if ascii_name else 0, 0)
    return cells.add(header + encoded)


def _key_cell(cells: _Cells, key: Key, parent: int, flags: int) -> int:
    """Write ``key`` and everything below it; the parent's offset is known because the parent is reserved first."""
    ascii_name = key.name.isascii()
    encoded = key.name.encode("ascii" if ascii_name else "utf-16-le")
    flags = flags | _ASCII_NAME if ascii_name else flags & ~_ASCII_NAME
    reserved = cells.add(bytes(80 + len(encoded)))
    value_offsets = [_value_cell(cells, name, value_type, data) for name, (value_type, data) in key.values.items()]
    values_list = cells.add(b"".join(struct.pack("<I", offset) for offset in value_offsets)) if value_offsets else _NO_OFFSET
    # Readers look a subkey up by bisecting the list, so it is sorted by name as Windows keeps it.
    child_offsets = [
        _key_cell(cells, child, reserved, _ASCII_NAME) for child in sorted(key.subkeys, key=lambda child: RegistryUnicode.Upper(child.name))
    ]
    if child_offsets:
        children_list = cells.add(b"li" + struct.pack("<H", len(child_offsets)) + b"".join(struct.pack("<I", o) for o in child_offsets))
    else:
        children_list = _NO_OFFSET
    class_offset, class_len = _NO_OFFSET, 0
    if key.class_name is not None:
        class_offset, class_len = cells.add(key.class_name), len(key.class_name)
    filetime = key.last_written * 10_000_000 + key.last_written_ticks + _FILETIME_UNIX_EPOCH
    node = (
        b"nk"
        + struct.pack(
            "<HQIIIIIIIIIIIIIIIHH",
            flags,
            filetime,
            0,
            parent,
            len(child_offsets),
            0,
            children_list,
            _NO_OFFSET,
            len(value_offsets),
            values_list,
            _NO_OFFSET,
            class_offset,
            0,
            0,
            0,
            0,
            0,
            len(encoded),
            class_len,
        )
        + encoded
    )
    # Overwrite the reserved cell: same size, so no later offset moves.
    start = reserved - _HBIN_HEADER
    cells.data[start + 4 : start + 4 + len(node)] = node
    return reserved


def build_hive(root: Key, *, dirty: bool = False, file_name: str = "") -> bytes:
    """Serialize ``root`` as a hive. ``dirty`` leaves the two sequence numbers different, as a hive with unmerged logs has.

    ``file_name`` is the name kept in the base block, by which RECmd tells a SYSTEM hive from a SOFTWARE one.
    """
    cells = _Cells()
    root_offset = _key_cell(cells, root, _NO_OFFSET, _ROOT_FLAGS)
    size = (_HBIN_HEADER + len(cells.data) + 4 + 4095) & ~4095
    free = size - _HBIN_HEADER - len(cells.data)
    hbin = b"hbin" + struct.pack("<IIQQI", 0, size, 0, 0, 0) + bytes(cells.data) + struct.pack("<i", free) + bytes(free - 4)
    header = bytearray(_BASE_BLOCK)
    header[0:4] = b"regf"
    struct.pack_into("<II", header, 4, 2 if dirty else 1, 1)
    struct.pack_into("<Q", header, 12, root.last_written * 10_000_000 + _FILETIME_UNIX_EPOCH)
    struct.pack_into("<IIII", header, 20, 1, 5, 0, 1)
    struct.pack_into("<III", header, 36, root_offset, size, 1)
    encoded_name = file_name.encode("utf-16-le")[:62]
    header[48 : 48 + len(encoded_name)] = encoded_name
    checksum = 0
    for index in range(127):
        checksum ^= struct.unpack_from("<I", header, index * 4)[0]
    struct.pack_into("<I", header, 508, checksum)
    return bytes(header) + hbin


def build_transaction_log(updated: bytes, *, sequence: int = 2) -> bytes:
    """A new-format transaction log that carries every page of ``updated`` onto a dirty primary built by ``build_hive(root, dirty=True)``.

    The dirty primary's data is its secondary sequence (1) and its primary sequence is 2, so the
    log's base block and its single entry carry sequence 2 and applying it brings the hive to
    ``updated`` -- as it stands before Windows folds the log back in. ``updated`` must be a hive
    of the same base-block size, built from the same writer.
    """
    hbins_size = struct.unpack_from("<I", updated, 40)[0]
    pages = [updated[_BASE_BLOCK + start : _BASE_BLOCK + start + 512] for start in range(0, hbins_size, 512)]
    references = b"".join(struct.pack("<II", start, 512) for start in range(0, hbins_size, 512))
    entry_size = (40 + len(references) + 512 * len(pages) + 511) & ~511
    entry = bytearray(
        b"HvLE"
        + struct.pack("<IIIII", entry_size, 0, sequence, hbins_size, len(pages))
        + bytes(16)
        + references
        + b"".join(pages)
        + bytes(entry_size - 40 - len(references) - 512 * len(pages)),
    )
    struct.pack_into("<Q", entry, 24, Marvin32(entry[40:entry_size]))
    struct.pack_into("<Q", entry, 32, Marvin32(entry[0:32]))
    base = bytearray(512)
    base[0:4] = b"regf"
    struct.pack_into("<II", base, 4, sequence, sequence)
    struct.pack_into("<Q", base, 12, struct.unpack_from("<Q", updated, 12)[0])
    struct.pack_into("<IIII", base, 20, 1, 5, FILE_TYPE_LOG_NEW, 1)
    struct.pack_into("<III", base, 36, struct.unpack_from("<I", updated, 36)[0], hbins_size, 1)
    struct.pack_into("<I", base, 44, 1)
    checksum = 0
    for index in range(127):
        checksum ^= struct.unpack_from("<I", base, index * 4)[0]
    struct.pack_into("<I", base, 508, checksum)
    return bytes(base) + bytes(entry)
