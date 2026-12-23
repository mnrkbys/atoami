# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The NTFS meaning of ``$LogFile`` records: ``logfile_records`` rows (docs/design/14-quality-and-ops.md 14.10, LFR-010 to LFR-030)."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import RunContext
from atoami.runners.disk.boot_sector import parse_boot_sector
from atoami.runners.disk.mft_reader import MftSequenceReader, file_header_sequence
from atoami.runners.disk.ntfs_logfile.lfs import LogFile, LogFileInvalidError
from atoami.runners.disk.ntfs_logfile.records import (
    OPERATION_NAMES,
    AttributeTable,
    _parse_oat_entry,
    decode_update,
    iter_record_rows,
    operation_name,
)
from atoami.runners.disk.ntfs_logfile.runners import LogFileRecordsRunner
from atoami.vocabulary import ArtifactType
from tests.synthetic_logfile import (
    ADD_INDEX_ALLOC,
    ADD_INDEX_ROOT,
    CREATE_ATTR,
    DEALLOC_FILE,
    DELETE_ATTR,
    DELETE_INDEX_ALLOC,
    DELETE_INDEX_ROOT,
    DIR_INDEX,
    FORGET,
    INIT_FILE,
    MFT_DATA,
    NAMES_DUMP,
    NOOP,
    OAT_DUMP,
    OPEN_ATTR,
    PAGE_SIZE,
    SET_BITS,
    STREAM_J,
    UPDATE_NONRESIDENT,
    UPDATE_RESIDENT,
    LogBuilder,
    attribute_names,
    boot_sector,
    file_name_attribute,
    file_record,
    index_entry,
    mft_file,
    mft_record,
    oat_dump,
    oat_entry,
    oat_offset,
    start_with_table,
    update_data,
)

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.runners.disk.boot_sector import VolumeGeometry

GEOMETRY = parse_boot_sector(boot_sector())
RECORD_SIZES = (1024, 4096)
#: (record size, cluster size): the default, one record per 4 KiB cluster, and a cluster larger than the record.
FILE_RECORD_VOLUMES = ((1024, 4096), (4096, 4096), (4096, 8192))
FILE_RECORD_VOLUME_IDS = ("1KiB-in-4KiB", "4KiB-in-4KiB", "4KiB-in-8KiB")


def volume_geometry(record_size: int = 1024, cluster_size: int = 4096) -> VolumeGeometry:
    return parse_boot_sector(boot_sector(record_size=record_size, sectors_per_cluster=cluster_size // 512))


def rows_of(tmp_path: Path, builder: LogBuilder, *, geometry: bool = True, mft: dict[int, int] | None = None) -> list[dict]:
    """Rows of ``builder``'s log, on a volume with the record and cluster sizes the builder was made for."""
    path = tmp_path / "$LogFile"
    path.write_bytes(builder.render())
    mft_path = tmp_path / "$MFT"
    if mft is not None:
        mft_path.write_bytes(mft_file(mft, record_size=builder.record_size))
    with LogFile(path) as log:
        reader = MftSequenceReader(mft_path, builder.record_size) if mft is not None else None
        try:
            geometry_in_use = volume_geometry(builder.record_size, builder.cluster_size) if geometry else None
            return list(iter_record_rows(log, geometry=geometry_in_use, mft=reader, common={}))
        finally:
            if reader is not None:
                reader.close()


def by_lsn(rows: list[dict]) -> dict[int, dict]:
    return {row["lsn"]: row for row in rows}


class TestClientHeader:
    """LFR-010: operation names, declared sizes, and records that are not updates."""

    def test_operations_are_named_and_unknown_codes_are_written_in_hex(self, tmp_path):
        builder = LogBuilder()
        known = builder.update(UPDATE_RESIDENT, UPDATE_RESIDENT, redo=b"\x01", undo=b"\x02")
        unknown = builder.update(0x26, 0x27)

        rows = by_lsn(rows_of(tmp_path, builder))

        assert (rows[known]["redo_operation"], rows[known]["undo_operation"]) == ("UpdateResidentValue", "UpdateResidentValue")
        assert (rows[unknown]["redo_operation"], rows[unknown]["undo_operation"]) == ("0x26", "0x27")
        assert operation_name(0x25) == "ZeroEndOfFileRecord"
        assert len(OPERATION_NAMES) == 0x26

    def test_header_fields_are_stored(self, tmp_path):
        builder = LogBuilder()
        lsn = builder.update(
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=b"abcd",
            undo=b"wxyz1234",
            target_attribute=0x18,
            record_offset=0x98,
            attribute_offset=0x30,
            cluster_block_offset=4,
            target_vcn=77,
            lcns=(900, 901),
            transaction_id=0x1E0,
        )

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert row["record_type"] == "update"
        assert (row["redo_length"], row["undo_length"]) == (4, 8)
        assert (row["target_attribute"], row["record_offset"], row["attribute_offset"]) == (0x18, 0x98, 0x30)
        assert (row["cluster_block_offset"], row["target_vcn"], row["transaction_id"]) == (4, 77, 0x1E0)
        assert json.loads(row["details"]) == {"client_data_length": 0x20 + 16 + 8 + 8, "flags": 0, "lcns": [900, 901]}

    def test_a_checkpoint_record_has_no_operations(self, tmp_path):
        builder = LogBuilder()
        lsn = builder.add(b"\0" * 0x40, record_type=2)

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert row["record_type"] == "checkpoint"
        assert row["redo_operation"] is None
        assert (row["mft_entry"], row["mft_entry_source"]) == (None, "unresolved")
        assert (row["sequence"], row["sequence_source"]) == (None, "unresolved")

    def test_a_record_declaring_data_the_log_does_not_hold_keeps_its_header(self, tmp_path):
        """Windows 10 logs large writes with flags 0x2/0x4 and no data: the sizes are declared, the bytes are absent."""
        builder = LogBuilder()
        header_only = update_data(UPDATE_RESIDENT, UPDATE_RESIDENT, redo=b"", undo=b"")[:0x28]
        # Declare a 512-byte redo that starts right after the header.
        header_only = header_only[:6] + (512).to_bytes(2, "little") + header_only[8:]
        lsn = builder.add(header_only, flags=6)

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert row["redo_operation"] == "UpdateResidentValue"
        assert row["redo_length"] == 512
        assert json.loads(row["details"])["flags"] == 6

    def test_a_target_vcn_beyond_what_sqlite_stores_is_left_out(self, tmp_path):
        builder = LogBuilder()
        lsn = builder.update(UPDATE_RESIDENT, UPDATE_RESIDENT, target_vcn=(1 << 63) + 5)

        assert by_lsn(rows_of(tmp_path, builder))[lsn]["target_vcn"] is None

    def test_decode_update_rejects_records_too_short_for_a_header(self):
        builder = LogBuilder()
        builder.add(b"\0" * 8)

        # A record shorter than the 0x20-byte client header is not an update.
        class Short:
            record_type = 1
            client_data = b"\0" * 8

        assert decode_update(Short()) is None  # type: ignore[arg-type]


class TestAttributeTable:
    """LFR-011: the Open Attribute Table gives the attribute a record writes."""

    def test_a_dump_names_the_attribute_and_its_owner(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        stream = builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=STREAM_J, target_vcn=3)
        index = builder.update(0x14, 0x14, target_attribute=DIR_INDEX)

        rows = by_lsn(rows_of(tmp_path, builder))

        assert (rows[stream]["attribute_type"], rows[stream]["attribute_name"]) == ("$DATA", "$J")
        assert (rows[stream]["mft_entry"], rows[stream]["sequence"]) == (11, 1)
        assert (rows[stream]["mft_entry_source"], rows[stream]["sequence_source"]) == ("attribute_table", "file_reference")
        assert (rows[index]["attribute_type"], rows[index]["attribute_name"]) == ("$INDEX_ALLOCATION", "$I30")
        assert (rows[index]["mft_entry"], rows[index]["sequence"]) == (5, 5)

    def test_the_32_bit_layout_is_read(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder, wide=False)
        lsn = builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=oat_offset(2, wide=False))

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["attribute_type"], row["mft_entry"], row["sequence"]) == ("$DATA", 11, 1)

    def test_a_windows_7_entry_is_44_bytes_as_a_real_log_holds_it(self):
        """The ``0x1C`` redo of a Windows 7 log: $INDEX_ALLOCATION of entry 0xD1A0, sequence 2, 4096-byte index buffers."""
        entry = bytes.fromhex("ffffffff e80c0000 a0d1000000000200 0e361c0e00000000 00000000 a0000000 00000000 00000000 00100000".replace(" ", ""))

        assert len(entry) == 44  # noqa: PLR2004
        assert _parse_oat_entry(entry, len(entry)) == (0xA0, 0xD1A0, 2)

    def test_open_nonresident_attribute_takes_a_new_slot_and_its_name_from_the_undo_data(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        slot = oat_offset(7)
        builder.update(OPEN_ATTR, NOOP, redo=oat_entry(0xA0, 40, 9), undo="$I30".encode("utf-16-le"), target_attribute=slot)
        write = builder.update(0x14, 0x14, target_attribute=slot)

        row = by_lsn(rows_of(tmp_path, builder))[write]

        assert (row["attribute_type"], row["attribute_name"], row["mft_entry"], row["sequence"]) == ("$INDEX_ALLOCATION", "$I30", 40, 9)

    def test_the_latest_mapping_at_the_record_is_used_when_a_slot_is_reused(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        before = builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=STREAM_J)
        builder.update(OPEN_ATTR, NOOP, redo=oat_entry(0x80, 60, 2), undo=b"", target_attribute=STREAM_J)
        after = builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=STREAM_J)

        rows = by_lsn(rows_of(tmp_path, builder))

        assert (rows[before]["mft_entry"], rows[before]["attribute_name"]) == (11, "$J")
        assert (rows[after]["mft_entry"], rows[after]["attribute_name"]) == (60, None)

    def test_a_dump_adds_to_the_table_rather_than_replacing_it(self, tmp_path):
        """An attribute opened between a checkpoint and its dump record is not in the dump."""
        builder = LogBuilder()
        start_with_table(builder)
        late = oat_offset(9)
        builder.update(OPEN_ATTR, NOOP, redo=oat_entry(0x80, 70, 4), undo=b"", target_attribute=late)
        builder.update(OAT_DUMP, NOOP, redo=oat_dump([oat_entry(0x80, 0, 1)]))
        write = builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=late)

        assert by_lsn(rows_of(tmp_path, builder))[write]["mft_entry"] == 70

    def test_records_before_the_first_mention_use_the_dump_that_first_mentions_the_slot(self, tmp_path):
        builder = LogBuilder()
        early = builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=STREAM_J)
        start_with_table(builder)

        row = by_lsn(rows_of(tmp_path, builder))[early]

        assert (row["attribute_type"], row["mft_entry"], row["sequence"]) == ("$DATA", 11, 1)
        assert row["mft_entry_source"] == "attribute_table"

    def test_names_dumped_after_the_table_reach_the_forward_mapping(self, tmp_path):
        """The checkpoint writes names before the table, but a log can begin between them."""
        builder = LogBuilder()
        early = builder.update(ADD_INDEX_ALLOC, DELETE_INDEX_ALLOC, redo=index_entry((300, 4), "child.txt"), target_attribute=DIR_INDEX)
        builder.update(OAT_DUMP, NOOP, redo=oat_dump([oat_entry(0x80, 0, 1), oat_entry(0xA0, 5, 5)]))
        builder.update(NAMES_DUMP, NOOP, redo=attribute_names({DIR_INDEX: "$I30"}))

        row = by_lsn(rows_of(tmp_path, builder))[early]

        assert (row["mft_entry"], row["sequence"], row["mft_entry_source"], row["attribute_name"]) == (300, 4, "index_entry", "$I30")

    def test_a_name_given_after_the_slot_was_reopened_is_not_the_first_attributes(self, tmp_path):
        """dump -> 0x1C reuse -> names: the name belongs to the reopened attribute."""
        builder = LogBuilder()
        early = builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=STREAM_J)
        builder.update(OAT_DUMP, NOOP, redo=oat_dump([oat_entry(0x80, 0, 1), oat_entry(0xA0, 5, 5), oat_entry(0x80, 11, 1)]))
        builder.update(OPEN_ATTR, NOOP, redo=oat_entry(0x80, 90, 2), undo="$J".encode("utf-16-le"), target_attribute=STREAM_J)
        builder.update(NAMES_DUMP, NOOP, redo=attribute_names({STREAM_J: "$J"}))

        row = by_lsn(rows_of(tmp_path, builder))[early]

        assert (row["mft_entry"], row["sequence"], row["attribute_name"]) == (11, 1, None)

    def test_records_before_a_0x1c_that_first_mentions_the_slot_stay_unresolved(self, tmp_path):
        """The slot may have held another attribute before the 0x1C opened this one."""
        builder = LogBuilder()
        early = builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=STREAM_J)
        builder.update(OPEN_ATTR, NOOP, redo=oat_entry(0x80, 60, 2), undo=b"", target_attribute=STREAM_J)
        start_with_table(builder)

        row = by_lsn(rows_of(tmp_path, builder))[early]

        assert (row["attribute_type"], row["mft_entry"], row["mft_entry_source"]) == (None, None, "unresolved")

    def test_a_dump_entry_with_an_implausible_attribute_type_is_ignored(self):
        table = AttributeTable()

        class Record:
            redo_operation = OAT_DUMP
            redo = oat_dump([oat_entry(0x1234, 9, 1)])
            undo = b""
            target_attribute = 0x18

        table.apply(Record())  # type: ignore[arg-type]

        assert table.lookup(oat_offset(0)) is None


class TestMftEntry:
    """LFR-012: which file a record concerns, and how the entry number is found."""

    def test_a_record_in_the_mft_data_stream_converts_its_position_with_the_boot_geometry(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 4_000_001, UPDATE_RESIDENT, UPDATE_RESIDENT)

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["mft_entry"], row["mft_entry_source"]) == (4_000_001, "boot_geometry")
        assert (row["attribute_type"], row["attribute_name"]) == ("$DATA", None)

    @pytest.mark.parametrize(("record_size", "cluster_size"), FILE_RECORD_VOLUMES, ids=FILE_RECORD_VOLUME_IDS)
    def test_a_record_position_converts_to_its_entry_for_every_record_and_cluster_size(self, tmp_path, record_size, cluster_size):
        """LFR-045: one record per 4 KiB cluster, and a cluster larger than the record (a non-zero cluster block offset)."""
        builder = LogBuilder(record_size=record_size, cluster_size=cluster_size)
        start_with_table(builder)
        entries = (0, 1, 3, 4, 7, 1_000_001)
        lsns = {entry: mft_record(builder, entry, UPDATE_RESIDENT, UPDATE_RESIDENT) for entry in entries}

        rows = by_lsn(rows_of(tmp_path, builder))

        assert {entry: (rows[lsn]["mft_entry"], rows[lsn]["mft_entry_source"]) for entry, lsn in lsns.items()} == {
            entry: (entry, "boot_geometry") for entry in entries
        }

    @pytest.mark.parametrize(("record_size", "cluster_size"), FILE_RECORD_VOLUMES, ids=FILE_RECORD_VOLUME_IDS)
    def test_the_mft_sequence_of_an_entry_is_read_at_its_record_size(self, tmp_path, record_size, cluster_size):
        """LFR-045: the $MFT copy is indexed by the record size of the volume (LFR-021)."""
        builder = LogBuilder(record_size=record_size, cluster_size=cluster_size)
        start_with_table(builder)
        lsn = mft_record(builder, 7, UPDATE_RESIDENT, UPDATE_RESIDENT)

        row = by_lsn(rows_of(tmp_path, builder, mft={0: 1, 7: 13}))[lsn]

        assert (row["mft_entry"], row["sequence"], row["sequence_source"]) == (7, 13, "mft")

    def test_without_boot_the_geometry_rows_are_unresolved(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 100, UPDATE_RESIDENT, UPDATE_RESIDENT)

        row = by_lsn(rows_of(tmp_path, builder, geometry=False))[lsn]

        assert (row["mft_entry"], row["mft_entry_source"], row["sequence_source"]) == (None, "unresolved", "unresolved")

    def test_a_position_the_volume_cannot_hold_is_unresolved(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = builder.update(UPDATE_RESIDENT, UPDATE_RESIDENT, target_attribute=MFT_DATA, target_vcn=GEOMETRY.max_mft_entries, cluster_block_offset=0)

        assert by_lsn(rows_of(tmp_path, builder))[lsn]["mft_entry_source"] == "unresolved"

    def test_a_bitmap_write_belongs_to_the_mft_that_owns_the_bitmap(self, tmp_path):
        builder = LogBuilder()
        builder.update(OAT_DUMP, NOOP, redo=oat_dump([oat_entry(0xB0, 0, 1)]))
        lsn = builder.update(SET_BITS, 0x16, target_attribute=oat_offset(0), redo=b"\x07\0\0\0\x01\0\0\0")

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["attribute_type"], row["mft_entry"], row["sequence"], row["mft_entry_source"]) == ("$BITMAP", 0, 1, "attribute_table")

    def test_dumps_and_transaction_control_name_no_file(self, tmp_path):
        builder = LogBuilder()
        dump = start_with_table(builder)
        forget = builder.update(FORGET, 0x01, target_attribute=MFT_DATA)
        noop = builder.update(NOOP, NOOP, target_attribute=MFT_DATA)

        rows = by_lsn(rows_of(tmp_path, builder))

        for lsn in (dump, forget, noop):
            assert (rows[lsn]["mft_entry"], rows[lsn]["mft_entry_source"], rows[lsn]["attribute_type"]) == (None, "unresolved", None)

    def test_a_noop_redo_with_a_releasing_undo_still_names_its_record(self, tmp_path):
        """00/03 writes the allocation of a FILE record; 00/00 writes nothing."""
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 77, NOOP, DEALLOC_FILE, undo=bytes(8))

        assert by_lsn(rows_of(tmp_path, builder))[lsn]["mft_entry"] == 77

    def test_an_index_entry_names_the_child_file_and_its_sequence(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        added = builder.update(ADD_INDEX_ALLOC, DELETE_INDEX_ALLOC, redo=index_entry((300, 4), "report.docx"), target_attribute=DIR_INDEX)
        deleted = builder.update(DELETE_INDEX_ALLOC, ADD_INDEX_ALLOC, undo=index_entry((301, 6), "old.txt"), target_attribute=DIR_INDEX)

        rows = by_lsn(rows_of(tmp_path, builder))

        assert (rows[added]["mft_entry"], rows[added]["sequence"], rows[added]["file_name"]) == (300, 4, "report.docx")
        assert (rows[added]["mft_entry_source"], rows[added]["sequence_source"]) == ("index_entry", "file_reference")
        assert (rows[added]["parent_mft_entry"], rows[added]["parent_sequence"]) == (5, 5)
        assert (rows[deleted]["mft_entry"], rows[deleted]["sequence"], rows[deleted]["file_name"]) == (301, 6, "old.txt")

    def test_index_root_entries_are_read_without_the_table(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        added = mft_record(builder, 9, ADD_INDEX_ROOT, DELETE_INDEX_ROOT, redo=index_entry((310, 2), "a.txt"))
        deleted = mft_record(builder, 9, DELETE_INDEX_ROOT, ADD_INDEX_ROOT, undo=index_entry((311, 3), "b.txt"))

        rows = by_lsn(rows_of(tmp_path, builder))

        assert (rows[added]["mft_entry"], rows[added]["mft_entry_source"]) == (310, "index_entry")
        assert (rows[deleted]["mft_entry"], rows[deleted]["file_name"]) == (311, "b.txt")

    def test_an_index_that_is_not_a_directory_index_falls_back_to_its_owner(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        builder.update(OPEN_ATTR, NOOP, redo=oat_entry(0xA0, 25, 1), undo="$SII".encode("utf-16-le"), target_attribute=oat_offset(5))
        lsn = builder.update(ADD_INDEX_ALLOC, DELETE_INDEX_ALLOC, redo=index_entry((300, 4), "x"), target_attribute=oat_offset(5))

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["mft_entry"], row["mft_entry_source"], row["attribute_name"]) == (25, "attribute_table", "$SII")

    def test_bytes_that_are_not_an_index_entry_name_no_child(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = builder.update(ADD_INDEX_ALLOC, DELETE_INDEX_ALLOC, redo=b"\x01" * 24, target_attribute=DIR_INDEX)

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["mft_entry"], row["mft_entry_source"], row["file_name"]) == (5, "attribute_table", None)


class TestSequence:
    """LFR-013: the sequence number of a FILE record target, in the order the design sets."""

    def test_a_record_that_writes_the_file_record_shows_its_own_sequence(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        created = mft_record(builder, 50, INIT_FILE, NOOP, redo=file_record(50, 8, "a.txt"))
        released = mft_record(builder, 51, DEALLOC_FILE, INIT_FILE, undo=file_record(51, 3, "b.txt"))

        rows = by_lsn(rows_of(tmp_path, builder))

        assert (rows[created]["sequence"], rows[created]["sequence_source"]) == (8, "file_record")
        # The release shows the seq of the file that was deleted (the log then bumps it by one).
        assert (rows[released]["sequence"], rows[released]["sequence_source"]) == (3, "file_record")

    def test_a_same_transaction_allocation_after_the_record_beats_an_earlier_release(self, tmp_path):
        """old dealloc(seq 7, tx 1) -> 00/03 (tx 2) -> init(seq 8, tx 2): the 00/03 belongs to the new file."""
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 50, DEALLOC_FILE, INIT_FILE, undo=file_record(50, 7), transaction_id=1)
        builder.update(FORGET, 0x01, transaction_id=1)
        prelude = mft_record(builder, 50, NOOP, DEALLOC_FILE, undo=bytes(8), transaction_id=2)
        mft_record(builder, 50, INIT_FILE, NOOP, redo=file_record(50, 8, "new.txt"), transaction_id=2)

        row = by_lsn(rows_of(tmp_path, builder))[prelude]

        assert (row["sequence"], row["sequence_source"]) == (8, "file_record")

    def test_the_nearest_earlier_allocation_is_used_when_the_next_one_is_another_transaction(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 50, INIT_FILE, NOOP, redo=file_record(50, 7, "a.txt"), transaction_id=1)
        builder.update(FORGET, 0x01, transaction_id=1)
        write = mft_record(builder, 50, UPDATE_RESIDENT, UPDATE_RESIDENT, transaction_id=2)
        builder.update(FORGET, 0x01, transaction_id=2)
        mft_record(builder, 50, DEALLOC_FILE, INIT_FILE, undo=file_record(50, 7), transaction_id=3)

        row = by_lsn(rows_of(tmp_path, builder))[write]

        # The release (seq 7) is in another transaction, so the earlier allocation (seq 7) decides; both agree here,
        # and the rule that picked it is the "nearest earlier" one.
        assert (row["sequence"], row["sequence_source"]) == (7, "file_record")

    def test_a_later_release_gives_the_sequence_when_nothing_precedes(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        write = mft_record(builder, 50, UPDATE_RESIDENT, UPDATE_RESIDENT, transaction_id=1)
        builder.update(FORGET, 0x01, transaction_id=1)
        mft_record(builder, 50, DEALLOC_FILE, INIT_FILE, undo=file_record(50, 4), transaction_id=2)

        row = by_lsn(rows_of(tmp_path, builder))[write]

        assert (row["sequence"], row["sequence_source"]) == (4, "file_record")

    def test_a_later_allocation_in_another_transaction_is_not_used(self, tmp_path):
        """The file that was written before the allocation has a sequence the log does not show."""
        builder = LogBuilder()
        start_with_table(builder)
        write = mft_record(builder, 50, UPDATE_RESIDENT, UPDATE_RESIDENT, transaction_id=1)
        builder.update(FORGET, 0x01, transaction_id=1)
        mft_record(builder, 50, INIT_FILE, NOOP, redo=file_record(50, 9, "a.txt"), transaction_id=2)

        row = by_lsn(rows_of(tmp_path, builder, mft={50: 9}))[write]

        assert (row["sequence"], row["sequence_source"]) == (None, "unresolved")

    def test_an_entry_the_log_never_allocates_takes_the_mft_sequence(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 50, UPDATE_RESIDENT, UPDATE_RESIDENT)

        row = by_lsn(rows_of(tmp_path, builder, mft={50: 13}))[lsn]

        assert (row["sequence"], row["sequence_source"]) == (13, "mft")

    def test_without_an_mft_the_sequence_is_unresolved(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 50, UPDATE_RESIDENT, UPDATE_RESIDENT)

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["mft_entry"], row["sequence"], row["sequence_source"]) == (50, None, "unresolved")

    def test_a_forgotten_transaction_id_that_is_reused_is_a_new_transaction(self, tmp_path):
        """Transaction IDs are slots: after 0x1B the same ID names an unrelated transaction."""
        builder = LogBuilder()
        start_with_table(builder)
        write = mft_record(builder, 50, UPDATE_RESIDENT, UPDATE_RESIDENT, transaction_id=1)
        builder.update(FORGET, 0x01, transaction_id=1)
        mft_record(builder, 50, INIT_FILE, NOOP, redo=file_record(50, 9, "a.txt"), transaction_id=1)  # same ID, new transaction

        row = by_lsn(rows_of(tmp_path, builder, mft={50: 9}))[write]

        assert row["sequence_source"] == "unresolved"

    def test_an_allocation_whose_entry_number_disagrees_with_the_position_is_not_trusted(self, tmp_path):
        """NTFS 3.1 FILE headers repeat their entry number; a mismatch means the position was converted wrongly."""
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 50, INIT_FILE, NOOP, redo=file_record(51, 8, "a.txt"))

        row = by_lsn(rows_of(tmp_path, builder, mft={50: 5}))[lsn]

        # The record is still a boundary of the entry's generations, with a sequence the log does not give.
        assert (row["sequence"], row["sequence_source"]) == (None, "unresolved")

    def test_a_release_without_a_readable_file_image_is_a_boundary_not_an_absence(self, tmp_path):
        """A header-only 03/02 (no undo bytes) must not make the entry look untouched and borrow the $MFT's sequence."""
        builder = LogBuilder()
        start_with_table(builder)
        released = mft_record(builder, 50, DEALLOC_FILE, INIT_FILE, undo=b"")

        row = by_lsn(rows_of(tmp_path, builder, mft={50: 9}))[released]

        assert (row["mft_entry"], row["sequence"], row["sequence_source"]) == (50, None, "unresolved")


class TestFileNames:
    """LFR-014: names carried by the record."""

    def test_a_file_record_gives_its_win32_name_over_the_dos_name(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 50, INIT_FILE, NOOP, redo=file_record(50, 1, ("LONGNA~1.TXT", 2), ("long name.txt", 1), parent=(40, 3)))

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["file_name"], row["parent_mft_entry"], row["parent_sequence"]) == ("long name.txt", 40, 3)

    def test_a_released_record_gives_the_name_from_its_undo_image(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 50, DEALLOC_FILE, INIT_FILE, undo=file_record(50, 2, "gone.txt", parent=(41, 1)))

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["file_name"], row["parent_mft_entry"]) == ("gone.txt", 41)

    def test_create_and_delete_attribute_carry_the_name_of_a_rename(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        old = mft_record(builder, 50, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("old.txt", parent=(40, 1)))
        new = mft_record(builder, 50, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("new.txt", parent=(42, 2)))

        rows = by_lsn(rows_of(tmp_path, builder))

        assert (rows[old]["file_name"], rows[old]["parent_mft_entry"]) == ("old.txt", 40)
        assert (rows[new]["file_name"], rows[new]["parent_mft_entry"], rows[new]["parent_sequence"]) == ("new.txt", 42, 2)

    def test_a_record_without_a_file_name_has_none(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 50, UPDATE_RESIDENT, UPDATE_RESIDENT, redo=b"\0" * 32)

        row = by_lsn(rows_of(tmp_path, builder))[lsn]

        assert (row["file_name"], row["parent_mft_entry"], row["parent_sequence"]) == (None, None, None)


class TestMftSequenceReader:
    """LFR-021: the minimal $MFT header read."""

    @pytest.mark.parametrize("record_size", RECORD_SIZES)
    def test_reads_the_sequence_of_an_entry(self, tmp_path, record_size):
        """LFR-021, and LFR-045 for a 4 KiB record."""
        path = tmp_path / "$MFT"
        path.write_bytes(mft_file({0: 1, 3: 9}, record_size=record_size))

        with MftSequenceReader(path, record_size) as reader:
            assert reader.sequence(3) == 9
            assert reader.sequence(1) is None  # an empty slot is not a FILE record
            assert reader.sequence(500) is None  # beyond the end of the file

    @pytest.mark.parametrize("record_size", RECORD_SIZES)
    def test_the_entry_number_in_the_header_is_checked(self, record_size):
        record = bytearray(mft_file({4: 6}, record_size=record_size)[4 * record_size : 4 * record_size + 0x30])

        assert file_header_sequence(bytes(record), 4) == 6
        assert file_header_sequence(bytes(record), 5) is None
        # An NTFS 3.0 header has no entry-number field, so the signature alone decides.
        record[4] = 0x2A
        assert file_header_sequence(bytes(record), 5) == 6


def run_context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="ntfs_metadata_dir-001",
        artifact_type=ArtifactType.NTFS_METADATA_DIR,
        capability="logfile_records",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def stored_rows(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY lsn")]
    finally:
        conn.close()


def small_log() -> LogBuilder:
    builder = LogBuilder()
    start_with_table(builder)
    mft_record(builder, 50, INIT_FILE, NOOP, redo=file_record(50, 8, "a.txt"), transaction_id=1)
    builder.update(FORGET, 0x01, transaction_id=1)
    return builder


class TestRunner:
    """LFR-020: LogFileRecordsRunner end to end."""

    def artifact(self, tmp_path: Path, builder: LogBuilder | None = None, *, boot: bool = True, mft: bool = True, image: bytes | None = None) -> Path:
        directory = tmp_path / "ntfs"
        directory.mkdir()
        if builder is not None:
            (directory / "$LogFile").write_bytes(builder.render() if image is None else image)
        if boot:
            (directory / "$Boot").write_bytes(boot_sector())
        if mft:
            (directory / "$MFT").write_bytes(mft_file({0: 1, 5: 5}))
        return directory

    def test_rows_are_stored_with_the_runner_as_their_source(self, tmp_path):
        artifact = self.artifact(tmp_path, small_log())
        context = run_context(tmp_path)

        db_path = LogFileRecordsRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)

        rows = stored_rows(db_path)
        assert len(rows) == 4  # names dump, table dump, file record write, forget
        assert {row["_source"] for row in rows} == {"atoami.runners.disk.ntfs_logfile.runners.LogFileRecordsRunner"}
        assert {row["_host_id"] for row in rows} == {"host-1"}
        assert all(row["action"] is None for row in rows)
        assert json.loads(rows[0]["details"])["client_data_length"] > 0
        assert context.record_count == 4
        assert context.warnings == []

    def test_a_second_run_replaces_rather_than_duplicates(self, tmp_path):
        artifact = self.artifact(tmp_path, small_log())

        for _ in range(2):
            db_path = LogFileRecordsRunner().run(context=run_context(tmp_path), tool_path=tmp_path, artifact_path=artifact)

        assert len(stored_rows(db_path)) == 4

    def test_a_missing_logfile_completes_with_no_rows(self, tmp_path):
        artifact = self.artifact(tmp_path, None)
        context = run_context(tmp_path)

        db_path = LogFileRecordsRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)

        assert stored_rows(db_path) == []
        assert any(warning.startswith("W_INPUT_OPTIONAL_FILE_MISSING") and "$LogFile" in warning for warning in context.warnings)

    def test_a_missing_boot_and_mft_are_reported_and_the_rows_say_what_is_unresolved(self, tmp_path):
        artifact = self.artifact(tmp_path, small_log(), boot=False, mft=False)
        context = run_context(tmp_path)

        db_path = LogFileRecordsRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)

        assert sum(warning.startswith("W_INPUT_OPTIONAL_FILE_MISSING") for warning in context.warnings) == 2
        write = next(row for row in stored_rows(db_path) if row["redo_operation"] == "InitializeFileRecordSegment")
        assert (write["mft_entry"], write["mft_entry_source"]) == (None, "unresolved")

    def test_unreadable_pages_are_reported_and_the_rest_is_kept(self, tmp_path):
        builder = small_log()
        builder.add(update_data(UPDATE_RESIDENT, UPDATE_RESIDENT, redo=bytes(5000), undo=b""))
        builder.damaged_pages = {builder.first_log_page + 1}
        artifact = self.artifact(tmp_path, builder)
        context = run_context(tmp_path)

        db_path = LogFileRecordsRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)

        assert stored_rows(db_path)
        (warning,) = [item for item in context.warnings if item.startswith("W_LOGFILE_PAGES_UNREADABLE")]
        assert "1 page(s)" in warning

    def test_a_torn_last_record_is_reported_without_claiming_a_damaged_page(self, tmp_path):
        """A record whose continuation was never written (the capture caught the log mid-write) is skipped and said so."""
        builder = small_log()
        builder.add(update_data(UPDATE_RESIDENT, UPDATE_RESIDENT, redo=bytes(5000), undo=b""))
        image = bytearray(builder.render())
        continuation = builder.first_log_page + 1
        image[continuation * PAGE_SIZE : (continuation + 1) * PAGE_SIZE] = b"\xff" * PAGE_SIZE  # a page that was never written
        artifact = self.artifact(tmp_path, builder, image=bytes(image))
        context = run_context(tmp_path)

        LogFileRecordsRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)

        (warning,) = [item for item in context.warnings if item.startswith("W_LOGFILE_PAGES_UNREADABLE")]
        assert "1 record(s) were skipped" in warning
        assert "page(s) of $LogFile could not be read" not in warning

    def test_an_unusable_log_fails_with_its_error_code(self, tmp_path):
        builder = small_log()
        builder.restart_valid = (False, False)
        artifact = self.artifact(tmp_path, builder)

        with pytest.raises(LogFileInvalidError, match="E_PARSE_LOGFILE_INVALID"):
            LogFileRecordsRunner().run(context=run_context(tmp_path), tool_path=tmp_path, artifact_path=artifact)

    def test_a_directory_that_is_not_there_fails(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
            LogFileRecordsRunner().run(context=run_context(tmp_path), tool_path=tmp_path, artifact_path=tmp_path / "nowhere")
