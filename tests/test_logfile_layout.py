# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Rebuilding the layout of a FILE record at an LSN (docs/design/14-quality-and-ops.md 14.10, LFR-069)."""

from __future__ import annotations

import pytest

from atoami.runners.disk.ntfs_logfile.layout import FileRecordCopies, LayoutOp
from tests.synthetic_logfile import UPDATE_RESIDENT, attributes_offset, data_attribute, file_name_attribute, file_record

ENTRY, SEQUENCE, CREATED = 100, 1, 10


@pytest.fixture(params=[1024, 4096], ids=["1KiB", "4KiB"], autouse=True)
def record_size(request) -> int:
    """LFR-045: the layout is rebuilt the same way for a 1 KiB record (first attribute at 0x38) and a 4 KiB one (0x48)."""
    return request.param


def resident_offset(record_size: int) -> int:
    """The resident ``$DATA`` the resizes change sits after ``$FILE_NAME``; the non-resident ``$DATA`` after it moves."""
    return attributes_offset(record_size) + len(file_name_attribute("a.bin"))


def resize(lsn: int, undo_length: int, redo_length: int, record_size: int) -> LayoutOp:
    return LayoutOp(
        lsn, UPDATE_RESIDENT, resident_offset(record_size), b"", b"", attribute_offset=0x18, redo_length=redo_length, undo_length=undo_length
    )


def copies(operations: list[LayoutOp], record_size: int) -> FileRecordCopies:
    image = file_record(ENTRY, SEQUENCE, "a.bin", data=bytes(8), tail=data_attribute(), record_size=record_size)
    return FileRecordCopies(None, {ENTRY: operations}, {}, {}, {ENTRY: ([CREATED], [image])})


def data_offset(found: FileRecordCopies, lsn: int, record_size: int) -> int | None:
    """Where the non-resident ``$DATA`` starts at ``lsn``, probed at every 8-byte step."""
    for offset in range(resident_offset(record_size) + 0x18, 0x200, 8):
        located = found.header_at(ENTRY, SEQUENCE, lsn, offset)
        if located is not None and not located[0].resident:
            return offset
    return None


class TestForwardReplay:
    @staticmethod
    def operations(record_size: int) -> list[LayoutOp]:
        return [resize(20, 8, 40, record_size), resize(30, 40, 16, record_size), resize(40, 16, 64, record_size)]

    def test_any_order_of_lsns_gives_what_a_replay_from_the_copy_gives(self, record_size):
        """The record kept from the last LSN asked about is continued forwards, and rebuilt from the copy for an earlier LSN."""
        kept = copies(self.operations(record_size), record_size)
        for lsn in (45, 25, 35, 15, 45, 30, 31):
            assert data_offset(kept, lsn, record_size) == data_offset(copies(self.operations(record_size), record_size), lsn, record_size)

    def test_each_lsn_sees_the_resizes_before_it(self, record_size):
        kept = copies(self.operations(record_size), record_size)
        resident = resident_offset(record_size)

        assert [data_offset(kept, lsn, record_size) for lsn in (15, 25, 35, 45)] == [
            resident + 0x20,
            resident + 0x40,
            resident + 0x28,
            resident + 0x58,
        ]

    def test_a_resize_that_does_not_fit_stops_every_later_lsn_but_not_an_earlier_one(self, record_size):
        kept = copies([resize(20, 8, 40, record_size), resize(30, 40, -0x30, record_size), resize(40, 16, 64, record_size)], record_size)

        assert data_offset(kept, 35, record_size) is None
        assert data_offset(kept, 45, record_size) is None
        assert data_offset(kept, 25, record_size) == resident_offset(record_size) + 0x40
