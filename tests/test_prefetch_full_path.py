# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Choosing the executable's full path (10章「パスのハッシュによる確認」, 14.32) and storing prefetch rows."""

# ruff: noqa: S101, SLF001, PLR2004

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import RunContext
from atoami.runners.prefetch._full_path import (
    _candidate_hash_paths,
    _find_prefetch_matches,
    _hashed_utf16,
    _is_executable_extension,
    _prefetch_path_hash,
)
from atoami.runners.prefetch.scca import SccaPrefetchRunner
from atoami.vocabulary import ArtifactType
from tests.synthetic_prefetch import Prefetch, build

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.runners.schema import ChildTableSpec


def _read_records_from_db(path: Path) -> list[dict[str, object]]:
    json_path = path.parent / "_test_readback.json"
    SccaPrefetchRunner.export_db_to_json(db_path=path, json_path=json_path)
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
    SccaPrefetchRunner()._merge_records(normalized_db_path=db_path, incoming=incoming, context=context)
    return context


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
            "_source": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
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
            "_source": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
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

    class _ExtraColumnRunner(SccaPrefetchRunner):
        @staticmethod
        def _ensure_tables(conn: sqlite3.Connection, spec: ChildTableSpec) -> None:
            SccaPrefetchRunner._ensure_tables(conn, spec)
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
    """An unprefixed sqlite error classifies as E_TOOL_EXEC_FAILED, pointing at a tool instead of the store."""
    db_path = tmp_path / "normalized.sqlite"
    db_path.write_bytes(b"this is not a sqlite database" * 16)

    with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
        _merge_records(db_path, [_pf_record()])


def test_find_prefetch_matches_longest_prefix_match_truncated_name() -> None:
    """Verify longest prefix match when ExecutableName is truncated (30-char limit)."""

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


def test_find_prefetch_matches_prefix_match_excludes_dlls() -> None:
    """Verify DLL files are excluded from prefix match candidates."""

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


def test_is_executable_extension_returns_true_for_executables() -> None:
    """Verify _is_executable_extension returns True for executable extensions."""

    assert _is_executable_extension("foo.exe") is True
    assert _is_executable_extension("bar.SCR") is True
    assert _is_executable_extension("baz.COM") is True


def test_is_executable_extension_returns_false_for_libraries() -> None:
    """Verify _is_executable_extension returns False for non-executable files."""

    assert _is_executable_extension("kernel32.dll") is False
    assert _is_executable_extension("ntoskrnl.sys") is False
    assert _is_executable_extension("readme.txt") is False


def test_pf_prefetch_path_hash_reproduces_real_prefetch_file_names() -> None:
    """PFH-001 (14.32): the hash equals what Windows put in the names of real .pf files.

    CMD.EXE-087B4001.pf is the name XP Pro and Server 2003 wrote (EricZimmerman/Prefetch
    Prefetch.Test/TestFiles/XPPro and Win2k3), CMD.EXE-89305D47.pf the name Vista wrote,
    CMD.EXE-4A81B364.pf the name Server 2012 wrote, and VBOXSDS.EXE-D8C87582.pf a Windows
    10 file whose stored path only hashes right through the volume substitution.
    """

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


def _run_over(tmp_path: Path, pf: Prefetch) -> str:
    """The stored ``details`` text of one synthetic file read by the runner."""
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    (prefetch_dir / "SAMPLE.pf").write_bytes(build(pf))
    context = RunContext(
        host_id="host-1",
        artifact_id="pf-001",
        artifact_type=ArtifactType.PREFETCH_DIR,
        capability="prefetch_execution",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )
    db_path = SccaPrefetchRunner().run(context=context, tool_path=tmp_path / "unused", artifact_path=prefetch_dir)
    with sqlite3.connect(db_path) as conn:
        return str(conn.execute("SELECT details FROM pf_files").fetchone()[0])


def test_the_ambiguous_candidates_are_stored_sorted_and_the_same_every_run(tmp_path: Path) -> None:
    """The list is stored as JSON text, so its order is part of the stored bytes, and delete&insert rebuilds it every run."""
    volume = r"\VOLUME{01dcea16f3c49a73-cef3d9c2}"
    # Discovery order B, A, C: neither it nor its reverse is the sorted order.
    loaded = [
        rf"{volume}\B\SOME_VERY_LONG_APPLICATION_NAME.EXE",
        rf"{volume}\A\SOME_VERY_LONG_APPLICATION_NAME_HELPER.EXE",
        rf"{volume}\C\SOME_VERY_LONG_APPLICATION_NAME_UPDATER.EXE",
    ]
    pf = Prefetch(executable="SOME_VERY_LONG_APPLICATION_NA", filenames=loaded, run_times=[134_000_000_000_000_000])

    first, second = _run_over(tmp_path / "one", pf), _run_over(tmp_path / "two", pf)

    assert json.loads(first)["path_match_candidates"] == sorted(loaded)
    assert first == second


def test_a_confirmed_single_candidate_is_stored_validated(tmp_path: Path) -> None:
    """PFH-003 (14.32): the real XP pair, read from a version-17 file."""
    cmd_path = r"\DEVICE\HARDDISKVOLUME1\WINDOWS\SYSTEM32\CMD.EXE"  # 0x087B4001, the XP file name
    pf = Prefetch(version=17, filenames=[cmd_path], path_hash=0x087B4001, run_times=[134_000_000_000_000_000])

    details = json.loads(_run_over(tmp_path, pf))

    assert details == {"Version": "Windows XP or Windows Server 2003", "full_path_validated": True}
