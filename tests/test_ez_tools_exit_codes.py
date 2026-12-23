# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, PLR0913
"""14.28: how the runners of the EZ Tools read exit code 1 (docs/design/08「EZ Toolsの終了コード」, ADR-0106).

The tools are replaced by stand-ins that exit with a chosen code and write chosen output and standard output.
"""

from __future__ import annotations

import csv
import json
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.config import RunnerConfig
from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.disk.mftecmd import MFTECmdRunner
from atoami.runners.jumplist.jlecmd import CSVF_PREFIX, JLECmdRunner
from atoami.runners.lnk.lecmd import LECmdRunner
from atoami.runners.prefetch.pecmd import PECmdRunner
from atoami.runners.registry.amcache_parser import AmcacheParserChildTableRunner, AmcacheParserRunner, _run_amcache_parser
from atoami.runners.registry.recmd import RECmdRunner
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch
from tests.tool_output import jlecmd_destlist_row, lecmd_row, pecmd_path_list_row

if TYPE_CHECKING:
    from collections.abc import Callable

#: The ConsoleLog every 2026.10 tool writes beside its output: <date>_<Tool>_<version>_ConsoleLog.txt.
_CONSOLE_LOG = "20261029002944_{tool}_2026.10.3_ConsoleLog.txt"


@dataclass(frozen=True)
class _Tool:
    """One directory-walking tool: what runs it, where it writes, and the lines it prints for a file it could not open."""

    name: str
    runner: type[BaseRunner]
    artifact_type: ArtifactType
    capability: str
    output_flag: str
    warning_code: str
    write_output: Callable[[Path, list[str]], None]


def _input_dir(command: list[str]) -> str:
    """The directory the tool was asked to walk; it prints the full path of each file it read there."""
    return command[command.index("-d") + 1]


def _write_lecmd(raw_dir: Path, command: list[str]) -> None:
    row = lecmd_row(SourceFile=f"{_input_dir(command)}/a.lnk")
    (raw_dir / "20261029002015_LECmd_Output.json").write_text(json.dumps(row), encoding="utf-8")


def _write_jlecmd(raw_dir: Path, command: list[str]) -> None:
    row = jlecmd_destlist_row(SourceFile=f"{_input_dir(command)}/a.automaticDestinations-ms")
    with (raw_dir / f"{CSVF_PREFIX.rsplit('.', 1)[0]}_AutomaticDestinations.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(row)
        writer.writerow(row.values())


def _write_pecmd(raw_dir: Path, command: list[str]) -> None:
    row = pecmd_path_list_row(SourceFilename=f"{_input_dir(command)}/a.pf")
    (raw_dir / command[command.index("--jsonf") + 1]).write_text(json.dumps([row]), encoding="utf-8")


_TOOLS = [
    _Tool("LECmd", LECmdRunner, ArtifactType.LNK_DIR, "lnk_access", "--json", "W_LECMD_ERROR", _write_lecmd),
    _Tool("JLECmd", JLECmdRunner, ArtifactType.JUMPLIST_DIR, "jumplist_access", "--csv", "W_JLECMD_ERROR", _write_jlecmd),
    _Tool("PECmd", PECmdRunner, ArtifactType.PREFETCH_DIR, "prefetch_execution", "--json", "W_PECMD_ERROR", _write_pecmd),
]


def _console(input_dir: Path) -> str:
    """What a 2026.10 tool prints for a file it could not open and a folder it could not read."""
    return (
        f"Unable to read folder {input_dir}: Permission denied\n"
        f"Error opening {input_dir}/a/locked.bin. Message: Access to the path '{input_dir}/a/locked.bin' is denied.\n"
        f"   at Interop.ThrowExceptionForIoErrno(ErrorInfo errorInfo, String path, Boolean isDirError)\n"
        "Processed 1 out of 2 files in 0.0133 seconds\n"
    )


def _context(tmp_path: Path, tool: _Tool) -> RunContext:
    return RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=tool.artifact_type,
        capability=tool.capability,
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: _Tool,
    *,
    exit_code: int,
    wrote_output: bool = True,
    console_log: bool = True,
    printed: Callable[[Path], str] = _console,
) -> tuple[RunContext, Path]:
    """Run the tool's runner over an empty input directory with a stand-in that exits ``exit_code``."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    tool_path = tmp_path / f"{tool.name}.exe"
    tool_path.write_text("", encoding="utf-8")
    input_dir = tmp_path / "input"
    # The error line names a file of the input; one that names no such file is not a report (ADR-0242).
    (input_dir / "a").mkdir(parents=True)
    (input_dir / "a" / "locked.bin").write_bytes(b"")
    context = _context(tmp_path, tool)

    def _fake(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        raw_dir = Path(command[command.index(tool.output_flag) + 1])
        raw_dir.mkdir(parents=True, exist_ok=True)
        if wrote_output:
            tool.write_output(raw_dir, command)
        if console_log:
            (raw_dir / _CONSOLE_LOG.format(tool=tool.name)).write_text("[09:29:44.172 INF] version\n", encoding="utf-8")
        return exit_code, printed(input_dir), ""

    patch_tool_launch(monkeypatch, _fake)
    tool.runner().run(context=context, tool_path=tool_path, artifact_path=input_dir)
    return context, input_dir


def _source(tool: _Tool) -> str:
    return f"{tool.runner.__module__}.{tool.runner.__name__}"


@pytest.mark.parametrize("tool", _TOOLS, ids=lambda tool: tool.name)
def test_exit_code_1_with_output_completes_with_the_runners_warnings_and_one_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: _Tool
) -> None:
    """EZX-001: the rows are kept, each message is one warning, and W_EZTOOLS_INCOMPLETE names the ConsoleLog."""
    context, _ = _run(tmp_path, monkeypatch, tool, exit_code=1)

    prefix = f"{tool.warning_code}: capability={tool.capability} source={_source(tool)}"
    assert context.warnings == [
        f"{prefix} reason=Access to the path '<file>' is denied. count=1 first=a/locked.bin",
        f"{prefix} reason=Unable to read folder {tmp_path / 'input'}: Permission denied count=1",
        (
            f"W_EZTOOLS_INCOMPLETE: capability={tool.capability} source={_source(tool)} exit_code=1 "
            f"console_log=raw/{tool.name.lower()}/{_CONSOLE_LOG.format(tool=tool.name)}"
        ),
    ]


@pytest.mark.parametrize("tool", _TOOLS, ids=lambda tool: tool.name)
def test_incomplete_leaves_out_console_log_when_the_tool_wrote_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: _Tool) -> None:
    """EZX-001: with no ConsoleLog (it could not be written) the warning still stands, without console_log."""
    context, _ = _run(tmp_path, monkeypatch, tool, exit_code=1, console_log=False)

    assert f"W_EZTOOLS_INCOMPLETE: capability={tool.capability} source={_source(tool)} exit_code=1" in context.warnings


@pytest.mark.parametrize("tool", _TOOLS, ids=lambda tool: tool.name)
def test_exit_code_1_without_output_is_the_failure_exit_code_0_gives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: _Tool) -> None:
    """EZX-003: no output after exit code 1 is E_TOOL_OUTPUT_MISSING, not an incomplete result; LECmd and PECmd quote the errors."""
    with pytest.raises(RuntimeError, match=r"^E_TOOL_OUTPUT_MISSING") as failure:
        _run(tmp_path, monkeypatch, tool, exit_code=1, wrote_output=False)

    if tool.name in {"LECmd", "PECmd"}:
        assert f"({tool.name} errors: " in str(failure.value)
        assert "Access to the path '<file>' is denied." in str(failure.value)


@pytest.mark.parametrize("tool", _TOOLS, ids=lambda tool: tool.name)
@pytest.mark.parametrize("exit_code", [2, 134, -9])
def test_any_other_exit_code_is_a_failed_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: _Tool, exit_code: int) -> None:
    """EZX-004: only 0 and 1 are read; the output the tool left does not rescue another code."""
    with pytest.raises(RuntimeError, match=rf"^E_TOOL_EXEC_FAILED: {tool.name.lower()} exited with code {exit_code}"):
        _run(tmp_path, monkeypatch, tool, exit_code=exit_code)


@pytest.mark.parametrize("tool", _TOOLS, ids=lambda tool: tool.name)
def test_exit_code_0_with_error_lines_records_only_the_runners_warnings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: _Tool) -> None:
    """EZX-006: a damaged file is reported at exit code 0, and W_EZTOOLS_INCOMPLETE is the tool's verdict on 1 alone."""
    context, _ = _run(tmp_path, monkeypatch, tool, exit_code=0)

    assert context.warnings
    assert all(warning.startswith(tool.warning_code) for warning in context.warnings)


@pytest.mark.parametrize("tool", _TOOLS, ids=lambda tool: tool.name)
def test_the_console_log_is_not_read_as_output_and_stays_in_the_raw_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: _Tool) -> None:
    """EZX-007: the ConsoleLog changes no row, and sits in the directory the dispatch table clears as raw output."""
    without, _ = _run(tmp_path / "without", monkeypatch, tool, exit_code=0, console_log=False, printed=lambda _dir: "")
    with_log, _ = _run(tmp_path / "with", monkeypatch, tool, exit_code=0, console_log=True, printed=lambda _dir: "")

    assert without.warnings == with_log.warnings == []
    assert (tmp_path / "with" / "out" / tool.capability / "raw" / tool.name.lower() / _CONSOLE_LOG.format(tool=tool.name)).is_file()
    raw = next(spec.raw_output_paths for spec in RUNNER_DISPATCH_TABLE.values() if spec.runner_name.endswith(f".{tool.runner.__name__}"))
    assert raw == (f"raw/{tool.name.lower()}",)


@pytest.mark.parametrize("runner_name", ["mftecmd", "amcache_parser", "amcache_parser_child_table"])
def test_the_single_file_tools_fail_on_exit_code_1_although_they_left_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner_name: str
) -> None:
    """EZX-005: there is no partial result for one input, so exit code 1 stays E_TOOL_EXEC_FAILED."""
    tool_name = "mftecmd" if runner_name == "mftecmd" else "amcache_parser"
    tool_path = tmp_path / f"{tool_name}.exe"
    tool_path.write_text("", encoding="utf-8")
    artifact = tmp_path / "input.bin"
    artifact.write_bytes(b"\0" * 16)

    def _fake(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        raw_dir = Path(command[command.index("--json" if runner_name == "mftecmd" else "--csv") + 1])
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / "20261029_out.json").write_text("[]", encoding="utf-8")
        return 1, "Unable to read the input", ""

    patch_tool_launch(monkeypatch, _fake)
    context = RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.NTFS_METADATA_DIR if runner_name == "mftecmd" else ArtifactType.AMCACHE_DIR,
        capability="mft_entries"
        if runner_name == "mftecmd"
        else ("amcache_file_entries" if runner_name.endswith("child_table") else "amcache_device_containers"),
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    def _run_the_runner() -> object:
        if runner_name == "mftecmd":
            return MFTECmdRunner().run_mftecmd(context=context, tool_path=tool_path, mft_path=artifact)
        runner = AmcacheParserChildTableRunner() if runner_name.endswith("child_table") else AmcacheParserRunner()
        return _run_amcache_parser(runner, context, amcache_parser_path=tool_path, amcache_hive_path=artifact)

    with pytest.raises(RuntimeError, match=rf"^E_TOOL_EXEC_FAILED: {tool_name} exited with code 1"):
        _run_the_runner()


# ---------------------------------------------------------------------------
# RECmd: one run per batch
# ---------------------------------------------------------------------------

_RECMD_LOG_HEADER = "RECmd version 2026.10.2\n\n"


def _hive(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"regf" + struct.pack("<II", 5, 5) + bytes(500))
    return path


def _line(level: str, message: str) -> str:
    return f"[09:29:44.828 {level}] {message}"


def _recmd_event(hive: Path) -> str:
    return json.dumps({"HivePath": str(hive), "KeyPath": "ROOT\\Select", "ValueName": "Current", "LastWriteTimestamp": "2026-06-25 06:41:44.3845289"})


def _run_recmd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    batches: dict[str, tuple[int, bool, list[str]]],
    without_console_log: tuple[str, ...] = (),
) -> tuple[RunContext, Path]:
    """Run RECmd's runner over one hive with one stand-in run per batch: ``{batch: (exit code, wrote rows, lines of its log)}``.

    Each batch's ConsoleLog is named ``<its position>_<batch>``; the batches in ``without_console_log`` write none.
    """
    registry_dir = tmp_path / "registry_dir"
    hive = _hive(registry_dir / "SOFTWARE")
    recmd_path = tmp_path / "tools" / "RECmd.exe"
    recmd_path.parent.mkdir()
    recmd_path.write_text("", encoding="utf-8")
    (recmd_path.parent / "BatchExamples").mkdir()
    for batch in batches:
        (recmd_path.parent / "BatchExamples" / batch).write_text("", encoding="utf-8")

    def _fake(command: list[str], stdout: object) -> tuple[int, str, str]:
        batch = Path(command[command.index("--bn") + 1]).name
        exit_code, wrote_rows, lines = batches[batch]
        out_dir = Path(command[command.index("--json") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        if wrote_rows:
            (out_dir / command[command.index("--jsonf") + 1]).write_text(_recmd_event(hive), encoding="utf-8")
        if batch not in without_console_log:
            position = list(batches).index(batch)
            (out_dir / f"2026102900294{position}_RECmd_2026.10.2_{Path(batch).stem}_ConsoleLog.txt").write_text("console\n", encoding="utf-8")
        stdout.write((_RECMD_LOG_HEADER + "\n".join(lines) + "\n").encode())  # type: ignore[attr-defined]
        return exit_code, "", ""

    patch_tool_launch(monkeypatch, _fake)
    context = RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        capability="registry_entries",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
        runner_config=RunnerConfig.model_validate(
            {"class": "atoami.runners.registry.recmd.RECmdRunner", "os": ["windows"], "recmd": {"batches": list(batches)}},
        ),
    )
    RECmdRunner().run_from_registry_input(context=context, recmd_path=recmd_path, registry_input=registry_dir)
    return context, registry_dir


def _hive_lines(registry_dir: Path, *, error: str | None = None) -> list[str]:
    hive = registry_dir / "SOFTWARE"
    lines = [_line("INF", f"Processing hive {hive}")]
    lines.append(_line("ERR", error.format(hive=hive)) if error else _line("DBG", "Hive processing complete!"))
    return lines


def test_a_batch_that_exits_1_with_rows_completes_and_names_every_unparsed_hive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EZX-002: 2026.10's wording of an error, a dirty hive and an unreadable folder become the three skip reasons, and only the exit-1 batch is incomplete."""
    registry_dir = tmp_path / "registry_dir"
    for name in ("SAM", "SYSTEM"):
        _hive(registry_dir / name)
    lines = [
        _line("ERR", f"Unable to read folder {registry_dir}: Permission denied"),
        _line("INF", f"Processing hive {registry_dir / 'SAM'}"),
        _line("ERR", f"There was an error processing {registry_dir / 'SAM'}: Access to the path is denied."),
        _line("INF", f"Processing hive {registry_dir / 'SYSTEM'}"),
        _line("WRN", "Registry hive is dirty and no transaction logs were found in the same directory! Aborting!!"),
        *_hive_lines(registry_dir),
    ]
    context, _ = _run_recmd(tmp_path, monkeypatch, batches={"One.reb": (1, True, lines), "Two.reb": (0, True, _hive_lines(registry_dir))})

    source = "atoami.runners.registry.recmd.RECmdRunner"
    skipped = [warning for warning in context.warnings if warning.startswith("W_RECMD_HIVE_SKIPPED")]
    assert sorted(skipped) == sorted(
        [
            (
                f"W_RECMD_HIVE_SKIPPED: capability=registry_entries source={source} name=SAM reason=error "
                f"detail=There was an error processing {registry_dir / 'SAM'}: Access to the path is denied."
            ),
            (
                f"W_RECMD_HIVE_SKIPPED: capability=registry_entries source={source} name=SYSTEM reason=dirty_no_logs "
                "detail=Registry hive is dirty and no transaction logs were found in the same directory! Aborting!!"
            ),
            (
                f"W_RECMD_HIVE_SKIPPED: capability=registry_entries source={source} name=registry_dir reason=inaccessible "
                f"detail=Unable to read folder {registry_dir}: Permission denied"
            ),
        ],
    )
    incomplete = [warning for warning in context.warnings if warning.startswith("W_EZTOOLS_INCOMPLETE")]
    assert len(incomplete) == 1
    assert incomplete[0].startswith(
        f"W_EZTOOLS_INCOMPLETE: capability=registry_entries source={source} exit_code=1 batch=One.reb console_log=raw/recmd/"
    )
    assert incomplete[0].endswith("_ConsoleLog.txt")


def test_every_batch_empty_after_exit_code_1_fails_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EZX-003: the failure is the existing E_TOOL_OUTPUT_MISSING, with the hives that were not parsed."""
    registry_dir = tmp_path / "registry_dir"

    with pytest.raises(FileNotFoundError, match=r"^E_TOOL_OUTPUT_MISSING: recmd wrote no output for any batch") as failure:
        _run_recmd(
            tmp_path, monkeypatch, batches={"One.reb": (1, False, _hive_lines(registry_dir, error="There was an error processing {hive}: denied"))}
        )

    assert "SOFTWARE: error" in str(failure.value)


def test_a_batch_that_exits_1_without_rows_is_an_empty_batch_beside_one_that_wrote_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EZX-009: it matched no key and could not read a hive, so it is W_RECMD_BATCH_NO_RESULTS and incomplete; the other batch's rows stay."""
    registry_dir = tmp_path / "registry_dir"
    unreadable = [_line("ERR", f"Unable to read folder {registry_dir}: Permission denied"), *_hive_lines(registry_dir)]
    context, _ = _run_recmd(
        tmp_path,
        monkeypatch,
        batches={"Narrow.reb": (1, False, unreadable), "Wide.reb": (0, True, _hive_lines(registry_dir))},
    )

    assert sum(warning.startswith("W_RECMD_BATCH_NO_RESULTS: Narrow.reb") for warning in context.warnings) == 1
    incomplete = [warning for warning in context.warnings if warning.startswith("W_EZTOOLS_INCOMPLETE")]
    assert len(incomplete) == 1
    assert " batch=Narrow.reb " in incomplete[0]
    assert not any("Wide.reb" in warning for warning in incomplete)


def test_recmd_exit_code_2_is_a_failed_run_with_the_log_and_its_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EZX-004: only 0 and 1 are read; the failure still names the log and quotes RECmd's errors."""
    registry_dir = tmp_path / "registry_dir"

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: recmd exited with code 2.*RECmd log: .*One\.log.*boom") as failure:
        _run_recmd(tmp_path, monkeypatch, batches={"One.reb": (2, True, [*_hive_lines(registry_dir), _line("ERR", "boom")])})

    assert "E_TOOL_EXEC_FAILED" in str(failure.value)


def test_recmd_exit_code_0_records_no_incomplete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EZX-006: a run that exits 0 is never incomplete, whatever it logged."""
    registry_dir = tmp_path / "registry_dir"
    context, _ = _run_recmd(tmp_path, monkeypatch, batches={"One.reb": (0, True, _hive_lines(registry_dir))})

    assert not any(warning.startswith("W_EZTOOLS_INCOMPLETE") for warning in context.warnings)


def test_each_batch_names_its_own_console_log_or_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EZX-002: every batch is its own run, so each incomplete warning names the ConsoleLog that run wrote and never a later batch's."""
    registry_dir = tmp_path / "registry_dir"
    unreadable = [_line("ERR", f"Unable to read folder {registry_dir}: Permission denied"), *_hive_lines(registry_dir)]
    context, _ = _run_recmd(
        tmp_path,
        monkeypatch,
        batches={
            "One.reb": (1, True, unreadable),
            "Two.reb": (1, True, unreadable),
            "Three.reb": (0, True, _hive_lines(registry_dir)),
        },
        without_console_log=("Two.reb",),
    )

    source = "atoami.runners.registry.recmd.RECmdRunner"
    incomplete = [warning for warning in context.warnings if warning.startswith("W_EZTOOLS_INCOMPLETE")]
    assert incomplete == [
        (
            f"W_EZTOOLS_INCOMPLETE: capability=registry_entries source={source} exit_code=1 batch=One.reb "
            "console_log=raw/recmd/20261029002940_RECmd_2026.10.2_One_ConsoleLog.txt"
        ),
        f"W_EZTOOLS_INCOMPLETE: capability=registry_entries source={source} exit_code=1 batch=Two.reb",
    ]
