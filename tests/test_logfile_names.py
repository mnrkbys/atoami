# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The name of a file at the LSN of an event that carries no ``$FILE_NAME`` (docs/design/14-quality-and-ops.md 14.10, LFR-078).

An event before the rename or the deletion of a file takes the name that operation takes away, which the log shows
only later; the whole log is read first, so the order the transactions are assembled in does not matter.
"""

from __future__ import annotations

from tests.synthetic_logfile import (
    CREATE_ATTR,
    DEALLOC_FILE,
    DELETE_ATTR,
    DELETE_INDEX_ALLOC,
    DIR_INDEX,
    INIT_FILE,
    NAMES_DUMP,
    NOOP,
    OAT_DUMP,
    STREAM_J,
    LogBuilder,
    attribute_names,
    data_attribute,
    file_name_attribute,
    file_record,
    index_entry,
    mft_record,
    oat_dump,
    oat_entry,
    oat_offset,
    start_with_table,
)
from tests.test_logfile_attribute_events import attribute, ea_value, extension_image
from tests.test_logfile_events import ALICE, T0, by_event, forget, run_events

ADD_INDEX_ALLOC = 0x0E


def nameless_file(builder: LogBuilder, *, sequence: int = 8, entry: int = 100) -> None:
    """A file whose creation image carries no ``$FILE_NAME``, so nothing earlier in the log names it."""
    mft_record(builder, entry, INIT_FILE, NOOP, redo=file_record(entry, sequence, si=(T0, T0, T0, T0)), transaction_id=1)
    forget(builder, 1)


def touch(builder: LogBuilder, *, tid: int = 7, entry: int = 100) -> int:
    """An event that needs the file's name: an attribute made on it."""
    lsn = mft_record(builder, entry, CREATE_ATTR, DELETE_ATTR, redo=attribute(0xE0, ea_value("user.note")), transaction_id=tid)
    forget(builder, tid)
    return lsn


def rename(builder: LogBuilder, old: str, new: str, *, tid: int = 8) -> None:
    mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute(old, parent=ALICE), transaction_id=tid)
    mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute(new, parent=ALICE), transaction_id=tid)
    forget(builder, tid)


def named(tmp_path, builder: LogBuilder) -> list[tuple[str | None, str | None]]:
    return [(row["file_name"], row["path"]) for row in by_event(run_events(tmp_path, builder), "EA_CREATE")]


class TestNameBeforeRemoval:
    """LFR-078."""

    def test_an_event_before_a_rename_takes_the_name_the_rename_drops(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        nameless_file(builder)
        touch(builder)
        rename(builder, "old.txt", "new.txt")

        assert named(tmp_path, builder) == [("old.txt", "\\Users\\alice\\old.txt")]

    def test_an_event_before_a_deletion_takes_the_name_of_the_index_entry_removed(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        nameless_file(builder)
        touch(builder)
        builder.update(
            DELETE_INDEX_ALLOC, ADD_INDEX_ALLOC, undo=index_entry((100, 8), "gone.txt", parent=ALICE), target_attribute=DIR_INDEX, transaction_id=8
        )
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 8)[:0x30], transaction_id=8)
        forget(builder, 8)

        assert named(tmp_path, builder) == [("gone.txt", "\\Users\\alice\\gone.txt")]

    def test_a_hard_link_removed_later_names_the_file_before_it(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        nameless_file(builder)
        touch(builder)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("link.txt", parent=ALICE), transaction_id=8)
        forget(builder, 8)

        assert named(tmp_path, builder) == [("link.txt", "\\Users\\alice\\link.txt")]

    def test_the_first_removal_counts_not_a_later_one(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        nameless_file(builder)
        touch(builder)
        rename(builder, "first.txt", "second.txt", tid=8)
        rename(builder, "second.txt", "third.txt", tid=9)

        assert named(tmp_path, builder) == [("first.txt", "\\Users\\alice\\first.txt")]

    def test_a_name_made_before_the_removal_means_the_removed_name_is_not_the_one_at_the_lsn(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        nameless_file(builder)
        touch(builder)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("made.txt", parent=ALICE), transaction_id=8)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("old.txt", parent=ALICE), transaction_id=8)
        forget(builder, 8)

        (name, _path) = named(tmp_path, builder)[0]

        assert name != "old.txt"

    def test_a_dos_name_removed_alone_names_nothing(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        nameless_file(builder)
        touch(builder)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("OLD~1.TXT", parent=ALICE, namespace=2), transaction_id=8)
        forget(builder, 8)

        assert named(tmp_path, builder) == [(None, None)]

    def test_a_removal_of_another_generation_is_not_this_files(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        nameless_file(builder)
        touch(builder)
        # Generation 8 is released, generation 9 takes the entry and drops a name.
        mft_record(builder, 100, DEALLOC_FILE, INIT_FILE, undo=file_record(100, 8)[:0x18], transaction_id=8)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 9, si=(T0, T0, T0, T0)), transaction_id=8)
        forget(builder, 8)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("later.txt", parent=ALICE), transaction_id=9)
        forget(builder, 9)

        assert named(tmp_path, builder) == [(None, None)]

    def test_a_name_in_the_log_before_the_event_is_preferred_to_one_removed_after_it(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        mft_record(builder, 100, INIT_FILE, NOOP, redo=file_record(100, 8, "current.txt", parent=ALICE, si=(T0, T0, T0, T0)), transaction_id=1)
        forget(builder, 1)
        touch(builder)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("other.txt", parent=ALICE), transaction_id=8)
        forget(builder, 8)

        assert named(tmp_path, builder)[0][0] == "current.txt"

    def test_the_name_also_confirms_ntfs_own_stream_before_the_rename(self, tmp_path):
        """``$J`` made while the file was ``$UsnJrnl`` under ``$Extend``, renamed afterwards: it is NTFS's own stream."""
        builder = LogBuilder()
        start_with_table(builder)
        nameless_file(builder)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=data_attribute(name="$J", resident_value=b"x"), transaction_id=7)
        forget(builder, 7)
        mft_record(builder, 100, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("$UsnJrnl", parent=(11, 11)), transaction_id=8)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("moved.bin", parent=ALICE), transaction_id=8)
        forget(builder, 8)

        assert by_event(run_events(tmp_path, builder), "STREAM_CREATE") == []

    def test_a_removal_from_another_index_is_not_a_name_of_the_file(self, tmp_path):
        """A key shaped like a ``$FILE_NAME`` in ``$SII`` is not evidence; only the removal from the directory's ``$I30`` is."""
        builder = LogBuilder()
        builder.update(NAMES_DUMP, NOOP, redo=attribute_names({DIR_INDEX: "$I30", STREAM_J: "$J", oat_offset(3): "$SII"}))
        slots = [oat_entry(0x80, 0, 1), oat_entry(0xA0, 5, 5), oat_entry(0x80, 11, 1), oat_entry(0xA0, 9, 9)]
        builder.update(OAT_DUMP, NOOP, redo=oat_dump(slots))
        nameless_file(builder)
        touch(builder)
        builder.update(
            DELETE_INDEX_ALLOC,
            ADD_INDEX_ALLOC,
            undo=index_entry((100, 8), "foreign.txt", parent=ALICE),
            target_attribute=oat_offset(3),
            transaction_id=8,
        )
        forget(builder, 8)
        builder.update(
            DELETE_INDEX_ALLOC, ADD_INDEX_ALLOC, undo=index_entry((100, 8), "real.txt", parent=ALICE), target_attribute=DIR_INDEX, transaction_id=9
        )
        forget(builder, 9)

        assert named(tmp_path, builder) == [("real.txt", "\\Users\\alice\\real.txt")]


class TestNameInAnExtensionRecord:
    """LFR-078: a name dropped or made in an extension record is a name of its base file."""

    def extended(self, builder: LogBuilder) -> None:
        nameless_file(builder)
        mft_record(builder, 102, INIT_FILE, NOOP, redo=extension_image(102, 5, (100, 8), data_attribute()), transaction_id=2)
        forget(builder, 2)

    def test_a_name_dropped_in_the_extension_names_the_base_file_before(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.extended(builder)
        touch(builder)
        mft_record(builder, 102, DELETE_ATTR, CREATE_ATTR, undo=file_name_attribute("old-in-extension.txt", parent=ALICE), transaction_id=8)
        forget(builder, 8)

        assert named(tmp_path, builder) == [("old-in-extension.txt", "\\Users\\alice\\old-in-extension.txt")]

    def test_a_name_made_in_the_extension_is_a_barrier_for_the_base_file(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        self.extended(builder)
        mft_record(builder, 100, CREATE_ATTR, DELETE_ATTR, redo=data_attribute(name="$J", resident_value=b"x"), transaction_id=7)
        forget(builder, 7)
        mft_record(builder, 102, CREATE_ATTR, DELETE_ATTR, redo=file_name_attribute("$UsnJrnl", parent=(11, 11)), transaction_id=8)
        forget(builder, 8)
        builder.update(
            DELETE_INDEX_ALLOC, ADD_INDEX_ALLOC, undo=index_entry((100, 8), "$UsnJrnl", parent=(11, 11)), target_attribute=DIR_INDEX, transaction_id=9
        )
        forget(builder, 9)

        rows = run_events(tmp_path, builder)

        assert [row["stream_name"] for row in by_event(rows, "STREAM_CREATE")] == ["$J"]
