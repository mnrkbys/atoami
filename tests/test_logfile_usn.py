# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""USN records that ``$LogFile`` carries (docs/design/14-quality-and-ops.md 14.10, LFR-080 to LFR-087).

The logs are synthetic (``tests/synthetic_logfile.py``): each test writes the few records of one scenario and runs
``LogFileUsnRunner`` over a small volume.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import RunContext
from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso
from atoami.runners.disk.ntfs_logfile.runners import LogFileUsnRunner
from atoami.vocabulary import ArtifactType
from tests.synthetic_logfile import DIR_INDEX, FILETIME_2026, FORGET, NOOP, STREAM_J, UPDATE_NONRESIDENT, LogBuilder, boot_sector, start_with_table
from tests.synthetic_mft import journal_image, mft_image, usn_record
from tests.synthetic_mft import mft_record as fs_record

if TYPE_CHECKING:
    from pathlib import Path

T0 = FILETIME_2026
ALICE = (41, 7)
DIRECTORIES = {
    5: fs_record(5, ".", parent=(5, 5)),
    40: fs_record(3, "Users"),
    41: fs_record(7, "alice", parent=(40, 3)),
}
FILE_CREATE = 0x100
CLOSE = 0x80000000


def run_usn(
    tmp_path: Path, builder: LogBuilder | None, *, journal: bytes | None = None, mft: bool = True, return_context: bool = False
) -> list[dict] | tuple[list[dict], RunContext]:
    artifact = tmp_path / "ntfs"
    artifact.mkdir()
    if builder is not None:
        (artifact / "$LogFile").write_bytes(builder.render())
    (artifact / "$Boot").write_bytes(boot_sector())
    if mft:
        (artifact / "$MFT").write_bytes(mft_image(DIRECTORIES))
    if journal is not None:
        (artifact / "$J").write_bytes(journal)
    context = RunContext(
        host_id="host-1",
        artifact_id="ntfs_metadata_dir-001",
        artifact_type=ArtifactType.NTFS_METADATA_DIR,
        capability="usn_journal",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )
    database = LogFileUsnRunner().run(context=context, tool_path=tmp_path, artifact_path=artifact)
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY usn")]
    finally:
        conn.close()
    return (rows, context) if return_context else rows


def usn_write(builder: LogBuilder, usn: int, name: str, *, target: int = STREAM_J, transaction_id: int = 1, **fields: object) -> int:
    return builder.update(
        UPDATE_NONRESIDENT,
        NOOP,
        target_attribute=target,
        redo=usn_record(usn, fields.pop("entry", 100), fields.pop("sequence", 8), name, **fields),
        transaction_id=transaction_id,
    )


def logged(builder: LogBuilder) -> LogBuilder:
    builder.update(FORGET, 0x01, transaction_id=1)
    return builder


class TestLoggedRecords:
    """LFR-080: the USN records of the log, minus those the collected $J holds."""

    def test_a_record_the_journal_lacks_is_a_row_with_the_columns_of_the_journal_runner(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = usn_write(builder, 5000, "report.docx", parent=ALICE, reason=FILE_CREATE | CLOSE, timestamp=T0)

        (row,) = run_usn(tmp_path, logged(builder))

        assert (row["usn"], row["name"], row["extension"], row["action"]) == (5000, "report.docx", "docx", "CREATE")
        assert (row["mft_entry"], row["sequence"], row["parent_mft_entry"], row["parent_sequence"]) == (100, 8, 41, 7)
        assert (row["update_reasons"], row["file_attributes"], row["is_dir"]) == ("FileCreate|Close", "Archive", 0)
        assert row["timestamp"] == filetime_to_iso(T0)
        assert (row["path"], row["path_source"], row["unresolved_path"]) == ("\\Users\\alice\\report.docx", "mft", None)
        assert json.loads(row["details"]) == {"lsn": lsn}
        assert row["_source"] == "atoami.runners.disk.ntfs_logfile.runners.LogFileUsnRunner"

    @pytest.mark.parametrize("version", [2, 3])
    def test_the_security_id_is_the_one_the_record_carries(self, tmp_path, version):
        """LFR-082."""
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "a.txt", parent=ALICE, version=version, security_id=1296)
        usn_write(builder, 5100, "b.txt", parent=ALICE, version=version)

        rows = run_usn(tmp_path, logged(builder))

        assert [(row["usn"], row["security_id"]) for row in rows] == [(5000, 1296), (5100, 0)]

    def test_a_record_the_journal_holds_has_no_row_so_no_security_id_of_its_own(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "kept.txt", parent=ALICE, security_id=264)
        journal = journal_image([usn_record(5000, 100, 8, "kept.txt", parent=ALICE, security_id=264)])

        assert run_usn(tmp_path, logged(builder), journal=journal) == []

    def test_a_record_the_journal_holds_is_not_repeated(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "kept.txt", parent=ALICE)
        usn_write(builder, 5100, "only-in-log.txt", parent=ALICE)
        journal = journal_image([usn_record(5000, 100, 8, "kept.txt", parent=ALICE)])

        rows = run_usn(tmp_path, logged(builder), journal=journal)

        assert [row["name"] for row in rows] == ["only-in-log.txt"]

    def test_without_a_journal_every_record_is_a_row(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "a.txt", parent=ALICE)
        usn_write(builder, 5100, "b.txt", parent=ALICE)

        assert [row["usn"] for row in run_usn(tmp_path, logged(builder))] == [5000, 5100]

    def test_the_same_usn_written_twice_keeps_the_later_lsn(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "a.txt", parent=ALICE)
        later = usn_write(builder, 5000, "a.txt", parent=ALICE)

        (row,) = run_usn(tmp_path, logged(builder))

        assert json.loads(row["details"]) == {"lsn": later}

    def test_a_write_that_is_not_to_the_journal_is_not_a_record(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "index.txt", target=DIR_INDEX, parent=ALICE)

        assert run_usn(tmp_path, logged(builder)) == []

    @pytest.mark.parametrize("table_first", [True, False])
    def test_a_write_before_the_first_table_dump_is_judged_by_that_dump(self, tmp_path, table_first):
        builder = LogBuilder()
        if table_first:
            start_with_table(builder)
        usn_write(builder, 5000, "j.txt", parent=ALICE)
        usn_write(builder, 5100, "i30.txt", target=DIR_INDEX, parent=ALICE)
        logged(builder)
        if not table_first:
            start_with_table(builder)

        assert [row["name"] for row in run_usn(tmp_path, builder)] == ["j.txt"]

    def test_a_version_3_record_is_read(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "v3.txt", parent=ALICE, version=3)

        (row,) = run_usn(tmp_path, logged(builder))

        assert (row["name"], row["parent_mft_entry"]) == ("v3.txt", 41)

    def test_a_version_4_record_comes_out_as_a_range_row(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        lsn = usn_write(builder, 5000, "", parent=ALICE, version=4, reason=0x80000001, extents=((0, 16384), (32768, 65536)))

        (row,) = run_usn(tmp_path, logged(builder))

        assert (row["usn"], row["mft_entry"], row["update_reasons"], row["timestamp"], row["name"], row["path"]) == (
            5000,
            100,
            "DataOverwrite|Close",
            None,
            None,
            None,
        )
        assert json.loads(row["details"]) == {
            "lsn": lsn,
            "extents": [{"offset": 0, "length": 16384}, {"offset": 32768, "length": 65536}],
            "remaining_extents": 0,
        }

    def test_a_version_4_record_the_journal_still_has_is_left_out(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "", parent=ALICE, version=4)
        usn_write(builder, 5080, "", parent=ALICE, version=4)

        rows = run_usn(tmp_path, logged(builder), journal=journal_image([usn_record(5000, 100, 8, "", parent=ALICE, version=4)]))

        assert [row["usn"] for row in rows] == [5080]

    @pytest.mark.parametrize(("version", "length", "rows"), [(2, 576, 1), (2, 584, 0), (2, 592, 0), (3, 592, 1), (3, 600, 0)])
    def test_a_record_longer_than_its_version_allows_is_not_a_record(self, tmp_path, version, length, rows):
        builder = LogBuilder()
        start_with_table(builder)
        record = bytearray(usn_record(5000, 100, 8, "a.txt", parent=ALICE, version=version).ljust(length, b"\0"))
        record[0:4] = length.to_bytes(4, "little")
        builder.update(UPDATE_NONRESIDENT, NOOP, target_attribute=STREAM_J, redo=bytes(record), transaction_id=1)

        assert len(run_usn(tmp_path, logged(builder))) == rows

    def test_a_journal_record_of_an_impossible_length_does_not_hide_the_logged_one(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "a.txt", parent=ALICE)
        bad = bytearray(usn_record(5000, 100, 8, "a.txt", parent=ALICE).ljust(592, b"\0"))
        bad[0:4] = (592).to_bytes(4, "little")

        rows = run_usn(tmp_path, logged(builder), journal=journal_image([bytes(bad)]))

        assert [row["usn"] for row in rows] == [5000]

    def test_a_time_that_cannot_be_written_as_a_date_gives_no_time_at_all(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "a.txt", parent=ALICE, timestamp=(1 << 63) - 1)

        (row,) = run_usn(tmp_path, logged(builder))

        assert (row["timestamp"], row["timestamp_unix_ms"]) == (None, None)

    def test_a_directory_is_marked(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "sub", parent=ALICE, directory=True)

        (row,) = run_usn(tmp_path, logged(builder))

        assert (row["is_dir"], row["file_attributes"]) == (1, "Directory")

    def test_a_parent_the_map_cannot_name_leaves_the_path_empty(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "x.txt", parent=(9999, 1))

        (row,) = run_usn(tmp_path, logged(builder))

        assert (row["path"], row["path_source"]) == (None, "unresolved")

    def test_without_an_mft_the_rows_still_come_and_the_path_is_unresolved(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "x.txt", parent=ALICE)

        rows, context = run_usn(tmp_path, logged(builder), mft=False, return_context=True)

        assert [(row["path"], row["path_source"]) for row in rows] == [(None, "unresolved")]
        assert any("$MFT" in warning for warning in context.warnings)

    def test_without_a_logfile_the_run_completes_with_no_rows(self, tmp_path):
        rows, context = run_usn(tmp_path, None, return_context=True)

        assert rows == []
        assert any("$LogFile" in warning for warning in context.warnings)


class TestSpelling:
    """LFR-081: the rows are spelled with the ``$J`` runner's vocabulary and provenance (ADR-0064).

    The vocabulary itself is checked bit by bit in ``tests/test_usn_journal.py``; what matters here is that the
    logged rows go through the same rules, so a value that used to come out as a number now comes out named.
    """

    def writes(self, tmp_path: Path) -> tuple[list[dict], tuple[int, int]]:
        builder = LogBuilder()
        start_with_table(builder)
        named = usn_write(builder, 5000, "a.txt", parent=ALICE, reason=0x1000100, attributes=0, timestamp=T0)
        source = usn_write(builder, 5100, "b.txt", parent=ALICE, reason=0, attributes=0x6 | 0x20, source_info=0x5, timestamp=T0)
        return run_usn(tmp_path, logged(builder)), (named, source)

    def test_a_value_that_used_to_be_a_number_now_carries_the_names(self, tmp_path):
        (named, source), _lsns = self.writes(tmp_path)

        assert (named["update_reasons"], named["action"], named["file_attributes"]) == ("FileCreate|DesiredStorageClassChange", "CREATE", None)
        assert (source["update_reasons"], source["action"], source["file_attributes"]) == (None, None, "Hidden|System|Archive")

    def test_the_details_hold_the_lsn_and_a_source_info_only_when_the_record_has_one(self, tmp_path):
        (named, source), (named_lsn, source_lsn) = self.writes(tmp_path)

        assert json.loads(named["details"]) == {"lsn": named_lsn}
        assert json.loads(source["details"]) == {"lsn": source_lsn, "source_info": "DataManagement|ReplicationManagement"}

    def test_the_action_follows_the_reasons_in_the_order_of_the_journal_runner(self, tmp_path):
        builder = LogBuilder()
        start_with_table(builder)
        usn_write(builder, 5000, "a", parent=ALICE, reason=0x100 | 0x200 | CLOSE)
        usn_write(builder, 5100, "b", parent=ALICE, reason=0x1000 | CLOSE)
        usn_write(builder, 5200, "c", parent=ALICE, reason=0x2 | CLOSE)
        usn_write(builder, 5300, "d", parent=ALICE, reason=0x8000 | CLOSE)
        usn_write(builder, 5400, "e", parent=ALICE, reason=CLOSE)

        rows = run_usn(tmp_path, logged(builder))

        assert [row["action"] for row in rows] == ["DELETE", "RENAME", "MODIFY", "CHANGE", None]
