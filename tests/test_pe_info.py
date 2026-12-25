# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``yara_x.pe_*`` tools (docs/mcp/06-evidence-access.md「PEの情報」「ツールの出力を行にする規則」, ADR-0169, docs/design/14-quality-and-ops.md 14.55).

FTL-001 to FTL-006 and FTL-010 to FTL-012 as they apply to the PE tools. The conversion is exercised on a small document
written by hand in the shape of ``yr dump --module pe --output-format json``; the worker runs for real against the
executable Python stub of ``yr`` that ``tests.test_file_jobs`` uses.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from atoami.core import operation_control
from atoami.core.adhoc_jobs import job_dir, read_job, result_jsonl_path
from atoami.core.operation_control import request_cancel
from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result
from atoami.mcp.access_log import access_log_path
from atoami.mcp.adhoc_catalog import ANALYSIS, CATALOG, DERIVATION, InputUnit, declaration
from atoami.runners.files import pe_info, table
from atoami.runners.memory import adhoc_worker
from atoami.runners.memory.adhoc import AdhocParamError
from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from tests.mcp_evidence_harness import CASE_ID
from tests.test_file_jobs import (
    _accept_and_run,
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


def _b64(data: bytes) -> dict[str, str]:
    return {"encoding": "base64", "value": base64.b64encode(data).decode("ascii")}


def _time(value: int) -> dict[str, Any]:
    return {"encoding": "timestamp", "value": value}


def _document() -> dict[str, Any]:
    """A PE as ``yr dump`` prints it: a DLL with two sections, imports, a delayed import, exports, resources, a signature and version information."""
    return {
        "pe": {
            "is_pe": True,
            "machine": "MACHINE_AMD64",
            "subsystem": "SUBSYSTEM_WINDOWS_GUI",
            "opthdr_magic": "IMAGE_NT_OPTIONAL_HDR64_MAGIC",
            "characteristics": 8226,
            "dll_characteristics": 33120,
            "timestamp": _time(1793959200),
            "image_base": 4194304,
            "entry_point": 4096,
            "linker_version": {"major": 14, "minor": 38},
            "os_version": {"major": 10, "minor": 0},
            "number_of_sections": 2,
            "is_signed": True,
            "dll_name": "sample.dll",
            "pdb_path": _b64(b"C:\\build\\sample.pdb"),
            "export_timestamp": _time(66505076),
            "overlay": {"offset": 2048, "size": 17},
            "sections": [
                {
                    "name": _b64(b".text"),
                    "full_name": _b64(b".text"),
                    "characteristics": 1610612768,
                    "raw_data_size": 512,
                    "raw_data_offset": 1024,
                    "virtual_address": 4096,
                    "virtual_size": 400,
                },
                {
                    "name": _b64(b".b\xffd"),
                    "full_name": _b64(b".b\xffd"),
                    "characteristics": 1073741888,
                    "raw_data_size": 0,
                    "raw_data_offset": 0,
                    "virtual_address": 8192,
                    "virtual_size": 16,
                },
            ],
            "import_details": [
                {
                    "library_name": "KERNEL32.dll",
                    "number_of_functions": 2,
                    "functions": [{"name": "ExitProcess", "ordinal": 7, "rva": 4000}, {"name": "Sleep", "rva": 4008}],
                },
                {"library_name": "EMPTY.dll", "number_of_functions": 0},
            ],
            "delayed_import_details": [{"library_name": "late.dll", "number_of_functions": 1, "functions": [{"name": "Late", "rva": 5000}]}],
            "export_details": [
                {"name": "Exported", "ordinal": 1, "rva": 4100, "offset": 1124},
                {"ordinal": 2, "rva": 4200, "offset": 1224, "forward_name": "NTDLL.Fwd"},
            ],
            "resources": [
                {"length": 684, "rva": 9000, "offset": 3000, "type": "RESOURCE_TYPE_VERSION", "id": 1, "language": 1033},
                {"length": 224, "rva": 9700, "offset": 3700, "id": 1, "language": 1033, "type_string": _b64(b"M\x00U\x00I\x00")},
                {"length": 10, "rva": 9800, "offset": 3800, "language": 1033, "name_string": _b64("NAMED".encode("utf-16-le"))},
            ],
            "signatures": [
                {
                    "subject": "/CN=Signer",
                    "issuer": "/CN=Issuer",
                    "thumbprint": "ab12",
                    "serial": "33:00",
                    "algorithm": "sha256WithRSAEncryption",
                    "not_before": _time(1776366555),
                    "not_after": _time(1792264155),
                    "verified": True,
                    "digest_alg": "sha256",
                    "digest": "dd",
                    "file_digest": "dd",
                    "number_of_certificates": 4,
                    "number_of_countersignatures": 1,
                    "signer_info": {"program_name": "Program", "more_info": "http://example.invalid/", "chain": [{"subject": "x"}]},
                }
            ],
            "version_info_list": [{"key": "CompanyName", "value": "Example"}, {"key": "FileVersion", "value": "1.0"}],
        }
    }


def _convert(tool: str, document: object) -> list[dict[str, Any]]:
    return list(pe_info.rows(tool, document))


# --- the conversion ---------------------------------------------------------------------------------------------------


def test_the_header_row_keeps_the_names_the_tool_printed_and_types_the_rest() -> None:
    """FTL-005: a name stays a name, a version pair is ``<major>.<minor>``, a timestamp is a UTC date-time with its ``_unix_ms``, a key ``yr`` did not print is missing."""
    (row,) = _convert(pe_info.HEADER_TOOL, _document())

    assert row["is_pe"] == 1
    assert (row["machine"], row["subsystem"], row["characteristics"]) == ("MACHINE_AMD64", "SUBSYSTEM_WINDOWS_GUI", 8226)
    assert (row["linker_version"], row["os_version"], row["image_version"]) == ("14.38", "10.0", None)
    assert (row["timestamp"], row["timestamp_unix_ms"]) == ("2026-11-06T10:00:00.000000Z", 1793959200000)
    assert row["export_timestamp_unix_ms"] == 66505076000
    assert (row["pdb_path"], row["overlay_offset"], row["overlay_size"], row["is_signed"]) == ("C:\\build\\sample.pdb", 2048, 17, 1)
    assert row["checksum"] is None
    assert row["details"] == {}


def test_each_table_has_one_row_per_item_and_the_columns_of_the_chapter() -> None:
    """FTL-005: the counts follow the document; unreadable bytes of a base64 name are written ``\\xNN``; a library without functions is one row with no ``name``."""
    sections = _convert(pe_info.SECTIONS_TOOL, _document())
    imports = _convert(pe_info.IMPORTS_TOOL, _document())
    exports = _convert(pe_info.EXPORTS_TOOL, _document())
    resources = _convert(pe_info.RESOURCES_TOOL, _document())
    signatures = _convert(pe_info.SIGNATURES_TOOL, _document())
    version_info = _convert(pe_info.VERSION_INFO_TOOL, _document())

    assert [(row["index"], row["name"], row["virtual_size"]) for row in sections] == [(0, ".text", 400), (1, ".b\\xffd", 16)]
    assert [(row["delayed"], row["library"], row["name"], row["ordinal"], row["rva"]) for row in imports] == [
        (0, "KERNEL32.dll", "ExitProcess", 7, 4000),
        (0, "KERNEL32.dll", "Sleep", None, 4008),
        (0, "EMPTY.dll", None, None, None),
        (1, "late.dll", "Late", None, 5000),
    ]
    assert [(row["name"], row["ordinal"], row["forward_name"]) for row in exports] == [("Exported", 1, None), (None, 2, "NTDLL.Fwd")]
    assert [(row["type"], row["type_string"], row["name_string"], row["id"]) for row in resources] == [
        ("RESOURCE_TYPE_VERSION", None, None, 1),
        (None, "MUI", None, 1),
        (None, None, "NAMED", None),
    ]
    (signature,) = signatures
    assert (signature["subject"], signature["verified"], signature["program_name"], signature["number_of_certificates"]) == (
        "/CN=Signer",
        1,
        "Program",
        4,
    )
    assert (signature["not_before_unix_ms"], signature["not_after_unix_ms"]) == (1776366555000, 1792264155000)
    assert "chain" not in json.dumps(signature)
    assert [(row["key"], row["value"]) for row in version_info] == [("CompanyName", "Example"), ("FileVersion", "1.0")]


def _cert(name: str, serial: str = "01") -> dict[str, Any]:
    return {
        "subject": f"/CN={name}",
        "issuer": "/CN=Root",
        "thumbprint": name.lower(),
        "version": 3,
        "algorithm": "sha256WithRSAEncryption",
        "algorithm_oid": "1.2.840.113549.1.1.11",
        "serial": serial,
        "not_before": _time(1616371200),
        "not_after": _time(2089756799),
    }


def _structures_document() -> dict[str, Any]:
    """A PE with a Rich header, 17 data directories, and two signatures: the first with two countersignatures and a certificate outside every chain."""
    first = {
        "verified": True,
        "certificates": [_cert("Leaf"), _cert("Mid"), _cert("Stray")],
        "signer_info": {"digest": "aa", "digest_alg": "sha256", "chain": [_cert("Leaf"), _cert("Mid")]},
        "countersignatures": [
            {"verified": True, "sign_time": _time(1700000000), "digest": "bb", "digest_alg": "sha256", "chain": [_cert("Stamp1")]},
            {"verified": False, "sign_time": _time(1700000100), "digest": "cc", "digest_alg": "sha1", "chain": [_cert("Stamp2"), _cert("StampRoot")]},
        ],
    }
    second = {"verified": False, "certificates": [_cert("Other")], "signer_info": {"chain": []}}
    return {
        "pe": {
            "is_pe": True,
            "rich_signature": {
                "offset": 128,
                "length": 104,
                "key": 3616889402,
                "raw_data": _b64(b"raw"),
                "clear_data": _b64(b"clear"),
                "tools": [{"toolid": 257, "version": 33145, "times": 2}, {"toolid": 147, "version": 30729, "times": 85}],
            },
            "data_directories": [{"virtual_address": index, "size": index * 2} for index in range(17)],
            "signatures": [first, second],
        }
    }


def test_the_rich_header_and_the_data_directories_are_one_row_per_entry() -> None:
    """FTL-018: a Rich entry is a row repeating the header's place and key, without its bytes; a directory is named by position up to 14; no Rich header is no row."""
    document = _structures_document()
    rich = _convert(pe_info.RICH_SIGNATURE_TOOL, document)
    directories = _convert(pe_info.DATA_DIRECTORIES_TOOL, document)

    assert [(row["index"], row["toolid"], row["version"], row["times"]) for row in rich] == [(0, 257, 33145, 2), (1, 147, 30729, 85)]
    assert {(row["offset"], row["length"], row["key"]) for row in rich} == {(128, 104, 3616889402)}
    assert not {"raw_data", "clear_data"} & {name for name, _kind in pe_info.COLUMNS[pe_info.RICH_SIGNATURE_TOOL]}
    assert [row["name"] for row in directories[:3]] == ["Export", "Import", "Resource"]
    assert (directories[4]["name"], directories[4]["virtual_address"]) == ("Security", 4)
    assert directories[14]["name"] == "ComDescriptor"
    assert [row["name"] for row in directories[15:]] == [None, None]
    assert len(directories) == 17
    del document["pe"]["rich_signature"]
    assert _convert(pe_info.RICH_SIGNATURE_TOOL, document) == []


def test_every_certificate_of_every_list_is_a_row_with_its_place_and_a_countersignature_is_a_row() -> None:
    """FTL-018: the three lists give a row per certificate, positioned by signature, list and countersignature; a certificate in no chain is only in ``certificates``."""
    document = _structures_document()
    certificates = _convert(pe_info.CERTIFICATES_TOOL, document)
    countersignatures = _convert(pe_info.COUNTERSIGNATURES_TOOL, document)

    places = [(row["signature_index"], row["source"], row["countersignature_index"], row["index"], row["thumbprint"]) for row in certificates]
    assert places == [
        (0, "certificates", None, 0, "leaf"),
        (0, "certificates", None, 1, "mid"),
        (0, "certificates", None, 2, "stray"),
        (0, "signer_info.chain", None, 0, "leaf"),
        (0, "signer_info.chain", None, 1, "mid"),
        (0, "countersignatures.chain", 0, 0, "stamp1"),
        (0, "countersignatures.chain", 1, 0, "stamp2"),
        (0, "countersignatures.chain", 1, 1, "stamproot"),
        (1, "certificates", None, 0, "other"),
    ]
    assert (certificates[0]["subject"], certificates[0]["version"], certificates[0]["algorithm_oid"]) == ("/CN=Leaf", 3, "1.2.840.113549.1.1.11")
    assert certificates[0]["not_before_unix_ms"] == 1616371200000
    assert [(row["signature_index"], row["index"], row["verified"], row["digest"], row["digest_alg"]) for row in countersignatures] == [
        (0, 0, 1, "bb", "sha256"),
        (0, 1, 0, "cc", "sha1"),
    ]
    assert countersignatures[0]["sign_time_unix_ms"] == 1700000000000


def test_a_resource_name_is_read_as_utf16le_and_what_it_cannot_be_is_written_as_hex() -> None:
    """FTL-005: ``type_string`` and ``name_string`` are UTF-16LE by the PE format; an odd length or a lone surrogate is written ``\\xNN``; the other base64 values stay UTF-8."""
    document = _document()
    document["pe"]["resources"] = [
        {"type_string": _b64("MUI".encode("utf-16-le")), "name_string": _b64("名前".encode("utf-16-le"))},
        {"type_string": _b64(b"M\x00U"), "name_string": _b64(b"\x00\xd8A\x00")},
    ]

    rows = _convert(pe_info.RESOURCES_TOOL, document)

    assert [(row["type_string"], row["name_string"]) for row in rows] == [("MUI", "名前"), ("M\\x55", "\\x00\\xd8A")]
    assert _convert(pe_info.SECTIONS_TOOL, document)[0]["name"] == ".text"


def test_every_row_carries_exactly_the_declared_columns() -> None:
    """FTL-001: a row's keys are the tool's declared columns, a ``datetime``'s ``_unix_ms``, and ``details``."""
    for tool in pe_info.TOOLS:
        declared = {column["name"] for column in table.result_columns(pe_info.COLUMNS[tool])}
        for row in _convert(tool, _document()):
            assert set(row) == declared | {"details"}, tool


def test_a_file_that_is_not_a_pe_is_one_header_row_and_no_other_rows() -> None:
    """FTL-006."""
    document = {"pe": {"is_pe": False}}

    (header,) = _convert(pe_info.HEADER_TOOL, document)

    assert header["is_pe"] == 0
    assert all(value is None for name, value in header.items() if name not in {"is_pe", "details"})
    assert all(_convert(tool, document) == [] for tool in pe_info.TOOLS if tool != pe_info.HEADER_TOOL)


@pytest.mark.parametrize(
    ("tool", "document"),
    [
        pytest.param(pe_info.HEADER_TOOL, [], id="not-an-object"),
        pytest.param(pe_info.HEADER_TOOL, {}, id="no-pe"),
        pytest.param(pe_info.HEADER_TOOL, {"pe": {"machine": "x"}}, id="no-is-pe"),
        pytest.param(pe_info.HEADER_TOOL, {"pe": {"is_pe": True, "machine": 7}}, id="machine-is-a-number"),
        pytest.param(
            pe_info.HEADER_TOOL, {"pe": {"is_pe": True, "timestamp": {"encoding": "timestamp", "value": 10**30}}}, id="timestamp-out-of-range"
        ),
        pytest.param(pe_info.SECTIONS_TOOL, {"pe": {"is_pe": True, "sections": "none"}}, id="sections-not-a-list"),
        pytest.param(pe_info.SECTIONS_TOOL, {"pe": {"is_pe": True, "sections": [{"name": {"encoding": "base64", "value": "***"}}]}}, id="bad-base64"),
    ],
)
def test_a_document_that_is_not_what_yr_prints_is_a_schema_mismatch(tool: str, document: object) -> None:
    """FTL-011: also from the iteration, which converts as it goes."""
    with pytest.raises(ValueError, match=f"E_SCHEMA_MISMATCH: {tool}"):
        _convert(tool, document)


# --- FTL-001, FTL-003: the catalog and the arguments --------------------------------------------------------------------


def test_the_seven_tools_are_declared_as_analyses_of_one_file_with_their_columns() -> None:
    """FTL-001: in the analysis enumeration, not in the derivation's; the columns are the declaration's, a ``datetime`` once."""
    analysis = adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["tool"]["enum"]
    derivation = adhoc_derivation.START_ADHOC_DERIVATION_TOOL.properties["tool"]["enum"]

    for tool in pe_info.TOOLS:
        declared = declaration(ANALYSIS, tool)
        assert declared is not None
        assert declared.input_unit is InputUnit.FILE
        assert declared.artifact_type is None
        assert declared.columns == pe_info.COLUMNS[tool]
        assert (declared.external_tool, declared.display_name) == ("yara_x", "YARA-X")
        assert tool in analysis
        assert tool not in derivation
        assert declaration(DERIVATION, tool) is None
    assert sum(1 for entry in CATALOG if entry.name in pe_info.TOOLS) == 11
    timestamps = [name for name, kind in pe_info.COLUMNS[pe_info.HEADER_TOOL] if kind == "datetime"]
    assert timestamps == ["timestamp", "export_timestamp"]


def test_a_request_without_a_path_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-001."""
    context, case_dir, _root = _file_case(tmp_path)
    workers = _spawn_with(monkeypatch, "idle")
    arguments = _arguments(tool=pe_info.HEADER_TOOL, args={})
    del arguments["path"]

    failure = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "path"
    assert workers == []
    assert _nothing_accepted(case_dir)


@pytest.mark.parametrize("args", [{"rules": "x"}, {"anything": 1}, "text", ["list"]])
def test_the_tools_take_no_argument(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: object) -> None:
    """FTL-003: any argument, and a value that is not an object, is ``E_ADHOC_PARAM_INVALID``; ``None`` and ``{}`` are no arguments."""
    context, _case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, tool=pe_info.IMPORTS_TOOL, args=args))
    accepted = [_start(context, tool=pe_info.IMPORTS_TOOL, args=empty).operation_id for empty in (None, {})]

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert len(set(accepted)) == 2
    with pytest.raises(AdhocParamError):
        pe_info.validate_args("yara_x.scan", {})


# --- FTL-002: availability follows YARA-X's settings --------------------------------------------------------------------


def test_the_tools_follow_tools_yara_x_and_mcp_adhoc_yara(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-002."""
    context, _case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context.mcp_config.mcp.adhoc.files.max_concurrent = len(pe_info.TOOLS)
    for tool in pe_info.TOOLS:
        assert _start(context, tool=tool, args={}).operation_id
    # Written after the accepted requests: it replaces the tools file the context reads.
    unset = _with_tools(context, tmp_path, {"volatility3": "/tools/vol"})
    off = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    off.mcp_config.mcp.adhoc.yara.enabled = False

    for tool in pe_info.TOOLS:
        for unavailable in (unset, off):
            failure = _failure(lambda unavailable=unavailable, tool=tool: _start(unavailable, tool=tool, args={}))
            assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"


# --- FTL-004, FTL-010, FTL-011, FTL-012: the run ------------------------------------------------------------------------


def _dump_plan(document: object, **plan: Any) -> dict[str, Any]:  # noqa: ANN401 -- the stub's plan values
    return {"output": [json.dumps(document)], **plan}


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, plan: dict[str, Any], **kwargs: Any) -> tuple[Any, ...]:  # noqa: ANN401 -- the harness's own keywords
    return _accept_and_run(tmp_path, monkeypatch, plan, arguments={"tool": tool, "args": {}}, **kwargs)


def test_yr_dump_is_started_as_the_chapter_gives_and_its_output_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-004 / FTL-012: ``yr dump --module pe --output-format json`` on the file, absolute paths, the job directory as the working directory; ``output.json`` stays."""
    _context, case_dir, root, operation_id, end, argvfile = _run(tmp_path, monkeypatch, pe_info.SECTIONS_TOOL, _dump_plan(_document()))

    assert end.end is AdhocJobEnd.COMPLETED
    (run,) = _runs(argvfile)
    argv = run["argv"]
    assert argv[1:] == ["dump", "--module", "pe", "--output-format", "json", str(root / "dir" / "sample.bin")]
    assert Path(argv[-1]).is_absolute()
    assert Path(run["cwd"]).resolve() == job_dir(case_dir, operation_id).resolve()
    assert json.loads((job_dir(case_dir, operation_id) / "output.json").read_text(encoding="utf-8")) == _document()
    assert [row["name"] for row in _rows(case_dir, operation_id)] == [".text", ".b\\xffd"]
    job = read_job(case_dir, operation_id)
    assert (job["result_count"], job["truncated"], job["tool_version"]) == (2, False, "9.9.9")
    assert job["columns"] == table.result_columns(pe_info.COLUMNS[pe_info.SECTIONS_TOOL])
    assert _finish_record(case_dir, operation_id)[0] == "success"


def test_get_adhoc_result_returns_the_datetime_with_its_unix_ms_and_the_declared_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-012: ``tool`` is ``{id, name, version}``; ``columns`` are the declaration's with a ``datetime``'s ``_unix_ms``; the log names ``yara_x``."""
    context, case_dir, _root, operation_id, end, _argvfile = _run(tmp_path, monkeypatch, pe_info.HEADER_TOOL, _dump_plan(_document()))
    assert end.end is AdhocJobEnd.COMPLETED

    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()

    assert result["tool"] == {"id": pe_info.HEADER_TOOL, "name": "YARA-X", "version": "9.9.9"}
    assert {"name": "timestamp", "type": "datetime"} in result["columns"]
    assert {"name": "timestamp_unix_ms", "type": "integer"} in result["columns"]
    assert result["items"][0]["timestamp_unix_ms"] == 1793959200000
    assert result["args"] == {}


def test_a_file_that_is_not_a_pe_completes_with_the_header_row_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-006: ``yr`` exits 0 on a text file and prints ``is_pe: false``."""
    document = {"pe": {"is_pe": False}}
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _, header_case, _, header_id, header_end, _ = _run(tmp_path / "a", monkeypatch, pe_info.HEADER_TOOL, _dump_plan(document))
    _, imports_case, _, imports_id, imports_end, _ = _run(tmp_path / "b", monkeypatch, pe_info.IMPORTS_TOOL, _dump_plan(document))

    assert header_end.end is imports_end.end is AdhocJobEnd.COMPLETED
    assert [row["is_pe"] for row in _rows(header_case, header_id)] == [0]
    assert result_jsonl_path(imports_case, imports_id).read_text(encoding="utf-8") == ""
    assert read_job(imports_case, imports_id)["result_count"] == 0


def test_the_job_stops_at_max_rows_and_completes_truncated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-010."""
    _, case_dir, _root, operation_id, end, _argvfile = _run(tmp_path, monkeypatch, pe_info.IMPORTS_TOOL, _dump_plan(_document()), max_rows=2)

    assert end.end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, operation_id)
    assert (job["result_count"], job["truncated"]) == (2, True)
    assert len(_rows(case_dir, operation_id)) == 2


def test_a_run_past_the_timeout_ends_the_job_with_e_adhoc_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-010."""
    _, case_dir, _root, operation_id, end, _argvfile = _run(
        tmp_path, monkeypatch, pe_info.HEADER_TOOL, {"output": [], "hang": 120}, timeout_seconds=2.0
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert _finish_record(case_dir, operation_id)[1] == "E_ADHOC_TIMEOUT"
    assert not result_jsonl_path(case_dir, operation_id).exists()


def test_a_tool_that_exits_with_a_code_ends_the_job_with_the_head_of_its_standard_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-011: ``E_TOOL_EXEC_FAILED``, the first 2000 characters of the standard error, and no ``result.jsonl``."""
    stderr = "x" * 2500 + "TAIL"
    _, case_dir, _root, operation_id, end, _argvfile = _run(
        tmp_path, monkeypatch, pe_info.HEADER_TOOL, {"output": [], "stderr": stderr, "exit_code": 3}
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    status, code, message = _finish_record(case_dir, operation_id)
    assert (status, code) == ("failed", "E_TOOL_EXEC_FAILED")
    assert message is not None
    assert "exited with code 3" in message
    assert "x" * 2000 in message
    assert "x" * 2001 not in message
    assert "TAIL" not in message
    assert not result_jsonl_path(case_dir, operation_id).exists()


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(["this is not json"], id="not-json"),
        pytest.param([], id="empty"),
        pytest.param([json.dumps({"pe": {"is_pe": True, "sections": [{"name": {"encoding": "base64", "value": "***"}}]}})], id="unreadable-value"),
    ],
)
def test_an_output_that_cannot_be_read_ends_the_job_with_e_schema_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: list[str]
) -> None:
    """FTL-011: an exit code of 0 with output that is not the document, or one value that is not what it should be; no ``result.jsonl`` either way."""
    _, case_dir, _root, operation_id, end, _argvfile = _run(tmp_path, monkeypatch, pe_info.SECTIONS_TOOL, {"output": output})

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_SCHEMA_MISMATCH")
    assert not result_jsonl_path(case_dir, operation_id).exists()
    assert read_job(case_dir, operation_id)["result_count"] == 0


def test_the_access_log_names_yara_x_and_keeps_the_path_and_no_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-012: the ``adhoc_query`` entry of a PE tool has ``tool`` ``yara_x``, the tool and the path in ``args``, and no rules."""
    context, case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    arguments = _arguments(tool=pe_info.EXPORTS_TOOL, args={})
    outcome = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)
    from atoami.mcp import server  # noqa: PLC0415 -- the dispatch's recorder

    server._append_access_entry(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, arguments, outcome)  # noqa: SLF001

    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        ((tool, args),) = conn.execute("SELECT tool, args FROM access_entries").fetchall()
    logged = json.loads(args)
    assert tool == "yara_x"
    assert (logged["tool"], logged["path"], logged["operation_id"]) == (pe_info.EXPORTS_TOOL, "dir/sample.bin", outcome.operation_id)
    assert logged["args"] == {}


def test_an_address_beyond_a_signed_64_bits_is_kept_whole() -> None:
    """A dumped PE32+ (a kernel module, or ``pedump`` rewriting ``ImageBase``) can have an ``image_base`` no signed 64-bit integer holds."""
    document = _document()
    document["pe"]["image_base"] = 0xFFFFF80000000000

    (row,) = _convert(pe_info.HEADER_TOOL, document)

    assert row["image_base"] == 0xFFFFF80000000000
    assert row["entry_point"] == 4096
    assert row["timestamp_unix_ms"] == 1793959200000


def test_the_result_returns_the_high_image_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The job completes and ``get_adhoc_result`` returns the value as printed."""
    document = _document()
    document["pe"]["image_base"] = 0xFFFFF80000000000
    context, case_dir, _root, operation_id, end, _argvfile = _run(tmp_path, monkeypatch, pe_info.HEADER_TOOL, _dump_plan(document))

    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()

    assert end.end is AdhocJobEnd.COMPLETED
    assert result["items"][0]["image_base"] == 0xFFFFF80000000000
    assert _rows(case_dir, operation_id)[0]["image_base"] == 0xFFFFF80000000000


def _cancel_when_asked(monkeypatch: pytest.MonkeyPatch, case_dir: Path, operation_id: str, question: str) -> list[str]:
    """Make the worker's stop check see a request the first time it is asked ``question``; returns the questions asked."""
    asked: list[str] = []
    real = adhoc_worker._raise_if_canceled_before  # noqa: SLF001

    def check(what: str) -> None:
        asked.append(what)
        if what == question and len([item for item in asked if item == question]) == 1:
            request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username="tester")
            # The worker looks at the request at most once per poll interval; the request is to be seen at this question.
            operation_control._poll_cache.reset()  # noqa: SLF001
        real(what)

    monkeypatch.setattr(adhoc_worker, "_raise_if_canceled_before", check)
    return asked


def _run_cancelled_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: object, question: str) -> tuple[Path, str, Any, list[str]]:
    from atoami.runners.memory.adhoc_worker import run_adhoc_job  # noqa: PLC0415 -- the worker, run in this process

    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, _dump_plan(document))
    context, case_dir, _root = _file_case(tmp_path, yr)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = _start(context, tool=pe_info.SECTIONS_TOOL, args={}).operation_id
    asked = _cancel_when_asked(monkeypatch, case_dir, operation_id, question)
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=100_000,
    )
    return case_dir, operation_id, end, asked


def test_a_request_to_stop_while_the_rows_are_stored_ends_the_job_with_no_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The conversion looks at the stop request as it goes, and a stopped job leaves no ``result.jsonl``."""
    document = _document()
    document["pe"]["sections"] = [{"name": "s", "virtual_size": number} for number in range(2500)]

    case_dir, operation_id, end, asked = _run_cancelled_at(tmp_path, monkeypatch, document, "the next rows were stored")

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_CANCELED_BY_USER")
    assert asked.count("the next rows were stored") == 1  # the first look after 1000 rows saw the request; the rest were not converted
    assert not result_jsonl_path(case_dir, operation_id).exists()
    assert _finish_record(case_dir, operation_id)[1] == "E_CANCELED_BY_USER"
    assert read_job(case_dir, operation_id)["result_count"] == 0


def test_a_request_to_stop_just_before_the_result_is_published_wins_even_with_no_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The last look is before completion, so an empty result is stopped too."""
    case_dir, operation_id, end, _asked = _run_cancelled_at(tmp_path, monkeypatch, {"pe": {"is_pe": False}}, "the result was published")

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_CANCELED_BY_USER")
    assert not result_jsonl_path(case_dir, operation_id).exists()
