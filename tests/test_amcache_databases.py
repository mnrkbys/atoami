# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, PLR0913
"""14.30 AMD-003..005: AmcacheParser's databases and old-format CSVs (docs/design/08「AmcacheParserのデータベースと古い形式」, ADR-0110).

AmcacheParser is replaced by a stand-in that writes chosen CSVs, and, like the real one, writes the database CSVs only
when it was handed a directory holding a database.
"""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path

import pytest

from atoami.runners.base import RunContext
from atoami.runners.registry.amcache_parser import CSVF_PREFIX, AmcacheParserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch
from tests.tool_output import amcache_csv_text, amcache_file_entry_row

_PREFIX = CSVF_PREFIX.rsplit(".", 1)[0]
_SOURCE = "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"

#: The CSV the hive produces, and the CSVs a database and an upgraded hive add (name -> text).
_DATABASE_CSVS = {
    # A cell with a line break inside quotes: one record on three lines.
    "Databases_ProgramEntries": 'Name,Note\nsetup,"first\nsecond\nthird"\nother,plain\n',
    # The hive's own kind name, but from a database: it must not be taken for the hive's CSV.
    "Databases_UnassociatedFileEntries": "FullPath,SHA1\nC:\\db-only.exe,aaa\n",
    # Only a header.
    "Databases_Metadata": "Key,Value\n",
    "OldFormat_UnassociatedFileEntries": "FullPath,SHA1\nC:\\old1.exe,b1\nC:\\old2.exe,b2\nC:\\old3.exe,b3\n",
}


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.AMCACHE_DIR,
        capability="amcache_file_entries",
        output_dir=tmp_path / "output",
        export_normalized_json=False,
    )


def _hive(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"regf" + struct.pack("<II", 5, 5) + bytes(500))
    return path


class _Tool:
    """The stand-in AmcacheParser: what it was asked, what it found where it was told to work, and what it wrote."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, exit_code: int = 0, interrupt: bool = False) -> None:
        self.tool_path = tmp_path / "AmcacheParser.exe"
        self.tool_path.write_text("", encoding="utf-8")
        self.commands: list[list[str]] = []
        #: What was in the ``--temp`` folder when the tool started, or None when there was no such folder.
        self.temp_at_start: list[str] | None = None
        #: The names beside the hive it was handed.
        self.beside_hive: list[str] = []
        self.exit_code = exit_code
        self.interrupt = interrupt
        patch_tool_launch(monkeypatch, self._run)

    def _run(self, command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        self.commands.append(command)
        temp = Path(command[command.index("--temp") + 1])
        self.temp_at_start = sorted(entry.name for entry in temp.iterdir()) if temp.is_dir() else None
        (temp / "copy-of-a-database.db").write_bytes(b"x")  # what it would leave behind
        if self.interrupt:
            raise KeyboardInterrupt
        hive = Path(command[command.index("-f") + 1])
        self.beside_hive = sorted(entry.name for entry in hive.parent.iterdir())
        raw_dir = Path(command[command.index("--csv") + 1])
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / f"{_PREFIX}_UnassociatedFileEntries.csv").write_text(amcache_csv_text([amcache_file_entry_row()]), encoding="utf-8")
        if any(name.endswith(".db") for name in self.beside_hive):
            for kind, text in _DATABASE_CSVS.items():
                (raw_dir / f"{_PREFIX}_{kind}.csv").write_text(text, encoding="utf-8")
        return self.exit_code, "", "boom" if self.exit_code else ""


def _temp_dir(tmp_path: Path) -> Path:
    return tmp_path / "output" / "amcache_file_entries" / "_tmp" / "amcache_parser"


def _stored_paths(db_path: Path) -> list[str]:
    with sqlite3.connect(db_path) as conn:
        return [row[0] for row in conn.execute("SELECT full_path FROM amcache_file_entries ORDER BY full_path")]


def _directory_artifact(tmp_path: Path, *, with_database: bool) -> Path:
    artifact = tmp_path / "amcache_dir"
    _hive(artifact / "Amcache.hve")
    if with_database:
        (artifact / "Inventory.db").write_bytes(b"SQLite format 3\x00")
        (artifact / "Inventory.db-wal").write_bytes(b"wal")
    return artifact


def test_the_temp_folder_is_handed_over_empty_and_gone_after_a_successful_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMD-003: --temp is the Capability's _tmp/amcache_parser/, emptied of an earlier run's leftovers first."""
    tool = _Tool(tmp_path, monkeypatch)
    stale = _temp_dir(tmp_path) / "left-by-an-earlier-run.db"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"stale")
    artifact = _directory_artifact(tmp_path, with_database=False)

    AmcacheParserChildTableRunner().run(context=_context(tmp_path), tool_path=tool.tool_path, artifact_path=artifact)

    assert Path(tool.commands[0][tool.commands[0].index("--temp") + 1]) == _temp_dir(tmp_path)
    assert tool.temp_at_start == []
    assert not _temp_dir(tmp_path).exists()
    assert not _temp_dir(tmp_path).parent.exists(), "an empty _tmp/ is not left behind either"


def test_the_temp_folder_is_gone_after_a_failed_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMD-003."""
    tool = _Tool(tmp_path, monkeypatch, exit_code=1)

    with pytest.raises(RuntimeError, match="^E_TOOL_EXEC_FAILED: amcache_parser exited with code 1"):
        AmcacheParserChildTableRunner().run(
            context=_context(tmp_path), tool_path=tool.tool_path, artifact_path=_directory_artifact(tmp_path, with_database=False)
        )

    assert tool.temp_at_start == []
    assert not _temp_dir(tmp_path).exists()


def test_the_temp_folder_is_gone_after_a_cancelled_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMD-003: a cancel reaches the runner as an exception that is not an Exception, and the folder still goes."""
    tool = _Tool(tmp_path, monkeypatch, interrupt=True)

    with pytest.raises(KeyboardInterrupt):
        AmcacheParserChildTableRunner().run(
            context=_context(tmp_path), tool_path=tool.tool_path, artifact_path=_directory_artifact(tmp_path, with_database=False)
        )

    assert not _temp_dir(tmp_path).exists()


def test_each_database_and_old_format_csv_with_rows_is_one_warning_and_the_hive_rows_are_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AMD-004: counted as records (a quoted line break is one), a header-only CSV is silent, and a database CSV is never taken for the hive's."""
    tool = _Tool(tmp_path, monkeypatch)
    context = _context(tmp_path)
    with_databases = AmcacheParserChildTableRunner().run(
        context=context, tool_path=tool.tool_path, artifact_path=_directory_artifact(tmp_path, with_database=True)
    )

    prefix = f"W_AMCACHE_CSV_NOT_STORED: capability=amcache_file_entries source={_SOURCE}"
    assert context.warnings == [
        f"{prefix} name=Databases_ProgramEntries count=2",
        f"{prefix} name=Databases_UnassociatedFileEntries count=1",
        f"{prefix} name=OldFormat_UnassociatedFileEntries count=3",
    ]
    # Only the hive's own CSV reached the rows, and the others stay as raw output.
    assert _stored_paths(with_databases) == ["C:\\Windows\\System32\\kernel32.dll"]
    raw_dir = tmp_path / "output" / "amcache_file_entries" / "raw" / "amcache_parser"
    assert sorted(path.name for path in raw_dir.glob(f"{_PREFIX}_Databases_*.csv")) == [
        f"{_PREFIX}_Databases_Metadata.csv",
        f"{_PREFIX}_Databases_ProgramEntries.csv",
        f"{_PREFIX}_Databases_UnassociatedFileEntries.csv",
    ]


def test_a_directory_without_a_database_records_no_such_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMD-004: a host older than 26H1 has no database CSV to report."""
    tool = _Tool(tmp_path, monkeypatch)
    context = _context(tmp_path)

    AmcacheParserChildTableRunner().run(context=context, tool_path=tool.tool_path, artifact_path=_directory_artifact(tmp_path, with_database=False))

    assert context.warnings == []


@pytest.mark.parametrize("handed", ["directory", "bare hive"])
def test_a_bare_hive_is_handed_over_alone_so_the_databases_beside_it_are_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handed: str
) -> None:
    """AMD-005: the directory artifact reaches AmcacheParser whole (with its databases); the bare hive goes alone into a directory of its own."""
    tool = _Tool(tmp_path, monkeypatch)
    context = _context(tmp_path)
    artifact = _directory_artifact(tmp_path, with_database=True)
    path = artifact if handed == "directory" else artifact / "Amcache.hve"

    AmcacheParserChildTableRunner().run(context=context, tool_path=tool.tool_path, artifact_path=path)

    if handed == "directory":
        assert tool.beside_hive == ["Amcache.hve", "Inventory.db", "Inventory.db-wal"]
        assert len(context.warnings) == 3
    else:
        assert tool.beside_hive == ["Amcache.hve"]
        assert context.warnings == []
        raw_dir = tmp_path / "output" / "amcache_file_entries" / "raw" / "amcache_parser"
        assert not list(raw_dir.glob(f"{_PREFIX}_Databases_*.csv"))
