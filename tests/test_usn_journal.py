# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The collected ``$J`` read in-process (docs/design/14-quality-and-ops.md 14.13, USN-001 to USN-030).

The journal is synthetic (``tests/synthetic_mft.py``): records are written in the raw ``USN_RECORD_V2`` / ``V3`` / ``V4``
layout without calling the reader under test, and the volume behind it is the small synthetic ``$MFT`` tree.
The real range-tracking volume of USN-041 is checked in ``tests/test_usn_v4_volume.py``.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import RunContext
from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso
from atoami.runners.disk.usn_journal import (
    ATTRIBUTE_NAMES,
    REASON_NAMES,
    SOURCE_INFO_NAMES,
    W_USN_PARENT_PATH_UNRESOLVED,
    UsnJournalRunner,
    attribute_text,
    reason_text,
    source_info_text,
    usn_action,
    usn_row,
)
from atoami.runners.disk.usn_record import UsnRangeRecord, iter_journal_records, iter_journal_records_and_ranges, parse_usn_record
from atoami.vocabulary import ArtifactType
from tests.synthetic_logfile import FILETIME_2026
from tests.synthetic_mft import journal_image, mft_image, usn_record
from tests.synthetic_mft import mft_record as fs_record

if TYPE_CHECKING:
    from pathlib import Path

T0 = FILETIME_2026
ALICE = (41, 7)
CLOSE = 0x80000000
FILE_CREATE = 0x100
FILE_DELETE = 0x200
RENAME_OLD = 0x1000
DIRECTORIES = {
    5: fs_record(5, ".", parent=(5, 5)),
    40: fs_record(3, "Users"),
    41: fs_record(7, "alice", parent=(40, 3)),
}


def read_database(path: Path) -> list[dict]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY usn")]
    finally:
        conn.close()


def make_context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="ntfs_metadata_dir-001",
        artifact_type=ArtifactType.NTFS_METADATA_DIR,
        capability="usn_journal",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def run_runner(tmp_path: Path, journal: bytes | None, *, mft: bool = True, return_context: bool = False):
    artifact = tmp_path / "ntfs"
    artifact.mkdir(exist_ok=True)
    if journal is not None:
        (artifact / "$J").write_bytes(journal)
    if mft:
        (artifact / "$MFT").write_bytes(mft_image(DIRECTORIES))
    context = make_context(tmp_path)
    database = UsnJournalRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)
    rows = read_database(database)
    return (rows, context) if return_context else rows


def write_journal(tmp_path: Path, image: bytes) -> Path:
    path = tmp_path / "$J"
    path.write_bytes(image)
    return path


def kind(record: object) -> str:
    return "V4" if isinstance(record, UsnRangeRecord) else f"V{record.version}"


class TestReading:
    """USN-001: V2, V3 and V4 in file order, and nothing lost around padding, damage, or a block cut."""

    def test_records_are_read_in_file_order_with_their_positions_in_the_file(self, tmp_path):
        first = usn_record(100, 100, 1, "first.txt")
        v4 = usn_record(150, 200, 1, "", version=4)
        second = usn_record(200, 200, 1, "second.bin", version=3)
        head = 0x8000  # the sparse head a collected $J may begin with

        records = list(iter_journal_records_and_ranges(write_journal(tmp_path, journal_image([first, v4, second], sparse_head=head))))

        assert [(record.usn, kind(record), record.offset) for record in records] == [
            (100, "V2", head),
            (150, "V4", head + len(first)),
            (200, "V3", head + len(first) + len(v4)),
        ]

    def test_the_path_map_input_leaves_v4_out(self, tmp_path):
        image = journal_image([usn_record(100, 100, 1, "a.txt"), usn_record(150, 100, 1, "", version=4), usn_record(200, 100, 1, "a.txt")])

        assert [record.usn for record in iter_journal_records(write_journal(tmp_path, image))] == [100, 200]

    def test_the_reader_does_not_lose_the_records_after_a_broken_one(self, tmp_path):
        first = usn_record(100, 100, 1, "a.txt")
        junk = b"\xad" * 64  # a length that is not a multiple of 8: no record starts here
        second = usn_record(200, 200, 1, "b.txt")

        records = list(iter_journal_records(write_journal(tmp_path, journal_image([first, junk, second]))))

        assert [(record.usn, record.offset) for record in records] == [(100, 0), (200, len(first) + len(junk))]

    def test_a_record_cut_by_the_reader_block_is_still_read(self, tmp_path):
        block = 1 << 20
        boundary = usn_record(300, 300, 1, "boundary-file.bin")
        image = b"\0" * (block - 40) + boundary + b"\0" * 4096

        (record,) = list(iter_journal_records(write_journal(tmp_path, image)))

        assert (record.usn, record.name, record.offset) == (300, "boundary-file.bin", block - 40)

    def test_a_long_v4_cut_by_the_reader_block_is_still_read(self, tmp_path):
        block = 1 << 20
        extents = tuple((index << 20, 16384) for index in range(252))  # 64 + 252 * 16 = 4096: the longest a V4 can be
        boundary = usn_record(300, 300, 1, "", version=4, extents=extents)
        image = b"\0" * (block - 2048) + boundary + b"\0" * 4096

        (record,) = list(iter_journal_records_and_ranges(write_journal(tmp_path, image)))

        assert (record.usn, len(record.extents), record.offset) == (300, 252, block - 2048)


def v4_bytes(*, count: int = 1, extent_size: int = 16, length: int | None = None) -> bytes:
    """A V4 record whose header can disagree with its extents."""
    raw = bytearray(usn_record(150, 100, 1, "", version=4, extents=tuple((index * 32768, 16384) for index in range(count))))
    raw[0:4] = (len(raw) if length is None else length).to_bytes(4, "little")
    raw[60:62] = count.to_bytes(2, "little")
    raw[62:64] = extent_size.to_bytes(2, "little")
    return bytes(raw.ljust(len(raw) if length is None else length, b"\0"))


class TestV4Shape:
    """USN-002: only a record of version 4.0 with 16-byte extents and a length that matches them is a V4."""

    @pytest.mark.parametrize("count", [1, 3, 210])
    def test_a_well_formed_v4_is_read_whatever_its_length(self, count):
        parsed = parse_usn_record(v4_bytes(count=count), 0)

        assert parsed is not None
        record, length = parsed
        assert (length, len(record.extents)) == (64 + 16 * count, count)
        assert record.extents[-1] == ((count - 1) * 32768, 16384)

    @pytest.mark.parametrize(
        "raw",
        [
            pytest.param(v4_bytes(extent_size=24), id="extent-size-24"),
            pytest.param(v4_bytes(count=0, length=80), id="no-extents"),
            pytest.param(v4_bytes(count=2, length=88), id="length-too-short-for-the-extents"),
            pytest.param(v4_bytes(count=1, length=96), id="length-longer-than-the-extents"),
            pytest.param(v4_bytes(count=253), id="longer-than-4-KiB"),
        ],
    )
    def test_a_v4_that_does_not_match_its_extents_is_not_a_record_and_the_next_one_survives(self, tmp_path, raw):
        image = raw + usn_record(200, 100, 1, "after.txt")

        assert parse_usn_record(raw, 0) is None
        assert [record.usn for record in iter_journal_records_and_ranges(write_journal(tmp_path, image))] == [200]


class TestVocabulary:
    """USN-010: every table bit named, unnamed bits as one trailing 8-digit hex, 0 as null."""

    @pytest.mark.parametrize(("bit", "name"), sorted(REASON_NAMES.items()))
    def test_every_reason_bit_has_its_name(self, bit, name):
        assert reason_text(bit) == name

    @pytest.mark.parametrize(("bit", "name"), sorted(ATTRIBUTE_NAMES.items()))
    def test_every_attribute_bit_has_its_name(self, bit, name):
        assert attribute_text(bit) == name

    @pytest.mark.parametrize(("bit", "name"), sorted(SOURCE_INFO_NAMES.items()))
    def test_every_source_info_bit_has_its_name(self, bit, name):
        assert source_info_text(bit) == name

    @pytest.mark.parametrize(
        ("value", "text"),
        [
            (0x2 | FILE_CREATE, "DataExtend|FileCreate"),
            (0x400000 | 0x1000000, "TransactedChange|DesiredStorageClassChange"),
            (CLOSE | 0x8, "Close|0x00000008"),
            (0x8, "0x00000008"),
            (0, None),
        ],
    )
    def test_reasons(self, value, text):
        assert reason_text(value) == text

    @pytest.mark.parametrize(
        ("value", "text"),
        [
            (0x6 | 0x20, "Hidden|System|Archive"),
            (0x20 | 0x10000000, "Archive|0x10000000"),
            (0, None),
        ],
    )
    def test_attributes(self, value, text):
        assert attribute_text(value) == text

    @pytest.mark.parametrize(("value", "text"), [(0x5, "DataManagement|ReplicationManagement"), (0, None)])
    def test_source_info(self, value, text):
        assert source_info_text(value) == text

    @pytest.mark.parametrize(
        ("reason", "action"),
        [
            (FILE_CREATE | FILE_DELETE | CLOSE, "DELETE"),
            (RENAME_OLD, "RENAME"),
            (0x2, "MODIFY"),
            (0x8000, "CHANGE"),
            (CLOSE, None),
            (0x400000 | CLOSE, None),
            (0x8, None),
        ],
    )
    def test_the_action_follows_the_precedence(self, reason, action):
        """USN-011: only tabled reasons classify; a Close or an unnamed bit on its own gives no action."""
        assert usn_action(reason_text(reason)) == action


def row_of(**fields: object) -> dict[str, object]:
    """One row built from a record written as raw V2 bytes, with no path resolution."""
    record, _length = parse_usn_record(usn_record(100, 100, 1, fields.pop("name", "a.txt"), **fields), 0)
    return usn_row(record, common={}, directory_map=None, details={"offset": 0})


class TestRow:
    """USN-012: extension, timestamp, is_dir, security_id, and details."""

    @pytest.mark.parametrize(("name", "extension"), [("a.txt", "txt"), ("a.tar.gz", "gz"), (".bashrc", "bashrc"), ("a.", None), ("plain", None)])
    def test_the_extension_is_path_get_extensions_without_the_dot(self, name, extension):
        assert row_of(name=name)["extension"] == extension

    def test_a_filetime_of_zero_has_no_time(self):
        assert (row_of(timestamp=0)["timestamp"], row_of(timestamp=0)["timestamp_unix_ms"]) == (None, None)
        assert row_of(timestamp=T0)["timestamp"] == filetime_to_iso(T0)

    def test_the_directory_bit_marks_the_row(self):
        assert (row_of(directory=True)["is_dir"], row_of(directory=True)["file_attributes"]) == (1, "Directory")

    def test_the_record_carries_the_security_id(self):
        assert row_of(security_id=1296)["security_id"] == 1296

    def test_the_details_hold_the_source_info_only_when_the_record_has_one(self):
        assert json.loads(row_of()["details"]) == {"offset": 0}
        assert json.loads(row_of(source_info=0x5)["details"]) == {"offset": 0, "source_info": "DataManagement|ReplicationManagement"}

    def test_there_is_no_unresolved_path(self):
        row = row_of(name="x.txt")
        assert (row["path"], row["path_source"], row["unresolved_path"]) == (None, "unresolved", None)


DELETED_DIR = usn_record(100, 900, 3, "Temp", parent=(40, 3), directory=True)
RECYCLED_DIR = usn_record(110, 901, 5, "Old", parent=(40, 3), directory=True)


def range_row(**fields: object) -> dict[str, object]:
    record, _length = parse_usn_record(usn_record(150, 100, 3, "", parent=ALICE, version=4, **fields), 0)
    return usn_row(record, common={}, directory_map=None, details={"offset": 0})


class TestRangeRow:
    """USN-013: a V4 row keeps the references and reasons, holds its ranges in details, and leaves the rest null."""

    def test_the_columns_v4_has_no_field_for_are_null(self):
        row = range_row(reason=0x80000001)

        assert (row["usn"], row["mft_entry"], row["sequence"], row["parent_mft_entry"], row["parent_sequence"]) == (150, 100, 3, 41, 7)
        assert row["update_reasons"] == "DataOverwrite|Close"
        nulls = ("timestamp", "timestamp_unix_ms", "name", "extension", "file_attributes", "is_dir", "security_id", "path", "path_source", "action")
        assert {column: row[column] for column in nulls} == dict.fromkeys(nulls)
        assert row["unresolved_path"] is None

    def test_the_details_hold_the_ranges_in_record_order_and_the_remaining_count(self):
        row = range_row(extents=((32768, 65536), (0, 16384)), remaining_extents=90, source_info=0x1)

        assert json.loads(row["details"]) == {
            "offset": 0,
            "source_info": "DataManagement",
            "extents": [{"offset": 32768, "length": 65536}, {"offset": 0, "length": 16384}],
            "remaining_extents": 90,
        }

    def test_a_v4_row_gets_no_path_even_when_its_parent_is_known(self, tmp_path):
        journal = journal_image([usn_record(150, 1000, 1, "", parent=ALICE, version=4), usn_record(200, 1000, 1, "report.docx", parent=ALICE)])

        rows = run_runner(tmp_path, journal)

        assert [(row["usn"], row["path"], row["path_source"]) for row in rows] == [(150, None, None), (200, "\\Users\\alice\\report.docx", "mft")]

    def test_a_v4_does_not_name_a_directory_in_the_path_map(self, tmp_path):
        journal = journal_image(
            [
                usn_record(100, 900, 3, "", parent=(40, 3), version=4),
                usn_record(200, 1000, 1, "x.txt", parent=(900, 3)),
            ]
        )

        rows = {row["usn"]: row for row in run_runner(tmp_path, journal)}

        assert (rows[200]["path"], rows[200]["path_source"]) == (None, "unresolved")


class TestPaths:
    """USN-020: the map is shared with the other $J readers, and an unresolvable parent stays without a name."""

    def rows(self, tmp_path: Path) -> dict[int, dict]:
        journal = journal_image(
            [
                DELETED_DIR,
                RECYCLED_DIR,
                usn_record(200, 1000, 1, "report.docx", parent=ALICE),
                usn_record(210, 1001, 1, "x.txt", parent=(900, 3)),
                usn_record(220, 1002, 1, "y.txt", parent=(901, 6)),
                usn_record(230, 1003, 1, "z.txt", parent=(9999, 1)),
            ]
        )
        return {row["usn"]: row for row in run_runner(tmp_path, journal)}

    def test_the_path_source_says_where_the_parent_came_from(self, tmp_path):
        rows = self.rows(tmp_path)

        assert (rows[200]["path"], rows[200]["path_source"]) == ("\\Users\\alice\\report.docx", "mft")
        assert (rows[210]["path"], rows[210]["path_source"]) == ("\\Users\\Temp\\x.txt", "usn_rewind")
        assert (rows[220]["path"], rows[220]["path_source"]) == (None, "unresolved")
        assert (rows[230]["path"], rows[230]["path_source"]) == (None, "unresolved")

    def test_an_entry_reused_under_another_sequence_does_not_borrow_the_old_directory_name(self, tmp_path):
        assert self.rows(tmp_path)[220]["path"] is None

    def test_without_an_mft_the_run_continues_and_only_the_path_is_lost(self, tmp_path):
        journal = journal_image([DELETED_DIR, usn_record(200, 1000, 1, "report.docx", parent=ALICE)])

        rows, context = run_runner(tmp_path, journal, mft=False, return_context=True)

        assert [(row["path"], row["path_source"], row["unresolved_path"]) for row in rows] == [(None, "unresolved", None)] * 2
        assert any(W_USN_PARENT_PATH_UNRESOLVED in warning for warning in context.warnings)


class TestRunner:
    """USN-030: storage, rerun, and a missing member."""

    def test_rows_are_stored_with_their_source_and_a_rerun_replaces_them(self, tmp_path):
        journal = journal_image([usn_record(100, 100, 1, "a.txt"), usn_record(200, 200, 1, "b.txt")])

        first = run_runner(tmp_path, journal)
        second = run_runner(tmp_path, journal)

        assert [row["usn"] for row in second] == [100, 200] == [row["usn"] for row in first]
        assert {row["_source"] for row in second} == {"atoami.runners.disk.usn_journal.UsnJournalRunner"}
        assert {row["_host_id"] for row in second} == {"host-1"}

    def test_without_a_journal_the_run_completes_with_no_rows(self, tmp_path):
        rows, context = run_runner(tmp_path, None, return_context=True)

        assert rows == []
        assert any("W_INPUT_OPTIONAL_FILE_MISSING" in warning and "$J" in warning for warning in context.warnings)

    def test_a_missing_artifact_directory_fails(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            UsnJournalRunner().run(context=make_context(tmp_path), tool_path=tmp_path, artifact_path=tmp_path / "absent")
