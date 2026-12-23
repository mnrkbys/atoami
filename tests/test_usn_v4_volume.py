# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""USN V4 records of a real range-tracking volume (docs/design/14-quality-and-ops.md 14.13, USN-041).

The volume's ``$J``, ``$LogFile``, ``$MFT`` and ``$Boot`` are in ``tests/fixtures/usn_v4/`` with the script that
built it and the log of the operations it ran (README.md there). The expected ranges are derived from that log, not
from the reader under test: each write widened to the 16 KiB chunk, adjacent chunks joined.
"""

from __future__ import annotations

import csv
import gzip
import json
import sqlite3
from itertools import groupby, pairwise
from pathlib import Path

import pytest

from atoami.runners.base import RunContext
from atoami.runners.disk.ntfs_logfile.runners import LogFileUsnRunner
from atoami.runners.disk.usn_journal import UsnJournalRunner
from atoami.vocabulary import ArtifactType

FIXTURE = Path(__file__).parent / "fixtures" / "usn_v4"
CHUNK = 16384
BIG = 39  # big.bin, the file above the 1 MiB threshold
SMALL = 40  # small.bin, below it
V4_USNS = [160, 400, 672, 4096, 5760, 6016, 6816]


def volume(tmp_path: Path, *, journal: bool = True) -> Path:
    artifact = tmp_path / "ntfs"
    artifact.mkdir()
    for member in ("J", "LogFile", "MFT", "Boot"):
        if member == "J" and not journal:
            continue
        (artifact / f"${member}").write_bytes(gzip.decompress((FIXTURE / f"{member}.gz").read_bytes()))
    return artifact


def run(tmp_path: Path, runner: type[UsnJournalRunner | LogFileUsnRunner], *, journal: bool = True) -> list[dict]:
    context = RunContext(
        host_id="host-1",
        artifact_id="ntfs_metadata_dir-001",
        artifact_type=ArtifactType.NTFS_METADATA_DIR,
        capability="usn_journal",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )
    database = runner().run(context=context, tool_path=tmp_path, artifact_path=volume(tmp_path, journal=journal))
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) | {"details": json.loads(row["details"])} for row in conn.execute("SELECT * FROM records ORDER BY usn")]
    finally:
        conn.close()


def is_v4(row: dict) -> bool:
    return "extents" in row["details"]


def widened(writes: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The ranges range tracking records for these writes: each widened to the chunk, adjacent ones joined."""
    chunks = sorted({(offset // CHUNK * CHUNK, -(-(offset + length) // CHUNK) * CHUNK) for offset, length in writes})
    joined: list[list[int]] = []
    for start, end in chunks:
        if joined and start <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, end])
    return [(start, end - start) for start, end in joined]


def recorded_ranges() -> list[list[tuple[int, int]]]:
    """Per step of the operation log that wrote big.bin, the ranges range tracking should record, in step order."""
    with (FIXTURE / "operations.csv").open(encoding="utf-8-sig", newline="") as handle:
        writes = [row for row in csv.DictReader(handle) if row["file"] == "big.bin" and row["operation"] == "write"]
    return [widened([(int(row["offset"]), int(row["length"])) for row in rows]) for _step, rows in groupby(writes, key=lambda row: row["step"])]


@pytest.fixture(scope="module")
def journal_rows(tmp_path_factory: pytest.TempPathFactory) -> list[dict]:
    return run(tmp_path_factory.mktemp("journal"), UsnJournalRunner)


class TestJournal:
    """USN-041: ``UsnJournalRunner`` over the volume's ``$J``."""

    def test_the_journal_holds_24_v2_rows_and_7_v4_rows(self, journal_rows):
        assert sum(not is_v4(row) for row in journal_rows) == 24
        assert [row["usn"] for row in journal_rows if is_v4(row)] == V4_USNS

    def test_each_run_of_v4_rows_is_followed_by_a_row_of_the_same_file_and_reasons(self, journal_rows):
        pairs = [(row, following) for row, following in pairwise(journal_rows) if is_v4(row) and not is_v4(following)]

        assert [following["usn"] for _row, following in pairs] == [240, 512, 5600, 5856, 6096, 6896]
        for row, following in pairs:
            assert (following["mft_entry"], following["sequence"], following["update_reasons"], following["name"]) == (
                row["mft_entry"],
                row["sequence"],
                row["update_reasons"],
                "big.bin",
            )

    def test_the_ranges_are_the_logged_writes_widened_to_the_chunk(self, journal_rows):
        runs = [list(rows) for v4, rows in groupby(journal_rows, key=is_v4) if v4]

        assert {row["mft_entry"] for rows in runs for row in rows} == {BIG}
        assert [[(extent["offset"], extent["length"]) for row in rows for extent in row["details"]["extents"]] for rows in runs] == recorded_ranges()

    def test_three_hundred_overwrites_split_into_two_records(self, journal_rows):
        rows = {row["usn"]: row for row in journal_rows}

        assert (len(rows[672]["details"]["extents"]), rows[672]["details"]["remaining_extents"]) == (210, 90)
        assert (len(rows[4096]["details"]["extents"]), rows[4096]["details"]["remaining_extents"]) == (90, 0)
        assert rows[5760]["details"]["extents"] == [{"offset": 0, "length": 16384}, {"offset": 32768, "length": 65536}]

    def test_a_truncation_and_a_file_below_the_threshold_have_no_v4(self, journal_rows):
        rows = {row["usn"]: row for row in journal_rows}

        assert not any(is_v4(rows[usn]) for usn in (6176, 6256))
        assert not any(is_v4(row) for row in journal_rows if row["mft_entry"] == SMALL)
        assert "DataTruncation" in rows[6256]["update_reasons"]


class TestLogFile:
    """USN-041: the V4 copies ``$LogFile`` keeps, and ``LogFileUsnRunner`` leaving them to the ``$J``."""

    def test_with_the_journal_the_logged_copies_are_left_out(self, tmp_path):
        assert [row for row in run(tmp_path, LogFileUsnRunner) if is_v4(row)] == []

    def test_without_the_journal_the_logged_v4_records_are_the_journal_ones(self, tmp_path, journal_rows):
        logged = [row for row in run(tmp_path, LogFileUsnRunner, journal=False) if is_v4(row)]

        def fields(row: dict) -> tuple:
            return row["usn"], row["mft_entry"], row["update_reasons"], row["details"]["extents"], row["details"]["remaining_extents"]

        assert [fields(row) for row in logged] == [fields(row) for row in journal_rows if is_v4(row)]
        assert all("lsn" in row["details"] for row in logged)
