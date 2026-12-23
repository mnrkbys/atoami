# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ERC-001 to ERC-005: the early runners key a row on where it was read and store ``source_file`` in the artifact (ADR-0134)."""

# ruff: noqa: S101, SLF001

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import closing
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

import pytest

from atoami.runners import source_files
from atoami.runners.base import RunContext
from atoami.runners.jumplist.jlecmd import CSVF_PREFIX, JLECmdRunner
from atoami.runners.lnk.lecmd import LECmdRunner
from atoami.runners.prefetch.pecmd import PECmdRunner
from atoami.runners.prefetch.scca import SccaPrefetchRunner
from atoami.runners.schema import CHILD_TABLE_SPECS
from atoami.runners.source_files import W_SOURCE_FILE_OUTSIDE_ARTIFACT
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch
from tests.synthetic_prefetch import Prefetch, build
from tests.tool_output import jlecmd_destlist_row, lecmd_row, pecmd_path_list_row

if TYPE_CHECKING:
    from collections.abc import Callable

TOOL_PATHS = ("under", "long_prefix", "subfolder", "outside")
PARENT_TABLES = {"prefetch_execution": "pf_files", "lnk_access": "lnk_files", "jumplist_access": "jumplist_files"}


def _context(tmp_path: Path, capability: str, artifact_type: ArtifactType) -> RunContext:
    return RunContext(host_id="h", artifact_id="a", artifact_type=artifact_type, capability=capability, output_dir=tmp_path / "out")


def _printed(root: Path, outside: Path) -> list[str]:
    """The paths a tool prints for the same four files: under the root, with the long-path prefix, in a subfolder and elsewhere."""
    return [
        str(root / "a.ext"),
        "\\\\?\\" + str(root / "b.ext"),
        str(root / "alice" / "c.ext"),
        str(outside / "d.ext"),
    ]


EXPECTED = ["a.ext", "b.ext", "alice/c.ext"]


def _run_pecmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, printed: Callable[[Path], list[str]]) -> tuple[RunContext, list[str]]:
    root = tmp_path / "prefetch"
    root.mkdir()
    rows = [pecmd_path_list_row(SourceFilename=path, Hash=str(index)) for index, path in enumerate(printed(root))]

    def _fake(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        (Path(command[command.index("--json") + 1]) / command[command.index("--jsonf") + 1]).write_text(json.dumps(rows), encoding="utf-8")
        return 0, "", ""

    tool = tmp_path / "PECmd.exe"
    tool.write_text("", encoding="utf-8")
    patch_tool_launch(monkeypatch, _fake)
    context = _context(tmp_path, "prefetch_execution", ArtifactType.PREFETCH_DIR)
    db_path = PECmdRunner().run(context=context, tool_path=tool, artifact_path=root)
    return context, _stored_files(db_path, "prefetch_execution")


def _run_lecmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, printed: Callable[[Path], list[str]]) -> tuple[RunContext, list[str]]:
    root = tmp_path / "lnk"
    root.mkdir()
    rows = [lecmd_row(SourceFile=path) for path in printed(root)]

    def _fake(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        raw_dir = Path(command[command.index("--json") + 1])
        (raw_dir / "20260101000000_LECmd_Output.json").write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
        return 0, "", ""

    tool = tmp_path / "LECmd.exe"
    tool.write_text("", encoding="utf-8")
    patch_tool_launch(monkeypatch, _fake)
    context = _context(tmp_path, "lnk_access", ArtifactType.LNK_DIR)
    db_path = LECmdRunner().run(context=context, tool_path=tool, artifact_path=root)
    return context, _stored_files(db_path, "lnk_access")


def _run_jlecmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, printed: Callable[[Path], list[str]]) -> tuple[RunContext, list[str]]:
    root = tmp_path / "jumplist"
    root.mkdir()
    rows = [jlecmd_destlist_row(SourceFile=path) for path in printed(root)]

    def _fake(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        raw_dir = Path(command[command.index("--csv") + 1])
        csv_path = raw_dir / f"{CSVF_PREFIX.rsplit('.', 1)[0]}_AutomaticDestinations.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(rows[0])
            writer.writerows(row.values() for row in rows)
        return 0, "", ""

    tool = tmp_path / "JLECmd.exe"
    tool.write_text("", encoding="utf-8")
    patch_tool_launch(monkeypatch, _fake)
    context = _context(tmp_path, "jumplist_access", ArtifactType.JUMPLIST_DIR)
    db_path = JLECmdRunner().run(context=context, tool_path=tool, artifact_path=root)
    return context, _stored_files(db_path, "jumplist_access")


def _stored_files(db_path: Path, capability: str) -> list[str]:
    with closing(sqlite3.connect(db_path)) as conn:
        return [row[0] for row in conn.execute(f"SELECT source_file FROM {PARENT_TABLES[capability]} ORDER BY id")]  # noqa: S608


@pytest.mark.parametrize("run", [_run_pecmd, _run_lecmd, _run_jlecmd], ids=["PECmd", "LECmd", "JLECmd"])
def test_the_tools_paths_become_paths_in_the_artifact_and_the_outside_one_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: Callable[..., tuple[RunContext, list[str]]]
) -> None:
    """ERC-001."""
    outside = tmp_path / "elsewhere"

    context, stored = run(tmp_path, monkeypatch, lambda root: _printed(root, outside))

    assert stored == [*EXPECTED, str(outside / "d.ext")]
    [warning] = [warning for warning in context.warnings if warning.startswith(W_SOURCE_FILE_OUTSIDE_ARTIFACT)]
    assert f"capability={context.capability} source=" in warning
    assert warning.endswith(f"count=1 first={outside / 'd.ext'}")


@pytest.mark.parametrize("run", [_run_pecmd, _run_lecmd, _run_jlecmd], ids=["PECmd", "LECmd", "JLECmd"])
def test_every_path_under_the_root_records_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: Callable[..., tuple[RunContext, list[str]]]
) -> None:
    context, stored = run(tmp_path, monkeypatch, lambda root: _printed(root, root)[:3])

    assert stored == EXPECTED
    assert not any(W_SOURCE_FILE_OUTSIDE_ARTIFACT in warning for warning in context.warnings)


def test_scca_stores_the_path_it_enumerated_relative_to_the_artifact(tmp_path: Path) -> None:
    root = tmp_path / "Prefetch"
    (root / "alice").mkdir(parents=True)
    for name in ("A.EXE-1.pf", "alice/B.EXE-2.pf"):
        (root / name).write_bytes(build(Prefetch(version=30, executable=name.rsplit("/", 1)[-1].split("-")[0], path_hash=1, run_times=[1])))
    context = _context(tmp_path, "prefetch_execution", ArtifactType.PREFETCH_DIR)

    db_path = SccaPrefetchRunner().run(context=context, tool_path=None, artifact_path=root)

    assert _stored_files(db_path, "prefetch_execution") == ["A.EXE-1.pf", "alice/B.EXE-2.pf"]
    assert not any(W_SOURCE_FILE_OUTSIDE_ARTIFACT in warning for warning in context.warnings)


def test_a_windows_path_is_placed_without_regard_to_case_separator_or_the_long_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """ERC-001: where the analysis runs on Windows, ``Path`` is a Windows path, as the tool ran there too."""
    monkeypatch.setattr(source_files, "Path", PureWindowsPath)
    root = PureWindowsPath("C:\\Evidence\\LNK")

    assert source_files.relative_to_root("c:\\evidence\\lnk\\Alice\\a.lnk", root) == "Alice/a.lnk"
    assert source_files.relative_to_root("\\\\?\\C:\\Evidence\\LNK\\a.lnk", root) == "a.lnk"
    assert source_files.relative_to_root("C:/Evidence/LNK/b.lnk", root) == "b.lnk"
    assert source_files.relative_to_root("D:\\Other\\a.lnk", root) is None


def test_the_long_path_spelling_of_a_drive_or_unc_root_is_the_same_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """ERC-001: the prefix on the root, on the file or on both does not change where the file is."""
    monkeypatch.setattr(source_files, "Path", PureWindowsPath)
    drive = PureWindowsPath("C:\\evidence")
    long_drive = PureWindowsPath("\\\\?\\C:\\evidence")
    unc = PureWindowsPath("\\\\server\\share\\evidence")
    long_unc = PureWindowsPath("\\\\?\\UNC\\server\\share\\evidence")

    for root in (drive, long_drive):
        for file in ("C:\\evidence\\a.lnk", "\\\\?\\C:\\evidence\\a.lnk"):
            assert source_files.relative_to_root(file, root) == "a.lnk", (root, file)
    for root in (unc, long_unc):
        for file in ("\\\\server\\share\\evidence\\a.lnk", "\\\\?\\UNC\\server\\share\\evidence\\a.lnk"):
            assert source_files.relative_to_root(file, root) == "a.lnk", (root, file)
    assert source_files.relative_to_root("\\\\?\\UNC\\server\\share\\other\\a.lnk", long_unc) is None


def test_the_jump_list_pin_status_is_a_boolean_field_that_accepts_true_and_refuses_ordering() -> None:
    """ERC-003: a 0/1 column takes equality and null tests, as the other booleans do (docs/mcp/08)."""
    from atoami.mcp.query_profile import field_types, filterable  # noqa: PLC0415

    assert field_types("jumplist_access")["pin_status"] == "boolean"
    assert "eq" in filterable("jumplist_access")["pin_status"]
    assert not {"lt", "gt", "lte", "gte"} & set(filterable("jumplist_access")["pin_status"])


def test_rows_of_other_files_with_the_same_attributes_are_kept_and_no_partial_index_is_made(tmp_path: Path) -> None:
    """ERC-002."""
    context = _context(tmp_path, "lnk_access", ArtifactType.LNK_DIR)
    lnk = LECmdRunner()
    records = [lnk._build_lnk_record(lecmd_row(SourceFile=f"{name}.lnk"), context) for name in ("a", "b")]
    lnk_db = lnk._merge_and_export(context=context, incoming=records)

    jumplist_context = _context(tmp_path / "jl", "jumplist_access", ArtifactType.JUMPLIST_DIR)
    jumplist = JLECmdRunner()
    same = {"AppId": "x", "EntryNumber": "", "LocalPath": "C:\\same.exe", "Arguments": ""}
    entries = [
        jumplist._build_jumplist_record(jlecmd_destlist_row(SourceFile="j.customDestinations-ms", **same), jumplist_context, "custom", entry_index=0),
        jumplist._build_jumplist_record(jlecmd_destlist_row(SourceFile="j.customDestinations-ms", **same), jumplist_context, "custom", entry_index=1),
        jumplist._build_jumplist_record(
            jlecmd_destlist_row(SourceFile="k.automaticDestinations-ms", **same), jumplist_context, "automatic", entry_index=0
        ),
    ]
    jumplist_db = jumplist._merge_and_export(context=jumplist_context, incoming=entries)

    with closing(sqlite3.connect(lnk_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM lnk_files").fetchone()[0] == 2
    with closing(sqlite3.connect(jumplist_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM jumplist_files").fetchone()[0] == 3
        assert [sql for (sql,) in conn.execute("SELECT sql FROM sqlite_master WHERE type = 'index' AND sql LIKE '%WHERE%'")] == []
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in [*context.warnings, *jumplist_context.warnings])
    assert [index.columns[3:] for index in (CHILD_TABLE_SPECS[name].unique_indexes[0] for name in PARENT_TABLES)] == [
        ("source_file",),
        ("source_file",),
        ("source_file", "entry_index"),
    ]


@pytest.mark.parametrize(("pin_status", "expected"), [("True", 1), ("False", 0), ("", None), ("Maybe", None)])
def test_the_jump_list_pin_status_is_a_bool_and_the_lnk_fields_are_columns(tmp_path: Path, pin_status: str, expected: int | None) -> None:
    """ERC-003."""
    context = _context(tmp_path, "jumplist_access", ArtifactType.JUMPLIST_DIR)
    runner = JLECmdRunner()
    with_fields = {"PinStatus": pin_status, "RelativePath": "..\\a.txt", "WorkingDirectory": "C:\\w", "DriveType": "Fixed storage media (Hard drive)"}
    without = {"PinStatus": pin_status, "RelativePath": "", "WorkingDirectory": "", "DriveType": ""}

    present = runner._build_jumplist_record(jlecmd_destlist_row(**with_fields), context, "automatic")
    absent = runner._build_jumplist_record(jlecmd_destlist_row(**without), context, "automatic")

    assert present["pin_status"] == expected
    assert (present["relative_path"], present["working_directory"], present["drive_type"]) == (
        "..\\a.txt",
        "C:\\w",
        "Fixed storage media (Hard drive)",
    )
    assert (absent["relative_path"], absent["working_directory"], absent["drive_type"]) == ("", "", None)
    for record in (present, absent):
        assert not {"RelativePath", "WorkingDirectory", "DriveType"} & json.loads(str(record["details"])).keys()


def test_an_lnk_drive_type_is_a_column_and_null_when_absent(tmp_path: Path) -> None:
    """ERC-004."""
    context = _context(tmp_path, "lnk_access", ArtifactType.LNK_DIR)
    runner = LECmdRunner()

    present = runner._build_lnk_record(lecmd_row(DriveType="Fixed storage media (Hard drive)"), context)
    absent = runner._build_lnk_record(lecmd_row(DriveType=""), context)

    assert present["drive_type"] == "Fixed storage media (Hard drive)"
    assert absent["drive_type"] is None
    assert "DriveType" not in json.loads(str(present["details"]))


def test_a_store_made_with_the_old_ddl_is_rebuilt_on_the_next_run(tmp_path: Path) -> None:
    """ERC-005: the parent table and ``records`` are recreated when the key or the columns changed (docs/design/08)."""
    context = _context(tmp_path, "prefetch_execution", ArtifactType.PREFETCH_DIR)
    db_path = tmp_path / "out" / "prefetch_execution" / "normalized.sqlite"
    db_path.parent.mkdir(parents=True)
    runner = PECmdRunner()
    with closing(sqlite3.connect(db_path)) as conn:
        runner._ensure_tables(conn, CHILD_TABLE_SPECS["prefetch_execution"])
        conn.execute("DROP INDEX ux_pf_files")
        conn.execute("CREATE UNIQUE INDEX ux_pf_files ON pf_files(_host_id, _artifact_id, _source, executable_name, pf_hash, source_file)")
        conn.commit()
    record = runner._prefetch_record(
        {"ExecutableName": "A.EXE", "SourceFilename": "A.EXE-1.pf", "Hash": "1", "LastRun": "2026-06-09 02:04:19"}, context
    )

    runner._merge_records(normalized_db_path=db_path, incoming=[record], context=context)

    with closing(sqlite3.connect(db_path)) as conn:
        assert [row[2] for row in conn.execute("PRAGMA index_info(ux_pf_files)")] == ["_host_id", "_artifact_id", "_source", "source_file"]
        assert conn.execute("SELECT COUNT(*) FROM pf_files").fetchone()[0] == 1


def test_a_jump_list_can_be_filtered_by_its_pin_status_as_a_boolean(tmp_path: Path) -> None:
    """ERC-003: ``where`` takes true and false for ``pin_status`` and refuses ordering it."""
    from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_pattern_b_store  # noqa: PLC0415

    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("jl-001", "jumplist_dir"),))])
    parents = [
        {"entry_type": "automatic", "app_id": "x", "entry_index": index, "source_file": "j", "pin_status": pin}
        for index, pin in enumerate((1, 0, None))
    ]
    write_pattern_b_store(case_dir, "DC01", "jl-001", "jumplist_access", parents, source="atoami.runners.jumplist.jlecmd.JLECmdRunner")
    context = make_context(cases)

    def query(where: dict[str, object]) -> list[int | None]:
        body = ok(
            context, "query_records", {"case_id": "IR-1", "capability": "jumplist_access", "where": where, "fields": ["pin_status"], "limit": 10}
        )
        return [item["pin_status"] for item in body["items"]]

    assert query({"pin_status": True}) == [1]
    assert query({"pin_status": False}) == [0]
    assert error(context, "query_records", {"case_id": "IR-1", "capability": "jumplist_access", "where": {"pin_status": {"lt": 1}}})[
        "error_code"
    ] == ("E_QUERY_FILTER_UNSUPPORTED")


def test_an_artifact_that_is_one_file_is_that_file_and_nothing_beside_it(tmp_path: Path) -> None:
    """A path equal to the root names the file by its name; a sibling is outside it."""
    from atoami.runners.source_files import relative_to_root  # noqa: PLC0415

    hive = tmp_path / "SYSTEM"
    hive.write_bytes(b"x")

    assert relative_to_root(str(hive), hive) == "SYSTEM"
    assert relative_to_root(str(tmp_path / "SOFTWARE"), hive) is None


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("7C", 124),
        ("7c", 124),
        ("9", 9),
        ("0", 0),
        ("10", 16),  # hexadecimal, not ten: the cell that tells the two bases apart
        ("0xD3", 211),
        ("", None),
        ("xyz", None),
        ("FFFFFFFFFFFFFFFFF", None),  # past 64 bits
    ],
)
def test_the_jump_list_entry_number_is_read_as_hexadecimal(tmp_path: Path, cell: str, expected: int | None) -> None:
    """ERC-006: JLECmd writes the DestList entry number in hexadecimal (ADR-0142); it is stored as an integer."""
    context = _context(tmp_path, "jumplist_access", ArtifactType.JUMPLIST_DIR)
    runner = JLECmdRunner()

    record = runner._build_jumplist_record(jlecmd_destlist_row(EntryNumber=cell), context, "automatic")
    db_path = runner._merge_and_export(context=context, incoming=[record])

    assert record["entry_number"] == expected
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT entry_number, typeof(entry_number) FROM jumplist_files").fetchall() == [
            (expected, "null" if expected is None else "integer")
        ]


def test_a_custom_entry_has_no_entry_number_and_the_other_numbers_stay_decimal(tmp_path: Path) -> None:
    context = _context(tmp_path, "jumplist_access", ArtifactType.JUMPLIST_DIR)
    runner = JLECmdRunner()

    custom = runner._build_jumplist_record(jlecmd_destlist_row(EntryNumber="", MRU="", InteractionCount=""), context, "custom")
    automatic = runner._build_jumplist_record(jlecmd_destlist_row(EntryNumber="1A", MRU="10", InteractionCount="12"), context, "automatic")

    assert custom["entry_number"] is None
    assert (automatic["entry_number"], automatic["mru"], automatic["interaction_count"]) == (26, 10, 12)
