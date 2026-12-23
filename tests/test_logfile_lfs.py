# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Log File Service layer of ``$LogFile`` (docs/design/14-quality-and-ops.md 14.10, LFR-001 to LFR-009).

Every image here is built by ``tests/synthetic_logfile.py``; none is a copy of sample data.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

import pytest

from atoami.runners.disk.ntfs_logfile.lfs import LogFile, LogFileInvalidError
from tests.synthetic_logfile import DATA_OFFSET, PAGE_SIZE, LogBuilder, update_data

if TYPE_CHECKING:
    from pathlib import Path


def write_log(tmp_path: Path, image: bytes) -> Path:
    path = tmp_path / "$LogFile"
    path.write_bytes(image)
    return path


def read_all(tmp_path: Path, builder: LogBuilder) -> tuple[list, LogFile]:
    """Open the rendered log and return its records; the caller closes nothing (tests are short-lived)."""
    log = LogFile(write_log(tmp_path, builder.render()))
    return list(log.records()), log


def payload(size: int = 16, fill: int = 0xAB) -> bytes:
    return update_data(0x07, 0x07, redo=bytes([fill]) * size, undo=bytes([fill]) * size)


class TestVersionAndRestartPages:
    """LFR-001: the version comes from the restart page, and an unusable log fails with E_PARSE_LOGFILE_INVALID."""

    @pytest.mark.parametrize(("version", "first_log_page"), [((2, 0), 0x22), ((1, 1), 4)])
    def test_both_supported_versions_are_read(self, tmp_path, version, first_log_page):
        builder = LogBuilder(version=version)
        lsns = [builder.add(payload()) for _ in range(3)]

        records, log = read_all(tmp_path, builder)

        assert (log.layout.major, log.layout.minor) == version
        assert log.layout.first_log_page == first_log_page
        assert [record.lsn for record in records] == lsns

    def test_unsupported_version_is_refused(self, tmp_path):
        builder = LogBuilder()
        builder.add(payload())
        builder.version = (3, 0)
        builder.first_log_page = 0x22  # the layout does not matter: the version is what is rejected

        with pytest.raises(LogFileInvalidError, match="E_PARSE_LOGFILE_INVALID.*unsupported LFS version 3.0"):
            LogFile(write_log(tmp_path, builder.render()))

    def test_one_unreadable_restart_page_is_enough(self, tmp_path):
        builder = LogBuilder()
        lsn = builder.add(payload())
        builder.restart_valid = (False, True)

        records, _log = read_all(tmp_path, builder)

        assert [record.lsn for record in records] == [lsn]

    def test_two_unreadable_restart_pages_fail(self, tmp_path):
        builder = LogBuilder()
        builder.add(payload())
        builder.restart_valid = (False, False)

        with pytest.raises(LogFileInvalidError, match="E_PARSE_LOGFILE_INVALID"):
            LogFile(write_log(tmp_path, builder.render()))

    def test_empty_file_fails(self, tmp_path):
        with pytest.raises(LogFileInvalidError, match="E_PARSE_LOGFILE_INVALID"):
            LogFile(write_log(tmp_path, b""))

    def test_a_file_too_short_for_the_log_area_fails(self, tmp_path):
        image = LogBuilder(ring_pages=1).render()[: 6 * PAGE_SIZE]

        with pytest.raises(LogFileInvalidError, match="E_PARSE_LOGFILE_INVALID"):
            LogFile(write_log(tmp_path, image))


class TestRecords:
    """LFR-002 to LFR-004: fixups, a header that names its own position, and records that continue on the next page."""

    def test_record_fields_are_decoded(self, tmp_path):
        builder = LogBuilder()
        first = builder.add(payload(), transaction_id=0x1E0)
        second = builder.add(payload(8), previous=first, undo_next=first, transaction_id=0x1E0, flags=1)

        records, _log = read_all(tmp_path, builder)

        assert [(r.lsn, r.previous_lsn, r.undo_next_lsn, r.transaction_id, r.flags, r.record_type) for r in records] == [
            (first, 0, 0, 0x1E0, 0, 1),
            (second, first, first, 0x1E0, 1, 1),
        ]
        assert records[0].client_data == payload()
        assert records[0].file_offset == builder.first_log_page * PAGE_SIZE + DATA_OFFSET

    def test_bytes_that_cross_a_sector_end_survive_the_update_sequence_array(self, tmp_path):
        """The last two bytes of every sector are replaced on disk; they must be put back before decoding."""
        builder = LogBuilder()
        data = bytes(range(256)) * 3  # long enough to cover the sector-end positions of the page
        builder.add(update_data(0x07, 0x07, redo=data, undo=b""))

        (record,), _log = read_all(tmp_path, builder)

        assert update_data(0x07, 0x07, redo=data, undo=b"") == record.client_data

    def test_a_page_whose_update_sequence_does_not_match_is_dropped_and_counted(self, tmp_path):
        builder = LogBuilder()
        builder.add(payload())
        builder.add(update_data(0x07, 0x07, redo=bytes(5000), undo=b""))  # continues onto the next page
        later = builder.add(payload())
        builder.damaged_pages = {builder.first_log_page}

        records, log = read_all(tmp_path, builder)

        assert log.unreadable_pages == {builder.first_log_page}
        # Nothing is spliced from the damaged page; the record on the next page that starts there is not found
        # (its header lies in the damaged page's neighbour), and the later record is still read.
        assert later in {record.lsn for record in records}
        assert builder.first_log_page not in {record.file_offset // PAGE_SIZE for record in records}

    def test_pages_that_were_never_written_are_not_damage(self, tmp_path):
        builder = LogBuilder(ring_pages=8)
        builder.add(payload())

        _records, log = read_all(tmp_path, builder)

        assert log.unreadable_pages == set()

    def test_a_word_that_does_not_name_its_own_position_is_not_a_record(self, tmp_path):
        """Stale or random bytes look like headers only if their LSN points at where they are."""
        builder = LogBuilder()
        real = builder.add(payload())
        # A would-be header one slot after the record, whose LSN names another position.
        slot = builder.first_log_page * PAGE_SIZE + DATA_OFFSET + 0x100
        image = bytearray(builder.render())
        struct.pack_into("<QQQIHHIIH", image, slot, builder.lsn_at(builder.first_log_page + 1, 0x80), 0, 0, 8, 0, 0, 1, 0, 0)

        with LogFile(write_log(tmp_path, bytes(image))) as log:
            assert [record.lsn for record in log.records()] == [real]

    def test_a_record_continues_on_the_next_page(self, tmp_path):
        builder = LogBuilder()
        big = update_data(0x08, 0x00, redo=bytes(i % 251 for i in range(6000)), undo=b"")
        first = builder.add(payload())
        spanning = builder.add(big)
        last = builder.add(payload())

        records, _log = read_all(tmp_path, builder)

        assert [record.lsn for record in records] == [first, spanning, last]
        assert records[1].client_data == big

    def test_a_header_that_straddles_a_page_boundary_is_read(self, tmp_path):
        """The 0x30-byte header can start in the last bytes of a page and finish on the next."""
        builder = LogBuilder()
        # Fill the first page so that 0x10 bytes remain for the next header.
        filler = update_data(0x07, 0x07, redo=bytes(PAGE_SIZE - DATA_OFFSET - 0x30 - 0x20 - 0x10 - 0x10), undo=b"")
        builder.add(filler)
        straddling = builder.add(payload())

        records, _log = read_all(tmp_path, builder)

        straddler = next(record for record in records if record.lsn == straddling)
        assert straddler.client_data == payload()

    def test_records_come_out_in_lsn_order(self, tmp_path):
        builder = LogBuilder()
        lsns = [builder.add(payload()) for _ in range(30)]

        records, log = read_all(tmp_path, builder)

        assert [record.lsn for record in records] == lsns
        assert len(log) == len(lsns)


class TestRing:
    """LFR-005 and LFR-006: the ring wraps, and earlier laps are still read."""

    def test_a_record_that_continues_past_the_end_of_the_ring_is_read_in_full(self, tmp_path):
        builder = LogBuilder(ring_pages=3)
        # Leave 0x200 bytes in the last page, so the next record has to wrap to the first.
        builder._page, builder._offset = builder.page_count - 1, PAGE_SIZE - 0x200
        redo = bytes(i % 7 for i in range(0x300))
        wrapping = builder.add(update_data(0x08, 0x00, redo=redo, undo=b""))
        after = builder.add(payload())

        records, log = read_all(tmp_path, builder)

        by_lsn = {record.lsn: record for record in records}
        assert by_lsn[wrapping].client_data == update_data(0x08, 0x00, redo=redo, undo=b"")
        assert after in by_lsn
        assert log.dropped_records == 0

    def test_a_continuation_page_from_another_lap_is_not_spliced_in(self, tmp_path):
        """A record whose later pages were overwritten by a newer lap is dropped, never completed with foreign bytes."""
        builder = LogBuilder(ring_pages=3)
        builder.add(payload())
        stale = builder.add(update_data(0x08, 0x00, redo=bytes(PAGE_SIZE * 2), undo=b""))
        # Lay a newer lap over the pages the record continues on.
        builder.lap += 1
        builder._page = builder.first_log_page + 1
        builder._offset = DATA_OFFSET
        builder.add(payload())

        records, log = read_all(tmp_path, builder)

        assert stale not in {record.lsn for record in records}
        assert log.dropped_records >= 1

    def test_a_header_continuing_on_a_foreign_lap_page_is_not_spliced_in(self, tmp_path):
        """The lap check covers the header too, not only the data after it."""
        builder = LogBuilder(ring_pages=3)
        builder._page, builder._offset = builder.first_log_page, PAGE_SIZE - 40  # the 0x30-byte header runs 8 bytes onto the next page
        stale = builder.add(payload(16))
        builder.lap += 1
        builder._page, builder._offset = builder.first_log_page + 1, DATA_OFFSET
        builder.add(payload(16))

        records, log = read_all(tmp_path, builder)

        assert stale not in {record.lsn for record in records}
        assert all(record.client_data == payload(16) for record in records)

    def test_records_of_an_earlier_lap_that_nothing_overwrote_are_still_output(self, tmp_path):
        builder = LogBuilder(ring_pages=3)
        old = [builder.add(payload(fill=0x11)) for _ in range(40)]  # the first lap fills the ring
        newer_lap_start = builder.lap + 1
        builder.lap = newer_lap_start
        builder._page, builder._offset = builder.first_log_page, DATA_OFFSET
        new = [builder.add(payload(fill=0x22)) for _ in range(5)]  # the second lap overwrites only the first part

        records, _log = read_all(tmp_path, builder)

        lsns = [record.lsn for record in records]
        assert lsns == sorted(lsns)
        assert set(new) <= set(lsns)
        # Whatever of the first lap survived is there, and it precedes the second lap's records.
        survivors = [lsn for lsn in lsns if lsn in old]
        assert survivors
        assert max(survivors) < min(new)


class TestAuxiliaryPages:
    """LFR-007: fast pages (LFS 2.0) and tail pages (LFS 1.1) hold copies; each LSN is output once."""

    @pytest.mark.parametrize("version", [(2, 0), (1, 1)])
    def test_a_copy_in_an_auxiliary_page_is_not_a_second_record(self, tmp_path, version):
        builder = LogBuilder(version=version)
        lsns = [builder.add(payload()) for _ in range(4)]
        builder.copy_page_to_aux(builder.first_log_page, 2)

        records, _log = read_all(tmp_path, builder)

        assert [record.lsn for record in records] == lsns

    @pytest.mark.parametrize("version", [(2, 0), (1, 1)])
    def test_a_record_only_the_auxiliary_page_holds_is_output(self, tmp_path, version):
        builder = LogBuilder(version=version)
        kept = builder.add(payload())
        only_in_copy = builder.add(payload(fill=0xCD))
        builder.copy_page_to_aux(builder.first_log_page, 2)
        builder.drop_from_ring(only_in_copy)

        records, _log = read_all(tmp_path, builder)

        assert [record.lsn for record in records] == [kept, only_in_copy]
        assert records[1].client_data == payload(fill=0xCD)
        # The row says where the bytes really are: the auxiliary page, not the ring position the LSN names.
        assert records[1].file_offset // PAGE_SIZE == 2

    def test_an_auxiliary_record_that_would_need_the_next_page_is_skipped(self, tmp_path):
        """A fast page continues only on the next page of the same multi-page write."""
        builder = LogBuilder()
        spanning = builder.add(update_data(0x08, 0x00, redo=bytes(PAGE_SIZE), undo=b""))
        builder.copy_page_to_aux(builder.first_log_page, 2)
        builder.drop_from_ring(spanning)

        records, log = read_all(tmp_path, builder)

        assert spanning not in {record.lsn for record in records}
        assert log.dropped_records >= 1


class TestContinuationOnlyPageAfterTheWrap:
    """LFR-005/LFR-007: the first ring page holding only a wrapped record's end keeps that record's LSN, of the lap before."""

    @staticmethod
    def _wrapped(version: tuple[int, int] = (2, 0)) -> tuple[LogBuilder, int, bytes]:
        builder = LogBuilder(version=version, ring_pages=3)
        builder._page, builder._offset = builder.page_count - 1, PAGE_SIZE - 0x200
        data = update_data(0x08, 0x00, redo=bytes(i % 7 for i in range(0x300)), undo=b"")
        wrapping = builder.add(data)
        builder._headers[builder.first_log_page]["last_lsn"] = wrapping
        return builder, wrapping, data

    def test_the_ring_page_is_read(self, tmp_path):
        builder, wrapping, data = self._wrapped()

        records, log = read_all(tmp_path, builder)

        assert {record.lsn: record for record in records}[wrapping].client_data == data
        assert log.dropped_records == 0

    @pytest.mark.parametrize("version", [(2, 0), (1, 1)])
    def test_the_copy_is_read_when_the_ring_page_is_still_the_previous_laps(self, tmp_path, version):
        builder, wrapping, data = self._wrapped(version)
        page = builder.first_log_page
        builder.copy_page_to_aux(page, 2)
        TestStaleRingContinuation._make_stale(builder, page, lap=builder.lap - 1)

        records, log = read_all(tmp_path, builder)

        assert {record.lsn: record for record in records}[wrapping].client_data == data
        assert log.dropped_records == 0

    def test_a_copy_of_the_lap_before_is_still_not_spliced_in(self, tmp_path):
        builder, wrapping, _data = self._wrapped()
        page = builder.first_log_page
        builder.copy_page_to_aux(page, 2)
        # The same page as it stood a lap earlier: its last LSN names a page behind it, one lap down.
        builder._headers[2]["last_lsn"] = builder.lsn_at(builder.page_count - 1, 0x200, builder.lap - 2)
        TestStaleRingContinuation._make_stale(builder, page, lap=builder.lap - 1)

        records, _log = read_all(tmp_path, builder)

        assert wrapping not in {record.lsn for record in records}


class TestStaleRingContinuation:
    """LFR-007: the end of a log being written may be only in a fast/tail page, the ring page still holding the previous lap."""

    @staticmethod
    def _spanning(version: tuple[int, int] = (2, 0)) -> tuple[LogBuilder, int, bytes, int]:
        """A record that starts near the end of the first ring page and continues on the second, where another record follows it."""
        builder = LogBuilder(version=version, ring_pages=3)
        builder._page, builder._offset = builder.first_log_page, PAGE_SIZE - 0x200
        data = update_data(0x08, 0x00, redo=bytes(i % 7 for i in range(0x300)), undo=b"")
        spanning = builder.add(data)
        builder.add(payload())
        return builder, spanning, data, builder.first_log_page + 1

    @staticmethod
    def _make_stale(builder: LogBuilder, page: int, *, lap: int | None = None) -> None:
        """Leave ring ``page`` holding other bytes, as written ``lap`` (the previous one by default)."""
        builder._bodies[page] = bytearray(b"\xee" * PAGE_SIZE)
        builder._headers[page]["last_lsn"] = builder.lsn_at(page, DATA_OFFSET, builder.lap - 1 if lap is None else lap)

    @pytest.mark.parametrize("version", [(2, 0), (1, 1)])
    def test_the_continuation_is_read_from_the_copy(self, tmp_path, version):
        builder, spanning, data, page = self._spanning(version)
        builder.copy_page_to_aux(page, 2)
        self._make_stale(builder, page)

        records, log = read_all(tmp_path, builder)

        by_lsn = {record.lsn: record for record in records}
        assert by_lsn[spanning].client_data == data
        assert by_lsn[spanning].file_offset // PAGE_SIZE == builder.first_log_page, "the record is where its header is"
        assert log.dropped_records == 0

    def test_the_copy_with_the_newest_last_lsn_is_used(self, tmp_path):
        builder, spanning, data, page = self._spanning()
        builder.copy_page_to_aux(page, 3)
        # An older state of the same page, with other bytes where the record continues.
        builder.copy_page_to_aux(page, 2)
        builder._bodies[2][DATA_OFFSET : DATA_OFFSET + 0x20] = b"\x55" * 0x20
        builder._headers[2]["last_lsn"] = builder._headers[3]["last_lsn"] - 1
        self._make_stale(builder, page)

        records, _log = read_all(tmp_path, builder)

        assert {record.lsn: record for record in records}[spanning].client_data == data

    @pytest.mark.parametrize("version", [(2, 0), (1, 1)])
    def test_a_copy_of_a_page_holding_only_the_continuation_is_found_by_its_destination(self, tmp_path, version):
        """Its last LSN names the record header on the page before, not a position inside the page it copies."""
        builder = LogBuilder(version=version, ring_pages=3)
        builder._page, builder._offset = builder.first_log_page, PAGE_SIZE - 0x200
        data = update_data(0x08, 0x00, redo=bytes(i % 7 for i in range(0x300)), undo=b"")
        spanning = builder.add(data)
        page = builder.first_log_page + 1
        builder.copy_page_to_aux(page, 2)
        assert (builder._headers[2]["last_lsn"] & ((1 << 24) - 1)) * 8 // PAGE_SIZE == builder.first_log_page
        self._make_stale(builder, page)

        records, log = read_all(tmp_path, builder)

        assert {record.lsn: record for record in records}[spanning].client_data == data
        assert log.dropped_records == 0

    def test_the_copy_of_another_page_with_the_same_last_lsn_is_not_spliced_in(self, tmp_path):
        """Two fast pages of one multi-page write carry one last LSN; only their destinations tell them apart."""
        builder, spanning, data, page = self._spanning()
        builder.copy_page_to_aux(page, 3)
        builder.copy_page_to_aux(page, 2)
        builder._bodies[2][DATA_OFFSET : DATA_OFFSET + 0x20] = b"\x55" * 0x20
        builder._headers[2]["copy_of"] = (page + 1) * PAGE_SIZE
        self._make_stale(builder, page)

        records, _log = read_all(tmp_path, builder)

        assert {record.lsn: record for record in records}[spanning].client_data == data

    @pytest.mark.parametrize("flaw", ["previous-lap-copy", "copy-of-another-page"])
    def test_a_copy_that_is_not_of_this_page_and_lap_is_not_spliced_in(self, tmp_path, flaw):
        builder, spanning, _data, page = self._spanning()
        builder.copy_page_to_aux(page, 2)
        if flaw == "previous-lap-copy":
            builder._headers[2]["last_lsn"] = builder.lsn_at(page, 0x200, builder.lap - 1)
        else:
            builder._headers[2]["copy_of"] = (page + 1) * PAGE_SIZE
        self._make_stale(builder, page)

        records, log = read_all(tmp_path, builder)

        assert spanning not in {record.lsn for record in records}
        assert log.dropped_records == 1

    def test_a_ring_page_of_a_newer_lap_is_not_replaced_by_an_older_copy(self, tmp_path):
        builder, spanning, _data, page = self._spanning()
        builder.copy_page_to_aux(page, 2)
        self._make_stale(builder, page, lap=builder.lap + 1)

        records, _log = read_all(tmp_path, builder)

        assert spanning not in {record.lsn for record in records}
