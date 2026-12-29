# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""NTF-001 to NTF-005: MFTECmd always runs with ``--at``, ``fn_*`` are real values, and ``file_timeline`` is keyed on its source row (ADR-0139)."""

# ruff: noqa: S101

from __future__ import annotations

import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from atoami.config import load_runtime_config
from atoami.runners.disk import mftecmd as mftecmd_module
from atoami.runners.disk.mftecmd import MFTECmdRunner
from atoami.runners.source_files import W_SOURCE_FILE_OUTSIDE_ARTIFACT
from atoami.vocabulary import ArtifactType
from tests.test_ntfs_runners import (
    MFT_OUTPUT_NAME,
    BodyfileTimelineRunner,
    _runner_config,
    make_context,
    mft_row,
    ntfs_artifact,
    read_records,
    run_mftecmd_runner,
    write_jsonl,
)

MFTECMD = "atoami.runners.disk.mftecmd.MFTECmdRunner"
NO_DUPLICATES = "W_STORE_DUPLICATE_RECORDS"
SI_TIMES = {
    "Created0x10": "2026-05-22T18:15:21.4200435+00:00",
    "LastModified0x10": "2026-05-22T18:15:22.4200435+00:00",
    "LastRecordChange0x10": "2026-05-22T18:15:23.4200435+00:00",
    "LastAccess0x10": "2026-05-22T18:15:24.4200435+00:00",
}
FN_NAMES = ("Created0x30", "LastModified0x30", "LastRecordChange0x30", "LastAccess0x30")


@pytest.mark.parametrize("options", [{}, {"recover_slack": True}, {"dos_names": True}, {"recover_slack": True, "dos_names": True}])
def test_mftecmd_is_always_given_at(tmp_path: Path, options: dict[str, bool]) -> None:
    """NTF-001."""
    artifact = ntfs_artifact(tmp_path, "$MFT")
    context = make_context(tmp_path, "mft_entries", runner_config=_runner_config(mftecmd=options))
    seen: list[list[str]] = []

    def fake_run_tool(command: list[str], **_options: object) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        write_jsonl(Path(command[command.index("--json") + 1]) / MFT_OUTPUT_NAME, [mft_row()])
        return subprocess.CompletedProcess(command, 0, "", "")

    with patch.object(mftecmd_module, "run_tool", side_effect=fake_run_tool), patch.object(mftecmd_module, "require_tool"):
        MFTECmdRunner().run(context=context, tool_path=Path("MFTECmd.exe"), artifact_path=artifact)

    assert seen[0].count("--at") == 1


def test_a_configuration_that_sets_all_timestamps_is_rejected(tmp_path: Path) -> None:
    """NTF-001: the switch is not configurable any more, so an old file that names it fails as an unknown key."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "capabilities:\n"
        "  mft_entries:\n"
        "    artifact_types: [ntfs_metadata_dir]\n"
        "    runners:\n"
        f"      - class: {MFTECMD}\n"
        "        os: [windows]\n"
        "        enabled: true\n"
        "        mftecmd:\n"
        "          all_timestamps: true\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(config_path)


def test_fn_columns_hold_the_actual_values_and_are_null_only_without_a_0x30_time(tmp_path: Path) -> None:
    """NTF-002: a 0x30 time equal to the 0x10 one is still stored; a row MFTECmd wrote no 0x30 time for has null."""
    artifact = ntfs_artifact(tmp_path, "$MFT")
    context = make_context(tmp_path, "mft_entries")
    same = mft_row(EntryNumber=1, **SI_TIMES, **dict(zip(FN_NAMES, SI_TIMES.values(), strict=True)))
    different = mft_row(EntryNumber=2, **SI_TIMES, Created0x30="2019-01-01T00:00:00.0000000+00:00")
    none = mft_row(EntryNumber=3, **SI_TIMES)

    db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, [same, different, none], MFT_OUTPUT_NAME)

    by_entry = {record["mft_entry"]: record for record in read_records(db_path)}
    assert by_entry[1]["fn_created"] == by_entry[1]["created"] == "2026-05-22T18:15:21.420043Z"
    assert by_entry[1]["fn_accessed"] == by_entry[1]["accessed"]
    assert by_entry[2]["fn_created"] == "2019-01-01T00:00:00.000000Z"
    assert by_entry[2]["fn_modified"] is None
    assert all(by_entry[3][column] is None for column in ("fn_created", "fn_modified", "fn_accessed", "fn_mft_modified"))


def test_file_timeline_has_the_eight_kinds_and_skips_an_fn_equal_to_its_si(tmp_path: Path) -> None:
    """NTF-003: ``--at`` writes every 0x30 time, and only those that differ are events."""
    artifact = ntfs_artifact(tmp_path, "$MFT")
    context = make_context(tmp_path, "file_timeline")
    differing = {name: f"2019-01-01T00:00:0{index}.0000000+00:00" for index, name in enumerate(FN_NAMES)}
    equal = dict(zip(FN_NAMES, SI_TIMES.values(), strict=True))

    db_path = run_mftecmd_runner(
        MFTECmdRunner(),
        context,
        artifact,
        [mft_row(EntryNumber=1, **SI_TIMES, **differing), mft_row(EntryNumber=2, **SI_TIMES, **equal)],
        MFT_OUTPUT_NAME,
    )

    records = read_records(db_path)
    assert {record["time_kind"] for record in records if record["inode"] == "1-1"} == {
        "crtime",
        "mtime",
        "ctime",
        "atime",
        "fn_crtime",
        "fn_mtime",
        "fn_ctime",
        "fn_atime",
    }
    assert {record["time_kind"] for record in records if record["inode"] == "2-1"} == {"crtime", "mtime", "ctime", "atime"}
    assert not any("timestamp_type" in record for record in records)


def test_file_timeline_rows_are_told_apart_by_their_source_row(tmp_path: Path) -> None:
    """NTF-004: a deleted and a live entry on one path and time, and two rows without a path, are all kept."""
    artifact = ntfs_artifact(tmp_path, "$MFT")
    context = make_context(tmp_path, "file_timeline")
    no_path = {"ParentPath": None, "FileName": None}
    rows = [
        mft_row(EntryNumber=500, SequenceNumber=2, InUse=False, **SI_TIMES),
        mft_row(EntryNumber=900, SequenceNumber=1, **SI_TIMES),
        mft_row(EntryNumber=7, **SI_TIMES, **no_path),
        mft_row(EntryNumber=7, **SI_TIMES, **no_path),
    ]

    db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, rows, MFT_OUTPUT_NAME)

    records = read_records(db_path)
    assert len(records) == 16
    assert sorted({(record["row_index"], record["source_file"]) for record in records}) == [(0, "$MFT"), (1, "$MFT"), (2, "$MFT"), (3, "$MFT")]
    assert not any(NO_DUPLICATES in warning for warning in context.warnings)


def test_a_bodyfile_row_index_counts_the_lines_it_dropped(tmp_path: Path) -> None:
    """NTF-004: identical lines are two rows, and the line a malformed one takes is still counted."""
    line = "0|/etc/passwd|261|r/rrwxrwxrwx|0|0|2841|1779473721|1779473722|1779473723|1779473724"
    bodyfile = tmp_path / "evidence" / "bodyfile"
    bodyfile.parent.mkdir()
    bodyfile.write_text(f"{line}\nnot|a|bodyfile|line\n{line}\n", encoding="utf-8")
    context = make_context(tmp_path, "file_timeline")
    context.artifact_type = ArtifactType.BODYFILE

    db_path = BodyfileTimelineRunner().run(context=context, tool_path=Path(), artifact_path=bodyfile)

    records = read_records(db_path)
    assert len(records) == 8
    assert sorted({(record["row_index"], record["source_file"]) for record in records}) == [(0, "bodyfile"), (2, "bodyfile")]
    assert not any(NO_DUPLICATES in warning for warning in context.warnings)


def test_source_file_is_the_mft_in_the_artifact_and_leaves_details(tmp_path: Path) -> None:
    """NTF-005: the path MFTECmd printed, relative to the artifact; one that is not under it keeps its path and is counted once."""
    artifact = ntfs_artifact(tmp_path, "$MFT")
    outside = tmp_path / "elsewhere" / "$MFT"
    context = make_context(tmp_path, "mft_entries")
    rows = [mft_row(EntryNumber=1), mft_row(EntryNumber=2, SourceFile=str(outside)), mft_row(EntryNumber=3, SourceFile=str(outside))]

    db_path = run_mftecmd_runner(MFTECmdRunner(), context, artifact, rows, MFT_OUTPUT_NAME)

    assert [(record["mft_entry"], record["source_file"]) for record in read_records(db_path)] == [(1, "$MFT"), (2, str(outside)), (3, str(outside))]
    with closing(sqlite3.connect(db_path)) as conn:
        assert not any("SourceFile" in details for (details,) in conn.execute("SELECT details FROM records"))
    [warning] = [warning for warning in context.warnings if warning.startswith(W_SOURCE_FILE_OUTSIDE_ARTIFACT)]
    assert warning == f"{W_SOURCE_FILE_OUTSIDE_ARTIFACT}: capability=mft_entries source={MFTECMD} count=2 first={outside}"
