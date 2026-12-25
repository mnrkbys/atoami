# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``prefetch.*`` (docs/mcp/06-evidence-access.md「Prefetch」「ディレクトリの入力」「結果の網羅性」, ADR-0185, docs/design/14-quality-and-ops.md 14.59).

MFR-001, MFR-002, MFR-008 to MFR-010 and MFR-020 to MFR-025 for the five tables. The reader is the parser ``SccaPrefetchRunner`` uses; the
worker runs for real over synthetic ``.pf`` files (``tests.synthetic_prefetch``), with no external program.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from atoami.core import operation_control
from atoami.core.adhoc_jobs import read_job, result_jsonl_path
from atoami.core.operation_control import request_cancel
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_memory, adhoc_result, adhoc_tools, server
from atoami.mcp.access_log import access_log_path
from atoami.mcp.adhoc_catalog import ANALYSIS, InputUnit, declaration
from atoami.runners.files import directory_input, file_job, prefetch
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from atoami.version import get_version
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case, give_table
from tests.synthetic_prefetch import Prefetch, Volume, build, compress_mam
from tests.test_file_jobs import (
    _fast_start_watch,  # noqa: F401 -- an autouse fixture the module's tests rely on
    _finish_record,
    _nothing_accepted,
    _with_tools,
)
from tests.test_mcp_adhoc_memory import _failure, _spawn_with

ARTIFACT_ID = "file_collection-001"
SYSTEM_VOLUME = "\\VOLUME{01dcea16f3c49a73-cef3d9c2}"
USB_VOLUME = "\\VOLUME{0000000000000000-0a59f263}"
LAST_RUN = 134_239_473_214_200_435
EARLIER_RUN = 134_239_473_214_200_000


def _sample(version: int = 30, **overrides: object) -> Prefetch:
    fields: dict[str, object] = {
        "version": version,
        "executable": "CMD.EXE",
        "path_hash": 0x0ABCD123,
        "run_times": [LAST_RUN, EARLIER_RUN],
        "run_count": 5,
        "filenames": [f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\KERNEL32.DLL", f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\CMD.EXE"],
        "volumes": [
            Volume(SYSTEM_VOLUME, 0xCEF3D9C2, LAST_RUN, [f"{SYSTEM_VOLUME}\\WINDOWS", f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32"]),
            Volume(USB_VOLUME, 0x0A59F263, 0, [f"{USB_VOLUME}\\TOOLS"]),
        ],
    }
    fields.update(overrides)
    return Prefetch(**fields)


def _case(tmp_path: Path, files: dict[str, bytes]) -> tuple[Any, Path, Path]:
    """A case whose ``file_collection`` holds ``files`` and its integrity table; no tools file entry is needed, as no program runs."""
    context, case_dir, root = evidence_case(tmp_path, files)
    give_table(case_dir, root)
    return _with_tools(context, tmp_path, {}), case_dir, root


def _arguments(tool: str, path: str | None = "A.pf", **overrides: object) -> dict[str, Any]:
    arguments: dict[str, Any] = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT_ID, "tool": tool}
    if path is not None:
        arguments["path"] = path
    arguments.update(overrides)
    return arguments


def _accept_and_run(  # noqa: PLR0913 -- the case, the request, and the worker's two bounds
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, bytes],
    *,
    tool: str = prefetch.HEADER_TOOL,
    path: str | None = "A.pf",
    timeout_seconds: float = 30.0,
    max_rows: int = 1000,
    before_run: Any = None,  # noqa: ANN401 -- a callable taking (case_dir, root)
) -> tuple[Any, Path, str, Any]:
    context, case_dir, root = _case(tmp_path, files)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(tool, path)).operation_id
    if before_run is not None:
        before_run(case_dir, root)
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=timeout_seconds,
        max_rows=max_rows,
    )
    return context, case_dir, operation_id, end


def _result(context: Any, operation_id: str, **arguments: object) -> dict[str, Any]:  # noqa: ANN401 -- the tool's context
    return adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id, **arguments}).model_dump()


def _rows(case_dir: Path, operation_id: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in result_jsonl_path(case_dir, operation_id).read_text(encoding="utf-8").splitlines()]


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes], **options: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:  # noqa: ANN401
    context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch, files, **options)
    assert end.end is AdhocJobEnd.COMPLETED, end
    return _result(context, operation_id), _rows(case_dir, operation_id)


# --- MFR-001, MFR-002: the catalog and the switch ---------------------------------------------------------------------------


def test_the_five_tables_are_analysis_file_tools_that_read_directories_and_run_no_program() -> None:
    """MFR-001: declared with their columns, ``source_file`` first, a directory input, and no ``tools.yaml`` path."""
    assert len(prefetch.TOOLS) == 5
    for tool in prefetch.TOOLS:
        declared = declaration(ANALYSIS, tool)
        assert declared is not None
        assert declared.input_unit is InputUnit.FILE
        assert declared.reads_directories
        assert not declared.runs_program
        assert declared.config_section == "prefetch"
        assert declared.columns[0] == ("source_file", "text")
        assert declared.columns == prefetch.COLUMNS[tool]


def test_the_tools_are_available_with_no_tools_file_and_follow_mcp_adhoc_prefetch_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-002: only ``mcp.adhoc.prefetch.enabled`` decides; ``list_adhoc_tools`` says ``file_or_directory``."""
    context, case_dir, _root = _case(tmp_path, {"A.pf": build(_sample())})
    _spawn_with(monkeypatch, "idle")
    context.mcp_config.mcp.adhoc.files.max_concurrent = 20
    items = {item.tool: item for item in adhoc_tools.LIST_ADHOC_TOOLS_TOOL.handler(context, {"tool": prefetch.HEADER_TOOL}).items}
    assert items[prefetch.HEADER_TOOL].available
    assert items[prefetch.HEADER_TOOL].input == "file_or_directory"
    assert adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(prefetch.HEADER_TOOL)).operation_id

    off = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    off.mcp_config.mcp.adhoc.prefetch.enabled = False
    for tool in prefetch.TOOLS:
        failure = _failure(lambda tool=tool: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(off, _arguments(tool)))
        assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    item = adhoc_tools.LIST_ADHOC_TOOLS_TOOL.handler(off, {"tool": prefetch.RUNS_TOOL}).items[0]
    assert not item.available
    assert item.unavailable_reason == "disabled"
    assert case_dir.exists()


@pytest.mark.parametrize("args", [{"x": 1}, {"rules": "r"}, []])
def test_a_table_takes_no_argument(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: object) -> None:
    context, case_dir, _root = _case(tmp_path, {"A.pf": build(_sample())})
    _spawn_with(monkeypatch, "idle")
    failure = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(prefetch.HEADER_TOOL, args=args)))
    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert _nothing_accepted(case_dir)


# --- MFR-008: the rows ------------------------------------------------------------------------------------------------------


def test_the_five_tables_hold_what_the_file_holds_in_the_runners_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-008: one file named directly, every value as ``SccaPrefetchRunner`` reads it; ``source_file`` is the request's path."""
    data = build(_sample())
    got = {}
    for tool in prefetch.TOOLS:
        result, rows = _run(tmp_path / tool, monkeypatch, {"A.pf": data}, tool=tool)
        assert all(row["source_file"] == "A.pf" for row in rows)
        assert result["input"]["path"] == "A.pf"
        assert result["input"]["sha256"]
        got[tool] = rows
    header = got[prefetch.HEADER_TOOL][0]
    assert (header["status"], header["executable_name"], header["pf_hash"], header["run_count"], header["version"]) == (
        "complete",
        "CMD.EXE",
        "ABCD123",
        5,
        "Windows 10 or Windows 11",
    )
    assert (header["size"], header["compressed"], header["incomplete_fields"], header["errors"], header["zero_pages"]) == (len(data), 0, "[]", "", 0)
    assert [(row["time_kind"], row["run_time"]) for row in got[prefetch.RUNS_TOOL]] == [
        ("last_run", "2026-05-22T18:15:21.420043Z"),
        ("previous_run_0", "2026-05-22T18:15:21.420000Z"),
    ]
    assert [
        (row["volume_index"], row["serial"], row["device_path"], row["created"], row["directory_count"]) for row in got[prefetch.VOLUMES_TOOL]
    ] == [
        (0, "CEF3D9C2", SYSTEM_VOLUME, "2026-05-22T18:15:21.420043Z", 2),
        (1, "A59F263", USB_VOLUME, None, 1),
    ]
    assert [(row["index"], row["path"]) for row in got[prefetch.FILES_LOADED_TOOL]] == [
        (0, f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\KERNEL32.DLL"),
        (1, f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\CMD.EXE"),
    ]
    assert [(row["volume_index"], row["serial"], row["path"]) for row in got[prefetch.DIRECTORIES_TOOL]] == [
        (0, "CEF3D9C2", f"{SYSTEM_VOLUME}\\WINDOWS"),
        (0, "CEF3D9C2", f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32"),
        (1, "A59F263", f"{USB_VOLUME}\\TOOLS"),
    ]
    assert "detected_full_path" not in header


@pytest.mark.parametrize(
    ("version", "name"),
    [
        (17, "Windows XP or Windows Server 2003"),
        (23, "Windows Vista or Windows 7"),
        (26, "Windows 8.0, Windows 8.1, or Windows Server 2012(R2)"),
        (30, "Windows 10 or Windows 11"),
        (31, "Windows 11"),
    ],
)
def test_every_format_version_reads_with_its_name_and_a_compressed_file_reads_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int, name: str
) -> None:
    plain = build(_sample(version, run_times=[LAST_RUN]))
    _, plain_rows = _run(tmp_path / "plain", monkeypatch, {"A.pf": plain})
    _, packed_rows = _run(tmp_path / "packed", monkeypatch, {"A.pf": compress_mam(plain)})
    assert plain_rows[0]["version"] == name
    assert plain_rows[0]["compressed"] == 0
    assert packed_rows[0]["compressed"] == 1
    assert {key: value for key, value in packed_rows[0].items() if key != "compressed"} == {
        key: value for key, value in plain_rows[0].items() if key != "compressed"
    } | {"size": packed_rows[0]["size"]}


# --- MFR-009: coverage ------------------------------------------------------------------------------------------------------


def _volumes_offset(data: bytes) -> int:
    return int.from_bytes(data[84 + 24 : 84 + 28], "little")


def _filename_area(data: bytes) -> tuple[int, int]:
    return int.from_bytes(data[84 + 16 : 84 + 20], "little"), int.from_bytes(data[84 + 20 : 84 + 24], "little")


def test_a_complete_file_has_a_coverage_of_one_entry_and_no_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _rows_ = _run(tmp_path, monkeypatch, {"A.pf": build(_sample())})
    assert result["warnings"] == []
    coverage = result["coverage"]
    assert coverage["summary"] == {
        "files": 1,
        "not_selected": 0,
        "complete": 1,
        "partial": 0,
        "unreadable": 0,
        "with_zero_pages": 0,
        "with_problems": 0,
        "stored_through": "A.pf",
        "unstored_files": 0,
    }
    assert coverage["files"] == [
        {"source_file": "A.pf", "rows": {"returned": 1, "stored": 1}, "status": "complete", "incomplete_fields": [], "errors": [], "zero_pages": 0}
    ]
    assert coverage["files_truncated"] is False


@pytest.mark.parametrize("tool", prefetch.TOOLS)
def test_an_unreadable_file_completes_with_no_rows_and_says_so_in_every_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """MFR-009: a zeroed header, an empty file and a wrong signature are ``unreadable``; only the header table keeps a row."""
    data = build(_sample())
    for name, content in {"zero": bytes(len(data)), "empty": b"", "other": b"NOTSCCA" + data[7:]}.items():
        result, rows = _run(tmp_path / f"{tool}-{name}", monkeypatch, {"A.pf": content}, tool=tool)
        entry = result["coverage"]["files"][0]
        assert entry["status"] == "unreadable"
        assert entry["errors"]
        assert entry["zero_pages"] is None
        assert entry["incomplete_fields"] == []
        assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]
        assert result["coverage"]["summary"]["unreadable"] == 1
        if tool == prefetch.HEADER_TOOL:
            assert len(rows) == 1
            assert rows[0]["status"] == "unreadable"
            assert rows[0]["errors"] == "; ".join(entry["errors"])
            assert rows[0]["executable_name"] is None
            assert rows[0]["zero_pages"] is None
        else:
            assert rows == []


def test_a_cut_file_is_partial_and_the_coverage_and_the_row_carry_the_same_content_in_their_own_types(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(_sample())
    result, rows = _run(tmp_path, monkeypatch, {"A.pf": data[:-30]})
    entry = result["coverage"]["files"][0]
    assert entry["status"] == "partial"
    assert entry["incomplete_fields"] == ["directories"]
    assert isinstance(entry["errors"], list)
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]
    assert rows[0]["incomplete_fields"] == '["directories"]'
    assert rows[0]["errors"] == "; ".join(entry["errors"])
    assert rows[0]["status"] == "partial"
    assert result["coverage"]["summary"]["with_problems"] == 1


def test_a_zero_page_inside_the_filename_area_leaves_the_file_complete_and_is_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-009: the structure does not show it; ``zero_pages`` and the warning do (a 4 KiB hole took names from the list)."""
    names = [f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\DRIVERS\\LONGDRIVERNAME{index:04d}.SYS" for index in range(400)]
    data = build(_sample(filenames=names))
    offset, size = _filename_area(data)
    page = -(-offset // 4096) * 4096
    assert page + 4096 <= offset + size
    damaged = data[:page] + bytes(4096) + data[page + 4096 :]
    _, whole = _run(tmp_path / "whole", monkeypatch, {"A.pf": data}, tool=prefetch.FILES_LOADED_TOOL)
    result, rows = _run(tmp_path / "hole", monkeypatch, {"A.pf": damaged}, tool=prefetch.FILES_LOADED_TOOL)
    assert len(rows) < len(whole) == 400
    entry = result["coverage"]["files"][0]
    assert entry["status"] == "complete"
    assert entry["zero_pages"] >= 1
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]
    assert result["coverage"]["summary"]["with_zero_pages"] == 1


def test_a_run_time_no_calendar_holds_makes_the_file_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, rows = _run(tmp_path, monkeypatch, {"A.pf": build(_sample(run_times=[2**63 - 1]))}, tool=prefetch.RUNS_TOOL)
    assert rows == []
    assert result["coverage"]["files"][0]["status"] == "unreadable"


# --- MFR-010: the record of the job -----------------------------------------------------------------------------------------


def test_the_result_names_the_package_not_a_program_and_the_log_names_it_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch, {"A.pf": build(_sample())})
    assert end.end is AdhocJobEnd.COMPLETED
    result = _result(context, operation_id)
    assert result["tool"] == {"id": prefetch.HEADER_TOOL, "name": "atoami", "version": get_version()}
    assert _finish_record(case_dir, operation_id)[0] == "success"
    assert read_job(case_dir, operation_id)["coverage"]["summary"]["files"] == 1


def test_the_access_log_names_the_package_as_the_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _root = _case(tmp_path, {"A.pf": build(_sample())})
    _spawn_with(monkeypatch, "idle")
    arguments = _arguments(prefetch.HEADER_TOOL)
    outcome = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)
    server._append_access_entry(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, arguments, outcome)  # noqa: SLF001
    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        ((tool, args),) = conn.execute("SELECT tool, args FROM access_entries").fetchall()
    assert tool == "atoami"
    assert (json.loads(args)["tool"], json.loads(args)["path"]) == (prefetch.HEADER_TOOL, "A.pf")


# --- MFR-020: which files a directory input reads ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "selected"),
    [
        ("a.pf", True),
        ("A.PF", True),
        ("file.0xfa80.0xfa81.DataSectionObject.CMD.EXE-0A.pf.dat", True),
        ("x.pf.img", True),
        ("x.PF.VACB", True),
        ("x.pf.bak", False),
        ("x.dat", False),
        ("a.pf.b.txt", False),
        ("notes.txt", False),
        ("pf", False),
    ],
)
def test_a_file_is_chosen_by_the_end_of_its_name(name: str, selected: bool) -> None:
    assert directory_input.is_selected(name, directory_input.PREFETCH_EXTENSION) is selected


def test_a_directory_reads_the_chosen_files_in_the_order_of_their_paths_and_counts_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MFR-020, MFR-024: ``input`` of a directory has the file count and size and no sha256; every row names its file."""
    data = build(_sample())
    files = {
        "z.pf": data,
        "sub/B.PF": data,
        "file.0x1.0x2.DataSectionObject.X.pf.dat": data,
        "y.pf.vacb": data,
        "z.pf.bak": data,
        "notes.txt": b"hello",
    }
    result, rows = _run(tmp_path, monkeypatch, files, path=None)
    assert [row["source_file"] for row in rows] == ["file.0x1.0x2.DataSectionObject.X.pf.dat", "sub/B.PF", "y.pf.vacb", "z.pf"]
    assert result["input"] == {"artifact_id": ARTIFACT_ID, "path": "", "file_count": 4, "total_bytes": 4 * len(data), "sha256": None}
    assert result["coverage"]["summary"]["files"] == 4
    assert result["coverage"]["summary"]["not_selected"] == 2
    assert result["warnings"] == []
    _, sub_rows = _run(tmp_path / "sub", monkeypatch, files, path="sub")
    assert [row["source_file"] for row in sub_rows] == ["sub/B.PF"]


def test_a_file_named_directly_is_read_whatever_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, rows = _run(tmp_path, monkeypatch, {"x.dat": build(_sample())}, path="x.dat")
    assert rows[0]["source_file"] == "x.dat"
    assert result["coverage"]["summary"]["not_selected"] == 0


def test_a_link_is_neither_read_nor_entered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "evidence" / ARTIFACT_ID
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "C.pf").write_bytes(build(_sample()))
    root.mkdir(parents=True)
    try:
        (root / "linked").symlink_to(outside, target_is_directory=True)
        (root / "alias.pf").symlink_to(root / "A.pf")
    except OSError:
        pytest.skip("symbolic links are not available here")
    context, case_dir, _root = _case(tmp_path, {"A.pf": build(_sample()), "real/B.pf": build(_sample())})
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(prefetch.HEADER_TOOL, None)).operation_id
    end = run_adhoc_job(
        case_dir, operation_id, tools_config_path=context.tools_config_path, actor_username="t", actor_origin="api", timeout_seconds=30, max_rows=100
    )
    assert end.end is AdhocJobEnd.COMPLETED, end
    assert [row["source_file"] for row in _rows(case_dir, operation_id)] == ["A.pf", "real/B.pf"]


# --- MFR-021: integrity -----------------------------------------------------------------------------------------------------


def test_a_changed_file_reads_nothing_and_names_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = build(_sample())

    def change(_case_dir: Path, root: Path) -> None:
        (root / "b.pf").write_bytes(data + b"x")

    context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch, {"a.pf": data, "b.pf": data}, path=None, before_run=change)
    assert end.end is AdhocJobEnd.FAILED
    assert end.error_code == "E_INPUT_HASH_MISMATCH"
    assert not result_jsonl_path(case_dir, operation_id).exists()
    assert _finish_record(case_dir, operation_id)[1] == "E_INPUT_HASH_MISMATCH"
    assert context is not None


# --- MFR-022 (Prefetch): a file that cannot be read does not fail the job; MFR-025: nothing to read ----------------------------


def test_a_mix_of_readable_and_unreadable_files_completes_with_the_problem_files_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = build(_sample())
    files = {"a.pf": data, "b.pf": bytes(len(data)), "c.pf": data, "d.pf": data[:-30]}
    result, rows = _run(tmp_path, monkeypatch, files, path=None)
    assert [row["source_file"] for row in rows] == ["a.pf", "b.pf", "c.pf", "d.pf"]
    summary = result["coverage"]["summary"]
    assert (summary["files"], summary["complete"], summary["partial"], summary["unreadable"], summary["with_problems"]) == (4, 2, 1, 1, 2)
    assert [entry["source_file"] for entry in result["coverage"]["files"]] == ["b.pf", "d.pf", "a.pf", "c.pf"]
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


@pytest.mark.parametrize("files", [{"notes.txt": b"hello"}, {"sub/x.bak": b"x"}])
def test_a_directory_with_nothing_to_read_completes_with_no_rows_and_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes]
) -> None:
    """MFR-025."""
    result, rows = _run(tmp_path, monkeypatch, files, path=None)
    assert rows == []
    assert result["coverage"]["summary"]["files"] == 0
    assert result["coverage"]["summary"]["not_selected"] == len(files)
    assert result["coverage"]["files"] == []
    assert result["warnings"] == []
    assert result["input"]["file_count"] == 0


# --- MFR-023: the limits of the whole job -----------------------------------------------------------------------------------


def test_reading_goes_on_past_max_rows_and_the_coverage_says_where_the_stored_rows_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = build(_sample())
    files = {"a.pf": data, "b.pf": data, "c.pf": data}
    result, rows = _run(tmp_path, monkeypatch, files, path=None, max_rows=2)
    assert [row["source_file"] for row in rows] == ["a.pf", "b.pf"]
    assert result["truncated"] is True
    assert result["result_count"] == 2
    summary = result["coverage"]["summary"]
    assert (summary["files"], summary["complete"], summary["stored_through"], summary["unstored_files"]) == (3, 3, "b.pf", 1)
    assert [(entry["source_file"], entry["rows"]) for entry in result["coverage"]["files"]] == [
        ("c.pf", {"returned": 1, "stored": 0}),
        ("a.pf", {"returned": 1, "stored": 1}),
        ("b.pf", {"returned": 1, "stored": 1}),
    ]
    exact, _ = _run(tmp_path / "exact", monkeypatch, files, path=None, max_rows=3)
    assert exact["truncated"] is False
    assert exact["coverage"]["summary"]["unstored_files"] == 0


def test_a_long_directory_keeps_exact_counts_and_one_hundred_entries_with_the_problems_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-024: 130 files, three of them cut."""
    good = build(_sample(filenames=[], volumes=[]))
    cut = build(_sample())[:-30]
    files = {f"f{index:03d}.pf": good for index in range(130)}
    for name in ("f120.pf", "f050.pf", "f129.pf"):
        files[name] = cut
    result, rows = _run(tmp_path, monkeypatch, files, path=None)
    summary = result["coverage"]["summary"]
    assert (summary["files"], summary["partial"], summary["complete"], summary["with_problems"]) == (130, 3, 127, 3)
    listed = [entry["source_file"] for entry in result["coverage"]["files"]]
    assert len(listed) == 100
    assert listed[:3] == ["f050.pf", "f120.pf", "f129.pf"]
    assert listed[3:] == sorted(listed[3:])
    assert result["coverage"]["files_truncated"] is True
    assert len(rows) == 130
    direct, _ = _run(tmp_path / "direct", monkeypatch, files, path="f129.pf")
    assert [entry["source_file"] for entry in direct["coverage"]["files"]] == ["f129.pf"]
    assert direct["coverage"]["summary"]["partial"] == 1


def test_the_deadline_counts_from_the_verification_and_is_looked_at_between_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-023: a clock that jumps an hour per look runs out at the first check, and nothing is left."""
    clock = iter(range(0, 10**6, 3600))
    monkeypatch.setattr(file_job.time, "monotonic", lambda: next(clock))
    context, case_dir, operation_id, end = _accept_and_run(
        tmp_path, monkeypatch, {"a.pf": build(_sample()), "b.pf": build(_sample())}, path=None, timeout_seconds=600
    )
    assert end.end is AdhocJobEnd.FAILED
    assert end.error_code == "E_ADHOC_TIMEOUT"
    assert not result_jsonl_path(case_dir, operation_id).exists()
    assert context is not None


def test_a_cancel_between_files_stops_before_the_next_file_and_leaves_no_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = build(_sample())
    seen: list[str] = []
    state: dict[str, Any] = {}
    real = prefetch.read_prefetch

    def reading(content: bytes) -> object:
        seen.append("read")
        if len(seen) == 1:
            request_cancel(case_dir=state["case_dir"], operation_id=state["operation_id"], actor_username="tester")
        return real(content)

    monkeypatch.setattr(prefetch, "read_prefetch", reading)
    # The request is looked for at most once per poll interval; look every time so that the one made after the first file is seen.
    monkeypatch.setattr(operation_control, "_POLL_INTERVAL_SECONDS", 0.0)
    context, case_dir, root = _case(tmp_path, {"a.pf": data, "b.pf": data})
    assert root.exists()
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(prefetch.HEADER_TOOL, None)).operation_id
    state.update(case_dir=case_dir, operation_id=operation_id)
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=30,
        max_rows=100,
    )
    assert end.end is AdhocJobEnd.FAILED
    assert end.error_code == "E_CANCELED_BY_USER"
    assert seen == ["read"]
    assert not result_jsonl_path(case_dir, operation_id).exists()
    assert operation_log_path(case_dir).exists()


def test_the_worker_is_handed_the_limits_of_mcp_adhoc_prefetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _case_dir, _root = _case(tmp_path, {"A.pf": build(_sample())})
    workers = _spawn_with(monkeypatch, "idle")
    adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(prefetch.HEADER_TOOL))
    command = workers[0].command
    assert "600.0" in command
    assert "100000" in command


# --- the bounds of one file's reading, and what is the reader's failure ------------------------------------------------------


def test_a_file_over_the_bound_is_unreadable_without_being_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A direct request may name anything the artifact holds (a ``memory_dir``'s image): it is refused by its size, before it is taken into memory."""
    monkeypatch.setattr(prefetch, "MAX_FILE_BYTES", 512)
    monkeypatch.setattr(prefetch, "read_prefetch", lambda _data: pytest.fail("a file over the bound must not be parsed"))
    result, rows = _run(tmp_path, monkeypatch, {"A.pf": build(_sample())})
    assert rows[0]["status"] == "unreadable"
    assert "over the 512" in rows[0]["errors"]
    assert result["coverage"]["files"][0]["status"] == "unreadable"


def test_a_file_that_starts_like_no_prefetch_file_is_unreadable_before_the_rest_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prefetch, "read_prefetch", lambda _data: pytest.fail("a file with no Prefetch signature must not be parsed"))
    result, rows = _run(tmp_path, monkeypatch, {"A.pf": b"\x00" * 100_000})
    assert rows[0]["status"] == "unreadable"
    assert "starts like neither" in rows[0]["errors"]
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


def test_a_failure_of_the_reader_itself_is_an_internal_error_and_not_a_schema_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_data: bytes) -> object:
        message = "a bug in the parser"
        raise ValueError(message)

    monkeypatch.setattr(prefetch, "read_prefetch", broken)
    _context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch, {"A.pf": build(_sample())})
    assert end.end is AdhocJobEnd.FAILED
    assert end.error_code == "E_INTERNAL"
    assert not result_jsonl_path(case_dir, operation_id).exists()


def test_a_failure_while_the_result_is_hashed_leaves_no_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_path: Path, _check: object = None) -> str:
        message = "disk failure"
        raise OSError(message)

    monkeypatch.setattr(file_job, "sha256_of_file", broken)
    _context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch, {"A.pf": build(_sample())})
    assert end.end is AdhocJobEnd.FAILED
    assert not result_jsonl_path(case_dir, operation_id).exists()


def test_the_deadline_is_looked_at_while_the_result_is_hashed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The last look is not before the hash: a clock that runs out as it reads ends the job, with nothing left."""
    state = {"looks": 0}
    real = file_job._Deadline.remaining  # noqa: SLF001

    def remaining(self: Any) -> float:  # noqa: ANN401 -- the deadline
        state["looks"] += 1
        if state["hashing"]:
            code, message = "E_ADHOC_TIMEOUT", "ran out while hashing"
            raise file_job.AdhocJobFailure(code, message)
        return real(self)

    state["hashing"] = False
    real_hash = file_job.sha256_of_file

    def hashing(path: Path, check: Any = None) -> str:  # noqa: ANN401 -- the caller's check
        state["hashing"] = True
        return real_hash(path, check)

    monkeypatch.setattr(file_job._Deadline, "remaining", remaining)  # noqa: SLF001
    monkeypatch.setattr(file_job, "sha256_of_file", hashing)
    _context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch, {"A.pf": build(_sample())})
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert not result_jsonl_path(case_dir, operation_id).exists()


def test_a_result_that_reports_no_coverage_does_not_carry_the_key() -> None:
    """The key belongs to the tools that report each file; a Volatility result stays as it was."""
    page = adhoc_result.ResultPage(limit=20, next_cursor=None, first_row=None)
    common: dict[str, Any] = {
        "provenance": "adhoc",
        "operation_id": "op",
        "tool": adhoc_result.MemoryPluginTool(id="windows.memmap.Memmap", name="Volatility 3", version="2"),
        "args": {},
        "basis": [],
        "input": adhoc_result.MemoryPluginImage(artifact_id="memory_dir-001", sha256=None),
        "columns": [],
        "items": [],
        "result_count": 0,
        "truncated": False,
        "page": page,
        "warnings": [],
        "content_trust": "untrusted_evidence",
    }
    assert "coverage" not in adhoc_result.MemoryPluginResult(**common).model_dump(mode="json")
    assert adhoc_result.MemoryPluginResult(**common, coverage={"summary": {}}).model_dump(mode="json")["coverage"] == {"summary": {}}


def test_the_last_look_at_the_deadline_comes_after_the_coverage_is_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no cap on the number of files, making the coverage can outlast the deadline: the job ends as timed out, with nothing left."""
    clock = {"now": 0.0}

    def now() -> float:
        # ``time`` is the one module the whole process shares, so the clock still moves for everything else that waits on it.
        clock["now"] += 0.001
        return clock["now"]

    monkeypatch.setattr(file_job.time, "monotonic", now)
    real = file_job._coverage  # noqa: SLF001

    def slow(*arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the function's own arguments
        clock["now"] += 10_000.0
        return real(*arguments)

    monkeypatch.setattr(file_job, "_coverage", slow)
    _context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch, {"A.pf": build(_sample())}, timeout_seconds=600)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert not result_jsonl_path(case_dir, operation_id).exists()
