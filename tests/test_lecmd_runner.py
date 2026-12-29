# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, PLR0913

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from atoami.runners.base import RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.lnk.lecmd import LECmdRunner
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch
from tests.tool_output import lecmd_row


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-01",
        artifact_id="lnk-001",
        artifact_type=ArtifactType.LNK_DIR,
        capability="lnk_access",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def test_lecmd_uses_json_directory_and_mp_option(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lecmd_path = tmp_path / "LECmd.exe"
    lecmd_path.write_text("", encoding="utf-8")
    lnk_dir = tmp_path / "lnk"
    lnk_dir.mkdir(parents=True)
    context = _context(tmp_path)

    def _fake_lecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        assert stdout == subprocess.PIPE
        assert command[0] == str(lecmd_path)
        assert "-d" in command
        assert "--json" in command
        # --mp would make LECmd ignore --dt (docs/design/08「.NETツールのカルチャ」).
        assert "--mp" not in command
        assert command[command.index("--dt") + 1] == "yyyy-MM-dd HH':'mm':'ss.fffffffK"
        assert "-f" not in command
        assert "-o" not in command

        raw_dir = Path(command[command.index("--json") + 1])
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / "20260706065604_LECmd_Output.json").write_text("[]", encoding="utf-8")
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake_lecmd)

    runner = LECmdRunner()
    normalized_db_path = runner.run(context=context, tool_path=lecmd_path, artifact_path=lnk_dir)

    assert normalized_db_path.exists()


def test_lecmd_raises_when_tool_output_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lecmd_path = tmp_path / "LECmd.exe"
    lecmd_path.write_text("", encoding="utf-8")
    lnk_dir = tmp_path / "lnk"
    lnk_dir.mkdir(parents=True)
    context = _context(tmp_path)

    patch_tool_launch(monkeypatch, lambda _command, _stdout: (0, "", ""))

    runner = LECmdRunner()
    with pytest.raises(RuntimeError, match="E_TOOL_OUTPUT_MISSING"):
        runner.run(context=context, tool_path=lecmd_path, artifact_path=lnk_dir)


def test_lecmd_raises_on_nonzero_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lecmd_path = tmp_path / "LECmd.exe"
    lecmd_path.write_text("", encoding="utf-8")
    lnk_dir = tmp_path / "lnk"
    lnk_dir.mkdir(parents=True)
    context = _context(tmp_path)

    patch_tool_launch(monkeypatch, lambda _command, _stdout: (2, "", "bad args"))

    runner = LECmdRunner()
    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        runner.run(context=context, tool_path=lecmd_path, artifact_path=lnk_dir)


def test_lecmd_prefers_new_generated_json_over_stale_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lecmd_path = tmp_path / "LECmd.exe"
    lecmd_path.write_text("", encoding="utf-8")
    lnk_dir = tmp_path / "lnk"
    lnk_dir.mkdir(parents=True)
    context = _context(tmp_path)

    raw_dir = context.output_dir / context.capability / "raw" / "lecmd"
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "old.json").write_text("{not-json", encoding="utf-8")

    def _fake_lecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        out_dir = Path(command[command.index("--json") + 1])
        (out_dir / "new_output.json").write_text("[]", encoding="utf-8")
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake_lecmd)

    runner = LECmdRunner()
    normalized_db_path = runner.run(context=context, tool_path=lecmd_path, artifact_path=lnk_dir)

    assert normalized_db_path.exists()


def test_scheduler_dispatch_uses_directory_raw_path_for_lecmd() -> None:
    dispatch = RUNNER_DISPATCH_TABLE["atoami.runners.lnk.lecmd.LECmdRunner"]
    assert dispatch.raw_output_paths == ("raw/lecmd",)


def test_lecmd_promotes_the_target_mft_reference_to_columns(tmp_path: Path) -> None:
    """Joining mft_entries on (entry, sequence) is exact where matching on path is not."""
    record = LECmdRunner()._build_lnk_record(lecmd_row(), _context(tmp_path))

    assert record is not None
    assert record["target_mft_entry"] == 0x3DD44
    assert record["target_mft_sequence"] == 5


def test_lecmd_leaves_the_mft_reference_null_when_the_lnk_has_none(tmp_path: Path) -> None:
    row = lecmd_row()
    del row["TargetMFTEntryNumber"]
    del row["TargetMFTSequenceNumber"]

    record = LECmdRunner()._build_lnk_record(row, _context(tmp_path))

    assert record is not None
    assert record["target_mft_entry"] is None
    assert record["target_mft_sequence"] is None


def test_lecmd_stores_the_tracker_mac_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """LECmd's field is MachineMACAddress; reading MACAddress left the column empty."""
    lecmd_path = tmp_path / "LECmd.exe"
    lecmd_path.write_text("", encoding="utf-8")
    lnk_dir = tmp_path / "lnk"
    lnk_dir.mkdir(parents=True)

    def _fake_lecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        raw_dir = Path(command[command.index("--json") + 1])
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / "20260706065604_LECmd_Output.json").write_text(json.dumps([lecmd_row()]), encoding="utf-8")
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake_lecmd)

    db_path = LECmdRunner().run(context=_context(tmp_path), tool_path=lecmd_path, artifact_path=lnk_dir)

    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("SELECT mac_addr FROM lnk_files").fetchall() == [("00:50:56:c0:00:08",)]
    finally:
        conn.close()


def test_lecmd_records_the_target_creation_time(tmp_path: Path) -> None:
    """LECmd's field is TargetCreated; reading TargetCreate dropped the event silently."""
    record = LECmdRunner()._build_lnk_record(lecmd_row(), _context(tmp_path))

    assert record is not None
    assert ("CREATE", "2026-06-09T05:28:43.206249Z", "target_created") in record["timestamps"]


def _lnk_files_schema_before_the_mft_columns(db_path: Path) -> None:
    """Create lnk_files as it stood before target_mft_entry/target_mft_sequence were added."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE lnk_files (
                id INTEGER PRIMARY KEY,
                _host_id TEXT,
                _artifact_id TEXT,
                _source TEXT,
                local_path TEXT,
                target_id_path TEXT,
                arguments TEXT,
                size INTEGER,
                relative_path TEXT,
                working_directory TEXT,
                volume_serial TEXT,
                volume_label TEXT,
                machine_id TEXT,
                mac_addr TEXT,
                source_file TEXT,
                details TEXT,
                UNIQUE(_host_id, _artifact_id, _source, local_path, arguments, relative_path,
                        working_directory, volume_serial, machine_id, source_file)
            )
            """,
        )
        conn.execute(
            """
            CREATE TABLE records (
                id INTEGER PRIMARY KEY,
                lnk_file_id INTEGER,
                action TEXT,
                timestamp TEXT,
                timestamp_unix_ms INTEGER,
                FOREIGN KEY (lnk_file_id) REFERENCES lnk_files(id)
            )
            """,
        )
        conn.commit()
    finally:
        conn.close()


def test_lecmd_recreates_a_lnk_files_table_predating_the_mft_columns(tmp_path: Path) -> None:
    """CREATE TABLE IF NOT EXISTS left the old table in place, so the INSERT named a missing column.

    Observed on a case whose normalized.sqlite was written before the columns existed:
    "table lnk_files has no column named target_mft_entry".
    """
    context = _context(tmp_path)
    _lnk_files_schema_before_the_mft_columns(tmp_path / "out" / "lnk_access" / "normalized.sqlite")
    runner = LECmdRunner()
    record = runner._build_lnk_record(lecmd_row(), context)
    assert record is not None

    db_path = runner._merge_and_export(context=context, incoming=[record])

    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("SELECT target_mft_entry, target_mft_sequence FROM lnk_files").fetchall() == [(0x3DD44, 5)]
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 3
    finally:
        conn.close()


# --- Errors LECmd prints and still exits 0 on (docs/design/14「warning code定義（LECmd Runner）」) ---

_SOURCE = "atoami.runners.lnk.lecmd.LECmdRunner"


def _lecmd_output(lnk_dir: Path) -> str:
    """LECmd 2026.5.0's stdout over a directory holding four broken shortcuts."""
    return (
        "Warning: Administrator privileges not found!\n"
        f"Looking for lnk files in {lnk_dir}\n\n"
        "Found 6 files\n\n"
        f"Processing {lnk_dir}/garbage.lnk\n\n"
        f"Error opening {lnk_dir}/garbage.lnk. Message: File ({lnk_dir}/garbage.lnk) has an invalid signature! Is it a valid LNK file?\n"
        f"System.Exception: File ({lnk_dir}/garbage.lnk) has an invalid signature! Is it a valid LNK file?\n"
        "   at Lnk.LnkFile..ctor(Byte[] rawBytes, String sourceFile, Int32 codepage)\n\n"
        f"Error opening {lnk_dir}/sub/junk.lnk. Message: File ({lnk_dir}/sub/junk.lnk) has an invalid signature! Is it a valid LNK file?\n"
        f"Error opening {lnk_dir}/empty.lnk. Message: Index was outside the bounds of the array.\n"
        "System.IndexOutOfRangeException: Index was outside the bounds of the array.\n\n"
        "Processed 3 out of 6 files in 0.1527 seconds\n\n"
        "Failed files\n"
        f"  {lnk_dir}/garbage.lnk ==> (File ({lnk_dir}/garbage.lnk) has an invalid signature! Is it a valid LNK file?)\n"
        f"  {lnk_dir}/sub/junk.lnk ==> (File ({lnk_dir}/sub/junk.lnk) has an invalid signature! Is it a valid LNK file?)\n"
        f"  {lnk_dir}/empty.lnk ==> (Index was outside the bounds of the array.)\n\n"
        "Error exporting data! Error: No space left on device\n"
    )


def test_errors_lecmd_prints_become_one_warning_per_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """LECmd exits 0 when some shortcuts fail, so those rows would silently be missing."""
    lecmd_path = tmp_path / "LECmd.exe"
    lecmd_path.write_text("", encoding="utf-8")
    lnk_dir = tmp_path / "lnk"
    (lnk_dir / "sub").mkdir(parents=True)
    for name in ("garbage.lnk", "sub/junk.lnk", "empty.lnk"):
        (lnk_dir / name).write_bytes(b"")
    context = _context(tmp_path)

    def _fake_lecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        raw_dir = Path(command[command.index("--json") + 1])
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / "20260706065604_LECmd_Output.json").write_text(json.dumps(lecmd_row(SourceFile=str(lnk_dir / "Evernote.lnk"))), encoding="utf-8")
        return 0, _lecmd_output(lnk_dir), ""

    patch_tool_launch(monkeypatch, _fake_lecmd)

    LECmdRunner().run(context=context, tool_path=lecmd_path, artifact_path=lnk_dir)

    prefix = f"W_LECMD_ERROR: capability=lnk_access source={_SOURCE}"
    assert context.warnings == [
        # Not about one shortcut, so nothing to name.
        f"{prefix} reason=Error exporting data! Error: No space left on device count=1",
        # The shortcut's own path inside the message is replaced, so the two are one kind.
        f"{prefix} reason=File (<file>) has an invalid signature! Is it a valid LNK file? count=2 first=garbage.lnk",
        f"{prefix} reason=Index was outside the bounds of the array. count=1 first=empty.lnk",
    ]


def test_a_run_where_every_shortcut_failed_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """LECmd writes no JSON at all then, and a failed task keeps no warnings."""
    lecmd_path = tmp_path / "LECmd.exe"
    lecmd_path.write_text("", encoding="utf-8")
    lnk_dir = tmp_path / "lnk"
    lnk_dir.mkdir(parents=True)
    (lnk_dir / "a.lnk").write_bytes(b"")
    output = (
        f"Error opening {lnk_dir}/a.lnk. Message: File ({lnk_dir}/a.lnk) has an invalid signature! Is it a valid LNK file?\n"
        "Processed 0 out of 1 files in 0.0133 seconds\n"
    )
    patch_tool_launch(monkeypatch, lambda _command, _stdout: (0, output, ""))

    with pytest.raises(RuntimeError) as failure:
        LECmdRunner().run(context=_context(tmp_path), tool_path=lecmd_path, artifact_path=lnk_dir)

    message = str(failure.value)
    assert message.startswith("E_TOOL_OUTPUT_MISSING: lecmd output not found under directory: ")
    assert message.endswith(
        "(LECmd errors: reason=File (<file>) has an invalid signature! Is it a valid LNK file? count=1 first=a.lnk)",
    )


def test_lecmd_keeps_where_else_a_shortcut_names_its_target_and_what_is_wrong_with_it(tmp_path: Path) -> None:
    """A shortcut with neither LinkInfo nor shell items has no local_path and no target_id_path (ADR-0291)."""
    values = {
        "EnvironmentVariables": r"%SystemRoot%\System32\cmd.exe",
        "IconLocation": r"C:\Windows\System32\imageres.dll",
        "ShowWindow": "SwShowminnoactive",
        "Anomalies": "Arguments are 692 characters long | Arguments contain 600 consecutive whitespace characters",
    }
    plain = {key: value for key, value in lecmd_row().items() if key not in values}

    records = list(LECmdRunner().build_lnk_access_records([plain | values, plain], _context(tmp_path)))

    columns = ("environment_variables", "icon_location", "show_window", "anomalies")
    assert [records[0][column] for column in columns] == list(values.values())
    assert [records[1][column] for column in columns] == [None, None, None, None]
