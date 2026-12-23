# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF002 -- the docstring names the chapter section by its own Japanese title
"""MDP-012: a registered ``derived_files`` read through ``list_evidence_files`` and ``read_evidence_file``.

The dump is made by the worker over the stub Volatility of ``test_dump_worker`` with each plugin's own column names, so the
manifest under test is the one a promotion writes (docs/mcp/06-evidence-access.md「ダンプ由来（`dump`）」).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core.adhoc_jobs import accept_lock, create_job
from atoami.core.case import load_case_manifest
from atoami.mcp import evidence_files, evidence_read
from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from tests.mcp_harness import make_context
from tests.test_adhoc_worker import ARTIFACT_ID, CASE_ID, HOST_ID, _run
from tests.test_dump_worker import _case, _dumped, _fake_dump_vol
from tests.test_vadinfo_dump import ADDRESS, END, NAME, NO_FILE, REGION_BYTES, START, VADINFO, VADINFO_HEADER, _row

if TYPE_CHECKING:
    from pathlib import Path

HEX = "volatility3.framework.renderers.format_hints.Hex"
STR = "builtins.str"
INT = "builtins.int"

DUMPFILES = "windows.dumpfiles.DumpFiles"
PEDUMP = "windows.pedump.PEDump"
MEMMAP = "windows.memmap.Memmap"

DUMPFILES_HEADER = {
    "columns": [
        {"name": "Cache", "type": STR},
        {"name": "FileObject", "type": HEX},
        {"name": "FileName", "type": STR},
        {"name": "Result", "type": STR},
    ]
}
PEDUMP_HEADER = {"columns": [{"name": "PID", "type": INT}, {"name": "Process", "type": STR}, {"name": "File output", "type": STR}]}
MEMMAP_HEADER = {
    "columns": [
        {"name": "Virtual", "type": HEX},
        {"name": "Physical", "type": HEX},
        {"name": "Size", "type": HEX},
        {"name": "Offset in File", "type": HEX},
        {"name": "File output", "type": STR},
    ]
}

UPDATE = "file.0xfa8001234560.0xfa80056789a0.DataSectionObject.update.ps1.dat"
FAILED = "Error dumping file"


def _dump(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plugin: str,
    args: dict[str, Any],
    header: dict[str, Any],
    rows: list[list[Any]],
    files: dict[str, int],
    *,
    basis: list[dict[str, Any]] | None = None,
    fill: str = "x",
) -> Path:
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"header": header, "rows": rows, "files": files, "fill": fill})
    with accept_lock(case_dir):
        create_job(
            case_dir,
            operation_id="op-1",
            host_id=HOST_ID,
            artifact_id=ARTIFACT_ID,
            operation="adhoc_derivation",
            tool=plugin,
            args=args,
            basis=basis,
            max_bytes=100_000,
            now=datetime.now(UTC),
        )
    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED
    return case_dir


def _list(tmp_path: Path, **arguments: Any) -> Any:  # noqa: ANN401
    context = make_context(tmp_path)
    return evidence_files.LIST_EVIDENCE_FILES_TOOL.handler(
        context, {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "derived_files-001", **arguments}
    )


def _body(tmp_path: Path, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401
    return json.loads(_list(tmp_path, **arguments).model_dump_json())


def test_a_dumpfiles_dump_lists_each_file_with_the_row_that_named_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = {"pid": 4321, "filter": r"\.ps1$"}
    rows = [
        ["DataSectionObject", 0xFA8001234560, "update.ps1", UPDATE],
        ["ImageSectionObject", 0xFA80056789A0, "calc.exe", FAILED],
    ]
    _dump(tmp_path, monkeypatch, DUMPFILES, args, DUMPFILES_HEADER, rows, {UPDATE: 40})

    body = _body(tmp_path)

    assert body["content_trust"] == "untrusted_evidence"
    assert [item["path"] for item in body["items"]] == [UPDATE]
    assert body["items"][0]["dump"] == {"file_name": "update.ps1", "file_object": "0x0000fa8001234560", "cache": "DataSectionObject"}
    assert body["dump"] == {"source_artifact_id": ARTIFACT_ID, "operation_id": "op-1", "tool": DUMPFILES, "args": args, "basis": []}
    assert body["extraction"] is None
    assert body["filesystem_metadata"] is None
    assert body["warnings"] == []


def test_a_dump_requested_with_a_basis_keeps_it_in_the_definition_and_lists_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-004: the registered definition's derived_from carries the basis and list_evidence_files returns it as dump.basis."""
    basis = [{"operation_id": "op-seen", "row": 12}, {"operation_id": "op-seen", "row": 0}]
    rows = [["DataSectionObject", 0xFA8001234560, "update.ps1", UPDATE]]
    case_dir = _dump(tmp_path, monkeypatch, DUMPFILES, {"pid": 1}, DUMPFILES_HEADER, rows, {UPDATE: 40}, basis=basis)

    manifest = load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)
    (entry,) = [artifact for host in manifest.hosts for artifact in host.artifacts if artifact.artifact_id == "derived_files-001"]
    assert entry.metadata["derived_from"]["basis"] == basis
    assert _body(tmp_path)["dump"]["basis"] == basis


def test_a_dump_requested_without_a_basis_has_no_basis_key_and_lists_an_empty_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-004: no basis leaves no key in derived_from, and dump.basis is an empty array."""
    rows = [["DataSectionObject", 0xFA8001234560, "update.ps1", UPDATE]]
    case_dir = _dump(tmp_path, monkeypatch, DUMPFILES, {"pid": 1}, DUMPFILES_HEADER, rows, {UPDATE: 40})

    manifest = load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)
    (entry,) = [artifact for host in manifest.hosts for artifact in host.artifacts if artifact.artifact_id == "derived_files-001"]
    assert "basis" not in entry.metadata["derived_from"]
    assert _body(tmp_path)["dump"]["basis"] == []


def test_a_pedump_dump_names_the_process_and_the_base_the_request_gave(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [[4321, "evil.exe", "PID.4321.evil.exe.0x400000.dmp"], [8, "calc.exe", FAILED]]
    _dump(tmp_path, monkeypatch, PEDUMP, {"base": 4194304, "pid": [4321, 8]}, PEDUMP_HEADER, rows, {"PID.4321.evil.exe.0x400000.dmp": 20})

    body = _body(tmp_path)

    assert body["items"][0]["dump"] == {"pid": 4321, "process_name": "evil.exe", "base": 4194304}


def test_a_kernel_module_dump_is_the_system_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [[4, "System", "PID.4.System.0xfffff80000000000.dmp"]]
    _dump(tmp_path, monkeypatch, PEDUMP, {"base": 99, "kernel_module": True}, PEDUMP_HEADER, rows, {"PID.4.System.0xfffff80000000000.dmp": 20})

    assert _body(tmp_path)["items"][0]["dump"] == {"pid": 4, "process_name": "Kernel", "base": 99}


def test_a_memmap_dump_counts_the_page_mappings_of_its_file_and_returns_no_page_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "pid.4321.dmp"
    rows = [[0x1000, 0x2000, 0x1000, 0, name], [0x2000, 0x3000, 0x1000, 0x1000, name], [0x9000, 0xA000, 0x1000, 0x2000, name]]
    _dump(tmp_path, monkeypatch, MEMMAP, {"pid": 4321}, MEMMAP_HEADER, rows, {name: 30})

    body = _body(tmp_path)

    assert body["items"][0]["dump"] == {"pid": 4321, "mapping_count": 3}
    assert "rows" not in json.dumps(body)


def test_the_dumped_file_is_read_like_any_registered_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _dump(tmp_path, monkeypatch, MEMMAP, {"pid": 4321}, MEMMAP_HEADER, [[1, 2, 3, 0, "pid.4321.dmp"]], {"pid.4321.dmp": 12})
    assert (case_dir / HOST_ID / "dumped" / ARTIFACT_ID / "derived_files-001" / "pid.4321.dmp").is_file()

    result = evidence_read.READ_EVIDENCE_FILE_TOOL.handler(
        make_context(tmp_path),
        {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "derived_files-001", "path": "pid.4321.dmp"},
    )

    assert result.content_trust == "untrusted_evidence"
    assert result.size == 12


@pytest.mark.parametrize("damage", ["garbage", "missing", "not_an_object", "rows_not_a_list"])
def test_a_manifest_that_cannot_be_read_leaves_the_listing_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    _dump(tmp_path, monkeypatch, MEMMAP, {"pid": 4321}, MEMMAP_HEADER, [[1, 2, 3, 0, "pid.4321.dmp"]], {"pid.4321.dmp": 12})
    manifest = _dumped(tmp_path / CASE_ID) / "derived_files-001.json"
    if damage == "missing":
        manifest.unlink()
    else:
        manifest.write_text({"garbage": "{not json", "not_an_object": "[1]", "rows_not_a_list": '{"rows": 5}'}[damage], encoding="utf-8")

    body = _body(tmp_path)

    assert [item["path"] for item in body["items"]] == ["pid.4321.dmp"]
    assert body["items"][0]["dump"] is None
    assert body["dump"] is None
    assert body["warnings"] == ["W_EVIDENCE_DUMP_MANIFEST_UNREADABLE"]
    assert body["extraction"] is None
    assert body["filesystem_metadata"] is None


def test_another_artifact_type_has_no_dump_keys(tmp_path: Path) -> None:
    from tests.mcp_evidence_harness import evidence_case  # noqa: PLC0415

    context, _, _ = evidence_case(tmp_path, {"a.txt": "hello"})

    body = json.loads(
        evidence_files.LIST_EVIDENCE_FILES_TOOL.handler(
            context, {"case_id": "IR-EV", "host_id": "DC01", "artifact_id": "file_collection-001"}
        ).model_dump_json()
    )

    assert "dump" not in body
    assert "dump" not in body["items"][0]


def test_a_vadinfo_dump_lists_the_region_it_wrote_with_the_manifests_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-009a: the origin of the file is the region -- process, bounds, protection, private flag and file -- and not a memmap's shape."""
    row = _row(NAME, file="\\Windows\\System32\\apphelp.dll")
    row[8] = 0
    row[6] = "PAGE_EXECUTE_WRITECOPY"
    _dump(tmp_path, monkeypatch, VADINFO, {"pid": 7, "address": ADDRESS}, VADINFO_HEADER, [row], {NAME: REGION_BYTES})

    body = _body(tmp_path)

    assert [item["path"] for item in body["items"]] == [NAME]
    assert body["items"][0]["dump"] == {
        "pid": 7,
        "process_name": "evil.exe",
        "region_start": f"0x{START:016x}",
        "region_end": f"0x{END:016x}",
        "protection": "PAGE_EXECUTE_WRITECOPY",
        "private_memory": 0,
        "file": "\\Windows\\System32\\apphelp.dll",
    }
    assert "mapping_count" not in body["items"][0]["dump"]


def test_a_vadinfo_region_with_no_file_has_a_null_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-009a: a region that maps no file gives ``file: null``, with the rest of the origin unchanged."""
    _dump(tmp_path, monkeypatch, VADINFO, {"pid": 7, "address": ADDRESS}, VADINFO_HEADER, [_row(NAME, file=NO_FILE)], {NAME: REGION_BYTES})

    origin = _body(tmp_path)["items"][0]["dump"]

    assert origin["file"] is None
    assert (origin["pid"], origin["private_memory"], origin["protection"]) == (7, 1, "PAGE_READWRITE")
