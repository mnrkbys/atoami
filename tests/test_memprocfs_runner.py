# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MemProcFS's driver, conversion and one task's run, with the driver standing in for MemProcFS (14章 MPF-004, MPF-005, MPF-006).

MemProcFS itself is never started: the tool launch is replaced (``patch_tool_launch``) by a stand-in that writes the CSVs a test asks for where the
runner told the driver to, as the real driver does. The real driver is run against a stand-in ``memprocfs`` module in-process.
"""

# ruff: noqa: S101

from __future__ import annotations

import csv
import io
import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import IO, Any

import pytest
import yaml

from atoami.cli.case_run import resolve_tool_paths
from atoami.config import MemProcFSOptions, RunnerConfig, load_runtime_config
from atoami.core.case import canonicalize_case_request
from atoami.core.resolver import resolve_case_tasks
from atoami.core.scheduler import get_required_tools_for_runners
from atoami.runners.base import RunContext
from atoami.runners.catalog import runner_accepted_artifact_types
from atoami.runners.memory.memprocfs import (
    DRIVER_PATH,
    MemProcFSInputs,
    MemProcFSRunner,
    resolve_memprocfs_inputs,
)
from atoami.runners.memory.memprocfs_catalog import Column, load_memprocfs_catalog
from atoami.runners.memory.memprocfs_convert import check_shape, convert_cell, convert_rows
from atoami.runners.memory.memprocfs_driver import driver as memprocfs_driver
from atoami.vocabulary import ArtifactType, HostOS
from tests.fake_tool import patch_tool_launch

CATALOG = load_memprocfs_catalog()


def _column(kind: str, **extra: Any) -> Column:  # noqa: ANN401
    return Column(source="X", name="x", kind=kind, sql_type="INTEGER" if kind in {"integer", "hex_integer", "boolean"} else "TEXT", **extra)


# --- MPF-004: converting a cell --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "text", "expected"),
    [
        ("integer", "12", 12),
        ("integer", "-5", -5),
        ("integer", "9223372036854775807", 9223372036854775807),
        ("integer", "9223372036854775808", None),
        ("integer", "0x10", None),
        ("integer", "1.5", None),
        ("hex_integer", "d", 13),
        ("hex_integer", "0x1F", 31),
        ("hex_integer", "FF", 255),
        ("hex_integer", "7FFFFFFFFFFFFFFF", 9223372036854775807),
        ("hex_integer", "8000000000000000", None),
        ("hex_integer", "zz", None),
        ("address", "7ff612340000", "0x00007ff612340000"),
        ("address", "0X7FF612340000", "0x00007ff612340000"),
        ("address", "FFFFF80012345678", "0xfffff80012345678"),
        ("address", "0x0080000000000000", "0x0080000000000000"),
        ("address", "10000000000000000", None),
        ("address", "xyz", None),
        ("boolean", "0", 0),
        ("boolean", "1", 1),
        ("boolean", "2", None),
        ("boolean", "true", None),
        ("text", " kept as written ", " kept as written "),
    ],
)
def test_a_cell_is_read_as_its_declared_type_or_reported_as_unreadable(kind: str, text: str, expected: object) -> None:
    value, unreadable = convert_cell(_column(kind), text)

    assert value == expected
    assert unreadable is (expected is None)


@pytest.mark.parametrize("kind", ["text", "integer", "hex_integer", "address", "boolean", "datetime"])
def test_an_empty_cell_is_null_and_not_unreadable(kind: str) -> None:
    assert convert_cell(_column(kind, time_format="%Y-%m-%d %H:%M:%S") if kind == "datetime" else _column(kind), "") == (None, False)


def test_a_datetime_is_read_in_the_declared_format_as_utc() -> None:
    plain = _column("datetime", time_format="%Y-%m-%d %H:%M:%S")
    utc = _column("datetime", time_format="%Y-%m-%d %H:%M:%S UTC", null_values=("1970-01-01 00:00:00 UTC",))
    american = _column("datetime", time_format="%m/%d/%Y %H:%M:%S", null_values=("01/01/1970 00:00:00",))

    assert convert_cell(plain, "2021-01-02 03:04:05") == (("2021-01-02T03:04:05.000000Z", 1609556645000), False)
    assert convert_cell(utc, "2021-01-02 03:04:05 UTC") == (("2021-01-02T03:04:05.000000Z", 1609556645000), False)
    assert convert_cell(american, "01/02/2021 03:04:05") == (("2021-01-02T03:04:05.000000Z", 1609556645000), False)
    # The text of another column's format is not read: the declaration is per column.
    assert convert_cell(plain, "01/02/2021 03:04:05") == (None, True)
    assert convert_cell(plain, "2021-01-02 03:04:05 UTC") == (None, True)
    assert convert_cell(plain, "yesterday") == (None, True)


def test_the_text_a_column_declares_as_no_time_is_null_and_readable() -> None:
    utc = _column("datetime", time_format="%Y-%m-%d %H:%M:%S UTC", null_values=("1970-01-01 00:00:00 UTC",))
    american = _column("datetime", time_format="%m/%d/%Y %H:%M:%S", null_values=("01/01/1970 00:00:00",))

    assert convert_cell(utc, "1970-01-01 00:00:00 UTC") == (None, False)
    assert convert_cell(american, "01/01/1970 00:00:00") == (None, False)
    # Only the declared text: the epoch itself is a time where nothing declares it as none.
    assert convert_cell(_column("datetime", time_format="%Y-%m-%d %H:%M:%S"), "1970-01-01 00:00:00")[0] == ("1970-01-01T00:00:00.000000Z", 0)


# --- helpers for a task's run ----------------------------------------------------------------------------------------


def csv_text(csv_name: str, rows: list[dict[str, str]], *, headers: tuple[str, ...] | None = None) -> str:
    """The CSV MemProcFS would write for ``csv_name``: the catalog's header and one row per dict (a missing header is an empty cell)."""
    capability = CATALOG.capability(f"mpfs_{csv_name}")
    names = capability.headers if headers is None else headers
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(names)
    for row in rows:
        writer.writerow([row.get(name, "") for name in names])
    return buffer.getvalue()


def install_fake_memprocfs(
    monkeypatch: pytest.MonkeyPatch,
    csvs: dict[str, str],
    *,
    launches: list[list[str]] | None = None,
    exit_code: int = 0,
    stderr: bytes = b"",
) -> None:
    """Replace the driver's launch: write ``csvs`` (file name without ``.csv`` -> text) into ``--output-dir`` and print the driver's report."""

    def _fake(command: list[str], stdout: IO[bytes]) -> tuple[int, Any, Any]:
        if command[-1] == "--version":
            return 0, "5.19.4\n", ""
        if launches is not None:
            launches.append(command)
        if exit_code:
            return exit_code, None, stderr
        output_dir = Path(command[command.index("--output-dir") + 1])
        output_dir.mkdir(parents=True, exist_ok=True)
        for name, text in csvs.items():
            (output_dir / f"{name}.csv").write_text(text, encoding="utf-8", newline="")
        stdout.write(json.dumps({"memprocfs_version": "5.19.4", "csv": {f"{name}.csv": len(text) for name, text in csvs.items()}}).encode())
        return 0, None, b""

    patch_tool_launch(monkeypatch, _fake)


def memory_dir(tmp_path: Path, *companions: str) -> Path:
    directory = tmp_path / "memory_dir-001"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "memory.raw").write_bytes(b"image")
    for name in companions:
        (directory / name).write_bytes(b"page file")
    return directory


def context(tmp_path: Path, capability: str, *, memprocfs: dict[str, Any] | None = None, swap_files: dict[str, str] | None = None) -> RunContext:
    return RunContext(
        host_id="HOST-1",
        artifact_id="memory_dir-001",
        artifact_type=ArtifactType.MEMORY_DIR,
        capability=capability,
        output_dir=tmp_path / "cases" / "IR-1" / "HOST-1" / "memory_dir-001",
        export_normalized_json=False,
        host_os="windows",
        swap_files=swap_files,
        runner_config=RunnerConfig.model_validate({"class": "x", "os": ["windows"], **({"memprocfs": memprocfs} if memprocfs is not None else {})}),
    )


def run_task(tmp_path: Path, capability: str, *, tool: Path | None = None, **context_args: Any) -> tuple[RunContext, Path]:  # noqa: ANN401
    ctx = context(tmp_path, capability, **context_args)
    tool_path = tool or (tmp_path / "venv-python")
    tool_path.write_text("", encoding="utf-8")
    directory = tmp_path / "memory_dir-001"
    path = MemProcFSRunner().run(context=ctx, tool_path=tool_path, artifact_path=directory if directory.is_dir() else memory_dir(tmp_path))
    return ctx, path


def rows_of(db: Path, query: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(db) as connection:
        return connection.execute(query).fetchall()


# --- MPF-004/005: one task's run -------------------------------------------------------------------------------------


def test_a_flat_capability_stores_the_csv_rows_converted_by_the_declared_types(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    rows = [
        {"Proto": "TCP", "SrcAddr": "10.0.0.1", "SrcPort": "49000", "Time": "2020-09-19 03:30:00 UTC", "Object": "FFFFD0012345A000", "PID": "3316"},
        {"Proto": "TCP", "SrcPort": "not a port", "Time": "1970-01-01 00:00:00 UTC", "PID": "8324"},
        {"Proto": "UDP", "Time": "soon"},
    ]
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", rows)})

    ctx, db = run_task(tmp_path, "mpfs_net")

    stored = rows_of(db, "SELECT row_index, proto, src_port, time, time_unix_ms, object, pid, details FROM records ORDER BY row_index")
    assert stored[0] == (0, "TCP", 49000, "2020-09-19T03:30:00.000000Z", 1600486200000, "0xffffd0012345a000", 3316, "{}")
    assert stored[1][:7] == (1, "TCP", None, None, None, None, 8324)
    assert json.loads(stored[1][7]) == {"unparsed": {"src_port": "not a port"}}
    assert stored[2][1:7] == ("UDP", None, None, None, None, None)
    assert json.loads(stored[2][7]) == {"unparsed": {"time": "soon"}}
    assert ctx.raw_output_paths == ["raw/memprocfs/net.csv"]
    assert (db.parent / "raw" / "memprocfs" / "net.csv").read_text(encoding="utf-8") == csv_text("net", rows)
    assert not [path for path in db.parent.iterdir() if path.name.startswith("memprocfs-")], "the task's working directory is removed"
    assert {name for (name,) in rows_of(db, "SELECT DISTINCT _source FROM records")} == {"atoami.runners.memory.memprocfs.MemProcFSRunner"}


def test_a_pattern_b_capability_stores_each_readable_time_as_a_child_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    rows = [
        {"PID": "4", "Name": "System", "CreateTime": "2020-09-19 03:20:00", "ExitTime": "", "EPROCESS": "ffffc50b3c0c3040", "Wow64": "0"},
        {"PID": "5", "Name": "dead", "CreateTime": "2020-09-19 03:21:00", "ExitTime": "never"},
    ]
    install_fake_memprocfs(monkeypatch, {"process": csv_text("process", rows)})

    _, db = run_task(tmp_path, "mpfs_process")

    assert rows_of(
        db,
        "SELECT p.row_index, p.pid, p.eprocess, p.wow64, r.time_kind, r.timestamp FROM mpfs_rows p JOIN records r ON r.mpfs_row_id = p.id ORDER BY p.row_index, r.time_kind",
    ) == [
        (0, 4, "0xffffc50b3c0c3040", 0, "create_time", "2020-09-19T03:20:00.000000Z"),
        (1, 5, None, None, "create_time", "2020-09-19T03:21:00.000000Z"),
    ]
    assert json.loads(rows_of(db, "SELECT details FROM mpfs_rows WHERE row_index = 1")[0][0]) == {"unparsed": {"exit_time": "never"}}


def test_a_hex_value_with_the_high_bit_set_is_null_and_kept_as_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The review's case: handles.HandleCount holds values that do not fit SQLite's INTEGER."""
    memory_dir(tmp_path)
    rows = [{"PID": "4", "Handle": "4", "HandleCount": "FFFFFFFFFFFFFFFF"}, {"PID": "4", "Handle": "8", "HandleCount": "2"}]
    install_fake_memprocfs(monkeypatch, {"handles": csv_text("handles", rows)})

    _, db = run_task(tmp_path, "mpfs_handles")

    assert rows_of(db, "SELECT handle_count FROM records ORDER BY row_index") == [(None,), (2,)]
    assert json.loads(rows_of(db, "SELECT details FROM records WHERE row_index = 0")[0][0]) == {"unparsed": {"handle_count": "FFFFFFFFFFFFFFFF"}}


def test_a_cell_with_line_breaks_and_commas_in_quotes_is_one_cell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    description = 'first line, with "quotes"\nsecond line'
    install_fake_memprocfs(monkeypatch, {"handles": csv_text("handles", [{"PID": "4", "Description": description}])})

    _, db = run_task(tmp_path, "mpfs_handles")

    assert rows_of(db, "SELECT description FROM records") == [(description,)]


def test_a_csv_with_only_its_header_completes_with_no_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [])})

    ctx, db = run_task(tmp_path, "mpfs_net")

    assert rows_of(db, "SELECT COUNT(*) FROM records") == [(0,)]
    assert ctx.raw_output_paths == ["raw/memprocfs/net.csv"]


def test_an_optional_csv_that_was_not_written_completes_with_no_rows_and_no_raw_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MPF-005: a Windows build without the module writes no CSV; the capability is empty, not failed."""
    memory_dir(tmp_path)
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [])})

    for name in ("amcache_files", "prefetch", "yara", "eventlog", "tasks", "timeline_amcache"):
        ctx, db = run_task(tmp_path, f"mpfs_{name}")
        assert CATALOG.capability(f"mpfs_{name}").optional
        assert ctx.raw_output_paths == []
        capability = CATALOG.capability(f"mpfs_{name}")
        table = "mpfs_rows" if capability.multi_time else "records"
        assert rows_of(db, f"SELECT COUNT(*) FROM {table}") == [(0,)]


def test_a_required_csv_that_was_not_written_fails_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    install_fake_memprocfs(monkeypatch, {"process": csv_text("process", [])})

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: MemProcFS did not write net\.csv"):
        run_task(tmp_path, "mpfs_net")


@pytest.mark.parametrize(
    ("headers", "fragment"),
    [
        (("Proto", "State", "SrcAddr", "SrcPort", "DstAddr", "DstPort", "Time", "Object", "PID", "Process"), "missing or changed: ['ProcessPath']"),
        (
            ("Proto", "State", "SrcAddr", "SrcPort", "DstAddr", "DstPort", "Time", "Object", "PID", "Process", "ProcessPath", "Extra"),
            "added or changed: ['Extra']",
        ),
        (
            ("State", "Proto", "SrcAddr", "SrcPort", "DstAddr", "DstPort", "Time", "Object", "PID", "Process", "ProcessPath"),
            "same columns in another order",
        ),
        (
            ("Proto", "State", "SrcAddr", "SrcPort", "DstAddr", "DstPort", "Time", "Object", "PID", "Process", "ProcessPAth"),
            "added or changed: ['ProcessPAth']",
        ),
    ],
    ids=["column-removed", "column-added", "reordered", "renamed"],
)
def test_a_header_other_than_the_catalogs_is_a_schema_mismatch_and_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, headers: tuple[str, ...], fragment: str
) -> None:
    memory_dir(tmp_path)
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [{"Proto": "TCP"}], headers=headers)})

    with pytest.raises(ValueError, match=r"^E_TOOL_OUTPUT_SCHEMA_MISMATCH: mpfs_net: ") as raised:
        run_task(tmp_path, "mpfs_net")

    assert fragment in str(raised.value)
    assert not (tmp_path / "cases" / "IR-1" / "HOST-1" / "memory_dir-001" / "mpfs_net" / "normalized.sqlite").exists()


def test_an_empty_file_is_a_schema_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    install_fake_memprocfs(monkeypatch, {"net": ""})

    with pytest.raises(ValueError, match="no header row"):
        run_task(tmp_path, "mpfs_net")


def test_a_row_with_the_wrong_number_of_cells_is_a_schema_mismatch_and_nothing_is_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [{"Proto": "TCP"}]) + "UDP,LISTENING\n"})

    with pytest.raises(ValueError, match=r"row 1 has 2 cells; the header has 11"):
        run_task(tmp_path, "mpfs_net")
    assert not (tmp_path / "cases" / "IR-1" / "HOST-1" / "memory_dir-001" / "mpfs_net" / "normalized.sqlite").exists(), (
        "the shape is checked before any row is stored"
    )


def test_a_quoted_cell_left_open_at_the_end_of_the_file_is_a_malformed_csv_and_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory_dir(tmp_path)
    cut = csv_text("net", []) + ",".join([""] * 10) + ',"truncated'
    install_fake_memprocfs(monkeypatch, {"net": cut})

    with pytest.raises(ValueError, match=r"^E_TOOL_OUTPUT_SCHEMA_MISMATCH: mpfs_net: the CSV is not well formed"):
        run_task(tmp_path, "mpfs_net")
    assert not (tmp_path / "cases" / "IR-1" / "HOST-1" / "memory_dir-001" / "mpfs_net" / "normalized.sqlite").exists()


def test_a_number_with_thousands_of_digits_is_unreadable_and_the_other_rows_are_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    huge = "9" * 5000
    install_fake_memprocfs(
        monkeypatch, {"handles": csv_text("handles", [{"PID": huge, "Handle": huge, "Access": huge}, {"PID": "7", "Handle": "8"}])}
    )

    _, db = run_task(tmp_path, "mpfs_handles")

    assert rows_of(db, "SELECT row_index, pid, handle, access FROM records ORDER BY row_index") == [
        (0, None, None, None),
        (1, 7, "0x0000000000000008", None),
    ]
    assert json.loads(rows_of(db, "SELECT details FROM records WHERE row_index = 0")[0][0]) == {
        "unparsed": {"pid": huge, "handle": huge, "access": huge}
    }


def test_a_failing_driver_fails_the_task_with_its_message_and_stores_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    install_fake_memprocfs(monkeypatch, {}, exit_code=1, stderr=b"forensic mode did not write net.csv")

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: .*forensic mode did not write net\.csv"):
        run_task(tmp_path, "mpfs_net")


def test_the_timeout_is_the_configured_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.runners.memory import memprocfs as module  # noqa: PLC0415

    seen: list[float | None] = []
    real = module.run_tool_to_file
    monkeypatch.setattr(module, "run_tool_to_file", lambda command, **kwargs: (seen.append(kwargs["timeout_seconds"]), real(command, **kwargs))[1])
    for name, block in (("configured", {"timeout_seconds": 90}), ("default", None)):
        directory = tmp_path / name
        memory_dir(directory)
        install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [])})
        run_task(directory, "mpfs_net", memprocfs=block)

    assert seen == [90.0, MemProcFSOptions().timeout_seconds] == [90.0, 3600.0]


# --- MPF-006: the arguments ------------------------------------------------------------------------------------------


def test_the_driver_is_started_with_the_venv_python_isolated_and_the_fixed_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path, "pagefile.sys", "swapfile.sys")
    launches: list[list[str]] = []
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [])}, launches=launches)

    ctx, _ = run_task(tmp_path, "mpfs_net")

    [command] = launches
    separator = command.index("--")
    assert command[:3] == [str(tmp_path / "venv-python"), "-I", str(DRIVER_PATH)]
    assert command[separator + 1 :] == [
        "-device",
        str(tmp_path / "memory_dir-001" / "memory.raw"),
        "-pagefile0",
        str(tmp_path / "memory_dir-001" / "pagefile.sys"),
        "-pagefile1",
        str(tmp_path / "memory_dir-001" / "swapfile.sys"),
        "-forensic",
        "1",
        "-disable-python",
        "-waitinitialize",
        "-vm",
    ]
    assert "-forensic-yara-rules" not in command
    assert "-license-accept-elastic-license-2-0" not in command
    required = command[command.index("--required") + 1 : separator]
    assert required == [f"{capability.csv}.csv" for capability in CATALOG.capabilities if not capability.optional]
    assert not any(name.startswith(("amcache", "yara", "prefetch")) for name in required)
    assert ctx.warnings == []


def test_a_library_added_after_a_run_makes_forensic_mode_run_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MPF-008: the review's case -- the second task must not reuse the empty share of the run that had no library."""
    memory_dir(tmp_path)
    launches: list[list[str]] = []
    install_fake_memprocfs(monkeypatch, {"yara": csv_text("yara", [])}, launches=launches)
    library = tmp_path / "vmmyara.so"
    monkeypatch.setattr("atoami.runners.memory.memprocfs.yara_library_paths", lambda _python: [library] if library.is_file() else [])

    run_task(tmp_path, "mpfs_yara", memprocfs={"accept_elastic_license_2_0": True})
    library.write_bytes(b"library")
    run_task(tmp_path, "mpfs_yara", memprocfs={"accept_elastic_license_2_0": True})

    assert len(launches) == 2


@pytest.mark.parametrize(
    ("capability", "accepted", "library", "warned"),
    [
        pytest.param("mpfs_findevil", True, False, True, id="findevil"),
        pytest.param("mpfs_yara", True, False, True, id="yara"),
        pytest.param("mpfs_net", True, False, False, id="a-capability-that-needs-no-yara"),
        pytest.param("mpfs_findevil", False, False, False, id="not-accepted"),
        pytest.param("mpfs_findevil", True, True, False, id="library-present"),
        pytest.param("mpfs_findevil", True, None, False, id="driver-could-not-be-asked"),
    ],
)
def test_a_missing_yara_library_is_warned_for_the_yara_capabilities_when_the_license_is_accepted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capability: str,
    accepted: bool,
    library: bool | None,
    warned: bool,  # noqa: FBT001
) -> None:
    """MPF-014: MemProcFS does not say the library is missing; the task completes and says so (ADR-0209)."""
    memory_dir(tmp_path)
    csv = capability.removeprefix("mpfs_")
    install_fake_memprocfs(monkeypatch, {csv: csv_text(csv, [])})
    monkeypatch.setattr(MemProcFSRunner, "read_yara_library", classmethod(lambda _cls, *, tool_path: library))  # noqa: ARG005

    ctx, _ = run_task(tmp_path, capability, memprocfs={"accept_elastic_license_2_0": accepted})

    assert [warning.split(":")[0] for warning in ctx.warnings] == (["W_MEMPROCFS_YARA_UNAVAILABLE"] if warned else [])


def test_the_elastic_license_flag_is_passed_only_when_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    launches: list[list[str]] = []
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [])}, launches=launches)

    run_task(tmp_path, "mpfs_net", memprocfs={"accept_elastic_license_2_0": False})
    run_task(tmp_path, "mpfs_net", memprocfs={"accept_elastic_license_2_0": True})

    assert ["-license-accept-elastic-license-2-0" in command for command in launches] == [False, True]
    assert launches[1][-1] == "-license-accept-elastic-license-2-0"


def test_page_files_are_given_by_their_kernel_file_names_and_others_are_skipped_with_a_warning(tmp_path: Path) -> None:
    directory = memory_dir(tmp_path, "pf_c.dat", "pf_d.dat", "swap.dat", "other.dat")
    warnings: list[str] = []

    inputs = resolve_memprocfs_inputs(
        directory,
        swap_files={"C:\\pagefile.sys": "pf_c.dat", "D:\\pagefile.sys": "pf_d.dat", "C:\\swapfile.sys": "swap.dat", "E:\\pagefile2.sys": "other.dat"},
        warnings=warnings,
    )

    assert inputs.image_path == directory / "memory.raw"
    assert dict(inputs.page_files) == {"-pagefile0": directory / "pf_c.dat", "-pagefile1": directory / "swap.dat"}
    skipped = [warning for warning in warnings if warning.startswith("W_MEMPROCFS_SWAP_FILE_SKIPPED")]
    assert len(skipped) == 2
    assert any("D:\\pagefile.sys" in warning and "one pagefile.sys and one swapfile.sys" in warning for warning in skipped)
    assert any("E:\\pagefile2.sys" in warning for warning in skipped)


def test_a_page_file_named_in_the_mapping_that_is_not_collected_is_skipped_and_the_default_names_fill_the_gaps(tmp_path: Path) -> None:
    directory = memory_dir(tmp_path, "swapfile.sys")
    warnings: list[str] = []

    inputs = resolve_memprocfs_inputs(directory, swap_files={"C:\\pagefile.sys": "missing.dat"}, warnings=warnings)

    assert dict(inputs.page_files) == {"-pagefile1": directory / "swapfile.sys"}
    assert [warning.split(":")[0] for warning in warnings] == ["W_MEMPROCFS_SWAP_FILE_SKIPPED"]
    assert "no such file is collected" in warnings[0]


def test_a_collected_file_the_mapping_names_is_never_taken_by_its_default_name(tmp_path: Path) -> None:
    """The review's case: ``D:\\pagefile2.sys`` -> ``pagefile.sys`` is skipped, and the file is not then passed as ``-pagefile0``."""
    directory = memory_dir(tmp_path, "pagefile.sys")
    warnings: list[str] = []

    inputs = resolve_memprocfs_inputs(directory, swap_files={"D:\\pagefile2.sys": "pagefile.sys"}, warnings=warnings)

    assert dict(inputs.page_files) == {}
    assert [warning.split(":")[0] for warning in warnings] == ["W_MEMPROCFS_SWAP_FILE_SKIPPED"]


def test_a_role_the_mapping_names_is_not_filled_by_another_file(tmp_path: Path) -> None:
    """``C:\\pagefile.sys`` -> a file that is not collected leaves ``-pagefile0`` empty, though a ``pagefile.sys`` is there under the mapping of D:."""
    directory = memory_dir(tmp_path, "pagefile.sys", "swapfile.sys")

    inputs = resolve_memprocfs_inputs(directory, swap_files={"C:\\pagefile.sys": "missing.dat"}, warnings=[])

    assert dict(inputs.page_files) == {"-pagefile1": directory / "swapfile.sys"}


def test_without_a_mapping_the_files_named_pagefile_sys_and_swapfile_sys_are_passed(tmp_path: Path) -> None:
    directory = memory_dir(tmp_path, "PageFile.sys")

    inputs = resolve_memprocfs_inputs(directory, swap_files=None, warnings=[])

    assert dict(inputs.page_files) == {"-pagefile0": directory / "PageFile.sys"}
    assert MemProcFSInputs(inputs.image_path, {}).arguments(accept_elastic_license_2_0=False)[:2] == ["-device", str(directory / "memory.raw")]


# --- the driver ------------------------------------------------------------------------------------------------------


class _FakeVfs:
    def __init__(self, files: dict[str, bytes], *, progress: list[str]) -> None:
        self.files = files
        self.progress = progress
        self.reads: list[int] = []

    def read(self, path: str, length: int | None = None, offset: int = 0) -> bytes:
        if path == memprocfs_driver.PROGRESS_FILE:
            if not self.progress:
                return b"100"
            value = self.progress.pop(0)
            if value == "error":
                msg = "not there yet"
                raise RuntimeError(msg)
            return value.encode()
        data = self.files[path.removeprefix(memprocfs_driver.CSV_DIRECTORY)]
        if length is not None:
            self.reads.append(length)
        return data[offset : offset + length] if length is not None else data

    def list(self, path: str) -> dict[str, dict[str, Any]]:
        assert path == memprocfs_driver.CSV_DIRECTORY
        return {name: {"f_isdir": False, "size": len(data)} for name, data in self.files.items()} | {"sub": {"f_isdir": True, "size": 0}}


@pytest.fixture(autouse=True)
def _leechcore_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """The driver loads LeechCore before it imports ``memprocfs`` (ADR-0210); neither exists outside the MemProcFS venv."""
    monkeypatch.setattr(memprocfs_driver, "load_leechcore", lambda: None)


def _install_fake_module(monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes], *, progress: list[str] | None = None) -> list[Any]:
    created: list[Any] = []

    class Vmm:
        def __init__(self, arguments: list[str]) -> None:
            self.arguments = arguments
            self.vfs = _FakeVfs(files, progress=list(progress or []))
            self.closed = False
            created.append(self)

        def close(self) -> None:
            self.closed = True

    monkeypatch.setitem(sys.modules, "memprocfs", types.SimpleNamespace(Vmm=Vmm))
    monkeypatch.setattr(memprocfs_driver, "version", lambda _name: "5.19.4")
    monkeypatch.setattr(memprocfs_driver, "POLL_SECONDS", 0)
    return created


def test_the_driver_waits_for_forensic_mode_copies_every_csv_in_chunks_and_reports_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    big = b"x" * ((2 << 20) + 5)
    created = _install_fake_module(monkeypatch, {"a.csv": b"h\n1\n", "big.csv": big}, progress=["error", "10", "99"])
    monkeypatch.setattr(memprocfs_driver, "CHUNK_BYTES", 1 << 20)

    rc = memprocfs_driver.main(["--output-dir", str(tmp_path / "out"), "--required", "a.csv", "--", "-device", "image", "-forensic", "1"])

    assert rc == 0
    assert created[0].arguments == ["-device", "image", "-forensic", "1"]
    assert created[0].closed
    assert (tmp_path / "out" / "a.csv").read_bytes() == b"h\n1\n"
    assert (tmp_path / "out" / "big.csv").read_bytes() == big
    assert max(created[0].vfs.reads) == 1 << 20, "no read asks for more than 1 MiB"
    assert not (tmp_path / "out" / "sub").exists(), "a directory is not copied"
    assert json.loads(capsys.readouterr().out) == {"memprocfs_version": "5.19.4", "csv": {"a.csv": 4, "big.csv": len(big)}}


def test_the_driver_fails_when_a_required_csv_is_missing_and_still_closes_memprocfs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    created = _install_fake_module(monkeypatch, {"a.csv": b"h\n"})

    rc = memprocfs_driver.main(["--output-dir", str(tmp_path / "out"), "--required", "a.csv", "b.csv", "--", "-device", "image"])

    assert rc == 1
    assert "did not write b.csv" in capsys.readouterr().err
    assert created[0].closed


def test_the_driver_closes_memprocfs_when_a_copy_is_short(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_fake_module(monkeypatch, {"a.csv": b"abc"})
    monkeypatch.setattr(_FakeVfs, "read", lambda self, path, length=None, offset=0: b"" if length else b"100")  # noqa: ARG005

    with pytest.raises(RuntimeError, match=r"a\.csv: copied 0 of 3 bytes"):
        memprocfs_driver.main(["--output-dir", str(tmp_path / "out"), "--", "-device", "image"])

    assert created[0].closed


def test_the_driver_prints_the_memprocfs_version(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(memprocfs_driver, "version", lambda _name: "5.19.4")
    monkeypatch.setattr(memprocfs_driver, "yara_library_present", lambda: False)

    assert memprocfs_driver.main(["--version"]) == 0
    assert capsys.readouterr().out == "5.19.4\nyara_library: absent\n", "the first line is the version a runner reads"
    assert MemProcFSRunner.tool_version_args == ("-I", str(DRIVER_PATH), "--version")


def test_the_driver_imports_nothing_of_this_package() -> None:
    source = DRIVER_PATH.read_text(encoding="utf-8")

    assert "atoami" not in source.replace("# SPDX", "").split('"""', 2)[2], "it runs in a venv that does not have this package"


# --- the whole catalog against the shape check -----------------------------------------------------------------------


def test_every_capability_accepts_a_csv_with_its_own_header_and_one_empty_row(tmp_path: Path) -> None:
    for capability in CATALOG.capabilities:
        path = tmp_path / f"{capability.csv}.csv"
        path.write_text(csv_text(capability.csv, [{}]), encoding="utf-8")

        check_shape(capability, path)
        [record] = list(convert_rows(capability=capability, path=path, provenance={}))

        assert record["row_index"] == 0
        assert record["details"] == {}
        if capability.multi_time:
            assert record["events"] == []


# --- MPF-002: a host without memprocfs ---------------------------------------------------------------------------------


@pytest.mark.parametrize("platform", [HostOS.WINDOWS, HostOS.LINUX])
def test_the_bundled_config_wants_memprocfs_so_a_host_without_the_tool_does_not_start(tmp_path: Path, platform: HostOS) -> None:
    """The entries ship enabled (docs/design/05-configuration.md, ADR-0215), so a host with no ``tools.memprocfs`` asks for the tool and does not run; on Linux aarch64 the operator disables them."""
    memory = tmp_path / "mem"
    memory.mkdir()
    (memory / "memory.raw").write_bytes(b"image")
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-MPFS",
            "name": "IR-MPFS",
            "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": [{"artifact_id": "mem-001", "type": "memory_dir", "path": str(memory)}]}],
        },
        creation_operation_id="op-create",
    )

    resolved = resolve_case_tasks(
        manifest,
        load_runtime_config(Path("config/config.yaml")),
        case_dir=tmp_path,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=platform,
    )

    runners = {task.runner_name for task in resolved.runnable_tasks}
    assert any(name.endswith("VolatilityRunner") for name in runners)
    assert [task for task in resolved.runnable_tasks if task.capability.startswith("mpfs_")]
    required_tools = get_required_tools_for_runners(runners)
    assert "memprocfs" in required_tools

    tools_yaml = tmp_path / "tools.yaml"
    tools_yaml.write_text(
        yaml.safe_dump({"tools": {key: f"/opt/tools/{key}" for key in required_tools if key != "memprocfs"}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"^E_CONFIG_TOOL_MEMPROCFS_REQUIRED"):
        resolve_tool_paths(resolved.runnable_tasks, tools_yaml)

    # The operator's opt-out where no wheel exists: with the entries disabled, the same case resolves Volatility alone and resolves its tools without memprocfs.
    raw_config = yaml.safe_load(Path("config/config.yaml").read_text(encoding="utf-8"))
    for name, entry in raw_config["capabilities"].items():
        if name.startswith("mpfs_"):
            for runner in entry["runners"]:
                runner["enabled"] = False
    disabled_config = tmp_path / "config-mpfs-disabled.yaml"
    disabled_config.write_text(yaml.safe_dump(raw_config), encoding="utf-8")
    disabled_resolved = resolve_case_tasks(
        manifest,
        load_runtime_config(disabled_config),
        case_dir=tmp_path,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=platform,
    )

    assert not [task for task in disabled_resolved.runnable_tasks if task.capability.startswith("mpfs_")]
    resolved_paths = resolve_tool_paths(disabled_resolved.runnable_tasks, tools_yaml)
    assert "memprocfs" not in resolved_paths
    assert any(name.endswith("VolatilityRunner") for name in {task.runner_name for task in disabled_resolved.runnable_tasks})
