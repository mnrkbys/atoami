# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``speakeasy.emulate`` as an analysis (docs/design/14-quality-and-ops.md 14.70: EMU-001 to EMU-003, EMU-007 to EMU-011, EMU-015 and EMU-016).

``speakeasy`` is replaced by an executable Python stub that answers ``--version``, records its argv and working directory, and writes the
report the plan gives; the real emulator is not used here (EMU-013 is by hand). The worker runs in this process.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from atoami.config import McpAdhocSpeakeasyConfig
from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.mcp import adhoc_memory, adhoc_result
from atoami.mcp.access_log import access_log_path
from atoami.mcp.adhoc_catalog import ANALYSIS, InputUnit, declaration
from atoami.runners.files import speakeasy
from atoami.runners.memory.adhoc import AdhocParamError
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID
from tests.test_file_jobs import (
    _arguments,
    _fast_start_watch,  # noqa: F401 -- an autouse fixture the module's tests rely on
    _file_case,
    _finish_record,
    _nothing_accepted,
    _rows,
    _with_tools,
)
from tests.test_mcp_adhoc_memory import _dispatched, _failure, _spawn_with

TOOL = "speakeasy.emulate"
SHELLCODE_FILE = "dir/shellcode.bin"
FILES = {"dir/sample.exe": b"MZ" + bytes(98), SHELLCODE_FILE: bytes(range(64))}

_FAKE_SPEAKEASY = """
import json, os, sys, time

plan = json.loads(open(os.environ["FAKE_SPEAKEASY_PLAN"], encoding="utf-8").read())
args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("speakeasy 2.1.0")
    raise SystemExit(0)
with open(plan["argvfile"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": sys.argv, "cwd": os.getcwd()}) + "\\n")
if plan.get("hang"):
    time.sleep(plan["hang"])
if plan.get("report") is not None:
    with open(args[args.index("-o") + 1], "w", encoding="utf-8") as handle:
        json.dump(plan["report"], handle)
if plan.get("report_padding"):
    with open(args[args.index("-o") + 1], "a", encoding="utf-8") as handle:
        handle.write(" " * plan["report_padding"])
if plan.get("raw_report") is not None:
    with open(args[args.index("-o") + 1], "w", encoding="utf-8") as handle:
        handle.write(plan["raw_report"])
if plan.get("zip_hex") is not None and "--dropped-files-path" in args:
    with open(args[args.index("--dropped-files-path") + 1], "wb") as handle:
        handle.write(bytes.fromhex(plan["zip_hex"]))
if plan.get("stderr"):
    sys.stderr.write(plan["stderr"])
raise SystemExit(plan.get("exit_code", 0))
"""


def _fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any]) -> tuple[Path, Path]:
    """The stub as a real executable the worker starts directly; returns it and the file that records its runs."""
    argvfile = tmp_path / "speakeasy-runs.jsonl"
    script = tmp_path / "fake-speakeasy.py"
    script.write_text(f"#!{sys.executable}\n{_FAKE_SPEAKEASY}", encoding="utf-8")
    plan_path = tmp_path / "speakeasy-plan.json"
    plan_path.write_text(json.dumps({"argvfile": str(argvfile), **plan}), encoding="utf-8")
    monkeypatch.setenv("FAKE_SPEAKEASY_PLAN", str(plan_path))
    if os.name == "nt":
        launcher = tmp_path / "fake-speakeasy.bat"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "%~dpn0.py" %*\r\n', encoding="utf-8")
        return launcher, argvfile
    script.chmod(0o755)
    return script, argvfile


def _runs(argvfile: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in argvfile.read_text(encoding="utf-8").splitlines()] if argvfile.exists() else []


def _event(kind: str, tick: int, **fields: Any) -> dict[str, Any]:  # noqa: ANN401 -- the event's own fields
    return {"pos": {"tick": tick, "tid": 1260, "pid": 1240, "pc": "0x1400040ef"}, "event": kind, **fields}


def _report() -> dict[str, Any]:
    """The shape of a real report (``coreupdater.exe``): API calls with arguments, a connect and a received chunk, an allocation, and an error that ended the run."""
    return {
        "report_version": "7.1.0",
        "runs": [
            {
                "type": "module_entry",
                "tid": 1260,
                "pid": 1240,
                "events": [
                    _event(
                        "api",
                        441969,
                        api_name="kernel32.LoadLibraryA",
                        args=[{"name": "lpLibFileName", "type": "str", "value": "0x12ffd98", "display": "ws2_32"}],
                        return_value="0x78c00000",
                        return_address="0x140004131",
                        calls=1,
                    ),
                    _event("net_traffic", 3017119, server="203.78.103.109", port=443, proto="tcp", type="connect", method="winsock.connect"),
                    _event(
                        "net_traffic",
                        3866709,
                        server="203.78.103.109",
                        port=443,
                        proto="tcp",
                        type="data_in",
                        data_ref="ab" * 32,
                        method="winsock.recv",
                    ),
                    _event("mem_alloc", 4238582, path="C:\\Windows\\system32\\coreupdater.exe", base="0x50000", size=8, permissions="rwx"),
                ],
                "error": {
                    "type": "unhandled_interrupt",
                    "pc": "0x50007",
                    "instruction": "int3 ",
                    "address_region": {"base": "0x50000", "size": 4096},
                    "registers": {"rax": "0x8"},
                    "stack": [{"offset": 0, "value": "0x50000"}],
                    "context_summary": "unhandled_interrupt at 0x50007",
                },
            },
            {
                "type": "thread",
                "pid": 1240,
                "tid": 1300,
                "events": [_event("api", 5, api_name="kernel32.Sleep", args=[], return_value="0x0", calls=3)],
            },
        ],
    }


def _accepting_context(tmp_path: Path, stub: Path | str = "/tools/speakeasy") -> tuple[Any, Path, Path]:
    context, case_dir, root = _file_case(tmp_path, files=FILES)
    return _with_tools(context, tmp_path, {"speakeasy": str(stub), "yara_x": "/tools/yr"}), case_dir, root


def _request(**overrides: object) -> dict[str, Any]:
    return _arguments(**{"tool": TOOL, "path": "dir/sample.exe", "args": {}, **overrides})


def _accept_and_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], *, settings: dict[str, int] | None = None, **request: object
) -> tuple[Any, Path, str, Any, Path]:
    stub, argvfile = _fake(tmp_path, monkeypatch, plan)
    context, case_dir, _root = _accepting_context(tmp_path, stub)
    for name, value in (settings or {}).items():
        setattr(context.mcp_config.mcp.adhoc.speakeasy, name, value)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _request(**request)).operation_id
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=float(context.mcp_config.mcp.adhoc.speakeasy.timeout_seconds),
        max_rows=int(context.mcp_config.mcp.adhoc.speakeasy.max_rows),
    )
    return context, case_dir, operation_id, end, argvfile


# --- EMU-001: the arguments ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "args", "field"),
    [
        ("dir/shellcode.bin", {"format": "shellcode"}, "arch"),
        ("dir/sample.exe", {"format": "pe", "arch": "x64"}, "arch"),
        ("dir/sample.exe", {"arch": "x86"}, "arch"),
        ("dir/sample.exe", {"offset": 4}, "offset"),
        ("dir/shellcode.bin", {"format": "shellcode", "arch": "x64", "entry_point": 4}, "entry_point"),
        ("dir/shellcode.bin", {"format": "shellcode", "arch": "x64", "offset": -1}, "offset"),
        ("dir/sample.exe", {"entry_point": -1}, "entry_point"),
        ("dir/sample.exe", {"entry_point": 2**32}, "entry_point"),
        ("dir/shellcode.bin", {"format": "shellcode", "arch": "arm"}, "arch"),
        ("dir/shellcode.bin", {"format": "elf", "arch": "x64"}, "format"),
        ("dir/sample.exe", {"config": "x"}, "config"),
        ("dir/sample.exe", {"volumes": []}, "volumes"),
        ("dir/shellcode.bin", {"format": "shellcode", "arch": "x64", "offset": True}, "offset"),
    ],
)
def test_arguments_the_table_does_not_give_or_that_contradict_the_format_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, args: dict[str, Any], field: str
) -> None:
    """EMU-001."""
    context, case_dir, _root = _accepting_context(tmp_path)
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _request(path=path, args=args)))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == field
    assert _nothing_accepted(case_dir)


@pytest.mark.parametrize("offset", [64, 65, 10_000])
def test_an_offset_that_is_not_inside_the_file_names_the_files_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offset: int) -> None:
    """EMU-001: ``details.file_size``."""
    context, case_dir, _root = _accepting_context(tmp_path)
    _spawn_with(monkeypatch, "idle")
    arguments = _request(path=SHELLCODE_FILE, args={"format": "shellcode", "arch": "x64", "offset": offset})

    failure = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "offset"
    assert failure.error_object.details["file_size"] == 64
    assert _nothing_accepted(case_dir)


def test_the_arguments_the_table_gives_are_accepted_and_a_hexadecimal_offset_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _root = _accepting_context(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context.mcp_config.mcp.adhoc.files.max_concurrent = 20
    requests = [
        ("dir/sample.exe", None),
        ("dir/sample.exe", {}),
        ("dir/sample.exe", {"format": "pe", "entry_point": 0x1000}),
        (SHELLCODE_FILE, {"format": "shellcode", "arch": "x86"}),
        (SHELLCODE_FILE, {"format": "shellcode", "arch": "x64", "offset": "0x10"}),
        (SHELLCODE_FILE, {"format": "shellcode", "arch": "x64", "offset": 63}),
    ]

    accepted = [adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _request(path=path, args=args)).operation_id for path, args in requests]

    assert len(set(accepted)) == len(requests)
    assert read_job(case_dir, accepted[4])["args"]["offset"] == 16
    with pytest.raises(AdhocParamError):
        speakeasy.validate_args("capa.scan", {})


# --- EMU-010: the switch and the path ----------------------------------------------------------------------------------------


def test_the_tool_needs_its_switch_and_its_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-010: ``mcp.adhoc.speakeasy.enabled`` and ``tools.speakeasy``; only this tool is unavailable."""
    context, _case_dir, _root = _accepting_context(tmp_path)
    _spawn_with(monkeypatch, "idle")
    assert adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _request()).operation_id
    off = context.mcp_config.model_copy(deep=True)
    off.mcp.adhoc.speakeasy.enabled = False
    from dataclasses import replace  # noqa: PLC0415

    disabled = replace(context, mcp_config=off)
    assert _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(disabled, _request())).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(disabled, _arguments(tool="yara_x.pe_header", args={}, path="dir/sample.exe")).operation_id
    unset = _with_tools(context, tmp_path, {"yara_x": "/tools/yr"})
    failure = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(unset, _request()))
    assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert TOOL in failure.error_object.message


def test_the_tool_is_declared_as_an_analysis_of_one_file_with_its_columns() -> None:
    tool = declaration(ANALYSIS, TOOL)

    assert tool is not None
    assert (tool.input_unit, tool.external_tool, tool.config_section, tool.reads_directories) == (InputUnit.FILE, "speakeasy", "speakeasy", False)
    assert tool.columns == speakeasy.COLUMNS
    assert [name for name, _ in speakeasy.COLUMNS][:7] == ["run", "run_type", "tick", "tid", "pid", "pc", "event"]


# --- EMU-009: the settings ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "values",
    [
        {"emulation_seconds": 300},
        {"emulation_seconds": 301},
        {"timeout_seconds": 100},
        {"max_memory_mb": 0},
        {"max_memory_mb": 511},
    ],
)
def test_settings_that_cannot_work_are_refused_when_the_config_is_read(values: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        McpAdhocSpeakeasyConfig(**values)


@pytest.mark.parametrize("limit", [512, 2048, 3071])
def test_below_3072_is_refused_on_linux_where_unicorns_reservation_is_counted_and_allowed_elsewhere(
    limit: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EMU-009: the floor follows what was measured, per platform."""
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(ValidationError, match="at least 3072 on Linux"):
        McpAdhocSpeakeasyConfig(max_memory_mb=limit)
    assert McpAdhocSpeakeasyConfig(max_memory_mb=3072).max_memory_mb == 3072
    monkeypatch.setattr(sys, "platform", "win32")
    assert McpAdhocSpeakeasyConfig(max_memory_mb=limit).max_memory_mb == limit


def test_the_defaults_are_the_chapters() -> None:
    settings = McpAdhocSpeakeasyConfig()

    assert (settings.timeout_seconds, settings.emulation_seconds, settings.max_rows, settings.max_memory_mb) == (300, 120, 100_000, 4096)
    assert (settings.max_output_bytes, settings.max_report_bytes, settings.max_output_files) == (268435456, 268435456, 10_000)
    assert McpAdhocSpeakeasyConfig(timeout_seconds=121, emulation_seconds=120, max_memory_mb=4096).max_memory_mb == 4096


def test_the_repositorys_mcp_yaml_gives_the_defaults() -> None:
    from atoami.config import load_mcp_config  # noqa: PLC0415

    repo = Path(__file__).resolve().parent.parent
    assert load_mcp_config(repo / "config" / "mcp.yaml").mcp.adhoc.speakeasy == McpAdhocSpeakeasyConfig()


# --- EMU-002, EMU-016: the command and the rows -----------------------------------------------------------------------------


def test_an_analysis_of_a_pe_is_started_as_the_chapter_gives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-002, EMU-016: the file by its absolute path, the report by a name in the job directory, the fixed switches, and no contents of memory."""
    _context, case_dir, operation_id, end, argvfile = _accept_and_run(
        tmp_path, monkeypatch, {"report": _report()}, settings={"emulation_seconds": 90}
    )

    assert end.end is AdhocJobEnd.COMPLETED
    [run] = _runs(argvfile)
    argv = run["argv"]
    assert Path(argv[0]).is_absolute()
    assert argv[1:3] == ["-t", argv[2]]
    assert Path(argv[2]).is_absolute()
    assert argv[3:5] == ["-o", "report.json"]
    assert argv[5:] == [
        "--no-auto-mount",
        "--no-mp",
        "--limits-total-time",
        "90",
        "--no-memory-strings",
        "--no-memory-final-contents",
        "--no-memory-dynamic-code-contents",
    ]
    assert Path(run["cwd"]).resolve() == job_dir(case_dir, operation_id).resolve()
    for forbidden in ("-c", "-V", "--gdb", "--dropped-files-path", "--raw"):
        assert forbidden not in argv


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"format": "shellcode", "arch": "x64"}, ["--raw", "--arch", "x64", "--raw-offset", "0"]),
        ({"format": "shellcode", "arch": "x86", "offset": 16}, ["--raw", "--arch", "x86", "--raw-offset", "16"]),
    ],
)
def test_a_shellcode_is_started_raw_with_its_architecture_and_offset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: dict[str, Any], expected: list[str]
) -> None:
    _context, _case_dir, _operation_id, end, argvfile = _accept_and_run(tmp_path, monkeypatch, {"report": _report()}, path=SHELLCODE_FILE, args=args)

    assert end.end is AdhocJobEnd.COMPLETED
    argv = _runs(argvfile)[0]["argv"]
    assert argv[argv.index("--raw") : argv.index("--raw") + 5] == expected
    assert "--entry-point" not in argv


def test_an_entry_point_is_passed_as_a_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _context, _case_dir, _operation_id, end, argvfile = _accept_and_run(tmp_path, monkeypatch, {"report": _report()}, args={"entry_point": "0x1000"})

    assert end.end is AdhocJobEnd.COMPLETED
    argv = _runs(argvfile)[0]["argv"]
    assert argv[argv.index("--entry-point") + 1] == "4096"
    assert "--raw" not in argv


def test_one_event_is_one_row_and_a_run_that_ended_on_an_error_has_a_run_error_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-003."""
    context, case_dir, operation_id, end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"report": _report()})

    assert end.end is AdhocJobEnd.COMPLETED
    rows = _rows(case_dir, operation_id)
    assert [(row["run"], row["event"]) for row in rows] == [
        (0, "api"),
        (0, "net_traffic"),
        (0, "net_traffic"),
        (0, "mem_alloc"),
        (0, "run_error"),
        (1, "api"),
    ]
    api, connect, data_in, alloc, error, sleep = rows
    assert (api["run_type"], api["tick"], api["tid"], api["pid"], api["pc"]) == ("module_entry", 441969, 1260, 1240, "0x00000001400040ef")
    assert api["api_name"] == "kernel32.LoadLibraryA"
    assert json.loads(api["args"]) == [{"name": "lpLibFileName", "type": "str", "display": "ws2_32"}]
    assert (api["return_value"], api["return_address"], api["calls"]) == ("0x0000000078c00000", "0x0000000140004131", 1)
    assert (connect["server"], connect["port"], connect["proto"], connect["traffic_type"]) == ("203.78.103.109", 443, "tcp", "connect")
    assert connect["details"] == {"method": "winsock.connect"}
    assert data_in["traffic_type"] == "data_in"
    assert data_in["details"] == {"data_ref": "ab" * 32, "method": "winsock.recv"}
    assert (alloc["path"], alloc["details"]) == ("C:\\Windows\\system32\\coreupdater.exe", {"base": "0x50000", "size": 8, "permissions": "rwx"})
    assert (error["event"], error["pc"], error["tid"], error["pid"]) == ("run_error", "0x0000000000050007", 1260, 1240)
    assert error["details"] == {
        "type": "unhandled_interrupt",
        "pc": "0x50007",
        "instruction": "int3 ",
        "address_region": {"base": "0x50000", "size": 4096},
        "context_summary": "unhandled_interrupt at 0x50007",
    }
    assert (sleep["run_type"], sleep["calls"], sleep["args"]) == ("thread", 3, "[]")
    assert set(speakeasy_names()) <= set(api)
    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(
        context, {"case_id": CASE_ID, "operation_id": operation_id, "where": {"event": "net_traffic"}}
    ).model_dump()
    assert result["tool"]["name"] == "speakeasy"
    assert result["tool"]["version"] == "2.1.0"
    assert [row["traffic_type"] for row in result["items"]] == ["connect", "data_in"]
    assert (job_dir(case_dir, operation_id) / "report.json").is_file()


def speakeasy_names() -> list[str]:
    return [name for name, _ in speakeasy.COLUMNS]


def test_rows_past_max_rows_end_the_job_truncated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-003."""
    _context, case_dir, operation_id, end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"report": _report()}, settings={"max_rows": 3})

    assert end.end is AdhocJobEnd.COMPLETED
    assert len(_rows(case_dir, operation_id)) == 3
    assert read_job(case_dir, operation_id)["truncated"] is True


def test_a_report_without_events_has_no_rows_and_a_report_that_is_not_one_is_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _context, case_dir, operation_id, end, _ = _accept_and_run(tmp_path, monkeypatch, {"report": {"runs": []}})
    assert end.end is AdhocJobEnd.COMPLETED
    assert _rows(case_dir, operation_id) == []
    incomplete = [
        {"nothing": 1},
        {"runs": [{"type": "x"}]},
        {"runs": [{"type": "x", "events": ["x"]}]},
        {"runs": [{"type": "x", "events": [{}]}]},
        {"runs": [{"type": "x", "events": [{"event": "api"}]}]},
        {"runs": [{"type": "x", "events": [{"pos": {}}]}]},
        {"runs": [{"type": "x", "events": [{"event": "", "pos": {}}]}]},
        {"runs": [{"events": [_event("api", 1)]}]},
    ]
    for report in incomplete:
        sub = tmp_path / str(abs(hash(json.dumps(report))))
        sub.mkdir()
        _context, case_dir, operation_id, end, _ = _accept_and_run(sub, monkeypatch, {"report": report})
        assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
        assert not (case_dir / "adhoc" / operation_id / "result.jsonl").exists()


def test_a_report_that_is_not_json_or_is_missing_or_an_exit_code_fail_the_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for number, plan in enumerate(
        ({"raw_report": "{not json"}, {}, {"report": _report(), "exit_code": 3, "stderr": "emulator exploded in /srv/secret/path"})
    ):
        sub = tmp_path / f"case{number}"
        sub.mkdir()
        _context, case_dir, operation_id, end, _ = _accept_and_run(sub, monkeypatch, plan)
        assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
        assert not (job_dir(case_dir, operation_id) / "result.jsonl").exists()
        if plan.get("stderr"):
            # What the emulator said stays in the job directory; the failure names the exit code only (it can quote the server's paths).
            message = str(_finish_record(case_dir, operation_id)[2])
            assert "code 3" in message
            assert "emulator exploded" not in message
            assert "/srv/secret" not in message
            assert "emulator exploded in /srv/secret/path" in (job_dir(case_dir, operation_id) / "speakeasy-stderr.log").read_text(encoding="utf-8")


# --- EMU-015: the report is measured before it is opened --------------------------------------------------------------------


def test_a_report_over_max_report_bytes_is_not_read_and_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _context, case_dir, operation_id, end, _ = _accept_and_run(
        tmp_path, monkeypatch, {"report": _report(), "report_padding": 5000}, settings={"max_report_bytes": 4096}
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_OUTPUT_TOO_LARGE")
    status, code, message = _finish_record(case_dir, operation_id)
    assert (status, code) == ("failed", "E_ADHOC_OUTPUT_TOO_LARGE")
    assert "emulation_seconds" in str(message)
    assert not (job_dir(case_dir, operation_id) / "report.json").exists()
    assert not (job_dir(case_dir, operation_id) / "result.jsonl").exists()


def test_a_report_over_the_bound_is_removed_whatever_ended_the_run_and_the_failure_stays_the_runs_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EMU-015: the exit code of the emulator, not the size, is why this job failed; the oversized report is not kept."""
    _context, case_dir, operation_id, end, _ = _accept_and_run(
        tmp_path,
        monkeypatch,
        {"report": _report(), "report_padding": 5000, "exit_code": 3},
        settings={"max_report_bytes": 4096},
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert "code 3" in str(_finish_record(case_dir, operation_id)[2])
    assert not (job_dir(case_dir, operation_id) / "report.json").exists()


@pytest.mark.parametrize(("events", "max_rows", "truncated"), [(1, 1, False), (2, 1, True), (3, 3, False), (4, 3, True)])
def test_a_job_that_stops_exactly_at_max_rows_is_not_truncated_but_one_with_more_rows_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: int, max_rows: int, *, truncated: bool
) -> None:
    """EMU-003: ``truncated`` is true when rows were left out."""
    report = {"runs": [{"type": "module_entry", "events": [_event("api", tick, api_name="k.A", args=[]) for tick in range(events)]}]}

    _context, case_dir, operation_id, end, _ = _accept_and_run(tmp_path, monkeypatch, {"report": report}, settings={"max_rows": max_rows})

    assert end.end is AdhocJobEnd.COMPLETED
    assert len(_rows(case_dir, operation_id)) == min(events, max_rows)
    assert read_job(case_dir, operation_id).get("truncated", False) is truncated


# --- EMU-007, EMU-008: the memory limit and the time -----------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "linux", reason="Linux's RLIMIT_DATA")
def test_a_limit_that_cannot_be_set_ends_the_job_before_speakeasy_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-007."""
    from atoami.runners import tool_exec  # noqa: PLC0415

    class Refusing:
        RLIMIT_DATA = 2

        @staticmethod
        def setrlimit(*_args: object) -> None:
            message = "the kernel refused the limit"
            raise ValueError(message)

    stub, argvfile = _fake(tmp_path, monkeypatch, {"report": _report()})
    context, case_dir, _root = _accepting_context(tmp_path, stub)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _request()).operation_id
    monkeypatch.setattr(tool_exec, "_RESOURCE", Refusing)

    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=60.0,
        max_rows=1000,
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert "could not be set" in str(_finish_record(case_dir, operation_id)[2])
    assert _runs(argvfile) == []


def test_a_run_past_the_timeout_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-008."""
    stub, _argvfile = _fake(tmp_path, monkeypatch, {"hang": 30, "report": _report()})
    context, case_dir, _root = _accepting_context(tmp_path, stub)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _request()).operation_id

    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=2.0,
        max_rows=1000,
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert not (job_dir(case_dir, operation_id) / "result.jsonl").exists()


# --- EMU-011: the records ---------------------------------------------------------------------------------------------------


def test_the_job_keeps_the_bounds_it_runs_under_and_the_log_names_the_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, operation_id, end, _argvfile = _accept_and_run(
        tmp_path, monkeypatch, {"report": _report()}, path=SHELLCODE_FILE, args={"format": "shellcode", "arch": "x64", "offset": 8}
    )

    assert end.end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, operation_id)
    speakeasy_settings = context.mcp_config.mcp.adhoc.speakeasy
    assert (job["emulation_seconds"], job["max_memory_mb"], job["max_report_bytes"]) == (
        speakeasy_settings.emulation_seconds,
        speakeasy_settings.max_memory_mb,
        speakeasy_settings.max_report_bytes,
    )
    assert job["tool_version"] == "2.1.0"
    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        [(tool, args)] = conn.execute("SELECT tool, args FROM access_entries ORDER BY id").fetchall()
    logged = json.loads(args)
    assert tool == "speakeasy"
    assert (logged["tool"], logged["path"], logged["args"]) == (TOOL, "dir/shellcode.bin", {"format": "shellcode", "arch": "x64", "offset": 8})


def test_the_catalog_text_of_the_start_tools_names_the_tool() -> None:
    from atoami.mcp import adhoc_derivation, adhoc_notes  # noqa: PLC0415

    assert "`speakeasy.emulate`" in adhoc_memory.START_MEMORY_PLUGIN_TOOL.description
    assert "speakeasy.emulate" in adhoc_notes.ANALYSIS_USAGE["speakeasy.emulate"]
    assert "`speakeasy.emulate`" in adhoc_derivation.START_ADHOC_DERIVATION_TOOL.description
    assert yaml.safe_load("a: 1") == {"a": 1}


def test_each_event_is_converted_once_even_when_the_job_stops_at_max_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-003: whether rows were left out is told from the report's own count, not by converting the rows again."""
    calls: list[int] = []
    original = speakeasy._event_row  # noqa: SLF001
    monkeypatch.setattr(speakeasy, "_event_row", lambda *args: (calls.append(1), original(*args))[1])
    report = {"runs": [{"type": "module_entry", "events": [_event("api", 1, api_name="k.A", args=[])]}]}

    _context, case_dir, operation_id, end, _ = _accept_and_run(tmp_path, monkeypatch, {"report": report}, settings={"max_rows": 1})

    assert end.end is AdhocJobEnd.COMPLETED
    assert len(_rows(case_dir, operation_id)) == 1
    assert calls == [1]
