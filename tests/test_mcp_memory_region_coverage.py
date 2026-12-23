# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``list_memory_region_coverage``: the regions a report accounts for, joined from what the case stores (ADR-0257)."""

# ruff: noqa: S101

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_store

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

CASE, HOST, MEM = "IR-1", "WS01", "mem-001"
RWX = "PAGE_EXECUTE_READWRITE"


def _region(pid: int, start: int, end: int, *, protection: str = RWX, file: str | None = None, private: int = 1) -> dict[str, Any]:
    return {
        "pid": pid,
        "process": f"p{pid}.exe",
        "start_vpn": f"0x{start:016x}",
        "end_vpn": f"0x{end:016x}",
        "protection": protection,
        "private_memory": private,
        "file": file,
    }


def _job(
    case_dir: Path,
    operation_id: str,
    tool: str,
    artifact_id: str,
    args: dict[str, Any],
    rows: list[dict[str, Any]] | None = None,
    **extra: Any,  # noqa: ANN401 -- more job.json fields
) -> None:
    directory = case_dir / "adhoc" / operation_id
    directory.mkdir(parents=True)
    job = {
        "operation_id": operation_id,
        "host_id": HOST,
        "artifact_id": artifact_id,
        "tool": tool,
        "args": args,
        "finished_at": "2026-01-01T00:00:00Z",
        "result_count": len(rows or []),
        **extra,
    }
    (directory / "job.json").write_text(json.dumps(job), encoding="utf-8")
    if rows is not None:
        (directory / "result.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _dump(case_dir: Path, number: int, pid: int, start: int, end: int, *, absent: int = 0, size: int = 4096) -> str:
    derived = f"derived_files-{number:03d}"
    name = f"pid.{pid}.vad.0x{start:x}-0x{end:x}.dmp"
    base = case_dir / HOST / "dumped" / MEM
    (base / derived).mkdir(parents=True)
    (base / derived / name).write_bytes(b"\0" * size)
    manifest = {
        "tool": "memprocfs.vad_dump",
        "operation_id": f"op-dump-{number}",
        "args": {"pid": pid, "address": start},
        "rows": [{"pid": pid, "region_start": f"0x{start:016x}", "region_end": f"0x{end:016x}", "file_output": name}],
        "zero_pages": {name: 0},
        "absent_pages": {name: {"pages": absent}},
    }
    (base / f"{derived}.json").write_text(json.dumps(manifest), encoding="utf-8")
    return derived


LATER = "2999-01-01T00:00:00.000000Z"  # after any dump these tests make


def _access_log(case_dir: Path, rows: list[tuple[str, str, str, str | None]], host: str = HOST, when: str = LATER) -> None:
    """``rows`` are ``(artifact_id, relative_path, event_type, byte_range)``; only the columns the tool reads are made."""
    with closing(sqlite3.connect(case_dir / "access_log.sqlite")) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS access_entries (result_status TEXT, host_id TEXT, artifact_id TEXT, relative_path TEXT, event_type TEXT, byte_range TEXT, timestamp TEXT)"
        )
        connection.executemany("INSERT INTO access_entries VALUES ('success', ?, ?, ?, ?, ?, ?)", [(host, *row, when) for row in rows])
        connection.commit()


@pytest.fixture
def case_dir(tmp_path: Path) -> Path:
    cases = tmp_path / "cases"
    host = host_entry(HOST, artifacts=((MEM, "memory_dir"), *((f"derived_files-{n:03d}", "derived_files") for n in range(1, 5))))
    for artifact in host["artifacts"][1:]:
        number = int(artifact["artifact_id"].rsplit("-", 1)[1])
        artifact["metadata"] = {
            "derived_from": {"artifact_id": "mem-002" if number == 4 else MEM, "operation_id": f"op-dump-{number}", "tool": "memprocfs.vad_dump"}
        }
    directory = write_case(cases, CASE, hosts=[host])
    write_store(
        directory,
        HOST,
        MEM,
        "vol_windows_vadinfo",
        [
            _region(10, 0x10000, 0x10FFF),  # unbacked, executable, dumped whole
            _region(10, 0x20000, 0x20FFF, protection="PAGE_EXECUTE_WRITECOPY", file="\\x.dll", private=0),  # backed: not a region to account for
            _region(10, 0x30000, 0x3FFFF, protection="PAGE_READWRITE"),  # holds a file-less header row
            _region(10, 0x40000, 0x40FFF),  # unbacked, executable, never dumped
            _region(11, 0x50000, 0x50FFF),
        ],
    )
    _job(
        directory,
        "op-pe-vol",
        "pe_headers.PEHeaders",
        MEM,
        {"pid": [10]},
        [
            {"pid": 10, "file": None, "header_address": "0x0000000000030000", "header_offset": 0, "region_start": "0x0000000000030000"},
            {"pid": 10, "file": "\\x.dll", "header_address": "0x0000000000020000", "header_offset": 0},
        ],
        coverage={"processes": [{"pid": 10, "mapped": True}]},
    )
    _job(
        directory,
        "op-pe-mpfs",
        "memprocfs.pe_headers",
        MEM,
        {"pid": [10]},
        [{"pid": 10, "vad_type": "private", "header_address": "0x0000000000030000", "header_offset": 0}],
        coverage={"processes": [{"pid": 10, "mapped": True}]},
    )
    return directory


@pytest.fixture
def context(case_dir: Path) -> McpContext:
    return make_context(case_dir.parent)


def _call(context: McpContext, **extra: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return ok(context, "list_memory_region_coverage", {"case_id": CASE, "host_id": HOST, "artifact_id": MEM, "pid": [10, 11], **extra})


def test_the_regions_are_the_unbacked_executable_regions_and_the_regions_with_a_file_less_header_row(context: McpContext) -> None:
    result = _call(context)

    assert [(c["region_id"], c["basis"]) for c in result["regions"]] == [
        (f"{MEM}:10:0x10000", ["unbacked_executable"]),
        (f"{MEM}:10:0x30000", ["image_header"]),
        (f"{MEM}:10:0x40000", ["unbacked_executable"]),
        (f"{MEM}:11:0x50000", ["unbacked_executable"]),
    ]


def test_the_two_denominators_count_a_header_row_once_however_many_analyzers_found_it(context: McpContext) -> None:
    summary = _call(context)["summary"]

    assert summary["image_candidates"] == {"rows": 1, "regions": 1, "rows_without_a_region": 0}
    assert summary["regions_without_image_header"] == 3
    assert summary["pids_without_header_job"] == [11]


def test_a_dump_gives_the_state_and_what_was_read(case_dir: Path, context: McpContext) -> None:
    whole = _dump(case_dir, 1, 10, 0x10000, 0x10FFF)
    _dump(case_dir, 2, 10, 0x30000, 0x3FFFF, absent=3, size=65536)
    name = "pid.10.vad.0x10000-0x10fff.dmp"
    _access_log(
        case_dir, [(whole, name, "evidence_read", "0+512"), (whole, name, "evidence_read", "256+512"), (whole, name, "evidence_search", None)]
    )
    _job(case_dir, "op-yara", "yara_x.scan", whole, {})

    by_id = {c["region_id"]: c for c in _call(context)["regions"]}

    first = by_id[f"{MEM}:10:0x10000"]
    assert first["state"] == "dumped"
    assert first["dumps"][0]["derived_artifact_id"] == whole
    assert first["reads"] == {whole: {"reads": 2, "searches": 1, "bytes_read": 768, "artifact_searches_without_path": 0}}
    assert [analysis["tool"] for analysis in first["analyses"]] == ["yara_x.scan"]
    assert by_id[f"{MEM}:10:0x30000"]["state"] == "dumped_partial"
    assert by_id[f"{MEM}:10:0x40000"]["state"] == "not_dumped"
    assert by_id[f"{MEM}:10:0x40000"]["reads"] == {}


def test_reads_are_unknown_without_an_access_log(case_dir: Path, context: McpContext) -> None:
    _dump(case_dir, 1, 10, 0x10000, 0x10FFF)

    result = _call(context)

    assert result["summary"]["reads_known"] is False
    assert result["regions"][0]["reads"] is None


def test_a_scan_of_the_process_is_listed_on_each_of_its_candidates(case_dir: Path, context: McpContext) -> None:
    _job(case_dir, "op-scan", "memprocfs.yara", MEM, {"pid": 10, "rules": "rule r { condition: false }"})

    by_id = {c["region_id"]: c for c in _call(context)["regions"]}

    assert [scan["operation_id"] for scan in by_id[f"{MEM}:10:0x10000"]["process_scans"]] == ["op-scan"]
    assert by_id[f"{MEM}:11:0x50000"]["process_scans"] == []


def test_report_references_are_checked_for_unknown_duplicate_and_missing(context: McpContext) -> None:
    refs = [f"{MEM}:10:0x10000", "10:0x10010", "10:0x30000", "99:0x1", "nonsense"]

    check = _call(context, report_refs=refs)["references"]

    assert check["checked"] == 5
    assert check["unknown"] == ["99:0x1", "nonsense"]
    assert check["duplicate"] == [{"region_id": f"{MEM}:10:0x10000", "references": [f"{MEM}:10:0x10000", "10:0x10010"]}]
    assert check["missing"] == [f"{MEM}:10:0x40000", f"{MEM}:11:0x50000"]


def test_no_references_means_no_check(context: McpContext) -> None:
    assert _call(context)["references"] is None


def test_a_memory_image_without_a_stored_vadinfo_is_not_an_empty_list(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, CASE, hosts=[host_entry(HOST, artifacts=((MEM, "memory_dir"),))])

    failure = error(make_context(cases), "list_memory_region_coverage", {"case_id": CASE, "host_id": HOST, "artifact_id": MEM, "pid": [10]})

    assert failure["error_code"] == "E_ADHOC_MEMORY_NOT_ANALYZED"


@pytest.mark.parametrize("pid", [[], list(range(17))])
def test_the_process_ids_are_bounded(context: McpContext, pid: list[Any]) -> None:
    failure = error(context, "list_memory_region_coverage", {"case_id": CASE, "host_id": HOST, "artifact_id": MEM, "pid": pid})

    assert failure["error_code"] == "E_QUERY_INVALID_PARAM"


def test_a_pagefile_backed_memprocfs_row_counts_as_a_file_less_header_row(case_dir: Path, context: McpContext) -> None:
    _job(
        case_dir,
        "op-pf",
        "memprocfs.pe_headers",
        MEM,
        {"pid": [11]},
        [{"pid": 11, "vad_type": "Pf", "header_address": "0x0000000000050000", "header_offset": 0}],
    )

    by_id = {c["region_id"]: c for c in _call(context)["regions"]}

    assert "image_header" in by_id[f"{MEM}:11:0x50000"]["basis"]


def test_a_header_row_in_no_stored_region_is_counted_and_warned_about(case_dir: Path, context: McpContext) -> None:
    _job(
        case_dir, "op-stray", "memprocfs.pe_headers", MEM, {"pid": [11]}, [{"pid": 11, "vad_type": "private", "header_address": "0x0000000000990000"}]
    )

    result = _call(context)

    assert result["summary"]["image_candidates"]["rows_without_a_region"] == 1
    assert "W_MEMORY_REGION_COVERAGE_HEADER_SURVEY_INCOMPLETE" in result["warnings"]


def test_a_header_job_with_no_result_covers_no_process(case_dir: Path, context: McpContext) -> None:
    _job(case_dir, "op-failed", "pe_headers.PEHeaders", MEM, {"pid": [11]})
    job = case_dir / "adhoc" / "op-failed" / "job.json"
    body = json.loads(job.read_text())
    body.pop("result_count")
    job.write_text(json.dumps(body))

    result = _call(context)

    assert result["summary"]["pids_without_header_job"] == [11]
    assert result["summary"]["header_jobs_incomplete"] == [
        {"operation_id": "op-failed", "tool": "pe_headers.PEHeaders", "reason": "no_usable_result", "pids": [11]}
    ]
    assert "W_MEMORY_REGION_COVERAGE_HEADER_SURVEY_INCOMPLETE" in result["warnings"]


def test_a_truncated_header_result_is_read_but_reported_incomplete(case_dir: Path, context: McpContext) -> None:
    job = case_dir / "adhoc" / "op-pe-vol" / "job.json"
    body = json.loads(job.read_text())
    body["truncated"] = True
    job.write_text(json.dumps(body))

    summary = _call(context)["summary"]

    assert summary["image_candidates"]["rows"] == 1
    assert [entry["reason"] for entry in summary["header_jobs_incomplete"]] == ["truncated"]


def test_reads_are_scoped_by_host_and_by_the_file(case_dir: Path, context: McpContext) -> None:
    whole = _dump(case_dir, 1, 10, 0x10000, 0x10FFF)
    name = "pid.10.vad.0x10000-0x10fff.dmp"
    _access_log(case_dir, [(whole, name, "evidence_read", "0+100")])
    _access_log(case_dir, [(whole, name, "evidence_read", "0+9999"), (whole, "other.dmp", "evidence_read", "0+50")], host="OTHER")
    _access_log(case_dir, [(whole, name, "evidence_read", "200+10")])
    with closing(sqlite3.connect(case_dir / "access_log.sqlite")) as connection:
        connection.execute("INSERT INTO access_entries VALUES ('success', ?, ?, NULL, 'evidence_search', NULL, ?)", (HOST, whole, LATER))
        connection.commit()

    first = _call(context)["regions"][0]

    assert first["reads"] == {whole: {"reads": 2, "searches": 0, "bytes_read": 110, "artifact_searches_without_path": 1}}


def test_a_dump_whose_file_is_gone_or_whose_page_count_is_unknown_is_not_called_dumped(case_dir: Path, context: McpContext) -> None:
    gone = _dump(case_dir, 1, 10, 0x10000, 0x10FFF)
    (case_dir / HOST / "dumped" / MEM / gone / "pid.10.vad.0x10000-0x10fff.dmp").unlink()
    unknown = _dump(case_dir, 2, 10, 0x30000, 0x3FFFF)
    manifest = case_dir / HOST / "dumped" / MEM / f"{unknown}.json"
    body = json.loads(manifest.read_text())
    body["absent_pages"] = {}
    manifest.write_text(json.dumps(body))

    by_id = {c["region_id"]: c for c in _call(context)["regions"]}

    assert by_id[f"{MEM}:10:0x10000"]["state"] == "dump_not_materialized"
    assert by_id[f"{MEM}:10:0x30000"]["state"] == "dumped_unknown_coverage"


def test_another_artifacts_region_id_names_nothing_here(context: McpContext) -> None:
    check = _call(context, report_refs=["other-mem:10:0x10000", f"{MEM}:10:0x10000:extra"])["references"]

    assert check["unknown"] == ["other-mem:10:0x10000", f"{MEM}:10:0x10000:extra"]


def test_a_cap_limits_the_list_not_the_denominators_or_the_check(context: McpContext, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.mcp import memory_region_coverage  # noqa: PLC0415

    monkeypatch.setattr(memory_region_coverage, "MAX_REGIONS", 2)

    result = _call(context, report_refs=[f"{MEM}:11:0x50000"])

    assert len(result["regions"]) == 2
    assert result["summary"]["regions"] == 4
    assert result["summary"]["regions_returned"] == 2
    assert result["references"]["unknown"] == []
    assert result["references"]["missing"] == [f"{MEM}:10:0x10000", f"{MEM}:10:0x30000", f"{MEM}:10:0x40000"]
    assert "W_MEMORY_REGION_COVERAGE_TRUNCATED" in result["warnings"]


def test_a_failed_job_with_a_saved_row_covers_nothing(case_dir: Path, context: McpContext) -> None:
    row = {"pid": 11, "file": None, "header_address": "0x0000000000050000"}
    _job(
        case_dir,
        "op-timeout",
        "pe_headers.PEHeaders",
        MEM,
        {"pid": [11]},
        [row],
        error_code="E_ADHOC_TIMEOUT",
        coverage={"processes": [{"pid": 11, "mapped": True}]},
    )

    summary = _call(context)["summary"]

    assert summary["pids_without_header_job"] == [11]
    assert summary["header_jobs_incomplete"][0]["reason"] == "no_usable_result"


def test_a_result_with_a_line_that_is_not_json_is_not_taken_whole(case_dir: Path, context: McpContext) -> None:
    row = {"pid": 11, "file": None, "header_address": "0x0000000000050000"}
    _job(case_dir, "op-torn", "pe_headers.PEHeaders", MEM, {"pid": [11]}, [row], coverage={"processes": [{"pid": 11, "mapped": True}]})
    with (case_dir / "adhoc" / "op-torn" / "result.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("{not json\n")

    assert _call(context)["summary"]["pids_without_header_job"] == [11]


def test_a_truncated_job_credits_no_process_and_names_the_ones_it_touches(case_dir: Path, context: McpContext) -> None:
    row = {"pid": 10, "vad_type": "private", "header_address": "0x0000000000030000"}
    coverage = {"processes": [{"pid": 10, "mapped": True}, {"pid": 11, "mapped": True}]}
    _job(case_dir, "op-cut", "memprocfs.pe_headers", MEM, {"pid": [10, 11]}, [row], truncated=True, coverage=coverage)
    other = case_dir / "adhoc" / "op-pe-vol" / "job.json"
    body = json.loads(other.read_text())
    body["args"] = {"pid": [99]}
    other.write_text(json.dumps(body))

    summary = _call(context)["summary"]

    assert 11 in summary["pids_without_header_job"]
    cut = [entry for entry in summary["header_jobs_incomplete"] if entry["operation_id"] == "op-cut"]
    assert cut == [{"operation_id": "op-cut", "tool": "memprocfs.pe_headers", "reason": "truncated", "pids": [10, 11]}]
    assert all(entry["operation_id"] != "op-pe-vol" for entry in summary["header_jobs_incomplete"])


def test_a_sidecar_the_case_does_not_register_is_not_a_dump(case_dir: Path, context: McpContext) -> None:
    _dump(case_dir, 9, 10, 0x10000, 0x10FFF)  # derived_files-009 is not registered in case.yaml

    assert _call(context)["regions"][0]["state"] == "not_dumped"


def test_reads_made_before_the_dump_was_written_are_not_its_reads(case_dir: Path, context: McpContext) -> None:
    whole = _dump(case_dir, 1, 10, 0x10000, 0x10FFF)
    _access_log(case_dir, [(whole, "pid.10.vad.0x10000-0x10fff.dmp", "evidence_read", "0+4096")], when="2000-01-01T00:00:00.000000Z")

    assert _call(context)["regions"][0]["reads"] == {whole: {"reads": 0, "searches": 0, "bytes_read": 0, "artifact_searches_without_path": 0}}


def test_a_sidecar_registered_for_another_memory_image_is_not_this_images_dump(case_dir: Path, context: McpContext) -> None:
    _dump(case_dir, 4, 10, 0x10000, 0x10FFF)  # derived_files-004 is registered as a dump of mem-002

    assert _call(context)["regions"][0]["state"] == "not_dumped"


def test_a_sidecar_of_another_operation_than_the_registered_one_is_not_the_dump(case_dir: Path, context: McpContext) -> None:
    whole = _dump(case_dir, 1, 10, 0x10000, 0x10FFF)
    sidecar = case_dir / HOST / "dumped" / MEM / f"{whole}.json"
    body = json.loads(sidecar.read_text())
    body["operation_id"] = "op-someone-else"
    sidecar.write_text(json.dumps(body))

    assert _call(context)["regions"][0]["state"] == "not_dumped"


@pytest.mark.parametrize(
    ("registered", "when", "counted"),
    [
        ("2026-01-01T06:00:00.100000Z", "2026-01-01T06:00:00Z", 0),  # before the registration, although it sorts after as text
        ("2026-01-01T06:00:00Z", "2026-01-01T06:00:00.100000Z", 1),
    ],
)
def test_the_generation_bound_compares_moments_not_text(case_dir: Path, context: McpContext, registered: str, when: str, counted: int) -> None:
    import yaml  # noqa: PLC0415

    whole = _dump(case_dir, 1, 10, 0x10000, 0x10FFF)
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text())
    for artifact in manifest["hosts"][0]["artifacts"]:
        if artifact["artifact_id"] == whole:
            artifact["registered_at"] = registered
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest))
    _access_log(case_dir, [(whole, "pid.10.vad.0x10000-0x10fff.dmp", "evidence_read", "0+10")], when=when)
    with closing(sqlite3.connect(case_dir / "access_log.sqlite")) as connection:
        connection.execute("INSERT INTO access_entries VALUES ('success', ?, ?, NULL, 'evidence_search', NULL, ?)", (HOST, whole, when))
        connection.commit()

    reads = _call(context)["regions"][0]["reads"][whole]

    assert (reads["reads"], reads["artifact_searches_without_path"]) == (counted, counted)
