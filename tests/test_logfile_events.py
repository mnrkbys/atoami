# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""File-operation events from ``$LogFile`` transactions (docs/design/14-quality-and-ops.md 14.10, LFR-060 to LFR-079).

The logs are synthetic (``tests/synthetic_logfile.py``): each test writes the few records of one scenario and runs
``LogFileEventsRunner`` over a small volume, so what is checked is the whole path from log records to stored rows.
"""

from __future__ import annotations

import json
import sqlite3
import struct
from typing import TYPE_CHECKING, ClassVar

import pytest

from atoami.runners.base import RunContext
from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso, filetime_to_unix_ms
from atoami.runners.disk.ntfs_logfile.runners import LogFileEventsRunner
from atoami.vocabulary import ArtifactType
from tests.synthetic_logfile import (
    ADD_INDEX_ROOT,
    CREATE_ATTR,
    DEALLOC_FILE,
    DELETE_ATTR,
    DELETE_INDEX_ALLOC,
    DELETE_INDEX_ROOT,
    DIR_INDEX,
    FILETIME_2026,
    FORGET,
    INIT_FILE,
    NAMES_DUMP,
    NOOP,
    OAT_DUMP,
    STREAM_J,
    UPDATE_NONRESIDENT,
    UPDATE_RESIDENT,
    LogBuilder,
    attribute_names,
    attributes_offset,
    boot_sector,
    data_attribute,
    file_name_attribute,
    file_record,
    index_entry,
    index_root_attribute,
    mft_record,
    oat_dump,
    oat_entry,
    oat_offset,
    start_with_table,
)
from tests.synthetic_mft import journal_image, mft_image, usn_record
from tests.synthetic_mft import mft_record as fs_record

if TYPE_CHECKING:
    from pathlib import Path

SECOND = 10_000_000  # FILETIME ticks per second
T0 = FILETIME_2026
UPDATE_MAPPING_PAIRS = 0x09
SET_NEW_SIZES = 0x0B


def directories(record_size: int = 1024) -> dict[int, bytes]:
    return {
        5: fs_record(5, ".", parent=(5, 5), record_size=record_size),
        40: fs_record(3, "Users", record_size=record_size),
        41: fs_record(7, "alice", parent=(40, 3), record_size=record_size),
    }


DIRECTORIES = directories()
ALICE = (41, 7)
#: The file the rename tests act on, as the collected $MFT holds it.
RENAMED = {100: fs_record(5, "old.txt", parent=ALICE, directory=False)}


def run_events(tmp_path: Path, builder: LogBuilder, *, volume: dict[int, bytes] | None = None, journal: bytes | None = None) -> list[dict]:
    artifact = tmp_path / "ntfs"
    artifact.mkdir()
    (artifact / "$LogFile").write_bytes(builder.render())
    (artifact / "$Boot").write_bytes(boot_sector(record_size=builder.record_size, sectors_per_cluster=builder.cluster_size // 512))
    (artifact / "$MFT").write_bytes(mft_image({**directories(builder.record_size), **(volume or {})}, record_size=builder.record_size))
    if journal is not None:
        (artifact / "$J").write_bytes(journal)
    context = RunContext(
        host_id="host-1",
        artifact_id="ntfs_metadata_dir-001",
        artifact_type=ArtifactType.NTFS_METADATA_DIR,
        capability="logfile_transactions",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )
    database = LogFileEventsRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY lsn, event")]
    finally:
        conn.close()


def usn_write(builder: LogBuilder, entry: int, sequence: int, name: str, time: int, *, transaction_id: int, parent: tuple[int, int] = ALICE) -> int:
    """A write of one USN record to ``$J`` (what carries the time of an event)."""
    return builder.update(
        UPDATE_NONRESIDENT,
        NOOP,
        target_attribute=STREAM_J,
        redo=usn_record(1000 + entry, entry, sequence, name, parent=parent, timestamp=time),
        transaction_id=transaction_id,
    )


def forget(builder: LogBuilder, transaction_id: int) -> int:
    return builder.update(FORGET, 0x01, transaction_id=transaction_id)


def by_event(rows: list[dict], event: str) -> list[dict]:
    return [row for row in rows if row["event"] == event]


def si_write(builder: LogBuilder, entry: int, *, start: int, redo: bytes, undo: bytes, transaction_id: int = 9) -> int:
    """A write into ``$STANDARD_INFORMATION``: ``start`` is the offset inside the attribute (the value starts at 0x18)."""
    return mft_record(
        builder,
        entry,
        UPDATE_RESIDENT,
        UPDATE_RESIDENT,
        redo=redo,
        undo=undo,
        record_offset=0x38,
        attribute_offset=start,
        transaction_id=transaction_id,
    )


def times(*values: int) -> bytes:
    return b"".join(value.to_bytes(8, "little") for value in values)


class TestFileCreate:
    """LFR-060: a FILE record initialised in use."""

    def build(self, *, si_created: int, usn_time: int, directory: bool = False) -> LogBuilder:
        builder = LogBuilder()
        start_with_table(builder)
        image = file_record(100, 8, "report.docx", parent=ALICE, si=(si_created, si_created, si_created, si_created), directory=directory)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=3)
        usn_write(builder, 100, 8, "report.docx", usn_time, transaction_id=3)
        forget(builder, 3)
        return builder

    def test_event_with_the_time_of_the_usn_record_written_in_the_same_transaction(self, tmp_path):
        builder = self.build(si_created=T0 + 5 * SECOND, usn_time=T0 + 5 * SECOND)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (create["action"], create["file_name"], create["is_dir"]) == ("CREATE", "report.docx", 0)
        assert (create["mft_entry"], create["sequence"], create["sequence_source"]) == (100, 8, "file_record")
        assert (create["path"], create["path_source"]) == ("\\Users\\alice\\report.docx", "mft")
        assert (create["parent_mft_entry"], create["parent_sequence"]) == ALICE
        assert create["timestamp_source"] == "usn_record"
        assert create["timestamp"] == filetime_to_iso(T0 + 5 * SECOND) == create["timestamp_max"]
        assert create["timestamp_unix_ms"] == filetime_to_unix_ms(T0 + 5 * SECOND)
        # The attribute values the record writes are evidence, not the event's time.
        assert create["attr_created"] == filetime_to_iso(T0 + 5 * SECOND)
        assert create["anomaly"] is None

    @pytest.mark.parametrize("table_first", [True, False])
    def test_a_usn_record_in_a_target_that_is_not_the_journal_gives_no_time(self, tmp_path, table_first):
        """Whether the table dump comes before the write or only after it (the dump then shows what the slot was)."""
        builder = LogBuilder()
        if table_first:
            start_with_table(builder)
        image = file_record(100, 8, "report.docx", parent=ALICE, si=(T0, T0, T0, T0))
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=3)
        builder.update(
            UPDATE_NONRESIDENT,
            NOOP,
            target_attribute=DIR_INDEX,
            redo=usn_record(1100, 100, 8, "report.docx", parent=ALICE, timestamp=T0),
            transaction_id=3,
        )
        forget(builder, 3)
        if not table_first:
            start_with_table(builder)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert create["timestamp_source"] == "none"

    @pytest.mark.parametrize("length", [22, 23])
    def test_a_file_image_cut_before_its_flags_does_not_stop_the_run(self, tmp_path, length):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8)[:length], transaction_id=3)
        mft_record(builder, 101, DEALLOC_FILE, INIT_FILE, undo=file_record(101, 8)[:length], transaction_id=3)
        forget(builder, 3)

        assert by_event(run_events(tmp_path, builder), "FILE_CREATE") == []

    def test_a_directory_is_marked(self, tmp_path):
        (create,) = by_event(run_events(tmp_path, self.build(si_created=T0, usn_time=T0, directory=True)), "FILE_CREATE")

        assert create["is_dir"] == 1

    def test_the_transaction_range_and_id_tie_the_event_to_its_records(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        first = mft_record(builder, 100, NOOP, DEALLOC_FILE, undo=bytes(8), transaction_id=3)
        create = mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=ALICE), transaction_id=3)
        last = forget(builder, 3)

        (row,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (row["lsn"], row["lsn_first"], row["lsn_last"], row["transaction_id"]) == (create, first, last, 3)

    def test_a_record_that_is_not_in_use_is_not_a_creation(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=ALICE, in_use=False), transaction_id=3)
        forget(builder, 3)

        assert by_event(run_events(tmp_path, builder), "FILE_CREATE") == []


class TestTunneling:
    """LFR-068: a creation that takes the creation time of a name removed from the same directory just before."""

    OLD = T0 - 3600 * SECOND

    def remove(self, builder: LogBuilder, time: int | None, *, name: str = "a.txt", parent: tuple[int, int] = ALICE, tid: int = 1) -> None:
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 8, name, parent=parent), transaction_id=tid)
        if time is not None:
            usn_write(builder, 100, 8, name, time, transaction_id=tid)
        forget(builder, tid)

    def create(
        self, builder: LogBuilder, time: int | None, *, name: str = "A.TXT", parent: tuple[int, int] = ALICE, created: int | None = None, tid: int = 2
    ) -> int:
        created = self.OLD if created is None else created
        lsn = mft_record(builder, 101, INIT_FILE, NOOP, redo=file_record(101, 3, name, parent=parent, si=(created,) * 4), transaction_id=tid)
        if time is not None:
            usn_write(builder, 101, 3, name, time, transaction_id=tid)
        forget(builder, tid)
        return lsn

    def anomalies(self, tmp_path, builder: LogBuilder) -> list[str | None]:
        return [row["anomaly"] for row in by_event(run_events(tmp_path, builder), "FILE_CREATE")]

    def test_the_same_name_removed_from_the_same_directory_shortly_before_is_tunneling(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, T0)
        self.create(builder, T0 + 5 * SECOND)

        assert self.anomalies(tmp_path, builder) == ["File System Tunneling"]

    def test_a_name_that_was_never_removed_is_not_tunneling(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.create(builder, T0)

        assert self.anomalies(tmp_path, builder) == [None]

    def test_a_removal_from_another_directory_does_not_count(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, T0, parent=(40, 3))
        self.create(builder, T0 + SECOND)

        assert self.anomalies(tmp_path, builder) == [None]

    def test_a_different_name_does_not_count(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, T0, name="b.txt")
        self.create(builder, T0 + SECOND)

        assert self.anomalies(tmp_path, builder) == [None]

    def test_more_than_fifteen_seconds_after_the_removal_is_not_tunneling(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, T0)
        self.create(builder, T0 + 16 * SECOND)

        assert self.anomalies(tmp_path, builder) == [None]

    def test_exactly_fifteen_seconds_is_still_tunneling(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, T0)
        self.create(builder, T0 + 15 * SECOND)

        assert self.anomalies(tmp_path, builder) == ["File System Tunneling"]

    def test_a_removal_without_a_time_is_judged_by_the_order_of_the_log_alone(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, None)
        self.create(builder, T0)

        assert self.anomalies(tmp_path, builder) == ["File System Tunneling"]

    def test_a_creation_without_a_time_is_not_judged(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, None)
        self.create(builder, None)

        rows = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert [(row["timestamp_source"], row["anomaly"]) for row in rows] == [("none", None)]

    def test_a_time_that_cannot_be_written_as_a_date_is_no_time(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, None)
        self.create(builder, (1 << 63) - 1)

        (row,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (row["timestamp"], row["anomaly"]) == (None, None)

    def test_the_tunneled_time_is_given_to_every_creation_of_the_name_until_it_expires(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, T0)
        self.create(builder, T0 + SECOND, tid=2)
        mft_record(builder, 102, INIT_FILE, NOOP, redo=file_record(102, 4, "a.txt", parent=ALICE, si=(self.OLD,) * 4), transaction_id=3)
        usn_write(builder, 102, 4, "a.txt", T0 + 2 * SECOND, transaction_id=3)
        forget(builder, 3)

        assert self.anomalies(tmp_path, builder) == ["File System Tunneling", "File System Tunneling"]

    def test_the_nearest_removal_before_the_creation_is_the_one_whose_age_counts(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, T0, tid=1)
        mft_record(builder, 103, DEALLOC_FILE, INIT_FILE, undo=file_record(103, 2, "a.txt", parent=ALICE), transaction_id=5)
        usn_write(builder, 103, 2, "a.txt", T0 + 30 * SECOND, transaction_id=5)
        forget(builder, 5)
        self.create(builder, T0 + 31 * SECOND, tid=6)

        # The first removal is 31 s old but the second is 1 s old.
        assert self.anomalies(tmp_path, builder) == ["File System Tunneling"]

    def test_a_rename_away_from_the_name_counts_as_its_removal(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        TestRename().rename(builder, ("a.txt", ALICE), ("moved.txt", ALICE), tid=1)
        usn_write(builder, 100, 5, "moved.txt", T0, transaction_id=1)
        self.create(builder, T0 + 3 * SECOND)

        assert self.anomalies(tmp_path, builder) == ["File System Tunneling"]

    def test_a_creation_time_not_older_than_the_event_is_not_tunneling(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.remove(builder, T0)
        self.create(builder, T0 + SECOND, created=T0 + SECOND)

        assert self.anomalies(tmp_path, builder) == [None]


class TestFileDelete:
    """LFR-061: a FILE record released."""

    def test_the_name_and_the_deleted_files_sequence_come_from_the_undo_image(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 8, "gone.txt", parent=ALICE, directory=True), transaction_id=4)
        forget(builder, 4)

        (row,) = by_event(run_events(tmp_path, builder), "FILE_DELETE")

        assert (row["action"], row["file_name"], row["is_dir"], row["sequence"]) == ("DELETE", "gone.txt", 1, 8)
        assert row["path"] == "\\Users\\alice\\gone.txt"

    def test_a_name_missing_from_the_image_comes_from_the_index_entry_removed_in_the_transaction(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        # A release image that carries only its header (some volumes log just 24 bytes of it).
        short = file_record(100, 8)[:0x30]
        builder.update(DELETE_INDEX_ALLOC, 0x0E, undo=index_entry((100, 8), "gone.txt", parent=ALICE), target_attribute=0x18 + 0x28, transaction_id=4)
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=short, transaction_id=4)
        forget(builder, 4)

        (row,) = by_event(run_events(tmp_path, builder), "FILE_DELETE")

        assert (row["file_name"], row["sequence"]) == ("gone.txt", 8)


class TestRename:
    """LFR-062: a $FILE_NAME dropped and made again on one record."""

    def rename(self, builder: LogBuilder, old: tuple[str, tuple[int, int]], new: tuple[str, tuple[int, int]], *, tid: int = 5) -> list[int]:
        lsns = [
            mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute(old[0], parent=old[1]), transaction_id=tid),
            mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("OLD~1.TXT", parent=old[1], namespace=2), transaction_id=tid),
            mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute(new[0], parent=new[1]), transaction_id=tid),
            mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("NEW~1.TXT", parent=new[1], namespace=2), transaction_id=tid),
        ]
        forget(builder, tid)
        return lsns

    def test_a_new_name_under_the_same_parent_is_a_rename_on_the_win32_name(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsns = self.rename(builder, ("old.txt", ALICE), ("new.txt", ALICE))

        (row,) = [item for item in run_events(tmp_path, builder, volume=RENAMED) if item["event"] in ("RENAME", "MOVE")]

        # One event for the pair, on the 0x05 of the long name (not the DOS alias's).
        assert (row["event"], row["action"], row["lsn"]) == ("RENAME", "RENAME", lsns[2])
        assert (row["file_name"], row["old_file_name"]) == ("new.txt", "old.txt")
        assert (row["path"], row["old_path"]) == ("\\Users\\alice\\new.txt", "\\Users\\alice\\old.txt")

    def test_a_different_parent_is_a_move(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.rename(builder, ("doc.txt", ALICE), ("doc.txt", (40, 3)))

        (row,) = [item for item in run_events(tmp_path, builder, volume=RENAMED) if item["event"] in ("RENAME", "MOVE")]

        assert (row["event"], row["action"]) == ("MOVE", "RENAME")
        assert (row["path"], row["old_path"]) == ("\\Users\\doc.txt", "\\Users\\alice\\doc.txt")
        assert (row["parent_mft_entry"], row["parent_sequence"]) == (40, 3)

    def test_rewriting_the_same_name_is_no_event(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.rename(builder, ("same.txt", ALICE), ("same.txt", ALICE))

        assert [item for item in run_events(tmp_path, builder, volume=RENAMED) if item["event"] in ("RENAME", "MOVE")] == []


class TestStandardInformation:
    """LFR-063: writes into $STANDARD_INFORMATION are time or attribute changes."""

    def volume(self, builder: LogBuilder) -> None:
        start_with_table(builder)
        image = file_record(100, 8, "a.txt", parent=ALICE, si=(T0, T0 + SECOND, T0 + 2 * SECOND, T0 + 3 * SECOND))
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)

    def test_a_changed_modified_time_is_a_time_update(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        # Rewrite modified, MFT-modified and accessed (the value starts at 0x18: modified is at 0x18 + 8).
        si_write(
            builder,
            100,
            start=0x20,
            redo=times(T0 + 10 * SECOND, T0 + 11 * SECOND, T0 + 12 * SECOND),
            undo=times(T0 + SECOND, T0 + 2 * SECOND, T0 + 3 * SECOND),
        )
        forget(builder, 9)

        (update,) = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        assert (update["action"], update["anomaly"], update["file_name"]) == ("CHANGE", None, "a.txt")
        assert (update["attr_modified"], update["attr_mft_modified"], update["attr_accessed"]) == (
            filetime_to_iso(T0 + 10 * SECOND),
            filetime_to_iso(T0 + 11 * SECOND),
            filetime_to_iso(T0 + 12 * SECOND),
        )
        assert update["attr_created"] is None  # the write did not reach the creation time

    def test_a_time_that_goes_back_is_a_time_reversal(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        si_write(builder, 100, start=0x20, redo=times(T0 - 100 * SECOND), undo=times(T0 + SECOND))
        forget(builder, 9)

        (update,) = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        assert update["anomaly"] == "Time Reversal Event"

    def test_a_rewritten_creation_time_is_a_creation_time_update(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        si_write(builder, 100, start=0x18, redo=times(T0 + 500 * SECOND), undo=times(T0))
        forget(builder, 9)

        (update,) = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        assert (update["anomaly"], update["attr_created"]) == ("CreationTime Update Event", filetime_to_iso(T0 + 500 * SECOND))

    @staticmethod
    def keep_low_byte(time: int, delta: int) -> int:
        """``time`` moved by about ``delta`` ticks with its lowest byte unchanged (so a write of it starts mid-field)."""
        return time + (delta // 256) * 256

    def test_a_write_that_starts_inside_the_creation_time_is_a_creation_time_update(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        new = self.keep_low_byte(T0, 500 * SECOND)
        si_write(builder, 100, start=0x19, redo=new.to_bytes(8, "little")[1:], undo=T0.to_bytes(8, "little")[1:])
        forget(builder, 9)

        (update,) = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        # The byte the write leaves out is not in the log, so the creation time has no value.
        assert (update["anomaly"], update["attr_created"]) == ("CreationTime Update Event", None)
        assert update["attr_modified"] is None

    def test_a_creation_time_moved_back_is_a_time_reversal_not_a_creation_time_update(self, tmp_path):
        """A file copied in and given its original (older) time back: the common way a creation time is rewritten."""
        builder = LogBuilder()
        self.volume(builder)
        si_write(builder, 100, start=0x18, redo=times(T0 - 500 * SECOND), undo=times(T0))
        forget(builder, 9)

        (update,) = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        assert (update["anomaly"], update["attr_created"]) == ("Time Reversal Event", filetime_to_iso(T0 - 500 * SECOND))

    def test_a_partly_covered_creation_time_moved_back_is_a_time_reversal(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        new = self.keep_low_byte(T0, -500 * SECOND)
        si_write(builder, 100, start=0x19, redo=new.to_bytes(8, "little")[1:], undo=T0.to_bytes(8, "little")[1:])
        forget(builder, 9)

        (update,) = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        assert (update["anomaly"], update["attr_created"]) == ("Time Reversal Event", None)

    def test_a_partly_covered_time_that_goes_back_is_a_time_reversal(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        old, new = T0 + SECOND, self.keep_low_byte(T0 + SECOND, -100 * SECOND)
        si_write(builder, 100, start=0x21, redo=new.to_bytes(8, "little")[1:], undo=old.to_bytes(8, "little")[1:])
        forget(builder, 9)

        (update,) = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        assert (update["anomaly"], update["attr_modified"]) == ("Time Reversal Event", None)

    def test_a_partly_covered_time_does_not_take_its_other_bytes_from_an_older_image(self, tmp_path):
        """Two writes in a row: the second leaves out two bytes the first changed, which the creation image no longer shows."""
        builder = LogBuilder()
        self.volume(builder)
        first_old, first_new = T0 + SECOND, T0 + 365 * 86400 * SECOND
        si_write(builder, 100, start=0x20, redo=first_new.to_bytes(8, "little"), undo=first_old.to_bytes(8, "little"))
        forget(builder, 9)
        second = first_new + SECOND
        si_write(builder, 100, start=0x20, redo=second.to_bytes(8, "little")[:6], undo=first_new.to_bytes(8, "little")[:6], transaction_id=10)
        forget(builder, 10)

        rows = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        assert [row["attr_modified"] for row in rows] == [filetime_to_iso(first_new), None]

    def test_a_partly_covered_time_with_the_same_bytes_is_no_event(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        same = (T0 + SECOND).to_bytes(8, "little")[1:]
        si_write(builder, 100, start=0x21, redo=same, undo=same)
        forget(builder, 9)

        assert by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE") == []

    def test_a_creation_time_update_outranks_a_time_reversal(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        # Creation time moves forward while the modified time goes back, in one write.
        si_write(builder, 100, start=0x18, redo=times(T0 + 500 * SECOND, T0 - 100 * SECOND), undo=times(T0, T0 + SECOND))
        forget(builder, 9)

        (update,) = by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE")

        assert update["anomaly"] == "CreationTime Update Event"

    def test_the_same_values_written_again_are_no_event(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        si_write(builder, 100, start=0x20, redo=times(T0 + SECOND), undo=times(T0 + SECOND))
        forget(builder, 9)

        assert by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE") == []

    def test_a_write_over_times_and_attributes_gives_two_events_on_one_record(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        redo = times(T0 + 9 * SECOND) + (0x21).to_bytes(4, "little")
        undo = times(T0 + 3 * SECOND) + (0x20).to_bytes(4, "little")
        # The accessed time (value +24) and the file attributes (value +32) in one write.
        lsn = si_write(builder, 100, start=0x30, redo=redo + b"\0" * 0, undo=undo)
        forget(builder, 9)

        rows = [row for row in run_events(tmp_path, builder) if row["lsn"] == lsn]

        assert sorted(row["event"] for row in rows) == ["FILE_ATTRIBUTE_CHANGE", "SI_TIME_UPDATE"]

    def test_without_an_image_of_the_generation_a_write_is_no_event(self, tmp_path):
        """The attribute cannot be confirmed to be $STANDARD_INFORMATION, so the write is not judged (design 10.6)."""
        builder = LogBuilder()
        start_with_table(builder)
        si_write(builder, 100, start=0x20, redo=times(T0 + 10 * SECOND), undo=times(T0))
        forget(builder, 9)

        assert by_event(run_events(tmp_path, builder), "SI_TIME_UPDATE") == []

    def released_file(self, builder: LogBuilder, *, indexed_as: tuple[int, int] | None, header_sequence: int = 7, write_offset: int = 0x38) -> int:
        """A write to entry 100, then the release of generation 7 with the 24-byte header its undo carries (and, perhaps, its index entry)."""
        start_with_table(builder)
        lsn = mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=times(T0 + 10 * SECOND),
            undo=times(T0),
            record_offset=write_offset,
            attribute_offset=0x20,
            transaction_id=9,
        )
        forget(builder, 9)
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, header_sequence)[:24], transaction_id=10)
        if indexed_as is not None:
            builder.update(
                DELETE_INDEX_ALLOC, 0x0E, undo=index_entry(indexed_as, "gone.txt", parent=ALICE), target_attribute=0x18 + 0x28, transaction_id=10
            )
        forget(builder, 10)
        return lsn

    LATER_GENERATION: ClassVar[dict[int, bytes]] = {100: fs_record(9, "later", directory=False)}

    def test_with_only_the_release_header_a_write_at_the_first_attribute_of_an_indexed_file_is_the_standard_information(self, tmp_path):
        """LFR-070: the header places the first attribute; the index entry says the record is a base record."""
        builder = LogBuilder()
        lsn = self.released_file(builder, indexed_as=(100, 7))

        (update,) = by_event(run_events(tmp_path, builder, volume=self.LATER_GENERATION), "SI_TIME_UPDATE")

        assert (update["lsn"], update["attr_modified"], update["sequence"]) == (lsn, filetime_to_iso(T0 + 10 * SECOND), 7)

    def test_a_slot_reused_for_a_directory_index_does_not_vouch_for_the_entry_it_held_before(self, tmp_path):
        """Slot 3 is opened unnamed (owner 25), its entry is read, it is named $SII, then the slot is reopened as $I30 of directory 5."""
        builder = LogBuilder()
        start_with_table(builder)
        slot = oat_offset(3)
        builder.update(0x1C, NOOP, redo=oat_entry(0x90, 25, 1), undo=b"", target_attribute=slot)
        mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=times(T0 + 10 * SECOND),
            undo=times(T0),
            record_offset=0x38,
            attribute_offset=0x20,
            transaction_id=9,
        )
        forget(builder, 9)
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 7)[:24], transaction_id=10)
        builder.update(DELETE_INDEX_ALLOC, 0x0E, undo=index_entry((100, 7), "gone.txt", parent=ALICE), target_attribute=slot, transaction_id=10)
        forget(builder, 10)
        builder.update(NAMES_DUMP, NOOP, redo=attribute_names({slot: "$SII"}))
        builder.update(0x1C, NOOP, redo=oat_entry(0xA0, 5, 5), undo="$I30".encode("utf-16-le"), target_attribute=slot)

        assert by_event(run_events(tmp_path, builder, volume=self.LATER_GENERATION), "SI_TIME_UPDATE") == []

    def test_an_index_named_only_after_its_entry_is_still_judged_by_that_name(self, tmp_path):
        """Table dump, then the entry, then the names: the slot had no name when the entry was read."""
        builder = LogBuilder()
        builder.update(OAT_DUMP, NOOP, redo=oat_dump([oat_entry(0x80, 0, 1), oat_entry(0xA0, 5, 5), oat_entry(0x80, 11, 1), oat_entry(0x90, 9, 9)]))
        mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=times(T0 + 10 * SECOND),
            undo=times(T0),
            record_offset=0x38,
            attribute_offset=0x20,
            transaction_id=9,
        )
        forget(builder, 9)
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 7)[:24], transaction_id=10)
        builder.update(
            DELETE_INDEX_ALLOC, 0x0E, undo=index_entry((100, 7), "gone.txt", parent=ALICE), target_attribute=oat_offset(3), transaction_id=10
        )
        forget(builder, 10)
        builder.update(NAMES_DUMP, NOOP, redo=attribute_names({DIR_INDEX: "$I30", STREAM_J: "$J", oat_offset(3): "$SII"}))

        assert by_event(run_events(tmp_path, builder, volume=self.LATER_GENERATION), "SI_TIME_UPDATE") == []

    @pytest.mark.parametrize("table_first", [True, False])
    def test_an_entry_of_an_index_that_is_not_a_directorys_is_no_evidence_of_a_base_record(self, tmp_path, table_first):
        """LFR-070: $SII and the like also hold entries shaped like a directory's; only $I30 names files."""
        builder = LogBuilder()
        slots = [oat_entry(0x80, 0, 1), oat_entry(0xA0, 5, 5), oat_entry(0x80, 11, 1), oat_entry(0x90, 9, 9)]
        names = attribute_names({DIR_INDEX: "$I30", STREAM_J: "$J", oat_offset(3): "$SII"})

        def table() -> None:
            builder.update(NAMES_DUMP, NOOP, redo=names)
            builder.update(OAT_DUMP, NOOP, redo=oat_dump(slots))

        if table_first:
            table()
        mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=times(T0 + 10 * SECOND),
            undo=times(T0),
            record_offset=0x38,
            attribute_offset=0x20,
            transaction_id=9,
        )
        forget(builder, 9)
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 7)[:24], transaction_id=10)
        builder.update(
            DELETE_INDEX_ALLOC, 0x0E, undo=index_entry((100, 7), "gone.txt", parent=ALICE), target_attribute=oat_offset(3), transaction_id=10
        )
        forget(builder, 10)
        if not table_first:
            table()

        assert by_event(run_events(tmp_path, builder, volume=self.LATER_GENERATION), "SI_TIME_UPDATE") == []

    DIRECTORY = 200

    def released_file_named_in_a_directory_root(self, builder: LogBuilder, *, root_entry: bytes | None = None, with_copy: bool = True) -> None:
        """The file is named only by a record that writes the ``$INDEX_ROOT`` inside directory 200's own FILE record."""
        start_with_table(builder)
        directory = file_record(self.DIRECTORY, 3, "dir", parent=ALICE, si=(T0, T0, T0, T0), directory=True, tail=index_root_attribute())
        root_offset = 0x38 + 0x60 + len(file_name_attribute("dir", parent=ALICE))
        if with_copy:
            mft_record(builder, self.DIRECTORY, INIT_FILE, NOOP, redo=directory, transaction_id=1)
            forget(builder, 1)
        mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=times(T0 + 10 * SECOND),
            undo=times(T0),
            record_offset=0x38,
            attribute_offset=0x20,
            transaction_id=9,
        )
        forget(builder, 9)
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 7)[:24], transaction_id=10)
        mft_record(
            builder,
            self.DIRECTORY,
            DELETE_INDEX_ROOT,
            ADD_INDEX_ROOT,
            undo=root_entry or index_entry((100, 7), "gone.txt", parent=(self.DIRECTORY, 3)),
            record_offset=root_offset,
            attribute_offset=0x30,
            transaction_id=10,
        )
        forget(builder, 10)
        if not with_copy:
            # The directory goes later with only its header in the log: that gives its sequence, but no copy of the record.
            mft_record(builder, self.DIRECTORY, DEALLOC_FILE, INIT_FILE, undo=directory[:24], transaction_id=11)
            forget(builder, 11)

    @pytest.mark.parametrize("with_copy", [True, False])
    def test_a_directorys_own_index_root_vouches_for_the_file_it_points_at(self, tmp_path, with_copy):
        """The key's parent is the directory written, so the index is its $I30; no copy of the directory's record is needed."""
        builder = LogBuilder()
        self.released_file_named_in_a_directory_root(builder, with_copy=with_copy)

        (update,) = by_event(run_events(tmp_path, builder, volume=self.LATER_GENERATION), "SI_TIME_UPDATE")

        assert update["sequence"] == 7

    # An $SII entry: a 4-byte security ID as the key, and the descriptor's $SDS header as the data.
    SII_ENTRY = struct.pack("<HHIHHHH", 0x14, 0x14, 0, 0x28, 4, 0, 0) + struct.pack("<I", 0x100) + bytes(0x14)

    @pytest.mark.parametrize(
        "root_entry",
        [
            pytest.param(index_entry((100, 7), "gone.txt", parent=ALICE), id="parent-is-another-directory"),
            pytest.param(index_entry((100, 7), "gone.txt", parent=(DIRECTORY, 2)), id="parent-is-another-generation"),
            pytest.param(SII_ENTRY, id="not-keyed-by-a-file-name"),  # the index root of $Secure and the like
        ],
    )
    def test_an_index_root_that_is_not_the_directorys_i30_vouches_for_nothing(self, tmp_path, root_entry):
        builder = LogBuilder()
        self.released_file_named_in_a_directory_root(builder, root_entry=root_entry)

        assert by_event(run_events(tmp_path, builder, volume=self.LATER_GENERATION), "SI_TIME_UPDATE") == []

    @pytest.mark.parametrize(
        ("indexed_as", "header_sequence", "write_offset"),
        [
            (None, 7, 0x38),  # no index entry: it could be an extension record
            ((100, 6), 7, 0x38),  # the index names another generation
            ((101, 7), 7, 0x38),  # ... or another entry
            ((100, 7), 7, 0x98),  # not at the first attribute
            ((100, 7), 6, 0x38),  # the header is of another generation
        ],
    )
    def test_each_condition_of_the_header_rule_is_needed(self, tmp_path, indexed_as, header_sequence, write_offset):
        builder = LogBuilder()
        self.released_file(builder, indexed_as=indexed_as, header_sequence=header_sequence, write_offset=write_offset)

        assert by_event(run_events(tmp_path, builder, volume=self.LATER_GENERATION), "SI_TIME_UPDATE") == []

    def test_writes_into_a_creation_transaction_are_part_of_the_creation(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 101, INIT_FILE, NOOP, redo=file_record(101, 3, "n.txt", parent=ALICE, si=(T0, T0, T0, T0)), transaction_id=2)
        si_write(builder, 101, start=0x20, redo=times(T0 + 5 * SECOND), undo=times(T0), transaction_id=2)
        forget(builder, 2)

        rows = run_events(tmp_path, builder)

        assert [row["event"] for row in rows] == ["FILE_CREATE"]


class TestSecurityChange:
    """LFR-071: a write that changes the security ID of $STANDARD_INFORMATION (value +0x34, 4 bytes)."""

    #: The value starts at 0x18, so the security ID is at 0x18 + 0x34 in the attribute.
    SECURITY = 0x4C

    def volume(self, builder: LogBuilder) -> None:
        start_with_table(builder)
        image = file_record(100, 8, "a.txt", parent=ALICE, si=(T0, T0 + SECOND, T0 + 2 * SECOND, T0 + 3 * SECOND))
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)

    @staticmethod
    def u32(value: int) -> bytes:
        return value.to_bytes(4, "little")

    def test_a_changed_security_id_is_one_event_with_the_new_and_the_old_id(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        lsn = si_write(builder, 100, start=self.SECURITY, redo=self.u32(1296), undo=self.u32(264))
        forget(builder, 9)

        (change,) = by_event(run_events(tmp_path, builder), "SECURITY_CHANGE")

        assert (change["action"], change["file_name"], change["lsn"]) == ("CHANGE", "a.txt", lsn)
        assert (change["security_id"], change["old_security_id"]) == (1296, 264)
        assert (change["mft_entry"], change["sequence"]) == (100, 8)
        # The write did not reach any time or the attributes.
        assert (change["attr_created"], change["attr_modified"], change["anomaly"]) == (None, None, None)

    def test_the_other_events_carry_no_security_id(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        si_write(builder, 100, start=0x20, redo=times(T0 + 10 * SECOND), undo=times(T0 + SECOND))
        forget(builder, 9)

        rows = run_events(tmp_path, builder)

        assert {row["event"] for row in rows} == {"FILE_CREATE", "SI_TIME_UPDATE"}
        assert all(row["security_id"] is None and row["old_security_id"] is None for row in rows)

    def test_a_write_that_leaves_the_security_id_as_it_was_is_no_event(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        # The quota charged (value +0x38) changes; the security ID next to it does not.
        si_write(builder, 100, start=self.SECURITY, redo=self.u32(264) + self.u32(4096), undo=self.u32(264) + self.u32(0))
        forget(builder, 9)

        assert by_event(run_events(tmp_path, builder), "SECURITY_CHANGE") == []

    def test_a_write_over_the_times_and_the_security_id_gives_one_event_for_each(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        # The accessed time (value +24) through the security ID (value +52) in one write; the attributes stay as they were.
        middle = (0x20).to_bytes(4, "little") + bytes(16)
        lsn = si_write(
            builder,
            100,
            start=0x30,
            redo=times(T0 + 9 * SECOND) + middle + self.u32(1296),
            undo=times(T0 + 3 * SECOND) + middle + self.u32(264),
        )
        forget(builder, 9)

        rows = [row for row in run_events(tmp_path, builder) if row["lsn"] == lsn]

        assert sorted(row["event"] for row in rows) == ["SECURITY_CHANGE", "SI_TIME_UPDATE"]
        assert {row["event"]: (row["security_id"], row["old_security_id"]) for row in rows} == {
            "SECURITY_CHANGE": (1296, 264),
            "SI_TIME_UPDATE": (None, None),
        }

    @pytest.mark.parametrize("start", [0x4C, 0x4E])
    def test_a_write_over_part_of_the_security_id_gives_no_id(self, tmp_path, start):
        builder = LogBuilder()
        self.volume(builder)
        si_write(builder, 100, start=start, redo=b"\x10\x05", undo=b"\x08\x01")
        forget(builder, 9)

        (change,) = by_event(run_events(tmp_path, builder), "SECURITY_CHANGE")

        assert (change["security_id"], change["old_security_id"]) == (None, None)

    def test_a_short_undo_leaves_only_the_old_id_unknown(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        si_write(builder, 100, start=self.SECURITY, redo=self.u32(1296), undo=self.u32(264)[:2])
        forget(builder, 9)

        (change,) = by_event(run_events(tmp_path, builder), "SECURITY_CHANGE")

        assert (change["security_id"], change["old_security_id"]) == (1296, None)

    def test_a_file_created_in_the_same_transaction_has_no_change_and_another_file_does(self, tmp_path):
        builder = LogBuilder()
        self.volume(builder)
        created = file_record(102, 3, "b.txt", parent=ALICE, si=(T0, T0, T0, T0))
        mft_record(builder, 102, INIT_FILE, NOOP, redo=created, transaction_id=12)
        si_write(builder, 102, start=self.SECURITY, redo=self.u32(1296), undo=self.u32(264), transaction_id=12)
        si_write(builder, 100, start=self.SECURITY, redo=self.u32(1297), undo=self.u32(265), transaction_id=12)
        forget(builder, 12)

        (change,) = by_event(run_events(tmp_path, builder), "SECURITY_CHANGE")

        assert (change["mft_entry"], change["security_id"], change["old_security_id"]) == (100, 1297, 265)

    def test_without_an_image_of_the_generation_a_write_is_no_event(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        si_write(builder, 100, start=self.SECURITY, redo=self.u32(1296), undo=self.u32(264))
        forget(builder, 9)

        assert by_event(run_events(tmp_path, builder), "SECURITY_CHANGE") == []


class TestDataWrite:
    """LFR-064: data attribute updates, judged from an image whose layout still holds.

    Run for 1 KiB and 4 KiB FILE records (LFR-045): the first attribute starts at self.first_attribute or 0x48, and the layout
    rebuilt from the operations and the ``$MFT`` copy (LFR-069) follows from where it starts.
    """

    @pytest.fixture(params=[1024, 4096], ids=["1KiB", "4KiB"], autouse=True)
    def record_size(self, request):
        self.record_size = request.param
        self.first_attribute = attributes_offset(self.record_size)
        return request.param

    def log(self) -> LogBuilder:
        return LogBuilder(record_size=self.record_size)

    def record(self, *args: object, **kwargs: object) -> bytes:
        """A FILE record image sized for the volume."""
        return file_record(*args, record_size=self.record_size, **kwargs)  # type: ignore[arg-type]

    def collected(self, *args: object, **kwargs: object) -> bytes:
        """A FILE record as the collected ``$MFT`` holds it, sized for the volume."""
        return fs_record(*args, record_size=self.record_size, **kwargs)  # type: ignore[arg-type]

    def volume(self, builder: LogBuilder, *, named: bool = False) -> None:
        start_with_table(builder)
        data = data_attribute(name="$Streams") if named else data_attribute()
        image = self.record(100, 8, "a.bin", parent=ALICE, si=(T0, T0, T0, T0))
        # Splice the data attribute in front of the end marker.
        image = image[:-4] + data + b"\xff\xff\xff\xff"
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)

    def data_offset(self) -> int:
        return self.first_attribute + 0x60 + len(file_name_attribute("a.bin", parent=ALICE))

    def test_new_mapping_pairs_of_the_unnamed_data_are_a_data_write(self, tmp_path):
        builder = self.log()
        self.volume(builder)
        lsn = mft_record(
            builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=self.data_offset(),
            attribute_offset=0x40,
            transaction_id=6,
        )
        forget(builder, 6)

        (row,) = by_event(run_events(tmp_path, builder), "DATA_WRITE")

        assert (row["lsn"], row["action"], row["file_name"]) == (lsn, "MODIFY", "a.bin")

    def test_a_named_data_stream_is_not_a_data_write(self, tmp_path):
        builder = self.log()
        self.volume(builder, named=True)
        mft_record(
            builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=self.data_offset(),
            attribute_offset=0x40,
            transaction_id=6,
        )
        forget(builder, 6)

        assert by_event(run_events(tmp_path, builder), "DATA_WRITE") == []

    def test_an_image_from_before_a_rename_does_not_describe_the_record_after_it(self, tmp_path):
        """A longer $FILE_NAME moves what follows it, so the attribute at that offset is no longer the data."""
        builder = self.log()
        self.volume(builder)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("a.bin", parent=ALICE), transaction_id=7)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("a-much-longer-name.bin", parent=ALICE), transaction_id=7)
        forget(builder, 7)
        mft_record(
            builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=self.data_offset(),
            attribute_offset=0x40,
            transaction_id=8,
        )
        forget(builder, 8)

        assert by_event(run_events(tmp_path, builder), "DATA_WRITE") == []

    def mapping_pairs_write(self, builder: LogBuilder, offset: int, *, transaction_id: int = 8) -> int:
        lsn = mft_record(
            builder,
            100,
            UPDATE_MAPPING_PAIRS,
            UPDATE_MAPPING_PAIRS,
            redo=b"\x21\x01\x00",
            undo=b"\x00",
            record_offset=offset,
            attribute_offset=0x40,
            transaction_id=transaction_id,
        )
        forget(builder, transaction_id)
        return lsn

    def test_the_layout_after_a_rename_is_rebuilt_from_the_operations_in_between(self, tmp_path):
        """LFR-069: the same write is judged at the offset where the data now sits, not where the image had it."""
        builder = self.log()
        self.volume(builder)
        name_offset = self.first_attribute + 0x60
        mft_record(
            builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("a.bin", parent=ALICE), record_offset=name_offset, transaction_id=7
        )
        mft_record(
            builder,
            100,
            CREATE_ATTR,
            DELETE_ATTR,
            redo=file_name_attribute("a-much-longer-name.bin", parent=ALICE),
            record_offset=name_offset,
            transaction_id=7,
        )
        forget(builder, 7)
        moved = self.first_attribute + 0x60 + len(file_name_attribute("a-much-longer-name.bin", parent=ALICE))
        lsn = self.mapping_pairs_write(builder, moved)

        (row,) = by_event(run_events(tmp_path, builder), "DATA_WRITE")

        assert (row["lsn"], row["file_name"]) == (lsn, "a-much-longer-name.bin")

    def test_a_short_name_added_after_the_creation_moves_the_data_too(self, tmp_path):
        builder = self.log()
        self.volume(builder)
        dos = file_name_attribute("A~1.BIN", parent=ALICE, namespace=2)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=dos, record_offset=self.data_offset(), transaction_id=7)
        forget(builder, 7)
        lsn = self.mapping_pairs_write(builder, self.data_offset() + len(dos))

        (row,) = by_event(run_events(tmp_path, builder), "DATA_WRITE")

        assert row["lsn"] == lsn

    def test_a_write_that_lands_on_something_else_in_the_rebuilt_layout_is_no_event(self, tmp_path):
        builder = self.log()
        self.volume(builder)
        dos = file_name_attribute("A~1.BIN", parent=ALICE, namespace=2)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=dos, record_offset=self.data_offset(), transaction_id=7)
        forget(builder, 7)
        # The old offset now holds the short name.
        self.mapping_pairs_write(builder, self.data_offset())

        assert by_event(run_events(tmp_path, builder), "DATA_WRITE") == []

    def test_a_deletion_that_does_not_match_the_record_stops_the_rebuild(self, tmp_path):
        builder = self.log()
        self.volume(builder)
        # It claims to remove an attribute of another type than the one at that offset.
        mft_record(
            builder, 100, DELETE_ATTR, CREATE_ATTR, undo=data_attribute(name="$X"), record_offset=self.first_attribute + 0x60, transaction_id=7
        )
        forget(builder, 7)
        self.mapping_pairs_write(builder, self.data_offset())

        assert by_event(run_events(tmp_path, builder), "DATA_WRITE") == []

    def test_header_like_bytes_inside_another_attributes_value_are_not_an_attribute(self, tmp_path):
        """LFR-069: the offset must be where an attribute starts, found by walking the lengths from the first one."""
        builder = self.log()
        start_with_table(builder)
        fake_header = struct.pack("<II", 0x80, 0x28).ljust(0x30, b"\0")  # an unnamed resident $DATA header, as bytes of a value
        image = self.record(100, 8, "a.bin", parent=ALICE, si=(T0, T0, T0, T0))[:-4]
        unnamed = data_attribute()
        named = data_attribute(resident_value=fake_header, name="side")
        first = len(image)
        image += unnamed + named + b"\xff\xff\xff\xff"
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)
        inside_value = first + len(unnamed) + 0x20  # where the named attribute's value starts: the fake header
        mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=b"HELLO",
            undo=b"hello",
            record_offset=inside_value,
            attribute_offset=0x18,
            transaction_id=6,
        )
        forget(builder, 6)

        assert by_event(run_events(tmp_path, builder), "DATA_WRITE") == []

    def test_a_creation_whose_attribute_the_log_does_not_hold_leaves_the_layout_unknown(self, tmp_path):
        """A header-only record declares an attribute it does not carry: it is not a zero-byte insertion."""
        builder = self.log()
        start_with_table(builder)
        image = self.record(100, 8, "tiny.txt", parent=ALICE, si=(T0, T0, T0, T0), data=b"hello world!")
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)
        offset = self.first_attribute + 0x60 + len(file_name_attribute("tiny.txt", parent=ALICE))
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, declared_redo_length=104, record_offset=offset, transaction_id=7)
        forget(builder, 7)
        mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=b"HELLO",
            undo=b"hello",
            record_offset=offset,
            attribute_offset=0x18,
            transaction_id=8,
        )
        forget(builder, 8)

        assert by_event(run_events(tmp_path, builder), "DATA_WRITE") == []

    def test_with_no_image_in_the_log_the_collected_mft_is_taken_back_to_the_write(self, tmp_path):
        """The $MFT holds the record after the later rename; undoing it gives the layout the write saw."""
        builder = self.log()
        start_with_table(builder)
        old, new = file_name_attribute("a.bin", parent=ALICE), file_name_attribute("a-much-longer-name.bin", parent=ALICE)
        lsn = self.mapping_pairs_write(builder, self.first_attribute + len(old), transaction_id=6)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=old, record_offset=self.first_attribute, transaction_id=7)
        renamed = mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=new, record_offset=self.first_attribute, transaction_id=7)
        forget(builder, 7)
        volume = {100: self.collected(5, "a-much-longer-name.bin", parent=ALICE, directory=False, tail=data_attribute(), lsn=renamed)}

        (row,) = by_event(run_events(tmp_path, builder, volume=volume), "DATA_WRITE")

        assert row["lsn"] == lsn

    def descriptor(self, *, resident: bool) -> bytes:
        """A ``$SECURITY_DESCRIPTOR`` (resident with an 8-byte value, or non-resident) to sit between the name and the data."""
        attribute = bytearray(data_attribute(resident_value=bytes(8)) if resident else data_attribute())
        attribute[0:4] = struct.pack("<I", 0x50)
        return bytes(attribute)

    def volume_with_a_descriptor(self, builder: LogBuilder, *, resident: bool) -> int:
        """a.bin with a descriptor in front of its data, created in the log; returns where the data starts."""
        start_with_table(builder)
        descriptor = self.descriptor(resident=resident)
        image = self.record(100, 8, "a.bin", parent=ALICE, si=(T0, T0, T0, T0))[:-4] + descriptor + data_attribute() + b"\xff\xff\xff\xff"
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)
        return self.data_offset() + len(descriptor)

    def resize_descriptor(self, builder: LogBuilder, operation: int, *, redo: bytes, undo: bytes, transaction_id: int = 7, **fields: object) -> int:
        lsn = mft_record(
            builder,
            100,
            operation,
            operation,
            redo=redo,
            undo=undo,
            record_offset=self.data_offset(),
            attribute_offset=0x18 if operation == UPDATE_RESIDENT else 0x40,
            transaction_id=transaction_id,
            **fields,
        )
        forget(builder, transaction_id)
        return lsn

    # (resident descriptor, the write that resizes it, how far the data moves)
    RESIZES: ClassVar[list[tuple[bool, dict[str, object], int]]] = [
        (True, {"operation": UPDATE_RESIDENT, "redo": bytes(40), "undo": bytes(8)}, 0x20),  # the value ends after the 40 bytes written
        (True, {"operation": UPDATE_RESIDENT, "redo": b"", "undo": bytes(8), "declared_redo_length": 40}, 0x20),  # the log holds no data
        (False, {"operation": UPDATE_MAPPING_PAIRS, "redo": bytes(0x20), "undo": b"\x00"}, 0x18),  # the attribute ends after the runs
    ]

    @pytest.mark.parametrize(("resident", "resize", "shift"), RESIZES)
    def test_an_attribute_resized_in_front_of_the_data_moves_it(self, tmp_path, resident, resize, shift):
        """LFR-069: a write whose redo and undo differ in length resizes its attribute, by the lengths the header declares."""
        builder = self.log()
        data = self.volume_with_a_descriptor(builder, resident=resident)
        self.resize_descriptor(builder, **resize)
        lsn = self.mapping_pairs_write(builder, data + shift, transaction_id=8)
        self.mapping_pairs_write(builder, data, transaction_id=9)  # where the data was before the resize

        (row,) = by_event(run_events(tmp_path, builder), "DATA_WRITE")

        assert row["lsn"] == lsn

    def test_a_write_of_the_same_length_leaves_the_attribute_as_it_was(self, tmp_path):
        builder = self.log()
        data = self.volume_with_a_descriptor(builder, resident=True)
        self.resize_descriptor(builder, UPDATE_RESIDENT, redo=b"\x01" * 8, undo=bytes(8))
        lsn = self.mapping_pairs_write(builder, data)

        (row,) = by_event(run_events(tmp_path, builder), "DATA_WRITE")

        assert row["lsn"] == lsn

    @pytest.mark.parametrize(
        ("resident", "operation"),
        [
            (False, UPDATE_RESIDENT),  # a resident value written into a non-resident attribute
            (True, UPDATE_MAPPING_PAIRS),  # runs written into a resident one
        ],
    )
    def test_a_resize_that_does_not_fit_the_attribute_stops_the_rebuild(self, tmp_path, resident, operation):
        builder = self.log()
        data = self.volume_with_a_descriptor(builder, resident=resident)
        self.resize_descriptor(builder, operation, redo=bytes(40), undo=bytes(8))
        for shift, transaction_id in ((0, 8), (0x18, 9), (0x20, 10)):
            self.mapping_pairs_write(builder, data + shift, transaction_id=transaction_id)

        assert by_event(run_events(tmp_path, builder), "DATA_WRITE") == []

    def test_the_collected_mft_is_taken_back_through_a_resize(self, tmp_path):
        """The $MFT holds the record after the descriptor grew; shrinking it back gives the layout of the earlier write."""
        builder = self.log()
        start_with_table(builder)
        name = file_name_attribute("a.bin", parent=ALICE)
        lsn = self.mapping_pairs_write(builder, self.first_attribute + len(name) + len(self.descriptor(resident=True)), transaction_id=6)
        grown = mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=bytes(40),
            undo=bytes(8),
            record_offset=self.first_attribute + len(name),
            attribute_offset=0x18,
        )
        descriptor = bytearray(data_attribute(resident_value=bytes(40)))
        descriptor[0:4] = struct.pack("<I", 0x50)
        tail = bytes(descriptor) + data_attribute()
        volume = {100: self.collected(5, "a.bin", parent=ALICE, directory=False, tail=tail, lsn=grown)}

        (row,) = by_event(run_events(tmp_path, builder, volume=volume), "DATA_WRITE")

        assert row["lsn"] == lsn

    def test_a_write_after_the_collected_mft_record_is_reached_by_replaying_forwards(self, tmp_path):
        """The $MFT copy shows the record at the LSN in its header; what the log wrote later is applied, not undone."""
        builder = self.log()
        copied = start_with_table(builder)
        dos = file_name_attribute("A~1.BIN", parent=ALICE, namespace=2)
        name = file_name_attribute("a.bin", parent=ALICE)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=dos, record_offset=self.first_attribute + len(name), transaction_id=7)
        forget(builder, 7)
        lsn = self.mapping_pairs_write(builder, self.first_attribute + len(name) + len(dos))
        volume = {100: self.collected(5, "a.bin", parent=ALICE, directory=False, tail=data_attribute(), lsn=copied)}

        (row,) = by_event(run_events(tmp_path, builder, volume=volume), "DATA_WRITE")

        assert row["lsn"] == lsn

    def test_a_resident_unnamed_data_write(self, tmp_path):
        builder = self.log()
        start_with_table(builder)
        image = self.record(100, 8, "tiny.txt", parent=ALICE, si=(T0, T0, T0, T0), data=b"hello world!")
        mft_record(builder, 100, INIT_FILE, NOOP, redo=image, transaction_id=1)
        forget(builder, 1)
        offset = self.first_attribute + 0x60 + len(file_name_attribute("tiny.txt", parent=ALICE))
        lsn = mft_record(
            builder,
            100,
            UPDATE_RESIDENT,
            UPDATE_RESIDENT,
            redo=b"HELLO",
            undo=b"hello",
            record_offset=offset,
            attribute_offset=0x18,
            transaction_id=6,
        )
        forget(builder, 6)

        (row,) = by_event(run_events(tmp_path, builder), "DATA_WRITE")

        assert row["lsn"] == lsn


class TestEventTime:
    """LFR-065: where an event's time comes from, and when it stays empty."""

    def build(self, before: int | None, after: int | None) -> tuple[LogBuilder, int]:
        builder = LogBuilder()
        start_with_table(builder)
        if before is not None:
            usn_write(builder, 7, 1, "x", before, transaction_id=1)
            forget(builder, 1)
        lsn = mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=ALICE, si=(T0, T0, T0, T0)), transaction_id=2)
        forget(builder, 2)
        if after is not None:
            usn_write(builder, 8, 1, "y", after, transaction_id=3)
            forget(builder, 3)
        return builder, lsn

    def test_without_a_usn_record_of_its_own_the_nearest_ones_around_the_lsn_bound_it(self, tmp_path):
        builder, _ = self.build(T0 + SECOND, T0 + 3 * SECOND)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        # The lower bound is the time: the event cannot precede what caused it.
        assert create["timestamp_source"] == "lsn_bracket"
        assert (create["timestamp"], create["timestamp_max"]) == (filetime_to_iso(T0 + SECOND), filetime_to_iso(T0 + 3 * SECOND))

    @pytest.mark.parametrize(("before", "after"), [(None, T0), (T0, None), (None, None)])
    def test_a_missing_bound_leaves_the_time_empty(self, tmp_path, before, after):
        builder, _ = self.build(before, after)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (create["timestamp"], create["timestamp_max"], create["timestamp_source"], create["timestamp_unix_ms"]) == (None, None, "none", None)

    def test_times_that_fall_as_the_lsn_rises_are_not_bridged(self, tmp_path):
        """A clock set back: an estimate between the two would hide it."""
        builder, _ = self.build(T0 + 100 * SECOND, T0)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert create["timestamp_source"] == "none"

    def test_a_bracket_of_exactly_an_hour_is_still_an_estimate(self, tmp_path):
        builder, _ = self.build(T0, T0 + 3600 * SECOND)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (create["timestamp_source"], create["timestamp"]) == ("lsn_bracket", filetime_to_iso(T0))

    def test_a_bracket_wider_than_an_hour_is_not_an_estimate_but_its_bounds_stay_in_the_details(self, tmp_path):
        builder, _ = self.build(T0, T0 + 3601 * SECOND)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (create["timestamp"], create["timestamp_max"], create["timestamp_source"]) == (None, None, "none")
        assert json.loads(create["details"]) == {"bracket_min": filetime_to_iso(T0), "bracket_max": filetime_to_iso(T0 + 3601 * SECOND)}

    def test_a_clock_set_back_leaves_no_details(self, tmp_path):
        builder, _ = self.build(T0 + 100 * SECOND, T0)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert json.loads(create["details"]) == {}

    def test_the_usn_record_of_the_files_own_transaction_wins_over_the_bracket(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 7, 1, "x", T0 + SECOND, transaction_id=1)
        forget(builder, 1)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=ALICE), transaction_id=2)
        usn_write(builder, 100, 8, "a.txt", T0 + 2 * SECOND, transaction_id=2)
        forget(builder, 2)
        usn_write(builder, 8, 1, "y", T0 + 9 * SECOND, transaction_id=3)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (create["timestamp_source"], create["timestamp"]) == ("usn_record", filetime_to_iso(T0 + 2 * SECOND))

    def test_a_usn_record_of_another_file_in_the_transaction_is_not_this_files_time(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=ALICE), transaction_id=2)
        usn_write(builder, 101, 1, "other.txt", T0 + 2 * SECOND, transaction_id=2)
        forget(builder, 2)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert create["timestamp_source"] == "none"


class TestPath:
    """LFR-066: paths come from the map of the live tree and the journal."""

    def test_a_parent_the_journal_recovers_gives_usn_rewind(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        # Entry 44 is a directory deleted after the $MFT was copied; only the journal names it.
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=(44, 2)), transaction_id=2)
        forget(builder, 2)
        journal = journal_image([usn_record(100, 44, 2, "Cache", parent=ALICE, directory=True)])

        (create,) = by_event(run_events(tmp_path, builder, journal=journal), "FILE_CREATE")

        assert (create["path"], create["path_source"]) == ("\\Users\\alice\\Cache\\a.txt", "usn_rewind")

    def test_an_unknown_parent_leaves_the_path_empty(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=(77, 1)), transaction_id=2)
        forget(builder, 2)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (create["file_name"], create["path"], create["path_source"]) == ("a.txt", None, "unresolved")


class TestRunner:
    """LFR-067: the runner around the assembly."""

    def test_a_transaction_that_never_ends_in_the_log_is_still_assembled(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=ALICE), transaction_id=2)

        (create,) = by_event(run_events(tmp_path, builder), "FILE_CREATE")

        assert (create["lsn"], create["lsn_last"]) == (lsn, lsn)

    def test_unique_key_allows_two_events_on_one_record(self, tmp_path):
        """(lsn, event) is the key: a record that changes the times and the attributes is two rows."""
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "a.txt", parent=ALICE, si=(T0, T0, T0, T0)), transaction_id=1)
        forget(builder, 1)
        redo = times(T0 + 9 * SECOND) + (0x21).to_bytes(4, "little")
        undo = times(T0 + 3 * SECOND) + (0x20).to_bytes(4, "little")
        lsn = si_write(builder, 100, start=0x30, redo=redo, undo=undo)
        forget(builder, 9)

        rows = [row for row in run_events(tmp_path, builder) if row["lsn"] == lsn]

        assert len(rows) == 2
        assert len({(row["lsn"], row["event"]) for row in rows}) == 2

    def test_a_missing_logfile_completes_with_no_rows(self, tmp_path):
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(mft_image(DIRECTORIES))
        context = RunContext(
            host_id="h",
            artifact_id="a",
            artifact_type=ArtifactType.NTFS_METADATA_DIR,
            capability="logfile_transactions",
            output_dir=tmp_path / "out",
            export_normalized_json=False,
        )

        database = LogFileEventsRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)

        conn = sqlite3.connect(database)
        assert conn.execute("SELECT count(*) FROM records").fetchone() == (0,)
        assert any(warning.startswith("W_INPUT_OPTIONAL_FILE_MISSING") for warning in context.warnings)
