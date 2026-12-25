# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``capa.scan`` and ``floss.strings`` (docs/mcp/06-evidence-access.md「capa」「FLOSS」, ADR-0169, docs/design/14-quality-and-ops.md 14.55).

FTL-001 to FTL-004, FTL-008 to FTL-012 for the two tools. The conversion is exercised on small documents written by hand
in the shape of ``capa -j`` and ``floss -j``; the worker runs for real against the executable Python stub of ``yr`` that
``tests.test_file_jobs`` uses, which answers ``--version``, records its argv and working directory, and prints what the plan says.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from atoami.core.adhoc_jobs import job_dir, read_job, result_jsonl_path
from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result
from atoami.mcp.access_log import access_log_path
from atoami.mcp.adhoc_catalog import ANALYSIS, InputUnit, declaration
from atoami.runners.files import capa, floss, table
from atoami.runners.memory.adhoc import AdhocParamError
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID
from tests.test_file_jobs import (
    _arguments,
    _fake_yr,
    _fast_start_watch,  # noqa: F401 -- an autouse fixture the module's tests rely on
    _file_case,
    _finish_record,
    _nothing_accepted,
    _rows,
    _runs,
    _start,
    _with_tools,
)
from tests.test_mcp_adhoc_memory import _failure, _spawn_with

_STUB_TOOLS = ("yara_x", "capa", "floss", "die")


def _address(kind: str, value: int | None = None) -> dict[str, Any]:
    return {"type": kind} if value is None else {"type": kind, "value": value}


def _rule(name: str, matches: list[list[Any]], **meta: Any) -> dict[str, Any]:  # noqa: ANN401 -- the rule's meta values as capa prints them
    return {
        "meta": {
            "name": name,
            "scopes": {"static": "function", "dynamic": "call"},
            "attack": [],
            "mbc": [],
            "lib": False,
            "is_subscope_rule": False,
            **meta,
        },
        "source": "rule: ...",
        "matches": matches,
    }


def _capa_document() -> dict[str, Any]:
    """A rule with two matches and ATT&CK and MBC entries, a rule with no namespace, a library rule, a rule capa made up, and a match with no address."""
    tree = {"success": True, "node": {"type": "statement"}, "children": []}
    return {
        "meta": {"version": "10.0.0"},
        "rules": {
            "link function at runtime on Windows": _rule(
                "link function at runtime on Windows",
                [[_address("absolute", 5368734637), tree], [_address("absolute", 5368734700), tree]],
                namespace="linking/runtime-linking",
                attack=[
                    {
                        "parts": ["Execution", "Shared Modules"],
                        "tactic": "Execution",
                        "technique": "Shared Modules",
                        "subtechnique": "",
                        "id": "T1129",
                    },
                    {
                        "tactic": "Defense Evasion",
                        "technique": "Obfuscated Files or Information",
                        "subtechnique": "Software Packing",
                        "id": "T1027.002",
                    },
                ],
                mbc=[
                    {"objective": "Process", "behavior": "Create Mutex", "method": "", "id": "C0042"},
                    {"objective": "Anti-Static Analysis", "behavior": "Disassembler Evasion", "method": "Argument Obfuscation", "id": "B0012.001"},
                ],
            ),
            "create or open file": _rule(
                "create or open file", [[_address("absolute", 5368760924), tree]], namespace="host-interaction/file-system", lib=True
            ),
            "reference analysis tools strings": _rule(
                "reference analysis tools strings", [[_address("no address"), tree]], scopes={"static": "file", "dynamic": "file"}
            ),
            "internal: split rule": _rule("internal: split rule", [[_address("absolute", 1), tree]], is_subscope_rule=True),
            "process rule": _rule("process rule", [[{"type": "process", "value": [4, 8]}, tree]]),
        },
    }


def _floss_document() -> dict[str, Any]:
    return {
        "metadata": {"version": "v3.2.0-0-g69e8ea2"},
        "strings": {
            "static_strings": [{"string": "hello", "offset": 77, "encoding": "ASCII"}, {"string": "wide", "offset": 90, "encoding": "UTF-16LE"}],
            "stack_strings": [
                {
                    "function": 5368785452,
                    "string": "Lucida C",
                    "encoding": "UTF-16LE",
                    "program_counter": 1096560655,
                    "stack_pointer": 1,
                    "original_stack_pointer": 2,
                    "offset": 168,
                    "frame_offset": 96,
                }
            ],
            "tight_strings": [
                {
                    "function": 5368785500,
                    "string": "tight",
                    "encoding": "ASCII",
                    "program_counter": 77,
                    "stack_pointer": 1,
                    "original_stack_pointer": 2,
                    "offset": 8,
                    "frame_offset": 9,
                }
            ],
            "decoded_strings": [
                {
                    "address": 6000,
                    "address_type": "HEAP",
                    "string": "decoded",
                    "encoding": "ASCII",
                    "decoded_at": 5368790000,
                    "decoding_routine": 5368700000,
                }
            ],
            "language_strings": [{"string": "golang", "offset": 4096, "encoding": "ASCII"}],
            "language_strings_missed": [{"string": "missed", "offset": 5000, "encoding": "ASCII"}],
        },
    }


def _capa_rows(document: object) -> list[dict[str, Any]]:
    return list(table.convert(capa.TOOL, capa.COLUMNS, capa.rows(document)))


def _floss_rows(document: object) -> list[dict[str, Any]]:
    return list(table.convert(floss.TOOL, floss.COLUMNS, floss.rows(document)))


# --- FTL-008: capa's rows -------------------------------------------------------------------------------------------------


def test_capa_gives_one_row_per_match_and_joins_the_entries() -> None:
    """FTL-008: a match is a row; ``attack`` and ``mbc`` are ``<id> <parts>`` joined by ``; ``; a rule capa made up is no row; a library rule is."""
    rows = _capa_rows(_capa_document())

    assert [(row["rule"], row["address_type"], row["address"]) for row in rows] == [
        ("link function at runtime on Windows", "absolute", 5368734637),
        ("link function at runtime on Windows", "absolute", 5368734700),
        ("create or open file", "absolute", 5368760924),
        ("reference analysis tools strings", "no address", None),
        ("process rule", "process", None),
    ]
    first, library, file_rule = rows[0], rows[2], rows[3]
    assert first["attack"] == "T1129 Execution::Shared Modules; T1027.002 Defense Evasion::Obfuscated Files or Information::Software Packing"
    assert first["mbc"] == "C0042 Process::Create Mutex; B0012.001 Anti-Static Analysis::Disassembler Evasion::Argument Obfuscation"
    assert (first["namespace"], first["scope"], first["is_library"]) == ("linking/runtime-linking", "function", 0)
    assert (library["is_library"], library["attack"], library["mbc"]) == (1, None, None)
    assert (file_rule["namespace"], file_rule["scope"]) == (None, "file")
    assert all(row["details"] == {} for row in rows)
    assert all(set(row) == {name for name, _ in capa.COLUMNS} | {"details"} for row in rows)


@pytest.mark.parametrize(
    "document",
    [
        pytest.param([], id="not-an-object"),
        pytest.param({}, id="no-rules"),
        pytest.param({"rules": {"r": {"meta": {}}}}, id="no-matches"),
        pytest.param({"rules": {"r": {"meta": {}, "matches": [["x"]]}}}, id="match-without-address"),
        pytest.param({"rules": {"r": {"meta": {"attack": [{"tactic": "x"}]}, "matches": []}}}, id="entry-without-id"),
    ],
)
def test_capa_output_that_is_not_its_document_is_a_schema_mismatch(document: object) -> None:
    """FTL-011."""
    with pytest.raises(ValueError, match="E_SCHEMA_MISMATCH: capa.scan"):
        _capa_rows(document)


# --- FTL-009: FLOSS's rows ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("string", "length"),
    [("hello", 5), ("", 0), ("日本語のString", 10), ("e\u0301", 2), ("\U0001f600x", 2)],
)
def test_floss_length_is_the_number_of_code_points_of_the_string(string: str, length: int) -> None:
    """FTL-017: ASCII and non-ASCII strings (a combining mark and an astral character count as code points); the column follows ``string``."""
    document = {"strings": {"static_strings": [{"string": string, "encoding": "UTF-16LE", "offset": 1}]}}

    (row,) = _floss_rows(document)

    assert row["length"] == length
    assert [name for name, _ in floss.COLUMNS][:3] == ["kind", "string", "length"]
    assert dict(floss.COLUMNS)["length"] == "integer"


def test_floss_length_is_present_for_every_kind_of_string() -> None:
    """FTL-017: ``length`` is filled for stack, tight, decoded and language rows too."""
    rows = _floss_rows(_floss_document())

    assert [(row["string"], row["length"]) for row in rows] == [(row["string"], len(row["string"])) for row in rows]


def test_floss_gives_one_row_per_string_with_the_columns_of_each_kind() -> None:
    """FTL-009: ``static`` has an ``offset`` only; ``stack`` and ``tight`` a ``function`` and an ``address``; ``decoded`` the string's own address and kind too."""
    rows = _floss_rows(_floss_document())

    assert [(row["kind"], row["string"]) for row in rows] == [
        ("static", "hello"),
        ("static", "wide"),
        ("stack", "Lucida C"),
        ("tight", "tight"),
        ("decoded", "decoded"),
        ("language", "golang"),
    ]
    by_kind = {row["kind"]: row for row in reversed(rows)}  # the first row of each kind
    columns = ("offset", "function", "address", "string_address", "string_address_type")
    assert [by_kind["static"][name] for name in columns] == [77, None, None, None, None]
    assert [by_kind["stack"][name] for name in columns] == [None, 5368785452, 1096560655, None, None]
    assert [by_kind["tight"][name] for name in columns] == [None, 5368785500, 77, None, None]
    assert [by_kind["decoded"][name] for name in columns] == [None, 5368700000, 5368790000, 6000, "HEAP"]
    assert [by_kind["language"][name] for name in columns] == [4096, None, None, None, None]
    assert by_kind["static"]["encoding"] == "ASCII"
    assert all(set(row) == {name for name, _ in floss.COLUMNS} | {"details"} for row in rows)


def test_floss_with_nothing_found_has_no_rows() -> None:
    """A kind the run did not look for has no list or an empty one."""
    assert _floss_rows({"strings": {"static_strings": []}}) == []
    assert _floss_rows({"strings": {}}) == []


@pytest.mark.parametrize(
    "document",
    [
        pytest.param([], id="not-an-object"),
        pytest.param({}, id="no-strings"),
        pytest.param({"strings": {"static_strings": "text"}}, id="not-a-list"),
        pytest.param({"strings": {"static_strings": [{"string": "x", "offset": "late"}]}}, id="offset-not-a-number"),
    ],
)
def test_floss_output_that_is_not_its_document_is_a_schema_mismatch(document: object) -> None:
    """FTL-011."""
    with pytest.raises(ValueError, match="E_SCHEMA_MISMATCH"):
        _floss_rows(document)


# --- FTL-001, FTL-003: the catalog and the arguments --------------------------------------------------------------------------


def test_the_tools_are_declared_as_analyses_of_one_file_with_their_columns() -> None:
    """FTL-001: in the analysis enumeration, not in the derivation's; the config section names the tool's own switch."""
    analysis = adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["tool"]["enum"]
    derivation = adhoc_derivation.START_ADHOC_DERIVATION_TOOL.properties["tool"]["enum"]

    for module, section in ((capa, "capa"), (floss, "floss")):
        declared = declaration(ANALYSIS, module.TOOL)
        assert declared is not None
        assert (declared.input_unit, declared.artifact_type, declared.columns) == (InputUnit.FILE, None, module.COLUMNS)
        assert (declared.external_tool, declared.config_section) == (module.TOOLS_KEY, section)
        assert module.TOOL in analysis
        assert module.TOOL not in derivation


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("capa.scan", {"format": "cape"}),
        ("capa.scan", {"format": "vmray"}),
        ("capa.scan", {"format": 7}),
        ("capa.scan", {"os": "freebsd"}),
        ("capa.scan", {"rules": "x"}),
        ("capa.scan", "text"),
        ("floss.strings", {"kinds": []}),
        ("floss.strings", {"kinds": ["static", "static"]}),
        ("floss.strings", {"kinds": ["language"]}),
        ("floss.strings", {"kinds": ["static", "stack", "tight", "decoded", "static"]}),
        ("floss.strings", {"kinds": "static"}),
        ("floss.strings", {"min_length": 1}),
        ("floss.strings", {"min_length": 1025}),
        ("floss.strings", {"min_length": True}),
        ("floss.strings", {"format": "elf"}),
        ("floss.strings", {"functions": [1]}),
    ],
)
def test_arguments_the_table_does_not_give_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, args: object) -> None:
    """FTL-003: a ``format`` or ``os`` outside the enumeration (``cape`` included), a bad ``kinds`` or ``min_length``, and any argument not in the table."""
    context, case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))

    failure = _failure(lambda: _start(context, tool=tool, args=args))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert _nothing_accepted(case_dir)


def test_the_arguments_the_table_gives_are_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-003: the enumerations' own values, the bounds' own values, and no arguments."""
    context, _case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))
    context.mcp_config.mcp.adhoc.files.max_concurrent = 20
    requests = [
        ("capa.scan", None),
        ("capa.scan", {}),
        *(("capa.scan", {"format": value}) for value in ("auto", "pe", "dotnet", "elf", "sc32", "sc64")),
        *(("capa.scan", {"os": value}) for value in ("auto", "windows", "linux", "macos")),
        ("floss.strings", {}),
        ("floss.strings", {"kinds": ["static", "stack", "tight", "decoded"], "min_length": 2, "format": "sc64"}),
        ("floss.strings", {"min_length": 1024, "format": "pe"}),
    ]

    accepted = [_start(context, tool=tool, args=args).operation_id for tool, args in requests]

    assert len(set(accepted)) == len(requests)
    with pytest.raises(AdhocParamError):
        capa.validate_args("floss.strings", {})
    with pytest.raises(AdhocParamError):
        floss.validate_args("capa.scan", {})


# --- FTL-002: each tool follows its own settings -----------------------------------------------------------------------------


def test_each_tool_follows_its_own_switch_and_its_own_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-002: ``mcp.adhoc.capa`` and ``tools.capa`` (and FLOSS's) make only their own tool unavailable; YARA-X's tools are not affected."""
    context, _case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    full = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))
    full.mcp_config.mcp.adhoc.files.max_concurrent = 20
    capa_off = replace(full, mcp_config=full.mcp_config.model_copy(deep=True))
    capa_off.mcp_config.mcp.adhoc.capa.enabled = False
    floss_off = replace(full, mcp_config=full.mcp_config.model_copy(deep=True))
    floss_off.mcp_config.mcp.adhoc.floss.enabled = False

    def start(tool: str, on: Any) -> str:  # noqa: ANN401 -- the context under test
        return _start(on, tool=tool, args={} if tool != "yara_x.scan" else {"rules": "rule a { condition: true }"}).operation_id

    assert start("capa.scan", full)
    assert start("floss.strings", full)
    assert start("capa.scan", floss_off)
    assert start("floss.strings", capa_off)
    assert start("yara_x.scan", capa_off)
    assert start("yara_x.pe_header", floss_off)
    for tool, off in (("capa.scan", capa_off), ("floss.strings", floss_off)):
        failure = _failure(lambda tool=tool, off=off: start(tool, off))
        assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
        assert tool in failure.error_object.message
    # Written last: it replaces the tools file the contexts above read.
    capa_unset = _with_tools(full, tmp_path, {"yara_x": "/tools/stub", "floss": "/tools/stub"})
    assert _failure(lambda: start("capa.scan", capa_unset)).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert start("floss.strings", capa_unset)
    floss_unset = _with_tools(full, tmp_path, {"yara_x": "/tools/stub", "capa": "/tools/stub"})
    assert _failure(lambda: start("floss.strings", floss_unset)).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"


def test_the_worker_is_handed_the_limits_of_the_tools_own_section(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each tool's timeout and row limit are its own: capa's and FLOSS's defaults are 1800 seconds, 100000 and 1000000 rows."""
    context, _case_dir, _root = _file_case(tmp_path)
    workers = _spawn_with(monkeypatch, "idle")
    context = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))
    context.mcp_config.mcp.adhoc.files.max_concurrent = 5
    context.mcp_config.mcp.adhoc.floss.timeout_seconds = 77
    for tool in ("capa.scan", "floss.strings", "yara_x.pe_header"):
        _start(context, tool=tool, args={})

    handed = [
        (command[command.index("--timeout-seconds") + 1], command[command.index("--max-rows") + 1])
        for command in (worker.command for worker in workers)
    ]

    assert handed == [("1800.0", "100000"), ("77.0", "1000000"), ("600.0", "100000")]


# --- FTL-004, FTL-010 to FTL-012: the run ------------------------------------------------------------------------------------


def _run_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: dict[str, Any],
    plan: dict[str, Any],
    **limits: Any,  # noqa: ANN401 -- the worker's own keywords
) -> tuple[Any, Path, str, Any, Path]:
    """Accept a job through the tool with the stub standing in for every tool's executable, then run its worker in this process."""
    stub, argvfile = _fake_yr(tmp_path, monkeypatch, plan)
    context, case_dir, _root = _file_case(tmp_path, stub)
    context = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, str(stub)))
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = _start(context, tool=tool, args=args).operation_id
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=limits.get("timeout_seconds", 30.0),
        max_rows=limits.get("max_rows", 1000),
    )
    return context, case_dir, operation_id, end, argvfile


def test_capa_is_started_as_the_chapter_gives_and_its_output_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-004 / FTL-012: ``capa -j -q --format … --os … <file>``, absolute paths, the job directory as the working directory; ``output.json`` stays."""
    plan = {"output": [json.dumps(_capa_document())]}
    context, case_dir, operation_id, end, argvfile = _run_tool(tmp_path, monkeypatch, "capa.scan", {"format": "pe", "os": "windows"}, plan)

    assert end.end is AdhocJobEnd.COMPLETED
    run = _runs(argvfile)[0]
    assert run["argv"][1:5] == ["-j", "-q", "--format", "pe"]
    assert run["argv"][5:7] == ["--os", "windows"]
    assert Path(run["argv"][7]).is_absolute()
    assert Path(run["argv"][0]).is_absolute()
    assert len(run["argv"]) == 8
    assert Path(run["cwd"]).resolve() == job_dir(case_dir, operation_id).resolve()
    assert json.loads((job_dir(case_dir, operation_id) / "output.json").read_text(encoding="utf-8")) == _capa_document()
    assert len(_rows(case_dir, operation_id)) == 5
    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()
    assert result["tool"] == {"id": "capa.scan", "name": "capa", "version": "9.9.9"}
    assert result["columns"] == table.result_columns(capa.COLUMNS)
    assert result["args"] == {"format": "pe", "os": "windows"}
    assert result["content_trust"] == "untrusted_evidence"


def test_capa_defaults_to_auto_for_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-004."""
    _context, _case_dir, _operation_id, end, argvfile = _run_tool(tmp_path, monkeypatch, "capa.scan", {}, {"output": [json.dumps({"rules": {}})]})

    assert end.end is AdhocJobEnd.COMPLETED
    assert _runs(argvfile)[0]["argv"][1:7] == ["-j", "-q", "--format", "auto", "--os", "auto"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({}, ["-j", "-q", "--disable-progress", "-L", "--only", "static", "stack", "tight", "decoded", "--format", "auto"]),
        ({"kinds": ["static", "decoded"]}, ["-j", "-q", "--disable-progress", "-L", "--only", "static", "decoded", "--format", "auto"]),
        (
            {"min_length": 8, "format": "sc32"},
            ["-j", "-q", "--disable-progress", "-L", "--only", "static", "stack", "tight", "decoded", "-n", "8", "--format", "sc32"],
        ),
        (
            {"kinds": ["stack"], "min_length": 2, "format": "pe"},
            ["-j", "-q", "--disable-progress", "-L", "--only", "stack", "-n", "2", "--format", "pe"],
        ),
    ],
)
def test_floss_is_started_as_the_chapter_gives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: dict[str, Any], expected: list[str]) -> None:
    """FTL-004 / FTL-009: ``-L`` and ``--only`` always (all four kinds without ``kinds``, so that floss's own Go/Rust default of turning deobfuscation off when not on a terminal never applies); ``-n`` only with ``min_length``; nothing the chapter does not expose."""
    context, case_dir, operation_id, end, argvfile = _run_tool(
        tmp_path, monkeypatch, "floss.strings", args, {"output": [json.dumps(_floss_document())]}
    )

    assert end.end is AdhocJobEnd.COMPLETED
    argv = _runs(argvfile)[0]["argv"]
    assert argv[1:-1] == expected
    assert Path(argv[-1]).is_absolute()
    assert Path(argv[0]).is_absolute()
    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()
    assert result["tool"]["name"] == "FLOSS"
    assert result["columns"] == table.result_columns(floss.COLUMNS)
    assert [item["kind"] for item in result["items"]] == ["static", "static", "stack", "tight", "decoded", "language"]
    assert (job_dir(case_dir, operation_id) / "output.json").is_file()


def test_a_floss_job_result_is_filtered_by_the_length_of_its_strings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-017: ``where`` on ``length`` through ``get_adhoc_result`` drops the shorter strings and keeps one at the threshold."""
    context, _case_dir, operation_id, end, _argvfile = _run_tool(
        tmp_path, monkeypatch, "floss.strings", {}, {"output": [json.dumps(_floss_document())]}
    )
    assert end.end is AdhocJobEnd.COMPLETED

    def strings(**where: Any) -> list[str]:  # noqa: ANN401 -- the tool's own where
        arguments = {"case_id": CASE_ID, "operation_id": operation_id, "where": where}
        return [item["string"] for item in adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, arguments).model_dump()["items"]]

    assert strings() == ["hello", "wide", "Lucida C", "tight", "decoded", "golang"]
    assert strings(length={"gte": 6}) == ["Lucida C", "decoded", "golang"]  # "hello" (5), "wide" and "tight" are dropped
    assert strings(length={"gte": 8}) == ["Lucida C"]  # a string exactly at the threshold stays
    assert strings(length={"gte": 5, "lt": 6}) == ["hello", "tight"]


def test_the_job_stops_at_max_rows_and_completes_truncated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-010."""
    _context, case_dir, operation_id, end, _argvfile = _run_tool(
        tmp_path, monkeypatch, "floss.strings", {}, {"output": [json.dumps(_floss_document())]}, max_rows=3
    )

    assert end.end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, operation_id)
    assert (job["result_count"], job["truncated"]) == (3, True)
    assert len(_rows(case_dir, operation_id)) == 3


def test_a_run_past_the_timeout_ends_the_job_with_e_adhoc_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-010: the tool is stopped; no ``result.jsonl``."""
    _context, case_dir, operation_id, end, _argvfile = _run_tool(
        tmp_path, monkeypatch, "capa.scan", {}, {"output": [], "hang": 120}, timeout_seconds=2.0
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert not result_jsonl_path(case_dir, operation_id).exists()


@pytest.mark.parametrize("tool", ["capa.scan", "floss.strings"])
def test_a_tool_that_exits_with_a_code_ends_the_job_with_the_head_of_its_standard_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """FTL-011: ``E_TOOL_EXEC_FAILED`` whatever the code, an unsupported format included; the first 2000 characters; no ``result.jsonl``."""
    plan = {"output": [], "stderr": "unsupported format: " + "y" * 2500, "exit_code": 12}
    _context, case_dir, operation_id, end, _argvfile = _run_tool(tmp_path, monkeypatch, tool, {}, plan)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    message = _finish_record(case_dir, operation_id)[2]
    assert message is not None
    assert "exited with code 12: unsupported format: " in message
    assert len(message.split(": ", 2)[2]) == 2000
    assert not result_jsonl_path(case_dir, operation_id).exists()


@pytest.mark.parametrize("tool", ["capa.scan", "floss.strings"])
def test_an_output_that_is_not_the_document_ends_the_job_with_e_schema_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """FTL-011: exit code 0 with text, with a document of another shape, and with nothing."""
    for number, output in enumerate((["not json"], [json.dumps([1, 2])], [])):
        directory = tmp_path / str(number)
        directory.mkdir()
        _context, case_dir, operation_id, end, _argvfile = _run_tool(directory, monkeypatch, tool, {}, {"output": output})

        assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_SCHEMA_MISMATCH")
        assert not result_jsonl_path(case_dir, operation_id).exists()


def test_the_access_log_names_the_tool_and_keeps_its_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-012: ``tool`` is ``capa`` or ``floss``; ``args`` carries the tool, the path and the request's arguments, and the request's own unknown keys never."""
    context, case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context = _with_tools(context, tmp_path, dict.fromkeys(_STUB_TOOLS, "/tools/stub"))
    context.mcp_config.mcp.adhoc.files.max_concurrent = 5
    from atoami.mcp import server  # noqa: PLC0415 -- the dispatch's recorder

    requests = [
        _arguments(tool="capa.scan", args={"format": "sc32", "os": "windows"}),
        _arguments(tool="floss.strings", args={"kinds": ["static", "decoded"], "min_length": 6, "format": "pe"}),
        _arguments(tool="floss.strings", args={"kinds": ["language"], "bogus": 1}),
    ]
    for arguments in requests:
        try:
            outcome: Any = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)
        except Exception as exc:  # noqa: BLE001 -- the refused request is recorded as the dispatch records it
            outcome = exc
        server._append_access_entry(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, arguments, outcome)  # noqa: SLF001

    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        rows = conn.execute("SELECT tool, result_status, args FROM access_entries ORDER BY id").fetchall()
    assert [row[0] for row in rows] == ["capa", "floss", "floss"]
    capa_args, floss_args, refused_args = (json.loads(row[2]) for row in rows)
    assert (capa_args["tool"], capa_args["path"], capa_args["args"]) == ("capa.scan", "dir/sample.bin", {"format": "sc32", "os": "windows"})
    assert floss_args["args"] == {"kinds": ["static", "decoded"], "min_length": 6, "format": "pe"}
    assert refused_args["args"] == {"kinds": ["language"]}
