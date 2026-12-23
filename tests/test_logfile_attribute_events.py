# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Events of truncation, named streams, hard links and attribute creation (docs/design/14-quality-and-ops.md 14.10, LFR-072 to LFR-076; ADR-0062).

The logs are synthetic (``tests/synthetic_logfile.py``); each test writes the few records of one scenario and runs
``LogFileEventsRunner`` over a small volume.
"""

from __future__ import annotations

import json
import struct
import uuid

import pytest

from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso
from tests.synthetic_logfile import (
    CREATE_ATTR,
    DEALLOC_FILE,
    DELETE_ATTR,
    INIT_FILE,
    NOOP,
    SET_ATTR_SIZES,
    UPDATE_RESIDENT,
    LogBuilder,
    attributes_offset,
    data_attribute,
    file_name_attribute,
    file_record,
    mft_record,
    start_with_table,
)
from tests.synthetic_mft import mft_record as fs_record
from tests.test_logfile_events import ALICE, SECOND, T0, UPDATE_MAPPING_PAIRS, by_event, forget, run_events, usn_write

NEW_EVENTS = (
    "DATA_TRUNCATE",
    "STREAM_CREATE",
    "STREAM_DELETE",
    "STREAM_WRITE",
    "HARD_LINK_CREATE",
    "HARD_LINK_DELETE",
    "EA_CREATE",
    "EA_DELETE",
    "REPARSE_POINT_SET",
    "REPARSE_POINT_DELETE",
    "OBJECT_ID_CREATE",
    "TXF_DATA_CREATE",
    "STORAGE_CLASS_SET",
)
ZONE = "Zone.Identifier"
ZONE_VALUE = b"[ZoneTransfer]\r\nZoneId=3\r\n"
SYMLINK = 0xA000000C
MOUNT_POINT = 0xA0000003


def attribute(type_code: int, value: bytes, *, name: str = "") -> bytes:
    """A resident attribute of any type, header included."""
    encoded = name.encode("utf-16-le")
    length = (0x18 + len(encoded) + len(value) + 7) & ~7
    header = struct.pack("<IIBBHHHIHBx", type_code, length, 0, len(name), 0x18, 0, 1, len(value), 0x18 + len(encoded), 0)
    return header.ljust(0x18, b"\0") + encoded + value.ljust(length - 0x18 - len(encoded), b"\0")


def ea_value(*names: str) -> bytes:
    """A chain of FILE_FULL_EA_INFORMATION entries named ``names``, each with a 4-byte value."""
    out = b""
    for index, name in enumerate(names):
        encoded = name.encode()
        entry = struct.pack("<IBBH", 0, 0, len(encoded), 4) + encoded + b"\0" + b"abcd"
        padded = entry.ljust((len(entry) + 3) & ~3, b"\0")
        if index < len(names) - 1:
            padded = struct.pack("<I", len(padded)) + padded[4:]
        out += padded
    return out


def reparse_value(tag: int, substitute: str = "", printed: str = "") -> bytes:
    """A REPARSE_DATA_BUFFER; for a symbolic link (flags word) or a mount point (none) the two target names follow."""
    if tag not in (SYMLINK, MOUNT_POINT):
        return struct.pack("<IHH", tag, 0, 0)
    sub, show = substitute.encode("utf-16-le"), printed.encode("utf-16-le")
    flags = struct.pack("<I", 0) if tag == SYMLINK else b""
    body = struct.pack("<4H", 0, len(sub), len(sub), len(show)) + flags + sub + show
    return struct.pack("<IHH", tag, len(body), 0) + body


def sizes(allocated: int, data: int, initialized: int | None = None) -> bytes:
    return struct.pack("<3Q", allocated, data, data if initialized is None else initialized)


class Volume:
    """A volume whose file 100 (generation 8) is named ``a.bin`` and holds a non-resident unnamed ``$DATA``."""

    first_attribute = attributes_offset()

    def __init__(self, *, extra: bytes = b"") -> None:
        self.builder = LogBuilder()
        start_with_table(self.builder)
        image = file_record(100, 8, "a.bin", parent=ALICE, si=(T0, T0, T0, T0))
        image = image[:-4] + data_attribute() + extra + b"\xff\xff\xff\xff"
        mft_record(self.builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(self.builder, 1)

    @property
    def data_offset(self) -> int:
        return self.first_attribute + 0x60 + len(file_name_attribute("a.bin", parent=ALICE))

    def run(self, tmp_path) -> list[dict]:
        return run_events(tmp_path, self.builder)

    def make(self, value: bytes, *, tid: int = 7, entry: int = 100) -> int:
        return mft_record(self.builder, entry, CREATE_ATTR, DELETE_ATTR, redo=value, transaction_id=tid)

    def drop(self, value: bytes, *, tid: int = 7, entry: int = 100) -> int:
        return mft_record(self.builder, entry, DELETE_ATTR, CREATE_ATTR, undo=value, transaction_id=tid)

    def close(self, tid: int = 7) -> None:
        forget(self.builder, tid)


def new_events(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row["event"] in NEW_EVENTS]


class TestDataTruncate:
    """LFR-072: a ``0x0B`` that makes the data size of the unnamed non-resident ``$DATA`` smaller."""

    def truncate(self, volume: Volume, redo: bytes, undo: bytes, *, offset: int | None = None, tid: int = 7) -> int:
        lsn = mft_record(
            volume.builder,
            100,
            SET_ATTR_SIZES,
            SET_ATTR_SIZES,
            redo=redo,
            undo=undo,
            record_offset=volume.data_offset if offset is None else offset,
            transaction_id=tid,
        )
        volume.close(tid)
        return lsn

    def test_a_smaller_data_size_is_one_event_with_both_sizes(self, tmp_path):
        volume = Volume()
        lsn = self.truncate(volume, sizes(8192, 100), sizes(8192, 6000))

        (row,) = by_event(volume.run(tmp_path), "DATA_TRUNCATE")

        assert (row["lsn"], row["action"], row["file_name"]) == (lsn, "MODIFY", "a.bin")
        assert (row["size"], row["old_size"]) == (100, 6000)
        assert (row["mft_entry"], row["sequence"]) == (100, 8)

    def test_a_truncation_to_zero_is_an_event(self, tmp_path):
        volume = Volume()
        self.truncate(volume, sizes(0, 0), sizes(4096, 3000))

        (row,) = by_event(volume.run(tmp_path), "DATA_TRUNCATE")

        assert (row["size"], row["old_size"]) == (0, 3000)

    @pytest.mark.parametrize("new", [6000, 9000], ids=["unchanged", "larger"])
    def test_a_data_size_that_does_not_shrink_is_no_event(self, tmp_path, new):
        volume = Volume()
        self.truncate(volume, sizes(16384, new), sizes(16384, 6000))

        assert by_event(volume.run(tmp_path), "DATA_TRUNCATE") == []

    def test_the_other_events_carry_none_of_the_new_columns(self, tmp_path):
        volume = Volume()

        (create,) = by_event(volume.run(tmp_path), "FILE_CREATE")

        assert (create["size"], create["old_size"], create["stream_name"], create["reparse_tag"]) == (None, None, None, None)

    def test_the_largest_size_sqlite_holds_is_stored_and_a_larger_one_does_not_stop_the_run(self, tmp_path):
        top = (1 << 63) - 1
        volume = Volume()
        stored = self.truncate(volume, sizes(0, 0), sizes(top, top), tid=7)
        self.truncate(volume, sizes(0, 0), sizes(1 << 63, 1 << 63), tid=8)
        self.truncate(volume, sizes(0, 0), sizes((1 << 64) - 1, (1 << 64) - 1), tid=9)

        rows = volume.run(tmp_path)

        assert [(row["lsn"], row["size"], row["old_size"]) for row in by_event(rows, "DATA_TRUNCATE")] == [(stored, 0, top)]
        assert len(by_event(rows, "FILE_CREATE")) == 1

    def test_an_undo_shorter_than_the_sizes_is_no_event(self, tmp_path):
        volume = Volume()
        self.truncate(volume, sizes(0, 0), sizes(4096, 3000)[:16])

        assert by_event(volume.run(tmp_path), "DATA_TRUNCATE") == []

    def test_a_named_data_stream_is_no_event(self, tmp_path):
        volume = Volume(extra=data_attribute(name="Zone.Identifier"))
        offset = volume.data_offset + len(data_attribute())
        self.truncate(volume, sizes(0, 0), sizes(4096, 3000), offset=offset)

        assert by_event(volume.run(tmp_path), "DATA_TRUNCATE") == []

    def test_a_layout_that_cannot_be_confirmed_is_no_event(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, SET_ATTR_SIZES, SET_ATTR_SIZES, redo=sizes(0, 0), undo=sizes(4096, 3000), record_offset=0x100, transaction_id=7)
        forget(builder, 7)

        assert by_event(run_events(tmp_path, builder), "DATA_TRUNCATE") == []

    def test_a_file_created_in_the_same_transaction_is_no_event(self, tmp_path):
        volume = Volume()
        image = file_record(101, 3, "b.bin", parent=ALICE, si=(T0, T0, T0, T0))
        image = image[:-4] + data_attribute() + b"\xff\xff\xff\xff"
        mft_record(volume.builder, 101, INIT_FILE, NOOP, redo=image, transaction_id=9)
        offset = Volume.first_attribute + 0x60 + len(file_name_attribute("b.bin", parent=ALICE))
        mft_record(
            volume.builder, 101, SET_ATTR_SIZES, SET_ATTR_SIZES, redo=sizes(0, 0), undo=sizes(4096, 3000), record_offset=offset, transaction_id=9
        )
        forget(volume.builder, 9)

        assert by_event(volume.run(tmp_path), "DATA_TRUNCATE") == []


class TestStreams:
    """LFR-073: named ``$DATA`` streams are created, deleted and written."""

    def test_creating_and_deleting_a_named_stream_are_one_event_each(self, tmp_path):
        volume = Volume()
        made = volume.make(data_attribute(name=ZONE, resident_value=ZONE_VALUE), tid=7)
        volume.close(7)
        dropped = volume.drop(data_attribute(name=ZONE, resident_value=ZONE_VALUE), tid=8)
        volume.close(8)

        rows = new_events(volume.run(tmp_path))

        assert [(row["event"], row["action"], row["stream_name"], row["lsn"], row["file_name"]) for row in rows] == [
            ("STREAM_CREATE", "CHANGE", ZONE, made, "a.bin"),
            ("STREAM_DELETE", "CHANGE", ZONE, dropped, "a.bin"),
        ]

    def usn_journal_file(self, volume: Volume, *, name: str = "$UsnJrnl", parent: tuple[int, int] = (11, 11)) -> None:
        mft_record(volume.builder, 26, INIT_FILE, NOOP, redo=file_record(26, 4, name, parent=parent, si=(T0, T0, T0, T0)), transaction_id=3)
        volume.close(3)

    def test_the_streams_ntfs_writes_itself_and_the_unnamed_data_are_no_event(self, tmp_path):
        volume = Volume()
        self.usn_journal_file(volume)
        volume.make(data_attribute(name="$J", resident_value=b"x"), entry=26)
        volume.make(data_attribute(name="$Max", resident_value=b"x"), entry=26)
        volume.make(data_attribute(name="$SDS"), entry=9)
        volume.make(data_attribute(name="$Bad"), entry=8)
        volume.make(data_attribute(name="$SRAT"), entry=6)
        volume.make(data_attribute(resident_value=b"x"))
        volume.close()

        assert new_events(volume.run(tmp_path)) == []

    def test_every_other_stream_is_reported_even_one_named_with_a_leading_dollar(self, tmp_path):
        volume = Volume()
        self.usn_journal_file(volume)
        volume.make(data_attribute(name="$Extra", resident_value=b"x"), entry=26)  # another stream on $UsnJrnl
        volume.make(data_attribute(name="$J", resident_value=b"x"))  # $J on a user's file
        volume.make(data_attribute(name="$SDS"))  # $SDS on another file
        volume.make(data_attribute(name="$SRAT"), entry=9)  # $SRAT on a file that is not $Bitmap
        volume.make(data_attribute(name="$Max"), entry=77)  # a file whose name cannot be told
        volume.close()
        mft_record(volume.builder, 27, INIT_FILE, NOOP, redo=file_record(27, 2, "$UsnJrnl", parent=(40, 3)), transaction_id=4)
        volume.make(data_attribute(name="$J"), tid=4, entry=27)  # $UsnJrnl, but not under $Extend
        volume.close(4)

        rows = new_events(volume.run(tmp_path))

        assert [(row["event"], row["stream_name"], row["mft_entry"]) for row in rows] == [
            ("STREAM_CREATE", "$Extra", 26),
            ("STREAM_CREATE", "$J", 100),
            ("STREAM_CREATE", "$SDS", 100),
            ("STREAM_CREATE", "$SRAT", 9),
            ("STREAM_CREATE", "$Max", 77),
            ("STREAM_CREATE", "$J", 27),
        ]

    def test_a_name_made_later_does_not_confirm_the_journal_at_an_earlier_lsn(self, tmp_path):
        """Transaction 8 names the file ``$UsnJrnl`` under ``$Extend`` and ends first; at transaction 7 the file was not known to be it."""
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=data_attribute(name="$J", resident_value=b"x"), transaction_id=7)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("$UsnJrnl", parent=(11, 11)), transaction_id=8)
        forget(builder, 8)
        forget(builder, 7)

        rows = run_events(tmp_path, builder, volume={100: fs_record(8, "a.bin", parent=ALICE, directory=False)})

        assert [(row["event"], row["stream_name"]) for row in new_events(rows)] == [("STREAM_CREATE", "$J"), ("HARD_LINK_CREATE", None)]

    def test_a_write_is_judged_by_the_name_the_file_had_at_that_lsn(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        image = file_record(100, 8, si=(T0, T0, T0, T0))
        image = image[:-4] + data_attribute() + data_attribute(name="$J") + b"\xff\xff\xff\xff"
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)
        offset = Volume.first_attribute + 0x60 + len(data_attribute())
        mft_record(
            builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=offset,
            attribute_offset=0x40,
            transaction_id=7,
        )
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("$UsnJrnl", parent=(11, 11)), transaction_id=8)
        forget(builder, 8)
        forget(builder, 7)

        rows = run_events(tmp_path, builder)

        assert [row["stream_name"] for row in by_event(rows, "STREAM_WRITE")] == ["$J"]

    def renamed_later(self, builder: LogBuilder) -> None:
        """Transaction 8 renames file 100 to ``$UsnJrnl`` under ``$Extend`` and transaction 9 frees it with an image that shows that name."""
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("a.bin", parent=ALICE), transaction_id=8)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("$UsnJrnl", parent=(11, 11)), transaction_id=8)
        forget(builder, 8)
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 8, "$UsnJrnl", parent=(11, 11)), transaction_id=9)
        forget(builder, 9)

    def test_the_image_a_later_release_carries_does_not_confirm_the_journal(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=data_attribute(name="$J", resident_value=b"x"), transaction_id=7)
        forget(builder, 7)
        self.renamed_later(builder)

        rows = run_events(tmp_path, builder, volume={100: fs_record(8, "a.bin", parent=ALICE, directory=False)})

        assert [row["stream_name"] for row in by_event(rows, "STREAM_CREATE")] == ["$J"]

    def test_a_write_is_not_confirmed_as_the_journal_by_a_later_release_either(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        image = file_record(100, 8, si=(T0, T0, T0, T0))
        image = image[:-4] + data_attribute() + data_attribute(name="$J") + b"\xff\xff\xff\xff"
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)
        offset = Volume.first_attribute + 0x60 + len(data_attribute())
        mft_record(
            builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=offset,
            attribute_offset=0x40,
            transaction_id=7,
        )
        forget(builder, 7)
        self.renamed_later(builder)

        rows = run_events(tmp_path, builder)

        assert [row["stream_name"] for row in by_event(rows, "STREAM_WRITE")] == ["$J"]

    def test_a_name_that_was_removed_again_does_not_confirm_the_journal(self, tmp_path):
        """``$UsnJrnl`` under ``$Extend`` made as a hard link in transaction 7 and removed in 8; transaction 9 makes ``$J``."""
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.bin", parent=ALICE, si=(T0, T0, T0, T0)), transaction_id=1)
        forget(builder, 1)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("$UsnJrnl", parent=(11, 11)), transaction_id=7)
        forget(builder, 7)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("$UsnJrnl", parent=(11, 11)), transaction_id=8)
        forget(builder, 8)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=data_attribute(name="$J", resident_value=b"x"), transaction_id=9)
        forget(builder, 9)

        rows = run_events(tmp_path, builder)

        assert [row["stream_name"] for row in by_event(rows, "STREAM_CREATE")] == ["$J"]

    def test_a_write_to_the_usn_journal_of_ntfs_is_no_event(self, tmp_path):
        volume = Volume()
        image = file_record(26, 4, "$UsnJrnl", parent=(11, 11), si=(T0, T0, T0, T0))
        image = image[:-4] + data_attribute() + data_attribute(name="$J") + b"\xff\xff\xff\xff"
        mft_record(volume.builder, 26, INIT_FILE, NOOP, redo=image, transaction_id=3)
        volume.close(3)
        offset = Volume.first_attribute + 0x60 + len(file_name_attribute("$UsnJrnl", parent=(11, 11))) + len(data_attribute())
        mft_record(
            volume.builder,
            26,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=offset,
            attribute_offset=0x40,
            transaction_id=7,
        )
        volume.close()

        rows = volume.run(tmp_path)

        assert by_event(rows, "STREAM_WRITE") == []
        assert by_event(rows, "DATA_WRITE") == []

    def test_a_write_to_a_stream_named_like_the_journal_on_another_file_is_a_stream_write(self, tmp_path):
        named = Volume(extra=data_attribute(name="$J"))
        offset = named.data_offset + len(data_attribute())
        mft_record(
            named.builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=offset,
            attribute_offset=0x40,
            transaction_id=7,
        )
        named.close()

        assert [row["stream_name"] for row in by_event(named.run(tmp_path), "STREAM_WRITE")] == ["$J"]

    def test_a_resident_write_to_a_named_stream_is_a_stream_write(self, tmp_path):
        volume = Volume(extra=data_attribute(name=ZONE, resident_value=ZONE_VALUE))
        offset = volume.data_offset + len(data_attribute())
        lsn = mft_record(
            volume.builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=b"ZoneId=2",
            undo=b"ZoneId=3",
            record_offset=offset,
            attribute_offset=0x2C,
            transaction_id=7,
        )
        volume.close()

        rows = volume.run(tmp_path)

        (row,) = by_event(rows, "STREAM_WRITE")
        assert (row["lsn"], row["action"], row["stream_name"]) == (lsn, "MODIFY", ZONE)
        assert by_event(rows, "DATA_WRITE") == []

    def test_a_non_resident_write_to_a_named_stream_is_a_stream_write(self, tmp_path):
        volume = Volume(extra=data_attribute(name=ZONE))
        offset = volume.data_offset + len(data_attribute())
        mft_record(
            volume.builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=offset,
            attribute_offset=0x40,
            transaction_id=7,
        )
        volume.close()

        rows = volume.run(tmp_path)

        assert [row["stream_name"] for row in by_event(rows, "STREAM_WRITE")] == [ZONE]
        assert by_event(rows, "DATA_WRITE") == []

    def test_a_name_that_points_outside_its_attribute_is_not_a_stream(self, tmp_path):
        """The name offset reaches into the next attribute's value; that is not this stream's name."""
        bad = bytearray(data_attribute(name="x"))
        bad[9] = 7
        struct.pack_into("<H", bad, 0x0A, len(bad) + 0x18)
        volume = Volume(extra=bytes(bad) + attribute(0x50, "FOREIGN".encode("utf-16-le")))
        offset = volume.data_offset + len(data_attribute())
        mft_record(
            volume.builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=offset,
            attribute_offset=0x40,
            transaction_id=7,
        )
        volume.close()

        assert new_events(volume.run(tmp_path)) == []

    def test_a_write_to_the_unnamed_data_stays_a_data_write(self, tmp_path):
        volume = Volume()
        mft_record(
            volume.builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=volume.data_offset,
            attribute_offset=0x40,
            transaction_id=7,
        )
        volume.close()

        rows = volume.run(tmp_path)

        assert len(by_event(rows, "DATA_WRITE")) == 1
        assert by_event(rows, "STREAM_WRITE") == []

    def test_a_stream_deleted_and_made_again_in_one_transaction_is_a_delete_and_a_create(self, tmp_path):
        volume = Volume()
        dropped = volume.drop(data_attribute(name=ZONE, resident_value=ZONE_VALUE))
        made = volume.make(data_attribute(name=ZONE))
        volume.close()

        rows = new_events(volume.run(tmp_path))

        assert [(row["event"], row["lsn"], row["stream_name"]) for row in rows] == [("STREAM_DELETE", dropped, ZONE), ("STREAM_CREATE", made, ZONE)]

    def test_a_stream_made_in_the_transaction_that_creates_the_file_is_an_event(self, tmp_path):
        volume = Volume()
        mft_record(volume.builder, 102, INIT_FILE, NOOP, redo=file_record(102, 3, "c.bin", parent=ALICE, si=(T0, T0, T0, T0)), transaction_id=9)
        volume.make(data_attribute(name=ZONE, resident_value=ZONE_VALUE), tid=9, entry=102)
        volume.close(9)

        (row,) = new_events(volume.run(tmp_path))

        assert (row["event"], row["mft_entry"], row["sequence"], row["file_name"]) == ("STREAM_CREATE", 102, 3, "c.bin")


class TestHardLinks:
    """LFR-074: a ``$FILE_NAME`` made or dropped without the other half of a rename."""

    def link(self, volume: Volume, *, tid: int = 7) -> int:
        return volume.make(file_name_attribute("link.txt", parent=(40, 3)), tid=tid)

    def test_a_name_only_made_is_a_hard_link_create(self, tmp_path):
        volume = Volume()
        lsn = self.link(volume)
        volume.close()

        rows = volume.run(tmp_path)

        (row,) = by_event(rows, "HARD_LINK_CREATE")
        assert (row["lsn"], row["action"], row["file_name"]) == (lsn, "CHANGE", "link.txt")
        assert (row["parent_mft_entry"], row["parent_sequence"], row["path"]) == (40, 3, "\\Users\\link.txt")
        assert by_event(rows, "RENAME") == []

    def test_a_name_only_dropped_is_a_hard_link_delete(self, tmp_path):
        volume = Volume()
        lsn = volume.drop(file_name_attribute("link.txt", parent=(40, 3)))
        volume.close()

        (row,) = by_event(volume.run(tmp_path), "HARD_LINK_DELETE")

        assert (row["lsn"], row["action"], row["file_name"], row["parent_mft_entry"]) == (lsn, "CHANGE", "link.txt", 40)

    def test_both_halves_are_a_rename_and_not_a_hard_link(self, tmp_path):
        volume = Volume()
        volume.drop(file_name_attribute("old.txt", parent=ALICE))
        volume.make(file_name_attribute("new.txt", parent=ALICE))
        volume.close()

        rows = volume.run(tmp_path)

        assert [row["event"] for row in rows if row["event"] in ("RENAME", "HARD_LINK_CREATE", "HARD_LINK_DELETE")] == ["RENAME"]

    def test_a_dos_name_alone_is_no_event(self, tmp_path):
        volume = Volume()
        volume.make(file_name_attribute("LINK~1.TXT", parent=ALICE, namespace=2))
        volume.drop(file_name_attribute("OLD~1.TXT", parent=ALICE, namespace=2), tid=8)
        volume.close()
        volume.close(8)

        assert new_events(volume.run(tmp_path)) == []

    TIMES = (T0, T0 + SECOND, T0 + 2 * SECOND, T0 + 3 * SECOND)

    def test_the_four_times_of_the_name_go_to_the_details(self, tmp_path):
        volume = Volume()
        volume.make(file_name_attribute("link.txt", parent=(40, 3), times=self.TIMES))
        volume.drop(file_name_attribute("gone.txt", parent=(40, 3), times=self.TIMES), tid=8)
        volume.close()
        volume.close(8)

        rows = {row["event"]: json.loads(row["details"]) for row in new_events(volume.run(tmp_path))}

        expected = {
            key: filetime_to_iso(value)
            for key, value in zip(("fn_created", "fn_modified", "fn_mft_modified", "fn_accessed"), self.TIMES, strict=True)
        }
        assert rows["HARD_LINK_CREATE"] == expected
        assert rows["HARD_LINK_DELETE"] == expected

    def test_the_transaction_that_creates_the_file_is_an_event_too(self, tmp_path):
        volume = Volume()
        mft_record(volume.builder, 102, INIT_FILE, NOOP, redo=file_record(102, 3, "c.bin", parent=ALICE, si=(T0, T0, T0, T0)), transaction_id=9)
        volume.make(file_name_attribute("c2.bin", parent=ALICE), tid=9, entry=102)
        volume.close(9)

        (row,) = new_events(volume.run(tmp_path))

        assert (row["event"], row["file_name"], row["mft_entry"]) == ("HARD_LINK_CREATE", "c2.bin", 102)

    def test_the_transaction_that_deletes_the_file_is_an_event_too(self, tmp_path):
        volume = Volume()
        volume.drop(file_name_attribute("a.bin", parent=ALICE), tid=9)
        mft_record(volume.builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 8, "a.bin", parent=ALICE), transaction_id=9)
        volume.close(9)

        (row,) = new_events(volume.run(tmp_path))

        assert (row["event"], row["file_name"]) == ("HARD_LINK_DELETE", "a.bin")

    def test_a_name_made_right_after_a_hard_link_was_removed_is_tunneling(self, tmp_path):
        volume = Volume()
        volume.drop(file_name_attribute("B.TXT", parent=ALICE), tid=7)
        usn_write(volume.builder, 100, 8, "B.TXT", T0, transaction_id=7)
        volume.close(7)
        old = T0 - 3600 * SECOND
        mft_record(volume.builder, 101, INIT_FILE, NOOP, redo=file_record(101, 3, "b.txt", parent=ALICE, si=(old,) * 4), transaction_id=8)
        usn_write(volume.builder, 101, 3, "b.txt", T0 + 5 * SECOND, transaction_id=8)
        volume.close(8)

        rows = volume.run(tmp_path)

        assert [row["anomaly"] for row in by_event(rows, "FILE_CREATE") if row["mft_entry"] == 101] == ["File System Tunneling"]


class TestAttributes:
    """LFR-075: ``$EA``, ``$REPARSE_POINT``, ``$OBJECT_ID`` and the logged utility streams."""

    def only(self, volume: Volume, tmp_path) -> dict:
        volume.close()
        (row,) = new_events(volume.run(tmp_path))
        return row

    EA_INFORMATION = struct.pack("<HHI", 40, 1, 52)

    def test_ea_names_come_from_a_resident_value_and_the_ea_information_goes_to_the_same_event(self, tmp_path):
        volume = Volume()
        volume.make(attribute(0xD0, self.EA_INFORMATION))
        volume.make(attribute(0xE0, ea_value("$KERNEL.PURGE.ESBCACHE", "user.note")))

        row = self.only(volume, tmp_path)

        assert (row["event"], row["action"]) == ("EA_CREATE", "CHANGE")
        assert json.loads(row["details"]) == {
            "ea_names": ["$KERNEL.PURGE.ESBCACHE", "user.note"],
            "packed_ea_size": 40,
            "need_ea_count": 1,
            "unpacked_ea_size": 52,
        }

    def test_a_dropped_ea_information_goes_to_the_dropped_ea(self, tmp_path):
        volume = Volume()
        volume.drop(attribute(0xD0, self.EA_INFORMATION))
        volume.drop(attribute(0xE0, ea_value("user.note")))

        row = self.only(volume, tmp_path)

        assert (row["event"], json.loads(row["details"])) == (
            "EA_DELETE",
            {"ea_names": ["user.note"], "packed_ea_size": 40, "need_ea_count": 1, "unpacked_ea_size": 52},
        )

    def test_each_ea_of_repeated_rewrites_gets_its_own_ea_information(self, tmp_path):
        """Drop and make, twice: the sizes go 40 -> 50 -> 60, so the four events carry 40, 50, 50 and 60."""

        def info(packed: int) -> bytes:
            return attribute(0xD0, struct.pack("<HHI", packed, 0, packed + 12))

        volume = Volume()
        volume.drop(info(40))
        volume.drop(attribute(0xE0, ea_value("old")))
        volume.make(info(50))
        volume.make(attribute(0xE0, ea_value("middle")))
        volume.drop(info(50))
        volume.drop(attribute(0xE0, ea_value("middle")))
        volume.make(info(60))
        volume.make(attribute(0xE0, ea_value("new")))
        volume.close()

        rows = new_events(volume.run(tmp_path))

        assert [(row["event"], json.loads(row["details"])["ea_names"], json.loads(row["details"])["packed_ea_size"]) for row in rows] == [
            ("EA_DELETE", ["old"], 40),
            ("EA_CREATE", ["middle"], 50),
            ("EA_DELETE", ["middle"], 50),
            ("EA_CREATE", ["new"], 60),
        ]

    @pytest.mark.parametrize(("creating", "event"), [(True, "EA_CREATE"), (False, "EA_DELETE")])
    def test_an_ea_information_without_an_ea_is_an_event_with_its_values(self, tmp_path, creating, event):
        volume = Volume()
        (volume.make if creating else volume.drop)(attribute(0xD0, self.EA_INFORMATION))

        row = self.only(volume, tmp_path)

        assert (row["event"], json.loads(row["details"])) == (event, {"packed_ea_size": 40, "need_ea_count": 1, "unpacked_ea_size": 52})

    def test_an_ea_information_does_not_pair_across_files_or_directions(self, tmp_path):
        volume = Volume()
        mft_record(volume.builder, 102, INIT_FILE, NOOP, redo=file_record(102, 3, "c.bin", parent=ALICE), transaction_id=3)
        volume.close(3)
        volume.make(attribute(0xD0, self.EA_INFORMATION), entry=102)
        volume.make(attribute(0xE0, ea_value("user.note")))
        volume.close()

        rows = {row["mft_entry"]: json.loads(row["details"]) for row in new_events(volume.run(tmp_path))}

        assert rows == {102: {"packed_ea_size": 40, "need_ea_count": 1, "unpacked_ea_size": 52}, 100: {"ea_names": ["user.note"]}}

    def test_a_deleted_ea_is_an_event_and_a_non_resident_one_has_no_names(self, tmp_path):
        volume = Volume()
        volume.drop(attribute(0xE0, ea_value("user.note")))
        volume.make(_nonresident(0xE0), tid=8)
        volume.close()
        volume.close(8)

        rows = {row["event"]: row for row in new_events(volume.run(tmp_path))}

        assert json.loads(rows["EA_DELETE"]["details"]) == {"ea_names": ["user.note"]}
        assert json.loads(rows["EA_CREATE"]["details"]) == {}

    @pytest.mark.parametrize(
        ("tag", "name"),
        [
            (SYMLINK, "Symlink"),
            (MOUNT_POINT, "MountPoint"),
            (0x80000023, "AfUnix"),
            (0x9000001A, "Cloud"),
            (0x9000401A, "Cloud"),
            (0x9000F01A, "Cloud"),
            (0x80000026, "LxBlk"),
            (0x1234ABCD, "0x1234ABCD"),
        ],
    )
    def test_reparse_tags_are_named_by_the_vocabulary(self, tmp_path, tag, name):
        volume = Volume()
        volume.make(attribute(0xC0, reparse_value(tag)))

        row = self.only(volume, tmp_path)

        assert (row["event"], row["reparse_tag"]) == ("REPARSE_POINT_SET", name)

    @pytest.mark.parametrize("tag", [SYMLINK, MOUNT_POINT])
    def test_a_symbolic_link_and_a_mount_point_keep_their_target_names(self, tmp_path, tag):
        volume = Volume()
        volume.make(attribute(0xC0, reparse_value(tag, "\\??\\C:\\target", "C:\\target")))

        row = self.only(volume, tmp_path)

        assert json.loads(row["details"]) == {"substitute_name": "\\??\\C:\\target", "print_name": "C:\\target"}

    def test_a_deleted_reparse_point_is_an_event_with_its_tag(self, tmp_path):
        volume = Volume()
        volume.drop(attribute(0xC0, reparse_value(SYMLINK, "\\??\\C:\\t", "C:\\t")))

        row = self.only(volume, tmp_path)

        assert (row["event"], row["reparse_tag"]) == ("REPARSE_POINT_DELETE", "Symlink")

    def test_a_value_offset_inside_the_header_gives_no_tag(self, tmp_path):
        """A value that starts at 0 would be read from the attribute's own type field."""
        broken = bytearray(attribute(0xC0, bytes(8)))
        struct.pack_into("<H", broken, 0x14, 0)
        volume = Volume()
        volume.make(bytes(broken))

        row = self.only(volume, tmp_path)

        assert (row["event"], row["reparse_tag"]) == ("REPARSE_POINT_SET", None)

    def test_a_non_resident_reparse_point_has_no_tag(self, tmp_path):
        volume = Volume()
        volume.make(_nonresident(0xC0))

        row = self.only(volume, tmp_path)

        assert (row["event"], row["reparse_tag"]) == ("REPARSE_POINT_SET", None)

    def test_an_object_id_is_created_with_its_guid(self, tmp_path):
        identifier = uuid.UUID("0b8cc8b1-6c3e-4d24-9d3f-5d3f6f8a1c11")
        volume = Volume()
        volume.make(attribute(0x40, identifier.bytes_le + bytes(48)))

        row = self.only(volume, tmp_path)

        assert (row["event"], row["action"]) == ("OBJECT_ID_CREATE", "CHANGE")
        assert json.loads(row["details"]) == {"object_id": str(identifier)}

    def test_the_two_logged_utility_streams_have_their_own_events(self, tmp_path):
        volume = Volume()
        volume.make(attribute(0x100, b"\x00" * 16, name="$TXF_DATA"))
        volume.make(attribute(0x100, b"\x01\x00\x00\x00", name="$DSC"))
        volume.make(attribute(0x100, b"\x00", name="$EFS"))
        volume.close()

        assert sorted(row["event"] for row in new_events(volume.run(tmp_path))) == ["STORAGE_CLASS_SET", "TXF_DATA_CREATE"]

    def test_deleting_an_object_id_or_a_utility_stream_is_no_event(self, tmp_path):
        volume = Volume()
        volume.drop(attribute(0x40, bytes(64)))
        volume.drop(attribute(0x100, b"\x00" * 16, name="$TXF_DATA"))
        volume.close()

        assert new_events(volume.run(tmp_path)) == []

    def test_a_record_without_the_attribute_data_is_no_event(self, tmp_path):
        """Records with flags 0x2/0x4 declare data the log does not hold."""
        volume = Volume()
        mft_record(volume.builder, 100, CREATE_ATTR, DELETE_ATTR, redo=b"", declared_redo_length=0x58, transaction_id=7)
        volume.close()

        assert new_events(volume.run(tmp_path)) == []


def _nonresident(type_code: int) -> bytes:
    """A non-resident attribute header with an empty run list."""
    header = bytearray(0x48)
    struct.pack_into("<IIBBHHH", header, 0, type_code, 0x48, 1, 0, 0x40, 0, 1)
    return bytes(header)


class TestAttributeTransactions:
    """LFR-076: where in a transaction an attribute event is made."""

    def test_an_attribute_made_in_the_transaction_that_creates_the_file_is_an_event(self, tmp_path):
        volume = Volume()
        mft_record(volume.builder, 102, INIT_FILE, NOOP, redo=file_record(102, 3, "c.bin", parent=ALICE, si=(T0, T0, T0, T0)), transaction_id=9)
        volume.make(attribute(0x100, b"\x00" * 16, name="$TXF_DATA"), tid=9, entry=102)
        volume.close(9)

        (row,) = new_events(volume.run(tmp_path))

        assert (row["event"], row["mft_entry"], row["sequence"]) == ("TXF_DATA_CREATE", 102, 3)

    def test_an_attribute_deleted_in_the_transaction_that_deletes_the_file_is_an_event_too(self, tmp_path):
        volume = Volume()
        volume.drop(attribute(0xE0, ea_value("user.note")), tid=9)
        mft_record(volume.builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 8, "a.bin", parent=ALICE), transaction_id=9)
        volume.close(9)

        (row,) = new_events(volume.run(tmp_path))

        assert (row["event"], json.loads(row["details"])) == ("EA_DELETE", {"ea_names": ["user.note"]})

    def test_the_attributes_a_released_record_had_get_no_event(self, tmp_path):
        """NTFS frees the record with 0x03; the log holds no operation that drops its attributes one by one."""
        volume = Volume(extra=data_attribute(name=ZONE, resident_value=ZONE_VALUE))
        mft_record(volume.builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 8, "a.bin", parent=ALICE), transaction_id=9)
        volume.close(9)

        assert new_events(volume.run(tmp_path)) == []

    def test_an_attribute_deleted_and_made_again_is_two_events_and_the_delete_keeps_the_old_content(self, tmp_path):
        volume = Volume()
        dropped = volume.drop(attribute(0xE0, ea_value("user.note")))
        made = volume.make(attribute(0xE0, ea_value("user.note", "user.more")))
        volume.close()

        rows = new_events(volume.run(tmp_path))

        assert [(row["event"], row["lsn"], json.loads(row["details"])["ea_names"]) for row in rows] == [
            ("EA_DELETE", dropped, ["user.note"]),
            ("EA_CREATE", made, ["user.note", "user.more"]),
        ]

    def test_an_attribute_of_another_name_is_not_the_other_half_of_a_rewrite(self, tmp_path):
        volume = Volume()
        volume.drop(attribute(0x100, b"\x00", name="$EFS"))
        volume.make(attribute(0x100, b"\x00" * 16, name="$TXF_DATA"))
        volume.close()

        assert [row["event"] for row in new_events(volume.run(tmp_path))] == ["TXF_DATA_CREATE"]


def extension_image(entry: int, sequence: int, base: tuple[int, int], *attributes: bytes) -> bytes:
    """A FILE record that is an extension of ``base``: no ``$FILE_NAME``, the given attributes, and the base reference at +0x20."""
    image = bytearray(file_record(entry, sequence))
    body = b"".join(attributes)
    image = image[:-4] + body + b"\xff\xff\xff\xff"
    struct.pack_into("<Q", image, 0x20, base[0] | (base[1] << 48))
    struct.pack_into("<I", image, 0x18, len(image))
    return bytes(image)


class TestExtensionRecords:
    """LFR-077: what is written to an extension record belongs to its base file (ADR-0063)."""

    EXTENSION = (102, 5)

    def volume(self, *, attributes: tuple[bytes, ...] | None = None) -> Volume:
        """File 100 (generation 8) with extension record 102 (generation 5) allocated in transaction 3."""
        volume = Volume()
        body = (data_attribute(),) if attributes is None else attributes
        mft_record(volume.builder, 102, INIT_FILE, NOOP, redo=extension_image(102, 5, (100, 8), *body), transaction_id=3)
        volume.close(3)
        return volume

    @staticmethod
    def offset() -> int:
        return Volume.first_attribute

    def test_allocating_an_extension_record_is_its_own_event_on_the_base_file(self, tmp_path):
        volume = self.volume()

        rows = volume.run(tmp_path)

        (row,) = by_event(rows, "EXTENSION_RECORD_CREATE")
        assert (row["action"], row["mft_entry"], row["sequence"]) == ("CHANGE", 100, 8)
        assert (row["mft_entry_source"], row["sequence_source"]) == ("base_record", "file_reference")
        assert (row["file_name"], row["path"]) == ("a.bin", "\\Users\\alice\\a.bin")
        assert json.loads(row["details"]) == {"extension_entry": 102, "extension_sequence": 5}
        assert [item["mft_entry"] for item in by_event(rows, "FILE_CREATE")] == [100]

    def test_a_data_write_into_the_extension_is_a_data_write_of_the_file(self, tmp_path):
        volume = self.volume()
        mft_record(
            volume.builder,
            102,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=self.offset(),
            attribute_offset=0x40,
            transaction_id=7,
        )
        volume.close()

        (row,) = by_event(volume.run(tmp_path), "DATA_WRITE")

        assert (row["mft_entry"], row["sequence"], row["mft_entry_source"], row["sequence_source"]) == (100, 8, "base_record", "file_reference")
        assert (row["file_name"], row["is_dir"]) == ("a.bin", 0)
        assert json.loads(row["details"])["extension_entry"] == 102

    def test_a_truncation_in_the_extension_is_a_truncation_of_the_file(self, tmp_path):
        volume = self.volume()
        mft_record(
            volume.builder,
            102,
            SET_ATTR_SIZES,
            SET_ATTR_SIZES,
            redo=sizes(0, 0),
            undo=sizes(4096, 3000),
            record_offset=self.offset(),
            transaction_id=7,
        )
        volume.close()

        (row,) = by_event(volume.run(tmp_path), "DATA_TRUNCATE")

        assert (row["mft_entry"], row["file_name"], row["size"], row["old_size"]) == (100, "a.bin", 0, 3000)

    def test_an_attribute_made_in_the_extension_is_an_event_of_the_file(self, tmp_path):
        volume = self.volume()
        volume.make(attribute(0xE0, ea_value("user.note")), entry=102)
        volume.close()

        (row,) = new_events(volume.run(tmp_path))

        assert (row["event"], row["mft_entry"], row["sequence"], row["file_name"]) == ("EA_CREATE", 100, 8, "a.bin")
        assert (row["mft_entry_source"], json.loads(row["details"])["extension_sequence"]) == ("base_record", 5)

    def test_releasing_an_extension_record_is_its_own_event_and_not_a_file_delete(self, tmp_path):
        volume = self.volume()
        mft_record(volume.builder, 102, DEALLOC_FILE, INIT_FILE, undo=extension_image(102, 5, (100, 8), data_attribute()), transaction_id=7)
        volume.close()

        rows = volume.run(tmp_path)

        (row,) = by_event(rows, "EXTENSION_RECORD_DELETE")
        assert (row["action"], row["mft_entry"], row["file_name"]) == ("CHANGE", 100, "a.bin")
        assert by_event(rows, "FILE_DELETE") == []

    def test_a_record_with_no_image_stays_the_target(self, tmp_path):
        volume = Volume()
        volume.make(attribute(0xE0, ea_value("user.note")), entry=103)
        volume.close()

        (row,) = new_events(volume.run(tmp_path))

        assert row["mft_entry"] == 103
        assert row["mft_entry_source"] != "base_record"
        assert "extension_entry" not in json.loads(row["details"])

    def test_a_write_into_an_extension_given_to_an_existing_file_in_the_same_transaction_is_reported(self, tmp_path):
        volume = Volume()
        mft_record(volume.builder, 102, INIT_FILE, NOOP, redo=extension_image(102, 5, (100, 8), data_attribute()), transaction_id=9)
        mft_record(
            volume.builder,
            102,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=self.offset(),
            attribute_offset=0x40,
            transaction_id=9,
        )
        volume.close(9)

        rows = volume.run(tmp_path)

        assert len(by_event(rows, "EXTENSION_RECORD_CREATE")) == 1
        assert [row["mft_entry"] for row in by_event(rows, "DATA_WRITE")] == [100]

    def test_a_write_into_an_extension_of_a_file_created_in_the_same_transaction_is_part_of_the_creation(self, tmp_path):
        volume = Volume()
        base = file_record(104, 2, "n.bin", parent=ALICE, si=(T0, T0, T0, T0))
        mft_record(volume.builder, 104, INIT_FILE, NOOP, redo=base, transaction_id=9)
        mft_record(volume.builder, 105, INIT_FILE, NOOP, redo=extension_image(105, 3, (104, 2), data_attribute()), transaction_id=9)
        mft_record(
            volume.builder,
            105,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=self.offset(),
            attribute_offset=0x40,
            transaction_id=9,
        )
        volume.close(9)

        rows = volume.run(tmp_path)

        assert by_event(rows, "DATA_WRITE") == []
        assert [row["mft_entry"] for row in by_event(rows, "EXTENSION_RECORD_CREATE")] == [104]
        assert sorted(row["mft_entry"] for row in by_event(rows, "FILE_CREATE")) == [100, 104]

    def test_the_usn_journal_in_an_extension_record_is_still_ntfs_own_stream(self, tmp_path):
        volume = Volume()
        journal = file_record(28, 4, "$UsnJrnl", parent=(11, 11), si=(T0, T0, T0, T0))
        mft_record(volume.builder, 28, INIT_FILE, NOOP, redo=journal, transaction_id=3)
        mft_record(volume.builder, 213, INIT_FILE, NOOP, redo=extension_image(213, 4, (28, 4), data_attribute(name="$J")), transaction_id=3)
        volume.close(3)
        mft_record(
            volume.builder,
            213,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=self.offset(),
            attribute_offset=0x40,
            transaction_id=7,
        )
        volume.make(data_attribute(name="$Max"), entry=213)
        volume.close()

        rows = volume.run(tmp_path)

        assert by_event(rows, "STREAM_WRITE") == []
        assert by_event(rows, "STREAM_CREATE") == []

    def test_a_header_only_release_is_classified_by_the_copy_of_its_generation(self, tmp_path):
        """The 24-byte header a release carries stops before +0x20; the image the log wrote at the allocation says what the record is."""
        volume = self.volume()
        mft_record(volume.builder, 102, DEALLOC_FILE, INIT_FILE, undo=extension_image(102, 5, (100, 8), data_attribute())[:0x18], transaction_id=7)
        volume.close()

        rows = volume.run(tmp_path)

        (row,) = by_event(rows, "EXTENSION_RECORD_DELETE")
        assert (row["mft_entry"], row["file_name"]) == (100, "a.bin")
        assert by_event(rows, "FILE_DELETE") == []

    def test_a_base_record_that_is_entry_zero_is_still_a_base_reference(self, tmp_path):
        """The reference is zero only when no base is named: entry 0 with sequence 1 is a base."""
        volume = Volume()
        mft_record(volume.builder, 102, INIT_FILE, NOOP, redo=extension_image(102, 5, (0, 1), data_attribute()), transaction_id=3)
        mft_record(
            volume.builder,
            102,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=self.offset(),
            attribute_offset=0x40,
            transaction_id=3,
        )
        volume.close(3)

        rows = volume.run(tmp_path)

        assert [(row["mft_entry"], row["sequence"]) for row in by_event(rows, "EXTENSION_RECORD_CREATE")] == [(0, 1)]
        assert [(row["mft_entry"], row["sequence"]) for row in by_event(rows, "DATA_WRITE")] == [(0, 1)]
        assert sorted(row["mft_entry"] for row in by_event(rows, "FILE_CREATE")) == [100]

    def test_a_name_made_in_an_extension_record_is_a_hard_link_of_the_base_file(self, tmp_path):
        volume = self.volume()
        lsn = volume.make(file_name_attribute("new-link.txt", parent=ALICE), entry=102)
        volume.close()

        (row,) = new_events(volume.run(tmp_path))

        assert (row["event"], row["lsn"], row["file_name"]) == ("HARD_LINK_CREATE", lsn, "new-link.txt")
        assert (row["mft_entry"], row["sequence"], row["mft_entry_source"]) == (100, 8, "base_record")
        assert json.loads(row["details"])["extension_entry"] == 102

    def test_a_rename_in_an_extension_record_is_a_rename_of_the_base_file(self, tmp_path):
        volume = self.volume()
        volume.drop(file_name_attribute("a.bin", parent=ALICE), entry=102)
        volume.make(file_name_attribute("b.bin", parent=ALICE), entry=102)
        volume.close()

        rows = [row for row in volume.run(tmp_path) if row["event"] in ("RENAME", "MOVE", "HARD_LINK_CREATE", "HARD_LINK_DELETE")]

        assert [(row["event"], row["mft_entry"], row["file_name"], row["old_file_name"]) for row in rows] == [("RENAME", 100, "b.bin", "a.bin")]
        assert json.loads(rows[0]["details"])["extension_entry"] == 102
