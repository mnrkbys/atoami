# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import RunContext
from atoami.runners.prefetch.pecmd import PECmdRunner, run_pecmd_on_prefetch_dir
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch
from tests.tool_output import pecmd_multi_volume_row, pecmd_path_list_row

if TYPE_CHECKING:
    from atoami.runners.schema import ChildTableSpec


def _read_records_from_db(path: Path) -> list[dict[str, object]]:
    json_path = path.parent / "_test_readback.json"
    PECmdRunner.export_db_to_json(db_path=path, json_path=json_path)
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    finally:
        if json_path.exists():
            json_path.unlink()


def _merge_records(db_path: Path, incoming: list[dict[str, object]]) -> RunContext:
    """Merge prefetch records into ``db_path`` and return the context holding any warnings."""
    context = RunContext(
        host_id="host-1",
        artifact_id="pf-001",
        artifact_type=ArtifactType.PREFETCH_DIR,
        capability="prefetch_execution",
        output_dir=db_path.parent,
    )
    PECmdRunner()._merge_records(normalized_db_path=db_path, incoming=incoming, context=context)
    return context


def test_run_pecmd_on_prefetch_dir_executes_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pecmd_path = tmp_path / "PECmd.exe"
    pecmd_path.write_text("", encoding="utf-8")
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    output_path = tmp_path / "out" / "pecmd_output.json"

    def _fake_pecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        assert stdout == subprocess.PIPE
        assert command[0] == str(pecmd_path)
        assert command[1] == "-d"
        assert command[2] == str(prefetch_dir)
        assert command[3] == "--json"
        assert command[4] == str(output_path.parent)
        assert command[5] == "--jsonf"
        assert command[6] == "pecmd_output.json"
        assert "--mp" not in command
        assert command[command.index("--dt") + 1] == "yyyy-MM-dd HH':'mm':'ss.fffffffK"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("[]", encoding="utf-8")
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake_pecmd)

    run_pecmd_on_prefetch_dir(pecmd_path=pecmd_path, prefetch_dir=prefetch_dir, output_path=output_path)

    assert output_path.exists()


def test_run_pecmd_on_prefetch_dir_raises_on_nonzero_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pecmd_path = tmp_path / "PECmd.exe"
    pecmd_path.write_text("", encoding="utf-8")
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    output_path = tmp_path / "out" / "pecmd_output.json"

    patch_tool_launch(monkeypatch, lambda _command, _stdout: (2, "", "bad args"))

    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        run_pecmd_on_prefetch_dir(pecmd_path=pecmd_path, prefetch_dir=prefetch_dir, output_path=output_path)


def test_merge_records_is_idempotent_for_same_source(tmp_path: Path) -> None:
    db_path = tmp_path / "normalized.sqlite"
    record = {
        "_source": "RunnerA",
        "_artifact_id": "pf-001",
        "_host_id": "host-1",
        "executable_name": "cmd.exe",
        "pf_hash": "ABCD1234",
        "size": 12345,
        "run_count": 5,
        "source_file": "C:/Windows/System32/cmd.exe",
        "files_loaded": [],
        "execution_timestamps": [("2026-04-15T01:29:30Z", "last_run"), ("2026-04-14T10:00:00Z", "previous_run_0")],
    }

    _merge_records(db_path, [record])
    _merge_records(db_path, [record])

    with sqlite3.connect(db_path) as conn:
        pf_count = conn.execute("SELECT COUNT(*) FROM pf_files").fetchone()[0]
        rec_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    assert pf_count == 1
    assert rec_count == 2


def test_merge_records_keeps_same_record_from_different_sources(tmp_path: Path) -> None:
    db_path = tmp_path / "normalized.sqlite"
    base = {
        "_artifact_id": "pf-001",
        "_host_id": "host-1",
        "executable_name": "cmd.exe",
        "pf_hash": "ABCD1234",
        "size": 12345,
        "run_count": 5,
        "source_file": "C:/Windows/System32/cmd.exe",
        "files_loaded": [],
        "execution_timestamps": [("2026-04-15T01:29:30Z", "last_run"), ("2026-04-14T10:00:00Z", "previous_run_0")],
    }
    first = {"_source": "RunnerA", **base}
    second = {"_source": "RunnerB", **base}

    _merge_records(db_path, [first, second])

    records = _read_records_from_db(db_path)
    assert len(records) == 4
    assert {str(record["_source"]) for record in records} == {"RunnerA", "RunnerB"}


def test_pecmd_runner_rejects_disk_image_for_now(tmp_path: Path) -> None:
    pecmd_path = tmp_path / "PECmd.exe"
    pecmd_path.write_text("", encoding="utf-8")
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    context = RunContext(
        host_id="host-1",
        artifact_id="disk-001",
        artifact_type=ArtifactType.DISK_IMAGE,
        capability="prefetch_execution",
        output_dir=tmp_path / "out",
    )

    runner = PECmdRunner()
    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        runner.run(context=context, tool_path=pecmd_path, artifact_path=prefetch_dir)


def test_pecmd_runner_persists_detected_full_path_in_pf_files(tmp_path: Path) -> None:
    """Verify detected_full_path is stored in pf_files table after merge."""
    db_path = tmp_path / "normalized.sqlite"
    incoming = [
        {
            "_source": "atoami.runners.prefetch.pecmd.PECmdRunner",
            "_artifact_id": "pf-001",
            "_host_id": "host-1",
            "executable_name": "cmd.exe",
            "pf_hash": "ABCD1234",
            "size": 12345,
            "run_count": 5,
            "source_file": "C:\\Windows\\System32\\cmd.exe",
            "files_loaded": ["C:\\Windows\\System32\\kernel32.dll", "C:\\Windows\\System32\\cmd.exe"],
            "detected_full_path": "C:\\Windows\\System32\\cmd.exe",
            "execution_timestamps": [("2026-04-15T01:29:30Z", "last_run")],
        },
    ]
    _merge_records(db_path, incoming)

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT detected_full_path FROM pf_files WHERE executable_name = ?",
            ("cmd.exe",),
        ).fetchone()
    assert row is not None
    assert row[0] == "C:\\Windows\\System32\\cmd.exe"


def test_pecmd_runner_persists_null_detected_full_path(tmp_path: Path) -> None:
    """Verify detected_full_path is null when no match in files_loaded."""
    db_path = tmp_path / "normalized.sqlite"

    runner = PECmdRunner()
    context = RunContext(
        host_id="host-1",
        artifact_id="pf-002",
        artifact_type=ArtifactType.PREFETCH_DIR,
        capability="prefetch",
        output_dir=tmp_path,
    )
    records = runner.build_prefetch_execution_records(
        rows=[
            {
                "ExecutableName": "unknown.exe",
                "FilesLoaded": "C:\\Windows\\System32\\kernel32.dll",
                "SourceFilename": "C:\\Windows\\System32\\unknown.exe",
                "Hash": "EFGH5678",
                "Size": 0,
                "RunCount": 0,
                "Volume0Serial": "",
            },
        ],
        context=context,
    )

    _merge_records(db_path, records)

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT detected_full_path FROM pf_files WHERE executable_name = ?",
            ("unknown.exe",),
        ).fetchone()
    assert row is not None
    # No candidate matched, which chapter 10 stores as null so that
    # `detected_full_path IS NULL` selects the unresolved entries (ADR-0009).
    assert row[0] is None


def test_find_prefetch_matches_longest_prefix_match_truncated_name() -> None:
    """Verify longest prefix match when ExecutableName is truncated (30-char limit)."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    # 148.0.7778.167_CHROME_INSTALL → truncated from full installer name
    detected, validated, candidates = _find_prefetch_matches(
        executable_name="148.0.7778.167_CHROME_INSTALL",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=[
            "\\\\VOLUME{01d86d2e94bf7977-2e94f689}\\\\WINDOWS\\\\SYSTEMTEMP\\\\GOOGLEUPDATER_CHROME_UNPACKER_BEGINUNZIPPING37560_832774466\\\\148.0.7778.167_CHROME_INSTALLER_UNCOMPRESSED.EXE",
        ],
    )
    assert (
        detected
        == "\\\\VOLUME{01d86d2e94bf7977-2e94f689}\\\\WINDOWS\\\\SYSTEMTEMP\\\\GOOGLEUPDATER_CHROME_UNPACKER_BEGINUNZIPPING37560_832774466\\\\148.0.7778.167_CHROME_INSTALLER_UNCOMPRESSED.EXE"
    )
    assert validated is False  # 0x0ABCD123 is not the hash of this path
    assert candidates == []


def test_find_prefetch_matches_longest_prefix_match_missing_last_char() -> None:
    """Verify prefix match when ExecutableName is missing the last character."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    # CEFSHARP.BROWSERSUBPROCESS.EX → truncated from .EXE
    detected, validated, candidates = _find_prefetch_matches(
        executable_name="CEFSHARP.BROWSERSUBPROCESS.EX",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=[
            "\\\\VOLUME{01d86d2e94bf7977-2e94f689}\\\\USERS\\\\ALICE\\\\APPDATA\\\\LOCAL\\\\0INSTALL.NET\\\\IMPLEMENTATIONS\\\\SHA256NEW_BKTKEWCIR7C4BCMWF3GJC2FQGDNFGNL34Z4LRSEAN3K6LCCTSV7A\\\\CEFSHARP.BROWSERSUBPROCESS.EXE",
        ],
    )
    assert (
        detected
        == "\\\\VOLUME{01d86d2e94bf7977-2e94f689}\\\\USERS\\\\ALICE\\\\APPDATA\\\\LOCAL\\\\0INSTALL.NET\\\\IMPLEMENTATIONS\\\\SHA256NEW_BKTKEWCIR7C4BCMWF3GJC2FQGDNFGNL34Z4LRSEAN3K6LCCTSV7A\\\\CEFSHARP.BROWSERSUBPROCESS.EXE"
    )
    assert validated is False
    assert candidates == []


def test_find_prefetch_matches_exact_match_takes_precedence_over_prefix() -> None:
    """Verify exact match is preferred over prefix match."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="foo.exe",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=[
            "C:\\\\Apps\\\\foobar.exe",  # prefix match (foo.exe matches foobar.exe prefix)
            "C:\\\\Apps\\\\foo.exe",  # exact match
        ],
    )
    assert detected == "C:\\\\Apps\\\\foo.exe"
    assert validated is False
    assert candidates == []


def test_find_prefetch_matches_no_match_returns_none() -> None:
    """Verify (None, None, []) is returned when no prefix match exists."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="nonexistent.exe",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=[
            "C:\\\\Windows\\\\System32\\\\kernel32.dll",
            "C:\\\\Windows\\\\System32\\\\ntdll.dll",
        ],
    )
    assert detected is None
    assert validated is None
    assert candidates == []


def test_find_prefetch_matches_empty_executable_name_returns_none() -> None:
    """Verify (None, None, []) is returned when executable_name is empty."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=["C:\\\\Apps\\\\foo.exe"],
    )
    assert detected is None
    assert validated is None
    assert candidates == []


def test_find_prefetch_matches_empty_files_loaded_returns_none() -> None:
    """Verify (None, None, []) is returned when files_loaded is empty."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="foo.exe",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=[],
    )
    assert detected is None
    assert validated is None
    assert candidates == []


def test_find_prefetch_matches_multiple_exact_matches_returns_ambiguous() -> None:
    """Verify (None, None, [candidates]) is returned when multiple exact matches exist and none carries the hash."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="foo.exe",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=[
            "C:\\\\Apps\\\\foo.exe",
            "D:\\\\Backup\\\\foo.exe",
        ],
    )
    assert detected is None
    assert validated is None
    assert len(candidates) == 2
    assert set(candidates) == {"C:\\\\Apps\\\\foo.exe", "D:\\\\Backup\\\\foo.exe"}


def test_find_prefetch_matches_multiple_prefix_matches_returns_ambiguous() -> None:
    """Verify (None, None, [candidates]) is returned when multiple prefix matches exist."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="148.0.7778.167_CHROME_INSTALL",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=[
            "C:\\\\Program Files\\\\Google\\\\Updater\\\\148.0.7778.167_CHROME_INSTALLER_UNCOMPRESSED.EXE",
            "D:\\\\Temp\\\\148.0.7778.167_CHROME_INSTALL_NEW.EXE",
        ],
    )
    assert detected is None
    assert validated is None
    assert len(candidates) == 2
    assert set(candidates) == {
        "C:\\\\Program Files\\\\Google\\\\Updater\\\\148.0.7778.167_CHROME_INSTALLER_UNCOMPRESSED.EXE",
        "D:\\\\Temp\\\\148.0.7778.167_CHROME_INSTALL_NEW.EXE",
    }


def test_prefetch_record_includes_details_when_ambiguous(tmp_path: Path) -> None:
    """Verify details.path_match_candidates is set when multiple candidates match."""
    from atoami.runners.base import RunContext
    from atoami.runners.prefetch.pecmd import PECmdRunner

    runner = PECmdRunner()
    context = RunContext(
        host_id="host-1",
        artifact_id="pf-002",
        artifact_type=ArtifactType.PREFETCH_DIR,
        capability="prefetch",
        output_dir=tmp_path,
    )

    record = runner._prefetch_record(
        source={
            "ExecutableName": "148.0.7778.167_CHROME_INSTALL",
            # PECmd's own form: entries joined with ", ", each starting at the device name.
            "FilesLoaded": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\PROGRAM FILES\\GOOGLE\\UPDATER\\148.0.7778.167_CHROME_INSTALLER_UNCOMPRESSED.EXE, "
            "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\TEMP\\148.0.7778.167_CHROME_INSTALL_NEW.EXE",
            "SourceFilename": "C:\\\\Windows\\\\System32\\\\148.0.7778.167_CHROME_INSTALL.PF",
            "Hash": "ABCD1234",
            "Size": 0,
            "RunCount": 0,
            "Volume0Serial": "",
        },
        context=context,
    )

    assert record["detected_full_path"] is None
    assert record.get("details") is not None
    details = json.loads(record["details"])  # type: ignore[union-attr]
    assert "path_match_candidates" in details
    assert len(details["path_match_candidates"]) == 2


def test_prefetch_record_marks_the_unique_candidate_unconfirmed_when_the_hash_cannot_be_read(tmp_path: Path) -> None:
    """Exactly one candidate is stored, but the unparsable Hash confirms nothing."""
    from atoami.runners.base import RunContext
    from atoami.runners.prefetch.pecmd import PECmdRunner

    runner = PECmdRunner()
    context = RunContext(
        host_id="host-1",
        artifact_id="pf-002",
        artifact_type=ArtifactType.PREFETCH_DIR,
        capability="prefetch",
        output_dir=tmp_path,
    )

    record = runner._prefetch_record(
        source={
            "ExecutableName": "CEFSHARP.BROWSERSUBPROCESS.EX",
            "FilesLoaded": "C:\\\\Users\\\\User\\\\AppData\\\\Local\\\\0Install\\\\CEFSharp.BrowserSubprocess.exe",
            "SourceFilename": "C:\\\\Windows\\\\System32\\\\CEFSHARP.BROWSERSUBPROCESS.PF",
            "Hash": "EFGH5678",
            "Size": 0,
            "RunCount": 0,
            "Volume0Serial": "",
        },
        context=context,
    )

    assert record["detected_full_path"] == "C:\\\\Users\\\\User\\\\AppData\\\\Local\\\\0Install\\\\CEFSharp.BrowserSubprocess.exe"
    assert json.loads(record["details"]) == {"full_path_validated": False}  # type: ignore[union-attr]


def test_prefetch_record_excludes_details_when_no_match(tmp_path: Path) -> None:
    """Verify details is not set when no candidate matches."""
    from atoami.runners.base import RunContext
    from atoami.runners.prefetch.pecmd import PECmdRunner

    runner = PECmdRunner()
    context = RunContext(
        host_id="host-1",
        artifact_id="pf-002",
        artifact_type=ArtifactType.PREFETCH_DIR,
        capability="prefetch",
        output_dir=tmp_path,
    )

    record = runner._prefetch_record(
        source={
            "ExecutableName": "unknown.exe",
            "FilesLoaded": ["C:\\\\Windows\\\\System32\\\\kernel32.dll"],
            "SourceFilename": "C:\\\\Windows\\\\System32\\\\unknown.PF",
            "Hash": "IJKL9012",
            "Size": 0,
            "RunCount": 0,
            "Volume0Serial": "",
        },
        context=context,
    )

    assert record["detected_full_path"] is None
    assert record.get("details") is None


def test_export_includes_path_match_candidates_when_match_is_ambiguous(tmp_path: Path) -> None:
    """details must survive the merge/export round trip.

    An ambiguous prefix match is only visible to a reader through the exported
    records, so storing details without exporting it loses the finding
    (docs/design/10-normalized-schema.md prefetch_execution).
    """
    db_path = tmp_path / "normalized.sqlite"
    candidates = [
        r"C:\Program Files\App\SOME_VERY_LONG_APPLICATION_NAME.EXE",
        r"C:\Program Files\App\SOME_VERY_LONG_APPLICATION_NAME_HELPER.EXE",
    ]
    incoming = [
        {
            "_source": "atoami.runners.prefetch.pecmd.PECmdRunner",
            "_artifact_id": "pf-001",
            "_host_id": "host-1",
            "executable_name": "SOME_VERY_LONG_APPLICATION",
            "pf_hash": "ABCD1234",
            "size": 0,
            "run_count": 1,
            "source_file": r"C:\Windows\Prefetch\SOME_VERY_LONG_APPLICATION-ABCD1234.pf",
            "files_loaded": candidates,
            "detected_full_path": None,
            "details": json.dumps({"path_match_candidates": candidates}),
            "execution_timestamps": [("2026-04-15T01:29:30Z", "last_run")],
        },
    ]
    _merge_records(db_path, incoming)

    records = _read_records_from_db(db_path)

    assert len(records) == 1
    assert records[0]["details"] == {"path_match_candidates": candidates}


def test_export_reports_empty_details_when_match_is_unique(tmp_path: Path) -> None:
    """A record carrying no extra fields exports details as an empty JSON object."""
    db_path = tmp_path / "normalized.sqlite"
    incoming = [
        {
            "_source": "atoami.runners.prefetch.pecmd.PECmdRunner",
            "_artifact_id": "pf-001",
            "_host_id": "host-1",
            "executable_name": "cmd.exe",
            "pf_hash": "ABCD1234",
            "size": 0,
            "run_count": 1,
            "source_file": r"C:\Windows\Prefetch\CMD.EXE-ABCD1234.pf",
            "files_loaded": [r"C:\Windows\System32\cmd.exe"],
            "detected_full_path": r"C:\Windows\System32\cmd.exe",
            "execution_timestamps": [("2026-04-15T01:29:30Z", "last_run")],
        },
    ]
    _merge_records(db_path, incoming)

    records = _read_records_from_db(db_path)

    assert len(records) == 1
    assert records[0]["details"] == {}


def test_export_follows_the_parent_table_ddl(tmp_path: Path) -> None:
    """A column added to the parent DDL is exported with no second list to update.

    The exported keys are read back from the table itself, so ``_ensure_tables`` stays
    the only declaration of the physical schema (docs/design/10-normalized-schema.md).
    A hand-maintained column list is what previously stored ``details`` while silently
    dropping it from normalized.json.
    """

    class _ExtraColumnRunner(PECmdRunner):
        @staticmethod
        def _ensure_tables(conn: sqlite3.Connection, spec: ChildTableSpec) -> None:
            PECmdRunner._ensure_tables(conn, spec)
            existing = {row[1] for row in conn.execute("PRAGMA table_info(pf_files)")}
            if "newly_added" not in existing:
                conn.execute("ALTER TABLE pf_files ADD COLUMN newly_added TEXT")

    db_path = tmp_path / "normalized.sqlite"
    runner = _ExtraColumnRunner()
    runner._merge_records(
        normalized_db_path=db_path,
        incoming=[
            {
                "_source": runner.source_name,
                "_host_id": "host-1",
                "_artifact_id": "pf-001",
                "executable_name": "cmd.exe",
                "pf_hash": "ABCD1234",
                "size": 0,
                "run_count": 1,
                "source_file": r"C:\Windows\Prefetch\CMD.EXE-ABCD1234.pf",
                "files_loaded": [],
                "detected_full_path": None,
                "execution_timestamps": [("2026-04-15T01:29:30.000000Z", "last_run")],
            },
        ],
        context=RunContext(
            host_id="host-1",
            artifact_id="pf-001",
            artifact_type=ArtifactType.PREFETCH_DIR,
            capability="prefetch_execution",
            output_dir=db_path.parent,
        ),
    )

    json_path = tmp_path / "readback.json"
    _ExtraColumnRunner.export_db_to_json(db_path=db_path, json_path=json_path)
    records = json.loads(json_path.read_text(encoding="utf-8"))

    assert len(records) == 1
    assert "newly_added" in records[0]


def test_is_executable_extension_returns_true_for_executables() -> None:
    """Verify _is_executable_extension returns True for executable extensions."""
    from atoami.runners.prefetch.pecmd import _is_executable_extension

    assert _is_executable_extension("foo.exe") is True
    assert _is_executable_extension("bar.SCR") is True
    assert _is_executable_extension("baz.COM") is True


def test_is_executable_extension_returns_false_for_libraries() -> None:
    """Verify _is_executable_extension returns False for non-executable files."""
    from atoami.runners.prefetch.pecmd import _is_executable_extension

    assert _is_executable_extension("kernel32.dll") is False
    assert _is_executable_extension("ntoskrnl.sys") is False
    assert _is_executable_extension("readme.txt") is False


def test_find_prefetch_matches_prefix_match_excludes_dlls() -> None:
    """Verify DLL files are excluded from prefix match candidates."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="148.0.7778.167_CHROME_INSTALL",
        pf_hash=0x0ABCD123,
        format_version=30,
        files_loaded=[
            "C:\\\\Program Files\\\\Google\\\\Updater\\\\148.0.7778.167_CHROME_INSTALLER_UNCOMPRESSED.EXE",
            "C:\\\\Program Files\\\\Google\\\\Updater\\\\148.0.7778.167_CHROME_INSTALLER_UNCOMPRESSED.DLL",
            "C:\\\\Windows\\\\System32\\\\chrome.dll",  # DLL should be excluded
        ],
    )
    assert detected == "C:\\\\Program Files\\\\Google\\\\Updater\\\\148.0.7778.167_CHROME_INSTALLER_UNCOMPRESSED.EXE"
    assert validated is False
    assert candidates == []


def _pf_record(**overrides: object) -> dict[str, object]:
    record: dict[str, object] = {
        "_source": "RunnerA",
        "_artifact_id": "pf-001",
        "_host_id": "host-1",
        "executable_name": "cmd.exe",
        "pf_hash": "ABCD1234",
        "size": 12345,
        "run_count": 5,
        "source_file": "C:/Windows/System32/cmd.exe",
        "files_loaded": [],
        "execution_timestamps": [("2026-04-15T01:29:30Z", "last_run")],
    }
    record.update(overrides)
    return record


def test_merge_recreates_a_parent_table_missing_a_column(tmp_path: Path) -> None:
    """CREATE TABLE IF NOT EXISTS is a no-op against a table predating a column."""
    db_path = tmp_path / "normalized.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE pf_files (
                id INTEGER PRIMARY KEY,
                _host_id TEXT, _artifact_id TEXT, _source TEXT,
                executable_name TEXT, detected_full_path TEXT, pf_hash TEXT,
                size INTEGER, volume_serial TEXT, source_file TEXT,
                files_loaded TEXT, details TEXT
            )
            """,
        )
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, pf_file_id INTEGER, action TEXT, timestamp TEXT, timestamp_unix_ms INTEGER)")
        conn.commit()
    finally:
        conn.close()

    _merge_records(db_path, [_pf_record()])

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT run_count FROM pf_files").fetchall() == [(5,)]


def test_merge_keeps_rows_of_another_source_when_the_schema_is_current(tmp_path: Path) -> None:
    """The drift check must not fire on a healthy table: dropping it would lose the other runner's rows."""
    db_path = tmp_path / "normalized.sqlite"
    _merge_records(db_path, [_pf_record(_source="RunnerA")])
    _merge_records(db_path, [_pf_record(_source="RunnerB", executable_name="powershell.exe")])

    with sqlite3.connect(db_path) as conn:
        sources = {row[0] for row in conn.execute("SELECT _source FROM pf_files")}
    assert sources == {"RunnerA", "RunnerB"}


def test_merge_reports_a_store_failure_rather_than_blaming_the_tool(tmp_path: Path) -> None:
    """An unprefixed sqlite error classifies as E_TOOL_EXEC_FAILED, pointing at PECmd instead of the store."""
    db_path = tmp_path / "normalized.sqlite"
    db_path.write_bytes(b"this is not a sqlite database" * 16)

    with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
        _merge_records(db_path, [_pf_record()])


def _run_pecmd_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, str]]) -> Path:
    """Run the capability over `rows` as if PECmd had written them, returning the db path."""
    pecmd_path = tmp_path / "PECmd.exe"
    pecmd_path.write_text("", encoding="utf-8")
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)

    def _fake_pecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        output_path = Path(command[command.index("--json") + 1]) / command[command.index("--jsonf") + 1]
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("".join(f"{json.dumps(row)}\n" for row in rows), encoding="utf-8")
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake_pecmd)

    context = RunContext(
        host_id="host-1",
        artifact_id="pf-001",
        artifact_type=ArtifactType.PREFETCH_DIR,
        capability="prefetch_execution",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )
    return PECmdRunner().run(context=context, tool_path=pecmd_path, artifact_path=prefetch_dir)


def test_pecmd_stores_every_referenced_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reading Volume0Serial alone stored the volume that was not collected (ADR-0018)."""
    db_path = _run_pecmd_over(tmp_path, monkeypatch, [pecmd_multi_volume_row()])

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT volumes FROM pf_files").fetchone()[0]

    assert json.loads(stored) == [
        {"serial": "B6F1C893", "name": "\\VOLUME{0000000000000000-b6f1c893}", "created": None},
        {"serial": "CEF3D9C2", "name": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}", "created": "2026-05-22T18:15:21.420043Z"},
    ]


def test_pecmd_volumes_are_reachable_by_json_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The collected volume has to be findable wherever PECmd numbered it."""
    db_path = _run_pecmd_over(tmp_path, monkeypatch, [pecmd_multi_volume_row()])

    with sqlite3.connect(db_path) as conn:
        matched = conn.execute(
            "SELECT COUNT(*) FROM pf_files WHERE EXISTS (SELECT 1 FROM json_each(pf_files.volumes) WHERE json_extract(value, '$.serial') = ?)",
            ("CEF3D9C2",),
        ).fetchone()[0]

    assert matched == 1


def test_pecmd_records_the_truncated_volume_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PECmd caps its JSON at two volume groups, so volumes can be a partial view."""
    note = "File contains > 2 volumes! Please inspect output from main program for full details!"
    db_path = _run_pecmd_over(tmp_path, monkeypatch, [pecmd_multi_volume_row(Note=note)])

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT details FROM pf_files").fetchone()[0]

    assert json.loads(stored)["Note"] == note


def test_pecmd_omits_the_note_when_the_volume_list_is_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = _run_pecmd_over(tmp_path, monkeypatch, [pecmd_multi_volume_row()])

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT details FROM pf_files").fetchone()[0]

    # The one CMD.EXE candidate is stored without being confirmed: 0xABCD1234 is not its hash.
    assert json.loads(stored) == {"full_path_validated": False}


def test_pecmd_stores_the_referenced_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A folder an execution touched leaves no other trace when no file in it was opened."""
    db_path = _run_pecmd_over(tmp_path, monkeypatch, [pecmd_path_list_row()])

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT directories FROM pf_files").fetchone()[0]

    assert json.loads(stored) == [
        "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\USERS\\ALICE\\DOWNLOADS",
        "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\WINDOWS\\SYSTEM32",
    ]


def test_pecmd_keeps_directories_apart_from_files_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The two lists answer different questions, so neither absorbs the other."""
    db_path = _run_pecmd_over(tmp_path, monkeypatch, [pecmd_path_list_row()])

    with sqlite3.connect(db_path) as conn:
        files_loaded, directories = conn.execute("SELECT files_loaded, directories FROM pf_files").fetchone()

    assert len(json.loads(files_loaded)) == 2
    assert len(json.loads(directories)) == 2
    assert not set(json.loads(files_loaded)) & set(json.loads(directories))


def test_pecmd_stores_an_empty_list_when_no_directory_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A JSON array column holds [] rather than NULL when the field is absent."""
    row = {key: value for key, value in pecmd_path_list_row().items() if key != "Directories"}

    db_path = _run_pecmd_over(tmp_path, monkeypatch, [row])

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT directories FROM pf_files").fetchone()[0]

    assert json.loads(stored) == []


_WIN10 = "\\VOLUME{01dcea16f3c49a73-cef3d9c2}"
_XP = "\\DEVICE\\HARDDISKVOLUME1"


@pytest.mark.parametrize(
    "entries",
    [
        [f"{_WIN10}\\USERS\\U\\START MENU\\PROGRAMS\\GITHUB, INC\\GITHUB DESKTOP.LNK", f"{_WIN10}\\WINDOWS\\SYSTEM32\\NTDLL.DLL"],
        [f"{_WIN10}\\TEMP\\GIT-CREDENTIAL-MANAGER, VERSION=2.7.3.0, CULTURE=NEUTRAL, PUBLICKEYTOKEN=NULL", f"{_WIN10}\\TEMP"],
        [f"{_WIN10}\\TOOLS\\A,B.DLL", f"{_WIN10}\\TOOLS\\C.DLL"],
        [f"{_XP}\\PROGRAM FILES\\ACME, INC\\APP.EXE", f"{_XP}\\WINDOWS\\SYSTEM32\\NTDLL.DLL"],
    ],
    ids=["comma-and-space", "several-in-one-name", "comma-alone", "windows-xp-device-path"],
)
def test_pecmd_splits_its_path_lists_only_before_the_next_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entries: list[str]) -> None:
    """10章「prefetch_execution」: PECmd joins entries with ", ", and a name can hold ", " too.

    Splitting at every comma cut `...\\GITHUB, INC\\...` in two. Only a ", " before the
    backslash that starts the next path separates entries, for both device-path forms.
    """
    row = pecmd_path_list_row(FilesLoaded=", ".join(entries), Directories=", ".join(entries))

    db_path = _run_pecmd_over(tmp_path, monkeypatch, [row])

    with sqlite3.connect(db_path) as conn:
        files_loaded, directories = conn.execute("SELECT files_loaded, directories FROM pf_files").fetchone()
    assert json.loads(files_loaded) == entries
    assert json.loads(directories) == entries


def test_pecmd_still_splits_a_folder_name_ending_in_comma_and_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """10章「prefetch_execution」: the accepted limit of the rule.

    PECmd's list gives no way to tell `A, ` + `\\B` inside one path from two entries.
    Win32 drops trailing spaces from names, so such a folder is not made by ordinary means.
    """
    row = pecmd_path_list_row(FilesLoaded=f"{_WIN10}\\ODD, \\X.DLL", Directories="")

    db_path = _run_pecmd_over(tmp_path, monkeypatch, [row])

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT files_loaded FROM pf_files").fetchone()[0]
    assert json.loads(stored) == [f"{_WIN10}\\ODD", "\\X.DLL"]


def _details(db_path: Path) -> dict[str, object]:
    with sqlite3.connect(db_path) as conn:
        return json.loads(conn.execute("SELECT details FROM pf_files").fetchone()[0])


def test_pecmd_stores_the_prefetch_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Version says which Prefetch generation wrote the file; it went nowhere before."""
    row = pecmd_path_list_row(Version="Windows 11")

    stored = _details(_run_pecmd_over(tmp_path, monkeypatch, [row]))

    assert stored["Version"] == "Windows 11"


def test_pecmd_stores_a_clean_parse_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ParsingError=false is an observation, not an absence, so it is kept."""
    row = pecmd_path_list_row(ParsingError=False)

    stored = _details(_run_pecmd_over(tmp_path, monkeypatch, [row]))

    assert stored["ParsingError"] is False


def test_pecmd_stores_a_failed_parse_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A row PECmd could not parse has to be tellable from one it could."""
    row = pecmd_path_list_row(ParsingError=True)

    stored = _details(_run_pecmd_over(tmp_path, monkeypatch, [row]))

    assert stored["ParsingError"] is True


def test_pecmd_omits_source_metadata_the_tool_did_not_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An older PECmd reporting nothing is not the same as one reporting false."""
    row = {key: value for key, value in pecmd_path_list_row().items() if key not in {"Version", "ParsingError"}}

    stored = _details(_run_pecmd_over(tmp_path, monkeypatch, [row]))

    assert "Version" not in stored
    assert "ParsingError" not in stored


def test_pecmd_sorts_the_ambiguous_path_candidates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The list is stored as JSON text, so its order is part of the stored bytes."""
    # Discovery order B, A, C: neither it nor its reverse is the sorted order.
    loaded = ", ".join(
        [
            "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\B\\SOME_VERY_LONG_APPLICATION_NAME.EXE",
            "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\A\\SOME_VERY_LONG_APPLICATION_NAME_HELPER.EXE",
            "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\C\\SOME_VERY_LONG_APPLICATION_NAME_UPDATER.EXE",
        ],
    )
    row = pecmd_path_list_row(ExecutableName="SOME_VERY_LONG_APPLICATION_NAM", FilesLoaded=loaded)

    db_path = _run_pecmd_over(tmp_path, monkeypatch, [row])

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT details FROM pf_files").fetchone()[0]

    candidates = json.loads(stored)["path_match_candidates"]
    assert candidates == sorted(candidates)
    assert candidates == [
        "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\A\\SOME_VERY_LONG_APPLICATION_NAME_HELPER.EXE",
        "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\B\\SOME_VERY_LONG_APPLICATION_NAME.EXE",
        "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\C\\SOME_VERY_LONG_APPLICATION_NAME_UPDATER.EXE",
    ]


def test_pecmd_writes_the_same_bytes_for_the_same_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Delete&insert rebuilds the rows every run, so identical input must not drift."""
    # Discovery order B, A, C: neither it nor its reverse is the sorted order.
    loaded = ", ".join(
        [
            "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\B\\SOME_VERY_LONG_APPLICATION_NAME.EXE",
            "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\A\\SOME_VERY_LONG_APPLICATION_NAME_HELPER.EXE",
            "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\C\\SOME_VERY_LONG_APPLICATION_NAME_UPDATER.EXE",
        ],
    )
    row = pecmd_path_list_row(ExecutableName="SOME_VERY_LONG_APPLICATION_NAM", FilesLoaded=loaded)

    runs = []
    for name in ("one", "two"):
        directory = tmp_path / name
        directory.mkdir()
        runs.append(_run_pecmd_over(directory, monkeypatch, [row]))
    first, second = runs

    def _details_text(path: Path) -> str:
        with sqlite3.connect(path) as conn:
            return conn.execute("SELECT details FROM pf_files").fetchone()[0]

    assert _details_text(first) == _details_text(second)


def test_pf_prefetch_path_hash_reproduces_real_prefetch_file_names() -> None:
    """PFH-001 (14.32): the hash equals what Windows put in the names of real .pf files.

    CMD.EXE-087B4001.pf is the name XP Pro and Server 2003 wrote (EricZimmerman/Prefetch
    Prefetch.Test/TestFiles/XPPro and Win2k3), CMD.EXE-89305D47.pf the name Vista wrote,
    CMD.EXE-4A81B364.pf the name Server 2012 wrote, and VBOXSDS.EXE-D8C87582.pf a Windows
    10 file whose stored path only hashes right through the volume substitution.
    """
    from atoami.runners.prefetch.pecmd import _candidate_hash_paths, _prefetch_path_hash

    system32 = r"\WINDOWS\SYSTEM32\CMD.EXE"
    cases = [
        (rf"\DEVICE\HARDDISKVOLUME1{system32}", 17, 0x087B4001),
        (rf"\DEVICE\HARDDISKVOLUME1{system32}", 23, 0x89305D47),
        (rf"\DEVICE\HARDDISKVOLUME2{system32}", 30, 0x4A81B364),
        (r"\DEVICE\HARDDISKVOLUME3\PROGRAM FILES\ORACLE\VIRTUALBOX\VBOXSDS.EXE", 30, 0xD8C87582),
    ]
    for path, format_version, expected in cases:
        assert _prefetch_path_hash(path, format_version=format_version) == expected
        assert _prefetch_path_hash(path.lower(), format_version=format_version) == expected

    recorded = r"\VOLUME{01d18567c4833d76-28c534c8}\PROGRAM FILES\ORACLE\VIRTUALBOX\VBOXSDS.EXE"
    hashed = {_prefetch_path_hash(candidate, format_version=30) for candidate in _candidate_hash_paths(recorded)}
    assert 0xD8C87582 in hashed


def test_pf_the_recorded_path_is_hashed_as_written_apart_from_ascii() -> None:
    r"""PFH-001 (14.32) regression: no case table; ASCII folds, everything else is hashed as recorded.

    The Vista pair of PFH-001 spelled in lower case covers the ASCII fold. é, ß, U+0264
    and a Deseret letter stay exactly as written, because Windows had already upper-cased
    the path when it recorded it -- none of the reference image's 47,136 paths has a
    lower-case letter outside the volume GUID -- and consulting any case table (Python's
    or .NET's, which would fold U+0264 to U+A7CB) ties the hash to that table's version.
    A record's lower-case volume GUID is no obstacle either: the hash is made over the
    substituted ``\DEVICE`` path
    (docs/design/10-normalized-schema.md「パスのハッシュによる確認」).
    """
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches, _hashed_utf16, _prefetch_path_hash

    assert _prefetch_path_hash(r"\device\harddiskvolume1\windows\system32\cmd.exe", format_version=23) == 0x89305D47
    assert _hashed_utf16("café") == "CAFé".encode("utf-16-le")
    assert _hashed_utf16("straße") == "STRAßE".encode("utf-16-le")
    assert _prefetch_path_hash(rf"\DEVICE\HARDDISKVOLUME1\{chr(0x0264)}\CMD.EXE", format_version=23) == 0x29B3F600
    assert _prefetch_path_hash(rf"\DEVICE\HARDDISKVOLUME1\{chr(0x1F80)}\CMD.EXE", format_version=23) == 0x620DE9E9
    assert _prefetch_path_hash(rf"\DEVICE\HARDDISKVOLUME1\{chr(0x10428)}\CMD.EXE", format_version=23) == 0xBDDDFE13

    recorded = r"\VOLUME{01d18567c4833d76-28c534c8}\PROGRAM FILES\ORACLE\VIRTUALBOX\VBOXSDS.EXE"
    detected, validated, _ = _find_prefetch_matches(
        executable_name="VBOXSDS.EXE",
        pf_hash=0xD8C87582,
        format_version=30,
        files_loaded=[recorded],
    )
    assert (detected, validated) == (recorded, True)


def test_pf_the_hash_single_out_the_candidate_it_was_computed_over() -> None:
    """PFH-002 (14.32): of two identical names in different places, the hash picks its own."""
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    vista = r"\DEVICE\HARDDISKVOLUME1\WINDOWS\SYSTEM32\CMD.EXE"  # 0x89305D47, the Vista file name
    other = r"\DEVICE\HARDDISKVOLUME2\WINDOWS\SYSTEM32\CMD.EXE"

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="CMD.EXE",
        pf_hash=0x89305D47,
        format_version=30,
        files_loaded=[other, vista],
    )

    assert detected == vista
    assert validated is True
    assert candidates == sorted([other, vista])


def test_pf_two_candidates_that_both_match_the_hash_stay_null() -> None:
    r"""PFH-005 (14.32): two \VOLUME{...} paths can both hash right, and neither is then chosen.

    The volume number Windows hashed is not recorded, so two \VOLUME{...} paths with the
    same tail match the same HARDDISKVOLUME1 hash (PFH-001's 89305D47) at once; the runner
    must not silently take the first.
    """
    from atoami.runners.prefetch.pecmd import _find_prefetch_matches

    first = "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\WINDOWS\\SYSTEM32\\CMD.EXE"
    second = "\\VOLUME{01dcea16f3c49a73-cef3d9c3}\\WINDOWS\\SYSTEM32\\CMD.EXE"

    detected, validated, candidates = _find_prefetch_matches(
        executable_name="CMD.EXE",
        pf_hash=0x89305D47,
        format_version=30,
        files_loaded=[first, second],
    )

    assert detected is None
    assert validated is None
    assert candidates == sorted([first, second])


def test_pf_a_confirmed_single_candidate_is_stored_validated(tmp_path: Path) -> None:
    """PFH-003 (14.32): one candidate whose hash matches is stored as validated, real XP pair."""
    from atoami.runners.base import RunContext
    from atoami.runners.prefetch.pecmd import PECmdRunner

    cmd_path = r"\DEVICE\HARDDISKVOLUME1\WINDOWS\SYSTEM32\CMD.EXE"  # 0x087B4001, the XP file name
    record = PECmdRunner()._prefetch_record(
        source={
            "ExecutableName": "CMD.EXE",
            "FilesLoaded": cmd_path,
            "SourceFilename": r"C:\Windows\Prefetch\CMD.EXE-087B4001.pf",
            "Version": "Windows XP or Windows Server 2003",
            "Hash": "087B4001",
            "Size": 0,
            "RunCount": 0,
            "Volume0Serial": "",
        },
        context=RunContext(
            host_id="host-1",
            artifact_id="pf-002",
            artifact_type=ArtifactType.PREFETCH_DIR,
            capability="prefetch",
            output_dir=tmp_path,
        ),
    )

    assert record["detected_full_path"] == cmd_path
    assert json.loads(record["details"]) == {"Version": "Windows XP or Windows Server 2003", "full_path_validated": True}


def test_pf_a_row_without_a_usable_hash_leaves_the_path_unconfirmed(tmp_path: Path) -> None:
    """PFH-006 (14.32): an absent or unparsable Hash is not a failed check dressed up as one.

    A row PECmd could not parse carries no flag either: there is no path to vouch for.
    """
    from atoami.runners.prefetch.pecmd import PECmdRunner

    cmd_path = r"\DEVICE\HARDDISKVOLUME1\WINDOWS\SYSTEM32\CMD.EXE"

    for hash_value in ("", "not-hex"):
        record = PECmdRunner()._prefetch_record(
            source={
                "ExecutableName": "CMD.EXE",
                "FilesLoaded": cmd_path,
                "SourceFilename": r"C:\Windows\Prefetch\CMD.EXE.pf",
                "Hash": hash_value,
                "Size": 0,
                "RunCount": 0,
                "Volume0Serial": "",
            },
            context=RunContext(
                host_id="host-1", artifact_id="pf-002", artifact_type=ArtifactType.PREFETCH_DIR, capability="prefetch", output_dir=tmp_path
            ),
        )
        assert record["detected_full_path"] == cmd_path
        assert json.loads(record["details"]) == {"full_path_validated": False}

    record = PECmdRunner()._prefetch_record(
        source={
            "ExecutableName": "CMD.EXE",
            "ParsingError": True,
            "SourceFilename": r"C:\Windows\Prefetch\CMD.EXE.pf",
            "Hash": "087B4001",
            "Size": 0,
            "RunCount": 0,
            "Volume0Serial": "",
        },
        context=RunContext(
            host_id="host-1", artifact_id="pf-002", artifact_type=ArtifactType.PREFETCH_DIR, capability="prefetch", output_dir=tmp_path
        ),
    )
    assert record["detected_full_path"] is None
    assert json.loads(record["details"]) == {"ParsingError": True}
