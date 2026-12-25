# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``die.scan`` and ``die.entropy`` (docs/mcp/06-evidence-access.md「Detect It Easy」, ADR-0169, docs/design/14-quality-and-ops.md 14.55).

FTL-001 to FTL-004, FTL-007 and FTL-010 to FTL-012 for the two tools. The conversion is exercised on documents written by
hand in the shape of ``diec -j -d -u -b`` and ``diec -j -e``; the worker runs for real against the executable stub of
``tests.test_file_jobs``.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from atoami.core.adhoc_jobs import job_dir
from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result
from atoami.mcp.access_log import access_log_path
from atoami.mcp.adhoc_catalog import ANALYSIS, InputUnit, declaration
from atoami.runners.files import die, table
from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from tests.mcp_evidence_harness import CASE_ID
from tests.test_capa_floss import _STUB_TOOLS, _run_tool
from tests.test_file_jobs import (
    _arguments,
    _fast_start_watch,  # noqa: F401 -- an autouse fixture the module's tests rely on
    _file_case,
    _nothing_accepted,
    _rows,
    _runs,
    _start,
    _with_tools,
)
from tests.test_mcp_adhoc_memory import _failure, _spawn_with

_FILE_SIZE = len(b"hello world")  # dir/sample.bin of the harness


def _scan_document() -> dict[str, Any]:
    """A PE part with five detections (one heuristic, ``~``), and a part with none."""
    return {
        "detects": [
            {
                "filetype": "PE64",
                "info": "",
                "offset": "0",
                "parentfilepart": "Header",
                "size": "360448",
                "values": [
                    {
                        "info": "",
                        "name": "Microsoft Linker",
                        "string": "Linker: Microsoft Linker (14.38.33145)",
                        "type": "linker",
                        "version": "14.38.33145",
                    },
                    {
                        "info": "LTCG/C",
                        "name": "Microsoft Visual C/C++",
                        "string": "Compiler: Microsoft Visual C/C++ (19.38.33145) [LTCG/C]",
                        "type": "compiler",
                        "version": "19.38.33145",
                    },
                    {"info": "", "name": "Contains", "string": "(Heur) Debug data: Contains", "type": "~debug data", "version": ""},
                ],
            },
            {"filetype": "Binary", "offset": "4096", "parentfilepart": "Overlay", "size": "17", "values": []},
        ]
    }


def _entropy_document() -> dict[str, Any]:
    return {
        "records": [
            {"entropy": 0.98, "name": "Header", "offset": 0, "size": 4096, "status": "not packed"},
            {"entropy": 7.91, "name": 'Section (1) [".text"]', "offset": 4096, "size": 159744, "status": "packed"},
        ],
        "status": "not packed",
        "total": 6.48,
    }


def _scan(document: object) -> list[dict[str, Any]]:
    return list(table.convert(die.SCAN_TOOL, die.COLUMNS[die.SCAN_TOOL], die.scan_rows(document)))


def _entropy(document: object, size: int = 360448) -> list[dict[str, Any]]:
    return list(table.convert(die.ENTROPY_TOOL, die.COLUMNS[die.ENTROPY_TOOL], die.entropy_rows(document, size)))


# --- FTL-007: the rows -------------------------------------------------------------------------------------------------------


def test_scan_gives_one_row_per_detection_and_one_for_a_part_with_none() -> None:
    """FTL-007: the part's values repeat on each of its rows, numbers printed as strings are integers, ``~`` stays, a part with no detection has ``type`` and after missing."""
    rows = _scan(_scan_document())

    assert [(row["type"], row["name"], row["version"], row["info"]) for row in rows] == [
        ("linker", "Microsoft Linker", "14.38.33145", ""),
        ("compiler", "Microsoft Visual C/C++", "19.38.33145", "LTCG/C"),
        ("~debug data", "Contains", "", ""),
        (None, None, None, None),
    ]
    assert [(row["file_type"], row["parent_file_part"], row["offset"], row["size"]) for row in rows] == [
        ("PE64", "Header", 0, 360448),
        ("PE64", "Header", 0, 360448),
        ("PE64", "Header", 0, 360448),
        ("Binary", "Overlay", 4096, 17),
    ]
    assert rows[1]["string"] == "Compiler: Microsoft Visual C/C++ (19.38.33145) [LTCG/C]"
    assert rows[3]["string"] is None
    assert all(set(row) == {name for name, _ in die.COLUMNS[die.SCAN_TOOL]} | {"details"} for row in rows)


def test_a_file_with_no_detected_part_has_no_rows() -> None:
    assert _scan({"detects": []}) == []
    assert _scan({}) == []


def test_entropy_starts_with_the_whole_file_then_each_part() -> None:
    """FTL-007: the first row has no ``name``, offset 0, the file's size, ``total`` as its entropy and the document's ``status``."""
    rows = _entropy(_entropy_document(), size=163840)

    assert [(row["name"], row["offset"], row["size"], row["entropy"], row["status"]) for row in rows] == [
        (None, 0, 163840, 6.48, "not packed"),
        ("Header", 0, 4096, 0.98, "not packed"),
        ('Section (1) [".text"]', 4096, 159744, 7.91, "packed"),
    ]


@pytest.mark.parametrize(
    ("make", "document"),
    [
        pytest.param(_scan, [], id="scan-not-an-object"),
        pytest.param(_scan, {"detects": "none"}, id="scan-detects-not-a-list"),
        pytest.param(_scan, {"detects": [{"offset": "0x10"}]}, id="scan-offset-not-decimal"),
        pytest.param(_scan, {"detects": [{"size": "big"}]}, id="scan-size-not-a-number"),
        pytest.param(_scan, {"detects": [{"values": [{"name": 5}]}]}, id="scan-name-not-text"),
        pytest.param(_entropy, [], id="entropy-not-an-object"),
        pytest.param(_entropy, {"records": []}, id="entropy-without-total"),
        pytest.param(_entropy, {"total": "high", "records": []}, id="entropy-total-not-a-number"),
        pytest.param(_entropy, {"total": 1.0, "records": [{"offset": "x"}]}, id="entropy-offset-not-a-number"),
    ],
)
def test_a_document_that_is_not_what_diec_prints_is_a_schema_mismatch(make: Any, document: object) -> None:  # noqa: ANN401 -- one of the two converters
    """FTL-011."""
    with pytest.raises(ValueError, match="E_SCHEMA_MISMATCH: die"):
        make(document)


# --- FTL-001, FTL-002, FTL-003 -----------------------------------------------------------------------------------------------


def test_the_tools_are_declared_as_analyses_of_one_file_with_their_columns() -> None:
    """FTL-001."""
    analysis = adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["tool"]["enum"]
    derivation = adhoc_derivation.START_ADHOC_DERIVATION_TOOL.properties["tool"]["enum"]

    for tool in die.TOOLS:
        declared = declaration(ANALYSIS, tool)
        assert declared is not None
        assert (declared.input_unit, declared.artifact_type, declared.columns) == (InputUnit.FILE, None, die.COLUMNS[tool])
        assert (declared.external_tool, declared.config_section, declared.display_name) == ("die", "die", "Detect It Easy")
        assert tool in analysis
        assert tool not in derivation


@pytest.mark.parametrize("tool", die.TOOLS)
@pytest.mark.parametrize("args", [{"format": "pe"}, {"anything": 1}, "text", ["list"]])
def test_the_tools_take_no_argument(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, args: object) -> None:
    """FTL-003."""
    context, case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))

    failure = _failure(lambda: _start(context, tool=tool, args=args))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert _nothing_accepted(case_dir)
    assert _start(context, tool=tool, args=None).operation_id


def test_the_tools_follow_mcp_adhoc_die_and_tools_die_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-002: ``mcp.adhoc.die.enabled`` and ``tools.die`` make only these tools unavailable."""
    context, _case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    full = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))
    full.mcp_config.mcp.adhoc.files.max_concurrent = 20
    off = replace(full, mcp_config=full.mcp_config.model_copy(deep=True))
    off.mcp_config.mcp.adhoc.die.enabled = False

    for tool in die.TOOLS:
        assert _start(full, tool=tool, args={}).operation_id
        assert _failure(lambda tool=tool: _start(off, tool=tool, args={})).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    for other in ("yara_x.pe_header", "capa.scan", "floss.strings"):
        assert _start(off, tool=other, args={}).operation_id
    # Written last: it replaces the tools file the contexts above read.
    unset = _with_tools(full, tmp_path, {key: "/tools/stub" for key in _STUB_TOOLS if key != "die"})
    for tool in die.TOOLS:
        assert _failure(lambda tool=tool: _start(unset, tool=tool, args={})).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert _start(unset, tool="capa.scan", args={}).operation_id


def test_the_worker_is_handed_the_limits_of_mcp_adhoc_die(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The defaults are 120 seconds and 10000 rows."""
    context, _case_dir, _root = _file_case(tmp_path)
    workers = _spawn_with(monkeypatch, "idle")
    context = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))
    context.mcp_config.mcp.adhoc.files.max_concurrent = 5
    _start(context, tool="die.scan", args={})

    command = workers[0].command

    assert (command[command.index("--timeout-seconds") + 1], command[command.index("--max-rows") + 1]) == ("120.0", "10000")


# --- FTL-004, FTL-011, FTL-012: the run --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("tool", "options"), [("die.scan", ["-j", "-d", "-u", "-b"]), ("die.entropy", ["-j", "-e"])])
def test_diec_is_started_as_the_chapter_gives_and_its_output_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, options: list[str]
) -> None:
    """FTL-004 / FTL-012: ``diec -j -d -u -b`` and ``diec -j -e`` on the file, absolute paths, the job directory as the working directory, ``output.json`` kept."""
    document = _scan_document() if tool == "die.scan" else _entropy_document()
    context, case_dir, operation_id, end, argvfile = _run_tool(tmp_path, monkeypatch, tool, {}, {"output": [json.dumps(document)]})

    assert end.end is AdhocJobEnd.COMPLETED
    run = _runs(argvfile)[0]
    assert run["argv"][1:-1] == options
    assert Path(run["argv"][-1]).is_absolute()
    assert Path(run["argv"][0]).is_absolute()
    assert Path(run["cwd"]).resolve() == job_dir(case_dir, operation_id).resolve()
    assert json.loads((job_dir(case_dir, operation_id) / "output.json").read_text(encoding="utf-8")) == document
    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()
    assert result["tool"] == {"id": tool, "name": "Detect It Easy", "version": "9.9.9"}
    assert result["columns"] == table.result_columns(die.COLUMNS[tool])
    assert result["args"] == {}


def test_the_entropy_of_the_whole_file_carries_the_size_of_the_file_the_job_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-007: ``diec`` does not print it."""
    _context, case_dir, operation_id, end, _argvfile = _run_tool(
        tmp_path, monkeypatch, "die.entropy", {}, {"output": [json.dumps(_entropy_document())]}
    )

    assert end.end is AdhocJobEnd.COMPLETED
    rows = _rows(case_dir, operation_id)
    assert (rows[0]["name"], rows[0]["offset"], rows[0]["size"], rows[0]["entropy"]) == (None, 0, _FILE_SIZE, 6.48)
    assert [row["name"] for row in rows[1:]] == ["Header", 'Section (1) [".text"]']


def test_a_failure_of_diec_is_the_jobs_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-010 / FTL-011: a non-zero exit, text that is not JSON, and a run past the timeout."""
    _c, case_dir, operation_id, end, _a = _run_tool(tmp_path, monkeypatch, "die.scan", {}, {"output": [], "stderr": "no Qt", "exit_code": 1})
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert not (job_dir(case_dir, operation_id) / "result.jsonl").exists()

    other = tmp_path / "text"
    other.mkdir()
    _c, _case_dir, _operation_id, end, _a = _run_tool(other, monkeypatch, "die.entropy", {}, {"output": ["not json"]})
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_SCHEMA_MISMATCH")

    slow = tmp_path / "slow"
    slow.mkdir()
    _c, _case_dir, _operation_id, end, _a = _run_tool(slow, monkeypatch, "die.scan", {}, {"output": [], "hang": 120}, timeout_seconds=2.0)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")


def test_the_access_log_names_die(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-012: ``tool`` is ``die``; ``args`` names the tool and the path."""
    context, case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))
    from atoami.mcp import server  # noqa: PLC0415 -- the dispatch's recorder

    arguments = _arguments(tool="die.entropy", args={})
    outcome = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)
    server._append_access_entry(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, arguments, outcome)  # noqa: SLF001

    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        ((tool, args),) = conn.execute("SELECT tool, args FROM access_entries").fetchall()
    assert tool == "die"
    assert (json.loads(args)["tool"], json.loads(args)["path"], json.loads(args)["args"]) == ("die.entropy", "dir/sample.bin", {})
