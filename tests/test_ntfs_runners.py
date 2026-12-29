# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Tests for the MFTECmd-backed NTFS metadata capabilities (mft_entries / file_timeline /
usn_journal) and the volume geometry.

Row shapes are taken from real MFTECmd 2026.5.0 output
over samples/artifacts/ntfs_metadata_dir, so the fixtures exercise the cases that actually
occur (hard links, ADS, unresolved parents).
"""

from __future__ import annotations

import json
import sqlite3
import struct
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from atoami.config import RunnerConfig
from atoami.runners.base import RunContext
from atoami.runners.disk import mftecmd as mftecmd_module
from atoami.runners.disk.bodyfile_timeline import BodyfileTimelineRunner, epoch_to_iso_z, is_unrecorded_epoch
from atoami.runners.disk.boot_sector import VolumeInfoRunner, parse_boot_sector
from atoami.runners.disk.mftecmd import MFTECmdRunner
from atoami.runners.disk.ntfs_files import find_ntfs_file
from atoami.runners.disk.usn_rewind import DirectoryMap, collect_journal_directories, resolved_path_fields
from atoami.vocabulary import ArtifactType
from tests.synthetic_mft import journal_image, usn_record


def _runner_config(**blocks: object) -> RunnerConfig:
    """Build the config.yaml runner entry the scheduler hands to a runner."""
    return RunnerConfig.model_validate({"class": "x", "os": ["windows"], **blocks})


# MFTECmd derives these names from the run time and the input file; the runners
# locate them by suffix rather than pinning them with --jsonf/--csvf.
MFT_OUTPUT_NAME = "20260817060512_MFTECmd_$MFT_Output.json"


def make_context(tmp_path: Path, capability: str, **overrides: object) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="ntfs_metadata_dir-001",
        artifact_type=ArtifactType.NTFS_METADATA_DIR,
        capability=capability,
        output_dir=tmp_path / "out",
        export_normalized_json=False,
        **overrides,
    )


def read_records(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY id")]
    finally:
        conn.close()


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")


MFT_SOURCE_FILE = "C:\\evidence\\$MFT"


def mft_row(**overrides: object) -> dict:
    """A minimal MFTECmd $MFT row with the keys the runner reads."""
    row = {
        "EntryNumber": 100,
        "SequenceNumber": 1,
        "ParentEntryNumber": 5,
        "ParentSequenceNumber": 5,
        "InUse": True,
        "ParentPath": ".\\Users\\alice",
        "FileName": "notes.txt",
        "Extension": ".txt",
        "IsDirectory": False,
        "HasAds": False,
        "IsAds": False,
        "FileSize": 1024,
        "Created0x10": "2026-05-22T18:15:21.4200435+00:00",
        "LastModified0x10": "2026-05-22T18:15:22.4200435+00:00",
        "LastRecordChange0x10": "2026-05-22T18:15:23.4200435+00:00",
        "LastAccess0x10": "2026-05-22T18:15:24.4200435+00:00",
        "UpdateSequenceNumber": 4957667328,
        "LogfileSequenceNumber": 27503096293,
        "SecurityId": 256,
        "SiFlags": 6,
        "ReferenceCount": 1,
        "NameType": 3,
        "Timestomped": False,
        "uSecZeros": False,
        "Copied": False,
        "FnAttributeId": 3,
        "OtherAttributeId": 6,
        "SourceFile": MFT_SOURCE_FILE,
    }
    row.update(overrides)
    return row


def usn_row(**overrides: object) -> dict:
    row = {
        "Name": "state.vscdb-journal",
        "Extension": ".vscdb-journal",
        "EntryNumber": 672459,
        "SequenceNumber": 48,
        "ParentEntryNumber": 461440,
        "ParentSequenceNumber": 1,
        "ParentPath": ".\\Users\\alice\\AppData",
        "UpdateSequenceNumber": 4957667328,
        "UpdateTimestamp": "2026-08-16T03:48:54.1821358+00:00",
        "UpdateReasons": "DataExtend|FileCreate",
        "FileAttributes": "Archive",
        "OffsetToData": 0,
        "SourceFile": "C:\\evidence\\$J",
    }
    row.update(overrides)
    return row


def resolve(
    *,
    parent_path: str,
    name: str,
    parent_entry: int | None = None,
    parent_sequence: int | None = None,
    directory_map: DirectoryMap | None = None,
) -> tuple[str | None, str, str | None]:
    """Call resolved_path_fields with the record identity fields defaulted."""
    return resolved_path_fields(
        parent_path=parent_path,
        name=name,
        parent_entry=parent_entry,
        parent_sequence=parent_sequence,
        directory_map=directory_map,
    )


def run_mftecmd_runner(runner, context: RunContext, artifact_dir: Path, rows: list[dict], output_name: str, stdout: str = "") -> Path:
    """Run a MFTECmd-backed runner with the tool replaced by a fixture writer."""

    def fake_run_tool(command, **_options):  # noqa: ANN001, ANN003, ANN202
        assert "--mp" not in command
        assert command[command.index("--dt") + 1] == "yyyy-MM-dd HH':'mm':'ss.fffffffK"
        assert "--at" in command
        json_dir = Path(command[command.index("--json") + 1])
        # The tool prints the full path of the file it was given; the fixture rows carry a stand-in for it.
        given = command[command.index("-f") + 1]
        write_jsonl(json_dir / output_name, [{**row, "SourceFile": given} if row.get("SourceFile") == MFT_SOURCE_FILE else row for row in rows])
        return subprocess.CompletedProcess(command, 0, stdout.replace("<mft>", given), "")

    with (
        patch.object(mftecmd_module, "run_tool", side_effect=fake_run_tool),
        patch.object(mftecmd_module, "require_tool"),
    ):
        return runner.run(context=context, tool_path=Path("MFTECmd.exe"), artifact_path=artifact_dir)


def ntfs_artifact(tmp_path: Path, *names: str) -> Path:
    artifact = tmp_path / "ntfs"
    artifact.mkdir(exist_ok=True)
    for name in names:
        (artifact / name).write_bytes(b"")
    return artifact


# ---------------------------------------------------------------------------
# Member file resolution
# ---------------------------------------------------------------------------


class TestNtfsFileResolution:
    @pytest.mark.parametrize(
        ("filename", "role"),
        [
            ("$MFT", "$MFT"),
            ("$J", "$J"),
            ("$UsnJrnl$J", "$J"),
            ("$UsnJrnl%3A$J", "$J"),
            ("$UsnJrnl_$J", "$J"),
            ("$Extend.$UsnJrnl_$J", "$J"),
            ("$LogFile", "$LogFile"),
            ("$SDS", "$SDS"),
            ("$Secure$SDS", "$SDS"),
            ("$Secure%3A$SDS", "$SDS"),
        ],
    )
    def test_accepts_each_collection_tool_spelling(self, tmp_path, filename, role):
        (tmp_path / filename).write_bytes(b"")
        assert find_ntfs_file(tmp_path, role) == tmp_path / filename

    def test_matching_ignores_case(self, tmp_path):
        (tmp_path / "$mft").write_bytes(b"")
        assert find_ntfs_file(tmp_path, "$MFT") is not None

    def test_absent_role_returns_none(self, tmp_path):
        (tmp_path / "$MFT").write_bytes(b"")
        assert find_ntfs_file(tmp_path, "$LogFile") is None


# ---------------------------------------------------------------------------
# mft_entries
# ---------------------------------------------------------------------------


class TestMftEntries:
    def test_maps_the_documented_columns(self, tmp_path):
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "mft_entries")

        db_path = run_mftecmd_runner(
            MFTECmdRunner(),
            context,
            artifact,
            [mft_row(ZoneIdContents="[ZoneTransfer]ZoneId=3", ReparseTarget="\\??\\C:\\target")],
            MFT_OUTPUT_NAME,
        )

        (record,) = read_records(db_path)
        assert record["mft_entry"] == 100
        assert record["path"] == "\\Users\\alice\\notes.txt"
        assert record["created"] == "2026-05-22T18:15:21.420043Z"
        assert record["is_deleted"] == 0
        assert record["usn"] == 4957667328
        assert record["logfile_sequence_number"] == 27503096293
        assert record["security_id"] == 256
        assert record["zone_id_contents"] == "[ZoneTransfer]ZoneId=3"
        assert record["reparse_target"] == "\\??\\C:\\target"
        # Entity-oriented rows are not timeline events.
        assert record["action"] is None

    def test_resident_data_decoded_is_stored_as_written(self, tmp_path):
        """NTF-006: the string MFTECmd decoded from a resident ``$I`` file, in a record in use and in a free one.

        A row without the field and a row with an empty string both give null, and the value stays out of ``details``.
        """
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "mft_entries")
        decoded = "Version: 2 | Path: C:\\Users\\alice\\Downloads\\setup.exe | Size: 1048576 | Deleted: 2026-07-10 02:46:30.9960000+00:00"

        db_path = run_mftecmd_runner(
            MFTECmdRunner(),
            context,
            artifact,
            [
                mft_row(EntryNumber=100, InUse=True, ResidentDataDecoded=decoded),
                mft_row(EntryNumber=101, InUse=False, ResidentDataDecoded=decoded),
                mft_row(EntryNumber=102),
                mft_row(EntryNumber=103, ResidentDataDecoded=""),
            ],
            MFT_OUTPUT_NAME,
        )

        records = {record["mft_entry"]: record for record in read_records(db_path)}
        assert records[100]["resident_data_decoded"] == decoded
        assert records[100]["is_deleted"] == 0
        assert records[101]["resident_data_decoded"] == decoded
        assert records[101]["is_deleted"] == 1
        assert records[102]["resident_data_decoded"] is None
        assert records[103]["resident_data_decoded"] is None
        assert "ResidentDataDecoded" not in records[100]["details"]

    def test_the_extension_is_stored_without_its_dot(self, tmp_path):
        """NTF-008: one leading dot is removed from MFTECmd's ``Extension``; nothing left, or no value, is null (ADR-0239)."""
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "mft_entries")
        extensions = {100: ".txt", 101: ".vscdb-journal", 102: "", 103: ".", 104: "txt"}

        db_path = run_mftecmd_runner(
            MFTECmdRunner(),
            context,
            artifact,
            [mft_row(EntryNumber=entry, Extension=extension) for entry, extension in extensions.items()],
            MFT_OUTPUT_NAME,
        )

        records = {record["mft_entry"]: record["extension"] for record in read_records(db_path)}
        assert records == {100: "txt", 101: "vscdb-journal", 102: None, 103: None, 104: "txt"}

    def test_what_mftecmd_could_not_parse_is_kept_and_counted(self, tmp_path):
        """ParseErrors stays with its row; the counts MFTECmd only prints become warnings (ADR-0291)."""
        artifact = ntfs_artifact(tmp_path, "$MFT")
        context = make_context(tmp_path, "mft_entries")
        stdout = (
            "<mft>: FILE records found: 4,087 (Free records: 8) File size: 4MB\n"
            "<mft>: 1,203 FILE record(s) have damaged attributes; the rest of each record was used. See the ParseErrors column\n"
            "<mft>: 2 problem(s) with the MFT were found and skipped. Use --debug to see them\n"
            "  <mft>: 9 FILE record(s) have damaged attributes; the rest of each record was used.\n"
            "/elsewhere/$MFT: 7 FILE record(s) have damaged attributes; the rest of each record was used.\n"
        )
        row = mft_row(ParseErrors="Unknown attribute type 0x12345 at 0x38; skipped")

        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [row], MFT_OUTPUT_NAME, stdout)

        assert json.loads(read_records(db_path)[0]["details"])["ParseErrors"] == "Unknown attribute type 0x12345 at 0x38; skipped"
        prefix = f"W_MFTECMD_RECORD_PROBLEM: capability=mft_entries source={MFTECmdRunner().source_name}"
        assert context.warnings == [f"{prefix} reason=damaged_attributes count=1203", f"{prefix} reason=skipped the MFT count=2"]

    def test_deleted_entry_is_flagged(self, tmp_path):
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "mft_entries")

        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [mft_row(InUse=False)], MFT_OUTPUT_NAME)

        (record,) = read_records(db_path)
        assert record["is_deleted"] == 1

    def test_hard_links_and_ads_are_not_collapsed(self, tmp_path):
        """The UNIQUE key must keep every row MFTECmd emits for one MFT entry.

        Rows are the real shapes from samples/artifacts/ntfs_metadata_dir: WmiApRpl.ini is
        reachable through three directories, $Secure carries a $SDS stream that reuses
        the same attribute ids, and two hard links can share a parent and FnAttributeId
        while differing only by name.
        """
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "mft_entries")

        rows = [
            # Hard links: same entry, different parent directories.
            mft_row(EntryNumber=966, SequenceNumber=16, FileName="WmiApRpl.ini", ParentEntryNumber=968, FnAttributeId=4, OtherAttributeId=3),
            mft_row(EntryNumber=966, SequenceNumber=16, FileName="WmiApRpl.ini", ParentEntryNumber=969, FnAttributeId=5, OtherAttributeId=3),
            mft_row(EntryNumber=966, SequenceNumber=16, FileName="WmiApRpl.ini", ParentEntryNumber=55, FnAttributeId=2, OtherAttributeId=3),
            # ADS: the stream row shares the attribute ids of its base record.
            mft_row(EntryNumber=9, SequenceNumber=9, FileName="$Secure", ParentEntryNumber=5, FnAttributeId=7, OtherAttributeId=0),
            mft_row(EntryNumber=9, SequenceNumber=9, FileName="$Secure:$SDS", ParentEntryNumber=5, FnAttributeId=7, OtherAttributeId=0, IsAds=True),
            # Two names for one entry in the same directory, same FnAttributeId.
            mft_row(
                EntryNumber=45755,
                SequenceNumber=1,
                FileName="Icon.targetsize-256.png",
                ParentEntryNumber=604555,
                FnAttributeId=1,
                OtherAttributeId=3,
            ),
            mft_row(
                EntryNumber=45755,
                SequenceNumber=1,
                FileName="Icon.targetsize-256_alt.png",
                ParentEntryNumber=604555,
                FnAttributeId=1,
                OtherAttributeId=3,
            ),
        ]

        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, rows, MFT_OUTPUT_NAME)

        assert len(read_records(db_path)) == len(rows)
        assert context.warnings == []

    def test_rerunning_replaces_rather_than_appends(self, tmp_path):
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        rows = [mft_row(), mft_row(EntryNumber=101, FileName="other.txt")]

        for _ in range(2):
            context = make_context(tmp_path, "mft_entries")
            db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, rows, MFT_OUTPUT_NAME)

        assert len(read_records(db_path)) == len(rows)

    def test_missing_mft_completes_empty_with_a_warning(self, tmp_path):
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        context = make_context(tmp_path, "mft_entries")

        db_path = MFTECmdRunner().run(context=context, tool_path=Path("MFTECmd.exe"), artifact_path=artifact)

        assert read_records(db_path) == []
        assert any("W_INPUT_OPTIONAL_FILE_MISSING" in warning for warning in context.warnings)

    def test_runner_config_appends_the_optional_switches(self, tmp_path):
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(
            tmp_path,
            "mft_entries",
            runner_config=_runner_config(mftecmd={"recover_slack": True, "dos_names": True}),
        )
        seen: list[list[str]] = []

        def fake_run_tool(command, **_options):  # noqa: ANN001, ANN003, ANN202
            seen.append(command)
            write_jsonl(Path(command[command.index("--json") + 1]) / MFT_OUTPUT_NAME, [mft_row()])
            return subprocess.CompletedProcess(command, 0, "", "")

        with (
            patch.object(mftecmd_module, "run_tool", side_effect=fake_run_tool),
            patch.object(mftecmd_module, "require_tool"),
        ):
            MFTECmdRunner().run(context=context, tool_path=Path("MFTECmd.exe"), artifact_path=artifact)

        assert {"--rs", "--at", "--sn"} <= set(seen[0])


# ---------------------------------------------------------------------------
# file_timeline
# ---------------------------------------------------------------------------


class TestFileTimeline:
    def test_expands_one_row_per_standard_information_timestamp(self, tmp_path):
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "file_timeline")

        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [mft_row()], MFT_OUTPUT_NAME)

        records = read_records(db_path)
        assert {record["time_kind"] for record in records} == {"crtime", "mtime", "ctime", "atime"}
        assert {record["action"] for record in records} == {"CREATE", "MODIFY", "CHANGE", "ACCESS"}
        assert {record["inode"] for record in records} == {"100-1"}

    def test_deleted_and_live_entry_sharing_a_path_both_survive(self, tmp_path):
        """Without inode in the UNIQUE key these two collapse into one row."""
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "file_timeline")

        rows = [
            mft_row(EntryNumber=500, SequenceNumber=2, InUse=False),
            mft_row(EntryNumber=900, SequenceNumber=1),
        ]
        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, rows, MFT_OUTPUT_NAME)

        records = read_records(db_path)
        assert len(records) == 8
        assert {record["inode"] for record in records} == {"500-2", "900-1"}

    def test_backdated_entry_yields_both_the_si_and_fn_events(self, tmp_path):
        """The $SI value is forgeable and the $FN one is not, so the timeline needs both."""
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "file_timeline")

        row = mft_row(
            Created0x10="2019-01-01T00:00:00.0000000+00:00",
            Created0x30="2026-05-22T18:15:21.4200435+00:00",
            Timestomped=True,
        )
        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [row], MFT_OUTPUT_NAME)

        records = read_records(db_path)
        assert {record["time_kind"] for record in records} == {"crtime", "mtime", "ctime", "atime", "fn_crtime"}
        by_type = {record["time_kind"]: record for record in records}
        assert by_type["crtime"]["timestamp"] == "2019-01-01T00:00:00.000000Z"
        assert by_type["fn_crtime"]["timestamp"] == "2026-05-22T18:15:21.420043Z"
        # $FN events keep the MACB action of the timestamp they mirror.
        assert by_type["fn_crtime"]["action"] == "CREATE"
        assert by_type["fn_crtime"]["path"] == "\\Users\\alice\\notes.txt"

    def test_fn_matching_si_produces_no_extra_event(self, tmp_path):
        """--at makes MFTECmd emit every 0x30 value; identical ones are one event, not two."""
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(
            tmp_path,
            "file_timeline",
        )

        row = mft_row(
            Created0x30="2026-05-22T18:15:21.4200435+00:00",
            LastModified0x30="2026-05-22T18:15:22.4200435+00:00",
            LastRecordChange0x30="2026-05-22T18:15:23.4200435+00:00",
            LastAccess0x30="2026-05-22T18:15:24.4200435+00:00",
        )
        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [row], MFT_OUTPUT_NAME)

        records = read_records(db_path)
        assert len(records) == 4
        assert {record["time_kind"] for record in records} == {"crtime", "mtime", "ctime", "atime"}
        assert context.warnings == []


class TestResolvedPathFields:
    @pytest.mark.parametrize(
        ("parent", "name", "expected"),
        [
            (".", "$MFT", "\\$MFT"),
            (".\\Users\\alice", "notes.txt", "\\Users\\alice\\notes.txt"),
            (".", "", "\\"),
        ],
    )
    def test_mftecmd_resolved_parents_are_volume_rooted(self, parent, name, expected):
        path, path_source, unresolved = resolve(parent_path=parent, name=name)
        assert (path, path_source, unresolved) == (expected, "mft", None)

    def test_empty_parent_is_unresolved(self):
        """MFTECmd leaves ParentPath empty when it was run without -m."""
        assert resolve(parent_path="", name="orphan.txt") == (None, "unresolved", None)

    def test_placeholder_without_a_map_keeps_the_raw_value_out_of_path(self):
        path, path_source, unresolved = resolve(
            parent_path=".\\PathUnknown\\Directory with ID 0x0002A89C-00000031",
            name="tmp.dat",
        )
        assert path is None
        assert path_source == "unresolved"
        assert unresolved == "\\PathUnknown\\Directory with ID 0x0002A89C-00000031\\tmp.dat"

    def test_placeholder_with_a_map_is_rewound_and_the_raw_value_kept(self):
        directory_map = DirectoryMap()
        directory_map.seed_from_mft([mft_row(EntryNumber=900, SequenceNumber=3, IsDirectory=True, FileName="Temp", ParentPath=".\\ProgramData")])

        path, path_source, unresolved = resolve(
            parent_path=".\\PathUnknown\\Directory with ID 0x00000384-00000003",
            name="tmp.dat",
            parent_entry=900,
            parent_sequence=3,
            directory_map=directory_map,
        )
        assert path == "\\ProgramData\\Temp\\tmp.dat"
        assert path_source == "usn_rewind"
        # The tool's own observation stays visible next to what we derived.
        assert unresolved == "\\PathUnknown\\Directory with ID 0x00000384-00000003\\tmp.dat"


class TestDirectoryMap:
    def test_the_root_row_does_not_turn_the_root_into_a_dot(self):
        """MFTECmd names the root '.', and registering that would make a directory learned under the root '\\.\\name'."""
        directory_map = DirectoryMap()
        directory_map.seed_from_mft([mft_row(EntryNumber=5, SequenceNumber=5, IsDirectory=True, FileName=".", ParentPath=".")])

        learned = directory_map.learn_from_journal(
            collect_journal_directories(
                [
                    usn_row(
                        UpdateSequenceNumber=10,
                        EntryNumber=800,
                        SequenceNumber=2,
                        ParentEntryNumber=5,
                        ParentSequenceNumber=5,
                        Name="Temp",
                        FileAttributes="Directory",
                    )
                ]
            ),
        )

        assert learned == 1
        assert directory_map.resolve(5, 5, "pagefile.sys") == "\\pagefile.sys"
        assert directory_map.resolve(800, 2, "a.tmp") == "\\Temp\\a.tmp"

    def test_directory_ads_does_not_overwrite_the_directory(self):
        """A directory's ADS shares its (entry, sequence) and would hide the real path."""
        directory_map = DirectoryMap()
        directory_map.seed_from_mft(
            [
                mft_row(EntryNumber=3904, SequenceNumber=1, IsDirectory=True, FileName="Windows", ParentPath="."),
                mft_row(EntryNumber=3904, SequenceNumber=1, IsDirectory=True, IsAds=True, FileName="Windows:CM_be7995", ParentPath="."),
            ],
        )

        assert directory_map.resolve(3904, 1, "notepad.exe") == "\\Windows\\notepad.exe"

    def test_deleted_directory_is_learned_from_the_journal(self):
        directory_map = DirectoryMap()
        directory_map.seed_from_mft([mft_row(EntryNumber=700, SequenceNumber=1, IsDirectory=True, FileName="ProgramData", ParentPath=".")])

        learned = directory_map.learn_from_journal(
            collect_journal_directories(
                [
                    usn_row(
                        UpdateSequenceNumber=200,
                        EntryNumber=900,
                        SequenceNumber=3,
                        ParentEntryNumber=700,
                        ParentSequenceNumber=1,
                        Name="Temp",
                        FileAttributes="Directory|Archive",
                    ),
                ],
            ),
        )

        assert learned == 1
        assert directory_map.resolve(900, 3, "tmp.dat") == "\\ProgramData\\Temp\\tmp.dat"

    def test_nested_deleted_directories_resolve_regardless_of_journal_order(self):
        """The map must be complete before it is queried, so a child seen first still resolves."""
        directory_map = DirectoryMap()
        directory_map.seed_from_mft([mft_row(EntryNumber=700, SequenceNumber=1, IsDirectory=True, FileName="ProgramData", ParentPath=".")])

        # The inner directory carries the lower USN, so the reverse walk meets the
        # outer one first -- which is exactly why the technique works.
        records = collect_journal_directories(
            [
                usn_row(
                    UpdateSequenceNumber=100,
                    EntryNumber=901,
                    SequenceNumber=1,
                    ParentEntryNumber=900,
                    ParentSequenceNumber=3,
                    Name="inner",
                    FileAttributes="Directory",
                ),
                usn_row(
                    UpdateSequenceNumber=200,
                    EntryNumber=900,
                    SequenceNumber=3,
                    ParentEntryNumber=700,
                    ParentSequenceNumber=1,
                    Name="Temp",
                    FileAttributes="Directory",
                ),
            ],
        )
        assert directory_map.learn_from_journal(records) == 2
        assert directory_map.resolve(901, 1, "tmp.dat") == "\\ProgramData\\Temp\\inner\\tmp.dat"

    def test_non_directory_records_are_not_collected(self):
        assert collect_journal_directories([usn_row(FileAttributes="Archive")]) == []


class TestRewindInRunners:
    #: A file whose parent directory was deleted, plus the deleted directory's own
    #: journal record -- the shape the rewind exists for.
    ORPHAN = mft_row(
        EntryNumber=1000,
        SequenceNumber=1,
        ParentEntryNumber=900,
        ParentSequenceNumber=3,
        ParentPath=".\\PathUnknown\\Directory with ID 0x00000384-00000003",
        FileName="payload.exe",
    )
    LIVE_PARENT = mft_row(EntryNumber=700, SequenceNumber=1, IsDirectory=True, FileName="ProgramData", ParentPath=".")
    DELETED_DIR_RECORD = usn_record(500, 900, 3, "Temp", parent=(700, 1), directory=True)

    def artifact_with_journal(self, tmp_path: Path, records: list[bytes] | None = None) -> Path:
        """An artifact holding a collected ``$J``: the runner reads the journal file itself (ADR-0064)."""
        artifact = ntfs_artifact(tmp_path, "$MFT")
        (artifact / "$J").write_bytes(journal_image(records if records is not None else [self.DELETED_DIR_RECORD]))
        return artifact

    def test_a_directory_mftecmd_named_numeric_still_lands_in_the_rewind_map(self, tmp_path):
        """Pinned (0x80000) is outside MFTECmd's vocabulary, which renders such ``FileAttributes``
        as a bare number in its JSON, and the JSON-based learner discarded that directory
        (ADR-0064). The bit test does not, so ``mft_entries`` learns ``Directory|Pinned`` and
        ``runner_version`` says 2 (ADR-0060).
        """
        pinned_dir = usn_record(500, 900, 3, "Temp", parent=(700, 1), directory=True, attributes=0x80010)
        artifact = self.artifact_with_journal(tmp_path, [pinned_dir])
        context = make_context(tmp_path, "mft_entries")

        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [self.LIVE_PARENT, self.ORPHAN], MFT_OUTPUT_NAME)

        orphan = {record["mft_entry"]: record for record in read_records(db_path)}[1000]
        assert orphan["path"] == "\\ProgramData\\Temp\\payload.exe"
        assert orphan["path_source"] == "usn_rewind"
        assert MFTECmdRunner.runner_version >= 2  # raised once for the learned vocabulary (ADR-0060) and again for the year padding

    def test_mft_entries_recovers_the_path_from_the_journal(self, tmp_path):
        artifact = self.artifact_with_journal(tmp_path)
        context = make_context(tmp_path, "mft_entries")

        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [self.LIVE_PARENT, self.ORPHAN], MFT_OUTPUT_NAME)

        records = {record["mft_entry"]: record for record in read_records(db_path)}
        orphan = records[1000]
        assert orphan["path"] == "\\ProgramData\\Temp\\payload.exe"
        assert orphan["path_source"] == "usn_rewind"
        assert orphan["unresolved_path"] == "\\PathUnknown\\Directory with ID 0x00000384-00000003\\payload.exe"
        # The live entry is untouched and still marked as directly observed.
        assert (records[700]["path"], records[700]["path_source"]) == ("\\ProgramData", "mft")

    def test_mft_entries_without_a_journal_records_the_placeholder_but_not_as_a_path(self, tmp_path):
        artifact = ntfs_artifact(tmp_path, "$MFT")
        context = make_context(tmp_path, "mft_entries")

        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [self.ORPHAN], MFT_OUTPUT_NAME)

        (record,) = read_records(db_path)
        assert record["path"] is None
        assert record["path_source"] == "unresolved"
        assert record["unresolved_path"] == "\\PathUnknown\\Directory with ID 0x00000384-00000003\\payload.exe"

    def test_file_timeline_carries_the_recovered_path_on_every_event(self, tmp_path):
        artifact = self.artifact_with_journal(tmp_path)
        context = make_context(tmp_path, "file_timeline")

        db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [self.LIVE_PARENT, self.ORPHAN], MFT_OUTPUT_NAME)

        recovered = [record for record in read_records(db_path) if record["inode"] == "1000-1"]
        assert len(recovered) == 4
        assert {record["path"] for record in recovered} == {"\\ProgramData\\Temp\\payload.exe"}
        assert {record["path_source"] for record in recovered} == {"usn_rewind"}

    def test_the_rewind_reads_the_collected_journal_without_running_mftecmd_on_it(self, tmp_path):
        """USN-031: the tool runs against $MFT only, and no raw output exists for $J."""
        artifact = self.artifact_with_journal(tmp_path)
        context = make_context(tmp_path, "mft_entries")
        inputs: list[str] = []

        def fake_run_tool(command, **_options):  # noqa: ANN001, ANN003, ANN202
            inputs.append(Path(command[command.index("-f") + 1]).name)
            write_jsonl(Path(command[command.index("--json") + 1]) / MFT_OUTPUT_NAME, [self.LIVE_PARENT, self.ORPHAN])
            return subprocess.CompletedProcess(command, 0, "", "")

        with (
            patch.object(mftecmd_module, "run_tool", side_effect=fake_run_tool),
            patch.object(mftecmd_module, "require_tool"),
        ):
            db_path = MFTECmdRunner().run(context=context, tool_path=Path("MFTECmd.exe"), artifact_path=artifact)

        assert inputs == ["$MFT"]
        assert not (tmp_path / "out" / "mft_entries" / "raw" / "mftecmd_usn").exists()
        orphan = {record["mft_entry"]: record for record in read_records(db_path)}[1000]
        assert orphan["path"] == "\\ProgramData\\Temp\\payload.exe"


# ---------------------------------------------------------------------------
# bodyfile (Linux file_timeline)
# ---------------------------------------------------------------------------


class TestBodyfileTimeline:
    def test_expands_each_populated_time_column(self, tmp_path):
        bodyfile = tmp_path / "bodyfile"
        bodyfile.write_text(
            "0|/etc/passwd|261|r/rrwxrwxrwx|0|0|2841|1779473721|1779473722|1779473723|1779473724\n",
            encoding="utf-8",
        )
        context = make_context(tmp_path, "file_timeline")
        context.artifact_type = ArtifactType.BODYFILE

        db_path = BodyfileTimelineRunner().run(context=context, tool_path=Path(), artifact_path=bodyfile)

        records = read_records(db_path)
        assert len(records) == 4
        assert {record["time_kind"] for record in records} == {"atime", "mtime", "ctime", "crtime"}
        assert {record["path"] for record in records} == {"/etc/passwd"}
        assert {record["inode"] for record in records} == {"261"}

    def test_zero_timestamps_are_treated_as_absent(self, tmp_path):
        bodyfile = tmp_path / "bodyfile"
        bodyfile.write_text("0|/tmp/x|9|d/drwxrwxrwx|0|0|0|1779473721|0|0|0\n", encoding="utf-8")
        context = make_context(tmp_path, "file_timeline")
        context.artifact_type = ArtifactType.BODYFILE

        db_path = BodyfileTimelineRunner().run(context=context, tool_path=Path(), artifact_path=bodyfile)

        records = read_records(db_path)
        assert len(records) == 1
        assert records[0]["time_kind"] == "atime"
        assert records[0]["is_dir"] == 1

    def test_epoch_conversion(self):
        assert epoch_to_iso_z("1779473721") == "2026-05-22T18:15:21.000000Z"
        assert epoch_to_iso_z("0") is None
        assert epoch_to_iso_z("") is None

    def test_unrecorded_and_unreadable_epochs_are_distinguished(self):
        # Both yield no timestamp, but only the second one is a parse failure worth
        # reporting: 0 and an empty column are bodyfile's own "not recorded".
        assert is_unrecorded_epoch("0")
        assert is_unrecorded_epoch("")
        assert not is_unrecorded_epoch("not-a-time")

    def test_a_short_line_is_counted_instead_of_dropped_silently(self, tmp_path):
        bodyfile = tmp_path / "bodyfile"
        bodyfile.write_text(
            "0|/etc/passwd|261|r/rrwxrwxrwx|0|0|2841|1779473721|1779473722|1779473723|1779473724\n0|/etc/hosts|262|r/r\n",
            encoding="utf-8",
        )
        context = make_context(tmp_path, "file_timeline")
        context.artifact_type = ArtifactType.BODYFILE

        db_path = BodyfileTimelineRunner().run(context=context, tool_path=Path(), artifact_path=bodyfile)

        assert len(read_records(db_path)) == 4
        malformed = [warning for warning in context.warnings if warning.startswith("W_BODYFILE_MALFORMED_LINE")]
        assert len(malformed) == 1
        assert "count=1" in malformed[0]
        assert "first_line=2" in malformed[0]

    def test_an_unreadable_timestamp_column_is_counted(self, tmp_path):
        bodyfile = tmp_path / "bodyfile"
        bodyfile.write_text(
            "0|/etc/passwd|261|r/rrwxrwxrwx|0|0|2841|not-a-time|1779473722|0|0\n",
            encoding="utf-8",
        )
        context = make_context(tmp_path, "file_timeline")
        context.artifact_type = ArtifactType.BODYFILE

        db_path = BodyfileTimelineRunner().run(context=context, tool_path=Path(), artifact_path=bodyfile)

        # The rest of the row survives; only the column that could not be read is lost.
        records = read_records(db_path)
        assert [record["time_kind"] for record in records] == ["mtime"]
        assert [warning for warning in context.warnings if warning.startswith("W_BODYFILE_TIMESTAMP_UNPARSED")]

    def test_an_out_of_range_timestamp_does_not_abort_the_parse(self, tmp_path):
        bodyfile = tmp_path / "bodyfile"
        bodyfile.write_text(
            "0|/etc/passwd|261|r/rrwxrwxrwx|0|0|2841|99999999999999|1779473722|0|0\n",
            encoding="utf-8",
        )
        context = make_context(tmp_path, "file_timeline")
        context.artifact_type = ArtifactType.BODYFILE

        db_path = BodyfileTimelineRunner().run(context=context, tool_path=Path(), artifact_path=bodyfile)

        assert [record["time_kind"] for record in read_records(db_path)] == ["mtime"]
        assert [warning for warning in context.warnings if warning.startswith("W_BODYFILE_TIMESTAMP_UNPARSED")]

    def test_bytes_replaced_while_decoding_are_reported(self, tmp_path):
        bodyfile = tmp_path / "bodyfile"
        # A path that is not valid UTF-8 still parses, but the path stored is no longer
        # the one on the volume, so the substitution has to reach the operator.
        bodyfile.write_bytes(b"0|/tmp/\xff|261|r/rrwxrwxrwx|0|0|0|1779473721|0|0|0\n")
        context = make_context(tmp_path, "file_timeline")
        context.artifact_type = ArtifactType.BODYFILE

        db_path = BodyfileTimelineRunner().run(context=context, tool_path=Path(), artifact_path=bodyfile)

        assert len(read_records(db_path)) == 1
        assert [warning for warning in context.warnings if warning.startswith("W_BODYFILE_DECODE_REPLACED")]


# ---------------------------------------------------------------------------
# Streaming contract
# ---------------------------------------------------------------------------


class TestStreamingMerge:
    def test_merge_accepts_a_generator(self, tmp_path):
        """The NTFS capabilities produce millions of rows and must never be listed."""
        artifact = tmp_path / "ntfs"
        artifact.mkdir()
        (artifact / "$MFT").write_bytes(b"")
        context = make_context(tmp_path, "mft_entries")
        runner = MFTECmdRunner()

        def generate():
            for index in range(2500):
                yield from runner.build_mft_entry_records(iter([mft_row(EntryNumber=index)]), context)

        db_path = runner._merge_and_export(context=context, incoming=generate())

        assert len(read_records(db_path)) == 2500

    def test_unsupported_artifact_type_is_rejected(self, tmp_path):
        context = make_context(tmp_path, "mft_entries")
        context.artifact_type = ArtifactType.EVTX_DIR

        with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
            MFTECmdRunner().run(context=context, tool_path=Path("MFTECmd.exe"), artifact_path=tmp_path)


# ---------------------------------------------------------------------------
# volume_info ($Boot)
# ---------------------------------------------------------------------------


def boot_sector(**overrides: int) -> bytes:
    """A synthetic $Boot with the geometry of the reference sample."""
    data = bytearray(512)
    data[0:3] = bytes([0xEB, 0x52, 0x90])
    data[3:11] = b"NTFS    "
    struct.pack_into("<H", data, 0x0B, overrides.get("bytes_per_sector", 512))
    data[0x0D] = overrides.get("sectors_per_cluster", 8)
    struct.pack_into("<H", data, 0x0E, 0)
    struct.pack_into("<Q", data, 0x28, overrides.get("total_sectors", 1944909823))
    struct.pack_into("<Q", data, 0x30, 786432)
    struct.pack_into("<Q", data, 0x38, 2)
    struct.pack_into("<b", data, 0x40, overrides.get("mft_entry_size_raw", -10))
    struct.pack_into("<b", data, 0x44, overrides.get("index_entry_size_raw", 1))
    struct.pack_into("<Q", data, 0x48, overrides.get("serial", 0x0CCEF3FACEF3D9C2))
    data[0x1FE:0x200] = bytes([0x55, 0xAA])
    return bytes(data)


class TestBootSector:
    def test_parses_the_reference_geometry(self):
        geometry = parse_boot_sector(boot_sector())

        assert geometry.file_system == "NTFS    "
        assert (geometry.bytes_per_sector, geometry.sectors_per_cluster) == (512, 8)
        assert geometry.cluster_size == 4096
        assert geometry.total_sectors == 1944909823
        assert geometry.volume_serial == "0xCCEF3FACEF3D9C2"
        # The 32-bit form is what LNK / Prefetch / jump lists record.
        assert geometry.volume_serial_32 == "CEF3D9C2"

    def test_negative_size_fields_are_powers_of_two_bytes(self):
        """A positive BPB size counts clusters; a negative one is 2^-n bytes."""
        geometry = parse_boot_sector(boot_sector(mft_entry_size_raw=-10, index_entry_size_raw=1))

        assert geometry.mft_entry_size == 1024
        assert geometry.index_entry_size == 4096

    def test_unusable_geometry_fails_loudly(self):
        with pytest.raises(ValueError, match="E_PARSE_FAILED"):
            parse_boot_sector(boot_sector(bytes_per_sector=0))

    def test_truncated_boot_fails_loudly(self):
        with pytest.raises(ValueError, match="E_PARSE_FAILED"):
            parse_boot_sector(bytes(16))

    @pytest.mark.parametrize(
        ("target_vcn", "cluster_index", "expected"),
        [
            (0, 0, 0),
            # MFT_ClusterIndex is a sector offset, so the observed 0/2/4/6 become
            # records 0-3 of the cluster.
            (0, 2, 1),
            (0, 4, 2),
            (0, 6, 3),
            (1, 0, 4),
            (142661, 0, 570644),
        ],
    )
    def test_mft_entry_conversion(self, target_vcn, cluster_index, expected):
        assert parse_boot_sector(boot_sector()).mft_entry_for(target_vcn, cluster_index) == expected

    def test_cluster_block_offset_counts_512_byte_units_on_a_4kn_volume(self):
        """ClusterBlockOffset does not scale with the sector size (docs/design/10-normalized-schema.md 10.6)."""
        geometry = parse_boot_sector(boot_sector(bytes_per_sector=4096, sectors_per_cluster=2, mft_entry_size_raw=-12))

        assert (geometry.cluster_size, geometry.mft_entry_size) == (8192, 4096)
        assert geometry.mft_entry_for(2, 8) == 5

    def test_mft_entry_conversion_needs_both_positions(self):
        geometry = parse_boot_sector(boot_sector())
        assert geometry.mft_entry_for(None, 0) is None
        assert geometry.mft_entry_for(0, None) is None

    def test_position_the_volume_cannot_hold_is_rejected(self):
        """Not every log record targets the $MFT; TargetVCN is then some other file's VCN."""
        geometry = parse_boot_sector(boot_sector())

        assert geometry.max_mft_entries == 972454911
        assert geometry.mft_entry_for(3812189960, 6) is None
        assert geometry.mft_entry_for(geometry.max_mft_entries // 4, 0) is not None


class TestVolumeInfo:
    def test_emits_one_row_per_artifact(self, tmp_path):
        artifact = ntfs_artifact(tmp_path, "$MFT")
        (artifact / "$Boot").write_bytes(boot_sector())
        context = make_context(tmp_path, "volume_info")

        db_path = VolumeInfoRunner().run(context=context, tool_path=Path(), artifact_path=artifact)

        (record,) = read_records(db_path)
        assert record["cluster_size"] == 4096
        assert record["mft_entry_size"] == 1024
        assert record["volume_serial_32"] == "CEF3D9C2"
        assert record["action"] is None
        assert context.warnings == []

    def test_missing_boot_completes_with_no_rows(self, tmp_path):
        artifact = ntfs_artifact(tmp_path, "$MFT")
        context = make_context(tmp_path, "volume_info")

        db_path = VolumeInfoRunner().run(context=context, tool_path=Path(), artifact_path=artifact)

        assert read_records(db_path) == []
        assert any("W_INPUT_OPTIONAL_FILE_MISSING" in warning for warning in context.warnings)


@pytest.mark.parametrize(
    ("runner_class", "capability", "present"),
    [
        (MFTECmdRunner, "mft_entries", ()),
    ],
)
def test_a_runner_that_completes_empty_for_a_missing_member_still_leaves_the_raw_directory_it_declares(
    tmp_path: Path, runner_class: type, capability: str, present: tuple[str, ...]
) -> None:
    """The completion marker lists the dispatch table's raw paths and the next run checks they exist (docs/design/07「完了マーカーの検証」)."""
    from atoami.runners.catalog import RUNNER_DISPATCH_TABLE  # noqa: PLC0415

    artifact = ntfs_artifact(tmp_path, *present)
    context = make_context(tmp_path, capability)

    runner_class().run(context=context, tool_path=Path("tool.exe"), artifact_path=artifact)

    declared = RUNNER_DISPATCH_TABLE[f"{runner_class.__module__}.{runner_class.__qualname__}"].raw_output_paths
    assert declared
    for relative in declared:
        assert (context.output_dir / capability / relative).is_dir()
