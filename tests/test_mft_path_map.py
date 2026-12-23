# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The in-house path map: ``$MFT`` directories, ``$J`` records and the shared UsnJrnl Rewind map.

docs/design/14-quality-and-ops.md 14.10, LFR-040 to LFR-049. Images come from ``tests/synthetic_mft.py``.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

import pytest

from atoami.runners.disk.mft_reader import LiveDirectory, mft_record_size, read_directories
from atoami.runners.disk.usn_record import iter_journal_records, parse_usn_record
from atoami.runners.disk.usn_rewind import (
    DirectoryMap,
    JournalDirectory,
    build_directory_map,
    collect_journal_directories,
    read_journal_directories,
)
from tests.synthetic_mft import RECORD_SIZE, journal_image, mft_image, mft_record, usn_record

if TYPE_CHECKING:
    from pathlib import Path


def live(entry: int, sequence: int, parent_entry: int, parent_sequence: int, name: str, *, in_use: bool = True) -> LiveDirectory:
    return LiveDirectory(entry, sequence, parent_entry, parent_sequence, name, in_use)


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


#: root (5), Users (40), alice (41) under Users, a deleted directory (42) that was alice's Temp.
VOLUME = {
    5: mft_record(5, ".", parent=(5, 5)),
    40: mft_record(3, "Users"),
    41: mft_record(7, "alice", parent=(40, 3)),
    42: mft_record(9, "Temp", parent=(41, 7), in_use=False),  # released: the record already carries the next sequence number
    50: mft_record(2, "notes.txt", parent=(41, 7), directory=False),
}


class TestMftDirectories:
    """LFR-040: directories out of a ``$MFT``, record by record."""

    def test_the_record_size_is_read_from_the_mft_itself(self, tmp_path):
        assert mft_record_size(write(tmp_path, "$MFT", mft_image(VOLUME))) == RECORD_SIZE

    def test_a_file_that_is_not_an_mft_has_no_record_size(self, tmp_path):
        assert mft_record_size(write(tmp_path, "$MFT", b"\0" * 4096)) is None

    def test_directories_are_listed_with_name_parent_and_state(self, tmp_path):
        result = read_directories(write(tmp_path, "$MFT", mft_image(VOLUME)), RECORD_SIZE)

        assert sorted(result.directories) == [
            live(5, 5, 5, 5, ".", in_use=True),
            live(40, 3, 5, 5, "Users", in_use=True),
            live(41, 7, 40, 3, "alice", in_use=True),
            live(42, 9, 41, 7, "Temp", in_use=False),
        ]
        assert (result.unreadable, result.unnamed) == (0, 0)

    def test_files_are_not_listed(self, tmp_path):
        result = read_directories(write(tmp_path, "$MFT", mft_image(VOLUME)), RECORD_SIZE)

        assert 50 not in {directory.entry for directory in result.directories}

    def test_a_win32_name_is_preferred_over_the_dos_name(self, tmp_path):
        image = mft_image({40: mft_record(3, ("PROGRA~1", 2), ("Program Files", 1))})

        (directory,) = [d for d in read_directories(write(tmp_path, "$MFT", image), RECORD_SIZE).directories if d.entry == 40]

        assert directory.name == "Program Files"

    def test_an_extension_record_with_no_base_sequence_is_not_a_wildcard(self, tmp_path):
        image = mft_image({40: mft_record(3), 41: mft_record(1, "old-extension", directory=False, base=(40, 0))})

        result = read_directories(write(tmp_path, "$MFT", image), RECORD_SIZE)

        assert result.unnamed == 1
        assert 40 not in {directory.entry for directory in result.directories}

    def test_a_name_in_an_extension_record_reaches_its_base(self, tmp_path):
        """A base record whose attributes overflowed has its $FILE_NAME in an extension record that names the base."""
        image = mft_image(
            {
                40: mft_record(3),  # no $FILE_NAME of its own
                41: mft_record(1, "overflow-name", parent=(5, 5), directory=False, base=(40, 3)),
                42: mft_record(1, "stale-name", parent=(5, 5), directory=False, base=(40, 2)),  # an extension of an older generation
            },
        )

        (directory,) = [d for d in read_directories(write(tmp_path, "$MFT", image), RECORD_SIZE).directories if d.entry == 40]

        assert directory.name == "overflow-name"

    def test_a_directory_with_no_name_anywhere_is_counted_not_listed(self, tmp_path):
        image = mft_image({40: mft_record(3)})

        result = read_directories(write(tmp_path, "$MFT", image), RECORD_SIZE)

        assert 40 not in {directory.entry for directory in result.directories}
        assert result.unnamed == 1

    def test_a_record_whose_update_sequence_does_not_match_is_skipped_and_counted(self, tmp_path):
        image = mft_image({40: mft_record(3, "Users", broken_usa=True), 41: mft_record(7, "alice", parent=(40, 3))})

        result = read_directories(write(tmp_path, "$MFT", image), RECORD_SIZE)

        assert [directory.entry for directory in result.directories if directory.entry == 40] == []
        assert result.unreadable == 1

    def test_a_name_that_crosses_a_sector_end_is_read_after_the_fixup(self, tmp_path):
        long_name = "x" * 200  # the $FILE_NAME attribute runs over the first sector end (offset 510)
        image = mft_image({40: mft_record(3, long_name)})

        (directory,) = [d for d in read_directories(write(tmp_path, "$MFT", image), RECORD_SIZE).directories if d.entry == 40]

        assert directory.name == long_name


class TestSeedFromTree:
    """LFR-041: the live part of the map is built by walking parents, matching sequence numbers."""

    def directories(self, tmp_path: Path) -> list[LiveDirectory]:
        return read_directories(write(tmp_path, "$MFT", mft_image(VOLUME)), RECORD_SIZE).directories

    def test_paths_are_walked_up_to_the_root(self, tmp_path):
        directory_map = DirectoryMap()

        added = directory_map.seed_from_tree(self.directories(tmp_path))

        assert directory_map.resolve(41, 7, "notes.txt") == "\\Users\\alice\\notes.txt"
        assert directory_map.resolve(5, 5, "pagefile.sys") == "\\pagefile.sys"
        # The root is the volume root, not a directory named ".".
        assert directory_map.resolve(5, 5, "") == "\\"
        assert added == 3  # Users, alice, Temp; the root was there from the start

    def test_a_released_directory_is_known_by_the_sequence_it_had_while_alive(self, tmp_path):
        directory_map = DirectoryMap()
        directory_map.seed_from_tree(self.directories(tmp_path))

        # Files created under Temp referred to (42, 8); the record now says 9.
        assert directory_map.resolve(42, 8, "a.tmp") == "\\Users\\alice\\Temp\\a.tmp"
        assert directory_map.resolve(42, 9, "a.tmp") is None

    def test_a_parent_whose_entry_was_reused_is_not_followed(self):
        directories = [
            live(41, 7, 40, 3, "alice", in_use=True),
            live(40, 4, 5, 5, "Other", in_use=True),
        ]  # 41 recorded (40, 3); 40 is now generation 4
        directory_map = DirectoryMap()

        directory_map.seed_from_tree(directories)

        assert directory_map.resolve(41, 7, "x") is None
        assert directory_map.resolve(40, 4, "x") == "\\Other\\x"

    def test_a_parent_loop_resolves_to_nothing_instead_of_hanging(self):
        directory_map = DirectoryMap()

        directory_map.seed_from_tree([live(40, 1, 41, 1, "a", in_use=True), live(41, 1, 40, 1, "b", in_use=True)])

        assert directory_map.resolve(40, 1, "x") is None


class TestJournal:
    """LFR-042: the collected ``$J``."""

    def test_v2_and_v3_records_are_decoded_and_v4_is_not_used(self, tmp_path):
        image = journal_image(
            [
                usn_record(100, 41, 7, "alice", parent=(40, 3), directory=True),
                usn_record(200, 50, 2, "notes.txt", parent=(41, 7), version=3),
                usn_record(300, 50, 2, "", parent=(41, 7), version=4),
                usn_record(400, 51, 1, "tail.log", parent=(41, 7)),
            ],
        )

        records = list(iter_journal_records(write(tmp_path, "$J", image)))

        assert [(r.usn, r.entry, r.sequence, r.parent_entry, r.parent_sequence, r.name, r.version, r.is_directory) for r in records] == [
            (100, 41, 7, 40, 3, "alice", 2, True),
            (200, 50, 2, 41, 7, "notes.txt", 3, False),
            (400, 51, 1, 41, 7, "tail.log", 2, False),
        ]

    def test_a_sparse_head_and_block_padding_are_stepped_over(self, tmp_path):
        image = journal_image([usn_record(5_000_000, 41, 7, "alice", parent=(40, 3), directory=True)], sparse_head=3 << 20)

        assert [r.usn for r in iter_journal_records(write(tmp_path, "$J", image))] == [5_000_000]

    def test_a_record_cut_by_a_read_block_is_read_whole(self, tmp_path):
        """Reads are made in 1 MiB blocks; a record that straddles one must not be lost."""
        records = [usn_record(100 + index * 120, 100 + index, 1, f"file-{index:05d}.txt", parent=(5, 5)) for index in range(20_000)]
        path = write(tmp_path, "$J", b"".join(records))  # packed, so records cross the block boundary

        decoded = list(iter_journal_records(path))

        assert [r.usn for r in decoded] == [100 + index * 120 for index in range(20_000)]

    def test_a_damaged_record_does_not_hide_the_ones_after_it(self, tmp_path):
        damaged = bytearray(usn_record(200, 42, 1, "bad.txt"))
        damaged[4:6] = (55614).to_bytes(2, "little")  # a major version that does not exist
        image = journal_image([usn_record(100, 41, 7, "alice"), bytes(damaged), usn_record(300, 43, 1, "after.txt")])

        assert [r.usn for r in iter_journal_records(write(tmp_path, "$J", image))] == [100, 300]

    @pytest.mark.parametrize("length", [64, 72])
    def test_a_v3_header_cut_short_is_refused_not_an_error(self, tmp_path, length):
        """A declared length that cannot hold the fixed V3 header must not stop the reader."""
        fake = struct.pack("<IHH", length, 3, 0).ljust(length, b"\0")
        image = journal_image([usn_record(100, 41, 7, "alice"), fake, usn_record(300, 43, 1, "after.txt")])

        assert parse_usn_record(fake, 0) is None
        assert [r.usn for r in iter_journal_records(write(tmp_path, "$J", image))] == [100, 300]

    @pytest.mark.parametrize("version", [2, 3])
    def test_a_record_that_is_not_one_is_refused(self, version):
        garbage = bytearray(usn_record(1, 1, 1, "a", version=version))
        garbage[8:16] = b"\xff" * 8
        assert parse_usn_record(bytes(garbage), 0) is not None  # references can be anything
        garbage[0:4] = (32).to_bytes(4, "little")  # too short for a record
        assert parse_usn_record(bytes(garbage), 0) is None

    def test_only_directory_records_are_kept_for_the_rewind(self, tmp_path):
        image = journal_image([usn_record(100, 41, 7, "alice", parent=(40, 3), directory=True), usn_record(200, 50, 2, "notes.txt", parent=(41, 7))])

        assert read_journal_directories(write(tmp_path, "$J", image)) == [JournalDirectory(100, 41, 7, 40, 3, "alice")]


@pytest.mark.parametrize("record_size", [1024, 4096], ids=["1KiB", "4KiB"])
class TestRecordSizes:
    """LFR-045: a 4 KiB FILE record (first attribute at 0x48, a nine-entry fixup) reads as a 1 KiB one does."""

    @staticmethod
    def volume(record_size: int) -> dict[int, bytes]:
        return {
            5: mft_record(5, ".", parent=(5, 5), record_size=record_size),
            40: mft_record(3, "Users", record_size=record_size),
            41: mft_record(7, "alice", parent=(40, 3), record_size=record_size),
            42: mft_record(9, "Temp", parent=(41, 7), in_use=False, record_size=record_size),
            50: mft_record(2, "notes.txt", parent=(41, 7), directory=False, record_size=record_size),
        }

    def image(self, record_size: int, records: dict[int, bytes] | None = None) -> bytes:
        return mft_image(self.volume(record_size) if records is None else records, record_size=record_size)

    def test_the_record_size_is_read_from_the_mft_itself(self, tmp_path, record_size):
        assert mft_record_size(write(tmp_path, "$MFT", self.image(record_size))) == record_size

    def test_directories_are_those_a_1_kib_mft_gives(self, tmp_path, record_size):
        result = read_directories(write(tmp_path, "$MFT", self.image(record_size)), record_size)

        assert sorted(result.directories) == sorted(read_directories(write(tmp_path, "one-kib", mft_image(VOLUME)), RECORD_SIZE).directories)
        assert (result.unreadable, result.unnamed) == (0, 0)

    def test_a_record_whose_update_sequence_does_not_match_is_skipped_and_counted(self, tmp_path, record_size):
        records = {40: mft_record(3, "Users", broken_usa=True, record_size=record_size), 5: self.volume(record_size)[5]}

        result = read_directories(write(tmp_path, "$MFT", self.image(record_size, records)), record_size)

        assert [directory.entry for directory in result.directories] == [5]
        assert result.unreadable == 1

    def test_the_live_tree_resolves_paths(self, tmp_path, record_size):
        directories = read_directories(write(tmp_path, "$MFT", self.image(record_size)), record_size).directories
        directory_map = DirectoryMap()

        directory_map.seed_from_tree(directories)

        assert directory_map.resolve(41, 7, "notes.txt") == "\\Users\\alice\\notes.txt"

    def test_a_directory_deleted_after_the_mft_copy_is_learned_from_the_journal(self, tmp_path, record_size):
        volume = self.volume(record_size)
        mft = write(tmp_path, "$MFT", self.image(record_size, {5: volume[5], 40: volume[40], 41: volume[41]}))
        journal = write(
            tmp_path,
            "$J",
            journal_image([usn_record(100, 44, 2, "Cache", parent=(41, 7), directory=True), usn_record(200, 45, 1, "chunk.bin", parent=(44, 2))]),
        )

        directory_map = build_directory_map(mft, journal)

        assert directory_map is not None
        assert directory_map.resolve(44, 2, "chunk.bin") == "\\Users\\alice\\Cache\\chunk.bin"


class TestFourKibFixup:
    """LFR-045: a 4 KiB record has eight sector ends to undo, which a 1 KiB record cannot hold names across."""

    def test_a_name_that_crosses_a_late_sector_end_is_read_after_the_fixup(self, tmp_path):
        """Three long DOS names put the Win32 name across the end of the fourth sector (0x7FE)."""
        fillers = [(letter * 255, 2) for letter in "abc"]
        name = "Program Files (x86) " * 3  # 60 characters: the attribute runs from 0x750 to 0x828
        image = mft_image({40: mft_record(3, *fillers, (name, 1), record_size=4096)}, record_size=4096)

        (directory,) = [d for d in read_directories(write(tmp_path, "$MFT", image), 4096).directories if d.entry == 40]

        assert directory.name == name


class TestBuildDirectoryMap:
    """LFR-043: the map built from the files, and its agreement with the one built from MFTECmd rows."""

    def test_a_directory_deleted_after_the_mft_copy_is_learned_from_the_journal(self, tmp_path):
        mft = write(tmp_path, "$MFT", mft_image({5: VOLUME[5], 40: VOLUME[40], 41: VOLUME[41]}))
        journal = write(
            tmp_path,
            "$J",
            journal_image(
                [
                    usn_record(100, 44, 2, "Cache", parent=(41, 7), directory=True),  # gone from the $MFT: the entry was reused
                    usn_record(200, 45, 1, "chunk.bin", parent=(44, 2)),
                ],
            ),
        )

        directory_map = build_directory_map(mft, journal)

        assert directory_map is not None
        assert directory_map.resolve(44, 2, "chunk.bin") == "\\Users\\alice\\Cache\\chunk.bin"

    def test_a_child_the_mft_alone_holds_joins_once_the_journal_names_its_deleted_parent(self, tmp_path):
        """The parent (entry 40) was deleted and its entry reused; the child (41) only survives in the $MFT."""
        volume = {
            5: VOLUME[5],
            40: mft_record(9, "Reused", parent=(5, 5)),  # a different directory now owns entry 40
            41: mft_record(8, "Child", parent=(40, 3), in_use=False),  # released, so keyed as (41, 7)
        }
        mft = write(tmp_path, "$MFT", mft_image(volume))
        journal = write(tmp_path, "$J", journal_image([usn_record(100, 40, 3, "Parent", parent=(5, 5), directory=True)]))

        directory_map = build_directory_map(mft, journal)

        assert directory_map is not None
        assert directory_map.resolve(40, 3, "x") == "\\Parent\\x"
        assert directory_map.resolve(41, 7, "x") == "\\Parent\\Child\\x"

    def test_without_a_journal_only_the_live_tree_is_known(self, tmp_path):
        directory_map = build_directory_map(write(tmp_path, "$MFT", mft_image(VOLUME)), None)

        assert directory_map is not None
        assert directory_map.resolve(41, 7, "a") == "\\Users\\alice\\a"

    def test_a_file_that_is_not_an_mft_gives_no_map(self, tmp_path):
        assert build_directory_map(write(tmp_path, "$MFT", b"\0" * 8192), None) is None

    def test_it_agrees_with_the_map_built_from_mftecmd_rows(self, tmp_path):
        """The same volume described to MFTECmd gives the same directory paths (docs/design/10-normalized-schema.md 10.6)."""
        rows = [
            {"EntryNumber": 40, "SequenceNumber": 3, "IsDirectory": True, "IsAds": False, "FileName": "Users", "ParentPath": "."},
            {"EntryNumber": 41, "SequenceNumber": 7, "IsDirectory": True, "IsAds": False, "FileName": "alice", "ParentPath": ".\\Users"},
            {"EntryNumber": 50, "SequenceNumber": 2, "IsDirectory": False, "IsAds": False, "FileName": "notes.txt", "ParentPath": ".\\Users\\alice"},
        ]
        journal = [
            {
                "UpdateSequenceNumber": 100,
                "EntryNumber": 44,
                "SequenceNumber": 2,
                "ParentEntryNumber": 41,
                "ParentSequenceNumber": 7,
                "Name": "Cache",
                "FileAttributes": "Directory",
            },
        ]
        reference = DirectoryMap()
        reference.seed_from_mft(rows)
        reference.learn_from_journal(collect_journal_directories(journal))

        volume = {5: VOLUME[5], 40: VOLUME[40], 41: VOLUME[41], 50: VOLUME[50]}
        ours = build_directory_map(
            write(tmp_path, "$MFT", mft_image(volume)),
            write(tmp_path, "$J", journal_image([usn_record(100, 44, 2, "Cache", parent=(41, 7), directory=True)])),
        )

        assert ours is not None
        for parent in [(5, 5), (40, 3), (41, 7), (44, 2)]:
            assert ours.resolve(*parent, "x") == reference.resolve(*parent, "x")


class TestRewindInputsStayCompatible:
    """LFR-044: the MFTECmd-side adapters keep their shape (their runners' output is pinned by test_ntfs_runners)."""

    def test_journal_directory_is_still_the_plain_tuple_the_rewind_took(self):
        assert JournalDirectory(1, 2, 3, 4, 5, "n") == (1, 2, 3, 4, 5, "n")
        assert collect_journal_directories([]) == []
