# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The three Amcache capabilities, read from AmcacheParser's CSVs (AMC-001 to AMC-007, MTR-001; docs/design/10 10.3, ADR-0135)."""

# ruff: noqa: S101, SLF001

from __future__ import annotations

import json
import sqlite3
import struct
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.registry import amcache_parser
from atoami.runners.registry.amcache_parser import (
    CSVF_PREFIX,
    AmcacheParserChildTableRunner,
    AmcacheParserRunner,
    resolve_amcache_hive,
)
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch
from tests.tool_output import (
    amcache_csv_text,
    amcache_device_row,
    amcache_driver_package_row,
    amcache_driver_row,
    amcache_file_entry_row,
    amcache_pnp_row,
)

FILE_ENTRIES = "amcache_file_entries"
DRIVER_BINARIES = "amcache_driver_binaries"
DEVICE_CONTAINERS = "amcache_device_containers"
DEVICE_PNPS = "amcache_device_pnps"
DRIVER_PACKAGES = "amcache_driver_packages"
#: A hive whose two sequence numbers agree is clean, so no transaction log is needed.
CLEAN_HIVE = b"regf" + struct.pack("<II", 42, 42) + bytes(500)
PARENT_TABLES = {FILE_ENTRIES: "amcache_file_entries", DRIVER_BINARIES: "amcache_driver_binaries", DRIVER_PACKAGES: "amcache_driver_packages"}
LINK_COLUMNS = {
    FILE_ENTRIES: "amcache_file_entry_id",
    DRIVER_BINARIES: "amcache_driver_binary_id",
    DRIVER_PACKAGES: "amcache_driver_package_id",
}


def _runner(capability: str) -> BaseRunner:
    return AmcacheParserRunner() if capability in {DEVICE_CONTAINERS, DEVICE_PNPS} else AmcacheParserChildTableRunner()


def _context(tmp_path: Path, capability: str, artifact_type: ArtifactType = ArtifactType.AMCACHE_DIR) -> RunContext:
    return RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=artifact_type,
        capability=capability,
        output_dir=tmp_path / "output",
        export_normalized_json=False,
    )


def _artifact(tmp_path: Path) -> Path:
    """An ``amcache_dir`` holding a clean hive."""
    directory = tmp_path / "amcache"
    directory.mkdir(exist_ok=True)
    (directory / "Amcache.hve").write_bytes(CLEAN_HIVE)
    return directory


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capability: str,
    csvs: dict[str, str],
    *,
    artifact: Path | None = None,
) -> tuple[RunContext, Path, list[list[str]]]:
    """Run the capability's task over ``csvs`` (name without ``acp_output_`` and ``.csv`` -> text); return context, db path and the tool's command lines."""
    tool = tmp_path / "AmcacheParser.exe"
    tool.parent.mkdir(parents=True, exist_ok=True)
    tool.write_text("", encoding="utf-8")
    commands: list[list[str]] = []

    def _fake(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        assert "--mp" not in command
        assert command[command.index("--dt") + 1] == "yyyy-MM-dd HH':'mm':'ss.fffffffK"
        assert "-i" in command
        commands.append(command)
        raw_dir = Path(command[command.index("--csv") + 1])
        raw_dir.mkdir(parents=True, exist_ok=True)
        prefix = CSVF_PREFIX.rsplit(".", 1)[0]
        for name, text in csvs.items():
            (raw_dir / f"{prefix}_{name}.csv").write_text(text, encoding="utf-8")
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake)
    context = _context(tmp_path, capability)
    db_path = _runner(capability).run(context=context, tool_path=tool, artifact_path=artifact or _artifact(tmp_path))
    return context, db_path, commands


def _parents(db_path: Path, capability: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(f"SELECT * FROM {PARENT_TABLES[capability]} ORDER BY id")]  # noqa: S608


def _children(db_path: Path, capability: str) -> dict[int, list[tuple[str | None, str, str]]]:
    """``{row_index: [(action, timestamp, time_kind), ...]}`` of the file entries or driver binaries, keyed by the parent's position."""
    parent, link = PARENT_TABLES[capability], LINK_COLUMNS[capability]
    with closing(sqlite3.connect(db_path)) as conn:
        found: dict[int, list[tuple[str | None, str, str]]] = {}
        for (row_index,) in conn.execute(f"SELECT row_index FROM {parent} ORDER BY id"):  # noqa: S608
            found.setdefault(row_index, [])
        query = f"SELECT p.row_index, r.action, r.timestamp, r.time_kind FROM {parent} p JOIN records r ON r.{link} = p.id ORDER BY r.id"  # noqa: S608
        for row_index, action, timestamp, kind in conn.execute(query):
            found[row_index].append((action, timestamp, kind))
        return found


def _devices(db_path: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY id")]


def _details(row: dict[str, Any]) -> dict[str, Any]:
    return json.loads(row["details"])


def _file_csv(*rows: dict[str, str]) -> str:
    return amcache_csv_text(list(rows))


# --- AMC-001: each task stores its own CSVs -----------------------------------------------------------------------------


def _every_csv() -> dict[str, str]:
    return {
        "UnassociatedFileEntries": _file_csv(amcache_file_entry_row(FullPath="C:\\un.exe")),
        "AssociatedFileEntries": _file_csv(amcache_file_entry_row(FullPath="C:\\as.exe", ApplicationName="Contoso", ProgramId="0006abc")),
        "DriverBinaries": amcache_csv_text([amcache_driver_row(KeyName="Root\\InventoryDriverBinary\\a.sys")]),
        "DeviceContainers": amcache_csv_text([amcache_device_row()]),
        "DevicePnps": amcache_csv_text([amcache_pnp_row(Description="Pnp device")]),
        "DriverPackages": amcache_csv_text([amcache_driver_package_row(Inf="package.inf")]),
    }


def test_each_task_stores_only_its_own_csv_and_starts_the_tool_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-001."""
    _, files_db, files_commands = _run(tmp_path / "f", monkeypatch, FILE_ENTRIES, _every_csv())
    _, drivers_db, drivers_commands = _run(tmp_path / "d", monkeypatch, DRIVER_BINARIES, _every_csv())
    _, devices_db, devices_commands = _run(tmp_path / "c", monkeypatch, DEVICE_CONTAINERS, _every_csv())
    _, pnps_db, pnps_commands = _run(tmp_path / "p", monkeypatch, DEVICE_PNPS, _every_csv())
    _, packages_db, packages_commands = _run(tmp_path / "k", monkeypatch, DRIVER_PACKAGES, _every_csv())

    assert [(row["is_associated"], row["full_path"], row["application_name"]) for row in _parents(files_db, FILE_ENTRIES)] == [
        (0, "C:\\un.exe", "Unassociated"),
        (1, "C:\\as.exe", "Contoso"),
    ]
    assert [row["key_name"] for row in _parents(drivers_db, DRIVER_BINARIES)] == ["Root\\InventoryDriverBinary\\a.sys"]
    assert [row["friendly_name"] for row in _devices(devices_db)] == ["Office printer"]
    assert [row["description"] for row in _devices(pnps_db)] == ["Pnp device"]
    assert [row["inf"] for row in _parents(packages_db, DRIVER_PACKAGES)] == ["package.inf"]
    assert [len(commands) for commands in (files_commands, drivers_commands, devices_commands, pnps_commands, packages_commands)] == [1] * 5


@pytest.mark.parametrize(
    ("csvs", "expected"),
    [
        ({"DriveBinaries": "old"}, "old"),
        ({"DriverBinaries": "new"}, "new"),
        ({"DriveBinaries": "old", "DriverBinaries": "new"}, "new"),
    ],
    ids=["typo-only", "correct-only", "both"],
)
def test_the_driver_csv_is_read_under_either_name_and_the_correct_one_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, csvs: dict[str, str], expected: str
) -> None:
    named = {name: amcache_csv_text([amcache_driver_row(KeyName=marker)]) for name, marker in csvs.items()}

    _, db_path, _ = _run(tmp_path, monkeypatch, DRIVER_BINARIES, named)

    assert [row["key_name"] for row in _parents(db_path, DRIVER_BINARIES)] == [expected]


# --- AMC-002: conversion by type ------------------------------------------------------------------------------------------


def test_values_are_converted_by_the_declared_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-002: an empty cell is null, ``True`` and ``False`` are 1 and 0, and what does not convert is null and kept in details."""
    row = amcache_file_entry_row(
        Name="  padded.exe  ",
        Description="",
        IsOsComponent="True",
        IsPeFile="Yes",
        Size="abc",
        Usn="4611686018427387904",
        Language="1033",
        FileKeyLastWriteTimestamp="not a time",
        LinkDate="2026-07-07 18:02:53.0000000",
    )
    blank_bool = amcache_file_entry_row(IsOsComponent="", IsPeFile="False", Size="", Usn="99999999999999999999")

    _, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, {"UnassociatedFileEntries": _file_csv(row, blank_bool)})

    first, second = _parents(db_path, FILE_ENTRIES)
    assert (first["name"], first["description"], first["is_os_component"], first["is_pe_file"], first["size"]) == ("padded.exe", None, 1, None, None)
    assert (first["usn"], first["language"]) == (4611686018427387904, 1033)
    assert _details(first)["unconvertible_columns"] == {"IsPeFile": "Yes", "Size": "abc", "FileKeyLastWriteTimestamp": "not a time"}
    assert (second["is_os_component"], second["is_pe_file"], second["size"]) == (None, 0, None)
    # An integer SQLite cannot hold is not stored as one.
    assert second["usn"] is None
    assert _details(second)["unconvertible_columns"] == {"Usn": "99999999999999999999"}
    # An unreadable time is not a child; the readable one is.
    children = _children(db_path, FILE_ENTRIES)
    assert [kind for _, _, kind in children[0]] == ["link_date"]
    assert [kind for _, _, kind in children[1]] == ["file_key_last_write_timestamp", "link_date"]


def test_the_file_extension_is_stored_without_its_dot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-011: one leading dot is removed from ``FileExtension``; nothing left is null and not unconvertible (ADR-0239)."""
    extensions = [".exe", "", ".", "dll", " .sys "]
    rows = [amcache_file_entry_row(FullPath=f"C:\\{index}", FileExtension=extension) for index, extension in enumerate(extensions)]

    _, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, {"UnassociatedFileEntries": _file_csv(*rows)})

    parents = _parents(db_path, FILE_ENTRIES)
    assert [row["file_extension"] for row in parents] == ["exe", None, None, "dll", "sys"]
    assert all("unconvertible_columns" not in _details(row) for row in parents)


# --- AMC-003: columns the catalog does not match ------------------------------------------------------------------------


def test_an_undeclared_column_is_kept_in_details_with_one_warning_and_a_missing_column_is_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AMC-003."""
    rows = [amcache_file_entry_row(), amcache_file_entry_row(FullPath="C:\\b.exe")]
    for index, row in enumerate(rows):
        row["NewColumn"] = f"value-{index}" if index == 0 else ""
    context, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, {"UnassociatedFileEntries": _file_csv(*rows)})

    first, second = _parents(db_path, FILE_ENTRIES)
    assert first["publisher"] is None
    assert _details(first)["undeclared_columns"] == {"NewColumn": "value-0"}
    assert _details(second)["undeclared_columns"] == {"NewColumn": ""}
    [warning] = [warning for warning in context.warnings if warning.startswith("W_AMCACHE_UNDECLARED_COLUMN")]
    assert warning.endswith("column=NewColumn count=1")
    assert "capability=amcache_file_entries source=atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner" in warning


# --- AMC-004: no row is dropped -----------------------------------------------------------------------------------------


def test_a_row_without_a_path_or_a_time_is_stored_and_nothing_is_reported_as_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-004: on the Lenovo sample 56 of 835 rows had only the key time."""
    only_key_time = amcache_file_entry_row(FullPath="", Name="", SHA1="", LinkDate="")
    nothing = amcache_file_entry_row(FullPath="", Name="", SHA1="", LinkDate="", FileKeyLastWriteTimestamp="")

    context, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, {"UnassociatedFileEntries": _file_csv(only_key_time, nothing)})

    children = _children(db_path, FILE_ENTRIES)
    assert [kind for _, _, kind in children[0]] == ["file_key_last_write_timestamp"]
    assert children[1] == []
    assert not any("W_AMCACHE_ROW_DROPPED" in warning for warning in context.warnings)
    assert not hasattr(amcache_parser, "W_ROW_DROPPED")


def test_a_device_row_without_a_time_has_a_null_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, db_path, _ = _run(
        tmp_path,
        monkeypatch,
        DEVICE_CONTAINERS,
        {"DeviceContainers": amcache_csv_text([amcache_device_row(), amcache_device_row(KeyLastWriteTimestamp="")])},
    )

    timed, untimed = _devices(db_path)
    assert (timed["key_last_write_timestamp"], timed["key_last_write_timestamp_unix_ms"]) == ("2026-07-14T00:36:26.277418Z", 1783989386277)
    assert (untimed["key_last_write_timestamp"], untimed["key_last_write_timestamp_unix_ms"]) == (None, None)
    assert timed["action"] is None


# --- AMC-005: the key is the position -----------------------------------------------------------------------------------


def test_identical_rows_and_the_two_file_csvs_are_told_apart_by_position(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-005."""
    same = amcache_file_entry_row()
    csvs = {"UnassociatedFileEntries": _file_csv(same, same), "AssociatedFileEntries": _file_csv(same)}

    context, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, csvs)

    assert [(row["is_associated"], row["row_index"]) for row in _parents(db_path, FILE_ENTRIES)] == [(0, 0), (0, 1), (1, 0)]
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in context.warnings)


def test_identical_driver_and_device_rows_are_two_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    drivers = amcache_csv_text([amcache_driver_row(), amcache_driver_row()])
    context, db_path, _ = _run(tmp_path / "d", monkeypatch, DRIVER_BINARIES, {"DriverBinaries": drivers})
    devices = amcache_csv_text([amcache_device_row(), amcache_device_row()])
    device_context, devices_db, _ = _run(tmp_path / "c", monkeypatch, DEVICE_CONTAINERS, {"DeviceContainers": devices})

    assert [row["row_index"] for row in _parents(db_path, DRIVER_BINARIES)] == [0, 1]
    assert [row["row_index"] for row in _devices(devices_db)] == [0, 1]
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in [*context.warnings, *device_context.warnings])


# --- AMC-006: the databases and old-format CSVs ------------------------------------------------------------------------


def test_the_not_stored_warning_comes_from_the_file_entries_task_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-006."""
    csvs = {
        **_every_csv(),
        "Databases_ProgramEntries": "Name\nrow\n",
        "OldFormat_UnassociatedFileEntries": "Name\nrow\nrow\n",
        "Databases_Metadata": "Name\n",
    }

    warnings = {
        capability: _run(tmp_path / capability, monkeypatch, capability, csvs)[0].warnings
        for capability in (FILE_ENTRIES, DRIVER_BINARIES, DEVICE_CONTAINERS, DEVICE_PNPS, DRIVER_PACKAGES)
    }

    stored = [warning for warning in warnings[FILE_ENTRIES] if "W_AMCACHE_CSV_NOT_STORED" in warning]
    assert [warning.split("name=")[1] for warning in stored] == ["Databases_ProgramEntries count=1", "OldFormat_UnassociatedFileEntries count=2"]
    others = (DRIVER_BINARIES, DEVICE_CONTAINERS, DEVICE_PNPS, DRIVER_PACKAGES)
    assert not any("W_AMCACHE_CSV_NOT_STORED" in warning for capability in others for warning in warnings[capability])


# --- AMC-007: source_file ----------------------------------------------------------------------------------------------


def test_source_file_is_the_hives_place_in_the_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-007: a directory artifact names the hive as it is spelt there; a bare hive is its file name."""
    csvs = {"UnassociatedFileEntries": _file_csv(amcache_file_entry_row())}
    directory = tmp_path / "dir" / "amcache"
    directory.mkdir(parents=True)
    (directory / "amcache.hve").write_bytes(CLEAN_HIVE)
    bare = tmp_path / "bare" / "evidence" / "Amcache.hve"
    bare.parent.mkdir(parents=True)
    bare.write_bytes(CLEAN_HIVE)

    _, from_directory, _ = _run(tmp_path / "dir", monkeypatch, FILE_ENTRIES, csvs, artifact=directory)
    _, from_bare, _ = _run(tmp_path / "bare", monkeypatch, FILE_ENTRIES, csvs, artifact=bare)

    assert [row["source_file"] for row in _parents(from_directory, FILE_ENTRIES)] == ["amcache.hve"]
    assert [row["source_file"] for row in _parents(from_bare, FILE_ENTRIES)] == ["Amcache.hve"]


# --- MTR-001: the times of a row are children ---------------------------------------------------------------------------


def test_the_times_of_a_row_are_children_named_by_time_kind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MTR-001: all times, one without ``LinkDate``, a driver with ``DriverLastWriteTime``, and a row with no time at all."""
    _, files_db, _ = _run(
        tmp_path / "f",
        monkeypatch,
        FILE_ENTRIES,
        {"UnassociatedFileEntries": _file_csv(amcache_file_entry_row(), amcache_file_entry_row(LinkDate=""))},
    )
    drivers = amcache_csv_text(
        [
            amcache_driver_row(),
            amcache_driver_row(DriverLastWriteTime="", DriverTimeStamp=""),
            amcache_driver_row(KeyLastWriteTimestamp="", DriverLastWriteTime="", DriverTimeStamp=""),
        ]
    )
    _, drivers_db, _ = _run(tmp_path / "d", monkeypatch, DRIVER_BINARIES, {"DriverBinaries": drivers})

    files = _children(files_db, FILE_ENTRIES)
    assert [(action, kind) for action, _, kind in files[0]] == [(None, "file_key_last_write_timestamp"), (None, "link_date")]
    assert [kind for _, _, kind in files[1]] == ["file_key_last_write_timestamp"]
    driver_children = _children(drivers_db, DRIVER_BINARIES)
    assert [kind for _, _, kind in driver_children[0]] == ["key_last_write_timestamp", "driver_time_stamp", "driver_last_write_time"]
    assert [kind for _, _, kind in driver_children[1]] == ["key_last_write_timestamp"]
    assert driver_children[2] == []
    for parent in (*_parents(files_db, FILE_ENTRIES), *_parents(drivers_db, DRIVER_BINARIES)):
        assert not {"timestamp", "link_date", "file_key_last_write_timestamp", "key_last_write_timestamp"} & parent.keys()


def test_the_flags_and_times_are_read_as_the_tool_writes_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``IsOsComponent`` and ``DriverInBox`` hold ``True`` / ``False``; the times lose the offset-less seven-digit form."""
    _, files_db, _ = _run(
        tmp_path / "f",
        monkeypatch,
        FILE_ENTRIES,
        {"UnassociatedFileEntries": _file_csv(amcache_file_entry_row(), amcache_file_entry_row(IsOsComponent="False", FullPath="C:\\evil.exe"))},
    )
    _, drivers_db, _ = _run(
        tmp_path / "d",
        monkeypatch,
        DRIVER_BINARIES,
        {"DriverBinaries": amcache_csv_text([amcache_driver_row(), amcache_driver_row(DriverInBox="False")])},
    )

    assert [row["is_os_component"] for row in _parents(files_db, FILE_ENTRIES)] == [1, 0]
    assert [row["driver_in_box"] for row in _parents(drivers_db, DRIVER_BINARIES)] == [1, 0]
    assert _children(files_db, FILE_ENTRIES)[0] == [
        (None, "2026-07-14T00:36:26.277418Z", "file_key_last_write_timestamp"),
        (None, "2026-07-07T18:02:53.000000Z", "link_date"),
    ]
    assert _children(drivers_db, DRIVER_BINARIES)[0][1:] == [
        (None, "2014-04-03T18:42:02.000000Z", "driver_time_stamp"),
        (None, "2026-06-05T03:18:17.000000Z", "driver_last_write_time"),
    ]


# --- the hive the tool is handed -----------------------------------------------------------------------------------------


@pytest.fixture
def tool_runs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    """Replace the tool run: record what it is handed and write no CSV."""
    runs: list[dict[str, Any]] = []

    def _fake(runner: BaseRunner, context: RunContext, **kwargs: Any) -> Path:  # noqa: ANN401 -- the keywords of the real function
        del runner, context
        runs.append(kwargs)
        raw_dir = tmp_path / "raw"
        raw_dir.mkdir(exist_ok=True)
        return raw_dir

    monkeypatch.setattr(amcache_parser, "_run_amcache_parser", _fake)
    return runs


@pytest.mark.parametrize("capability", [FILE_ENTRIES, DEVICE_CONTAINERS])
def test_the_hive_in_the_artifact_directory_is_selected_whatever_the_case_of_its_name(
    tmp_path: Path, tool_runs: list[dict[str, Any]], capability: str
) -> None:
    """3.1.5節: the artifact is a directory of the hive plus its transaction logs; handing AmcacheParser the directory makes it write nothing."""
    directory = tmp_path / "amcache"
    directory.mkdir()
    for name in ("amcache.hve", "Amcache.hve.LOG1", "Amcache.hve.LOG2"):
        (directory / name).write_bytes(b"hive")
    context = _context(tmp_path, capability)
    context.warnings = []

    _runner(capability).run(context=context, tool_path=tmp_path / "AmcacheParser.exe", artifact_path=directory)

    assert tool_runs[0]["amcache_hive_path"] == directory / "amcache.hve"


def test_a_directory_that_holds_no_hive_is_reported(tmp_path: Path) -> None:
    directory = tmp_path / "amcache"
    directory.mkdir()
    (directory / "Amcache.hve.LOG1").write_bytes(b"log")

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        _runner(FILE_ENTRIES).run(context=_context(tmp_path, FILE_ENTRIES), tool_path=tmp_path / "AmcacheParser.exe", artifact_path=directory)

    assert resolve_amcache_hive(tmp_path / "Amcache.hve") == tmp_path / "Amcache.hve"


def test_a_bare_hive_goes_alone_to_the_tool_so_a_log_beside_it_is_not_handed_over(
    tmp_path: Path, tool_runs: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registered hash covers one file, so a log that only sits beside it must not reach AmcacheParser (F-0055)."""
    siblings: dict[str, list[str]] = {}

    def _capture(runner: BaseRunner, context: RunContext, **kwargs: Any) -> Path:  # noqa: ANN401
        del runner, context
        siblings["names"] = sorted(entry.name for entry in Path(kwargs["amcache_hive_path"]).parent.iterdir())
        return tmp_path / "raw"

    hive = tmp_path / "evidence" / "Amcache.hve"
    hive.parent.mkdir()
    hive.write_bytes(CLEAN_HIVE)
    (hive.parent / "Amcache.hve.LOG1").write_bytes(b"regf")
    context = _context(tmp_path, FILE_ENTRIES)
    context.warnings = []
    monkeypatch.setattr(amcache_parser, "_run_amcache_parser", _capture)

    _runner(FILE_ENTRIES).run(context=context, tool_path=tmp_path / "AmcacheParser.exe", artifact_path=hive)

    assert siblings["names"] == ["Amcache.hve"]
    assert tool_runs == []


def test_a_dirty_hive_with_no_logs_is_refused_before_the_tool_starts(tmp_path: Path, tool_runs: list[dict[str, Any]]) -> None:
    """AmcacheParser aborts such a hive at exit code 0, so the task would complete with zero records (14章)."""
    directory = tmp_path / "amcache_dir"
    directory.mkdir()
    (directory / "Amcache.hve").write_bytes(b"regf" + struct.pack("<II", 42, 41) + bytes(500))
    context = _context(tmp_path, FILE_ENTRIES)
    context.warnings = []

    with pytest.raises(ValueError, match="E_INPUT_DIRTY_HIVE_NO_LOGS"):
        _runner(FILE_ENTRIES).run(context=context, tool_path=tmp_path / "AmcacheParser.exe", artifact_path=directory)

    assert tool_runs == []


def test_a_dirty_bare_hive_is_not_replayed_from_a_log_beside_it(tmp_path: Path, tool_runs: list[dict[str, Any]]) -> None:
    hive = tmp_path / "evidence" / "Amcache.hve"
    hive.parent.mkdir()
    hive.write_bytes(b"regf" + struct.pack("<II", 42, 41) + bytes(500))
    (hive.parent / "Amcache.hve.LOG1").write_bytes(b"regf")
    context = _context(tmp_path, FILE_ENTRIES)
    context.warnings = []

    with pytest.raises(ValueError, match="E_INPUT_DIRTY_HIVE_NO_LOGS") as caught:
        _runner(FILE_ENTRIES).run(context=context, tool_path=tmp_path / "AmcacheParser.exe", artifact_path=hive)

    assert "register a directory artifact (amcache_dir) holding the hive and its .LOG1/.LOG2" in str(caught.value)
    assert tool_runs == []


def test_a_dirty_hive_with_its_logs_is_handed_over_as_it_is(tmp_path: Path, tool_runs: list[dict[str, Any]]) -> None:
    """The tool replays the logs, so this is the case the extraction targets produce."""
    directory = tmp_path / "amcache_dir"
    directory.mkdir()
    (directory / "Amcache.hve").write_bytes(b"regf" + struct.pack("<II", 42, 41) + bytes(500))
    (directory / "amcache.hve.LOG1").write_bytes(b"regf")
    context = _context(tmp_path, FILE_ENTRIES)
    context.warnings = []

    _runner(FILE_ENTRIES).run(context=context, tool_path=tmp_path / "AmcacheParser.dll", artifact_path=directory)

    assert context.warnings == []
    assert tool_runs[0]["amcache_hive_path"] == directory / "Amcache.hve"


def test_a_capability_that_is_not_an_amcache_one_is_refused(tmp_path: Path) -> None:
    context = _context(tmp_path, "registry_entries")

    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        _runner(FILE_ENTRIES).run(context=context, tool_path=tmp_path / "AmcacheParser.exe", artifact_path=_artifact(tmp_path))


def test_an_unsupported_artifact_type_is_refused(tmp_path: Path) -> None:
    context = _context(tmp_path, FILE_ENTRIES, ArtifactType.DISK_IMAGE)

    with pytest.raises(ValueError, match=r".*"):
        _runner(FILE_ENTRIES).run(context=context, tool_path=tmp_path / "AmcacheParser.exe", artifact_path=tmp_path / "Amcache.hve")


def test_the_catalog_columns_are_the_columns_of_the_stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The write side and the read side are declared once: every catalog column is a column of the store the runner writes."""
    from atoami.runners.registry import amcache_catalog  # noqa: PLC0415

    _, files_db, _ = _run(tmp_path / "f", monkeypatch, FILE_ENTRIES, {"UnassociatedFileEntries": _file_csv(amcache_file_entry_row())})
    _, devices_db, _ = _run(tmp_path / "c", monkeypatch, DEVICE_CONTAINERS, {"DeviceContainers": amcache_csv_text([amcache_device_row()])})

    file_columns = {column.name for column in amcache_catalog.FILE_ENTRIES.columns if column.kind != amcache_catalog.TIME}
    assert file_columns <= set(_parents(files_db, FILE_ENTRIES)[0])
    assert {c.name for c in amcache_catalog.DEVICE_CONTAINERS.columns} <= set(_devices(devices_db)[0])


def test_details_keep_an_unconvertible_and_an_undeclared_cell_as_the_csv_holds_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-002, AMC-003: the original string is kept, spaces included; the stripped text only decides what converts and what is empty."""
    row = amcache_file_entry_row(Size="  not-an-integer  ", IsPeFile="  Yes  ", Name="  padded.exe  ")
    row["NewColumn"] = "  evidence with trailing spaces  "
    row["BlankColumn"] = "   "

    context, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, {"UnassociatedFileEntries": _file_csv(row)})

    [parent] = _parents(db_path, FILE_ENTRIES)
    assert parent["name"] == "padded.exe"
    assert _details(parent)["unconvertible_columns"] == {"Size": "  not-an-integer  ", "IsPeFile": "  Yes  "}
    assert _details(parent)["undeclared_columns"] == {"NewColumn": "  evidence with trailing spaces  ", "BlankColumn": "   "}
    counts = {warning.split("column=")[1] for warning in context.warnings if "W_AMCACHE_UNDECLARED_COLUMN" in warning}
    assert counts == {"BlankColumn count=0", "NewColumn count=1"}


def test_a_link_date_of_year_one_completes_and_is_stored_as_a_child_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-002: AmcacheParser writes ``0001-01-01 00:00:00.0000000+00:00`` for a link date it has none for; it is a time as written."""
    rows = amcache_csv_text([amcache_file_entry_row(LinkDate="0001-01-01 00:00:00.0000000+00:00")])

    context, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, {"UnassociatedFileEntries": rows})

    link = [child for child in _children(db_path, FILE_ENTRIES)[0] if child[2] == "link_date"]
    assert link == [(None, "0001-01-01T00:00:00.000000Z", "link_date")]
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT timestamp_unix_ms FROM records WHERE time_kind = 'link_date'").fetchone() == (-62135596800000,)
    assert not [warning for warning in context.warnings if "FORMAT_INCORRECT" in warning]


def test_a_pnp_device_keeps_its_install_dates_as_dates_and_only_the_key_is_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-008: ``MM-DD-YYYY`` becomes ``YYYY-MM-DD``; an empty cell, a month past 12 and another order are null and kept in details."""
    rows = amcache_csv_text(
        [
            amcache_pnp_row(InstallDate="03-04-2024", FirstInstallDate="12-31-2023", DriverVerDate="06-21-2006"),
            amcache_pnp_row(InstallDate="", FirstInstallDate="", DriverVerDate=""),
            amcache_pnp_row(InstallDate="13-01-2024", FirstInstallDate="2024-01-13", DriverVerDate="02-30-2024"),
        ]
    )

    context, db_path, _ = _run(tmp_path, monkeypatch, DEVICE_PNPS, {"DevicePnps": rows})

    valid, empty, invalid = _devices(db_path)
    assert (valid["install_date"], valid["first_install_date"], valid["driver_ver_date"]) == ("2024-03-04", "2023-12-31", "2006-06-21")
    assert _details(valid) == {}
    assert (empty["install_date"], empty["first_install_date"], empty["driver_ver_date"]) == (None, None, None)
    assert _details(empty) == {}
    assert (invalid["install_date"], invalid["first_install_date"], invalid["driver_ver_date"]) == (None, None, None)
    assert _details(invalid)["unconvertible_columns"] == {
        "InstallDate": "13-01-2024",
        "FirstInstallDate": "2024-01-13",
        "DriverVerDate": "02-30-2024",
    }
    # The key's last write is the one time axis, with its unix_ms; a date is neither.
    assert valid["key_last_write_timestamp"] == "2026-07-14T00:36:26.277418Z"
    assert valid["key_last_write_timestamp_unix_ms"] == 1783989386277
    assert "install_date_unix_ms" not in valid
    assert (valid["install_state"], valid["problem_code"], valid["device_state"]) == (0, 0, 0)
    assert not [warning for warning in context.warnings if "W_AMCACHE" in warning]


def test_a_driver_package_has_the_key_time_and_the_driver_date_as_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AMC-009: ``Date`` and the key's last write are children; ``IsActive`` is the number the tool writes; ``DriverInBox`` is a bool."""
    rows = amcache_csv_text(
        [
            amcache_driver_package_row(),
            amcache_driver_package_row(Date="", IsActive="0", DriverInBox="True"),
            amcache_driver_package_row(IsActive="maybe"),
        ]
    )

    _, db_path, _ = _run(tmp_path, monkeypatch, DRIVER_PACKAGES, {"DriverPackages": rows})

    children = _children(db_path, DRIVER_PACKAGES)
    assert [(action, kind) for action, _, kind in children[0]] == [(None, "key_last_write_timestamp"), (None, "date")]
    assert children[0][1][1] == "2024-03-04T00:00:00.000000Z"
    assert [kind for _, _, kind in children[1]] == ["key_last_write_timestamp"]
    first, second, third = _parents(db_path, DRIVER_PACKAGES)
    assert (first["is_active"], first["driver_in_box"]) == (1, 0)
    assert (second["is_active"], second["driver_in_box"]) == (0, 1)
    assert third["is_active"] is None
    assert _details(third)["unconvertible_columns"] == {"IsActive": "maybe"}
    assert not {"date", "key_last_write_timestamp"} & first.keys()
