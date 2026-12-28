# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``evtx_dump.records`` (docs/mcp/06-evidence-access.md「Windowsイベントログ」「ディレクトリの入力」「結果の網羅性」, ADR-0185, docs/design/14-quality-and-ops.md 14.59).

MFR-001 to MFR-007 and MFR-015 to MFR-024 for the EVTX tool. The chunk scan reads synthetic ``.evtx`` files built here (a file header and 64 KiB
chunks whose headers state the numbers under test); the worker runs for real against an executable Python stub in place of ``evtx_dump`` that prints the
records of a plan, so a lost page is a plan that prints fewer records than the chunk header states.
"""

from __future__ import annotations

import json
import os
import struct
import sys
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from atoami.core.adhoc_jobs import job_dir, read_job, result_jsonl_path
from atoami.mcp import adhoc_memory, adhoc_result, adhoc_tools
from atoami.runners.files import directory_input, evtx, file_job
from atoami.runners.memory.adhoc import AdhocJobFailure
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case, give_table
from tests.test_file_jobs import (
    _fast_start_watch,  # noqa: F401 -- an autouse fixture the module's tests rely on
    _finish_record,
    _with_tools,
)
from tests.test_mcp_adhoc_memory import _failure, _spawn_with

ARTIFACT_ID = "file_collection-001"
UNSET = 2**64 - 1
CHUNK = 65536


# --- synthetic files ----------------------------------------------------------------------------------------------------------


@dataclass
class Chunk:
    """One 64 KiB position: ``signed`` states the ranges under test; ``empty`` is zeros; ``damaged`` has data and no signature."""

    kind: str = "signed"
    numbers: tuple[int, int] = (1, 1)
    #: ``None`` states the identifiers equal to the numbers.
    identifiers: tuple[int, int] | None = None
    #: How many bytes of the position the file keeps (``None`` for all of it): a cut file ends inside a chunk.
    keep: int | None = None


def _chunk_bytes(chunk: Chunk) -> bytes:
    if chunk.kind == "empty":
        data = bytes(CHUNK)
    elif chunk.kind == "damaged":
        data = b"JUNKJUNK" + b"\x01" * (CHUNK - 8)
    elif chunk.kind == "no_records":
        # What a healthy empty log holds: a signature, numbers (1, unset), identifiers unset, no last record, free space at 512.
        head = b"ElfChnk\x00" + struct.pack("<QQQQ", 1, UNSET, UNSET, UNSET) + struct.pack("<IIII", 128, 0, 512, 0)
        data = head + bytes(CHUNK - len(head))
    else:
        identifiers = chunk.identifiers or chunk.numbers
        head = b"ElfChnk\x00" + struct.pack("<QQQQ", *chunk.numbers, *identifiers) + struct.pack("<IIII", 128, 65000, 65100, 0)
        data = head + b"\x07" * (CHUNK - len(head))
    return data if chunk.keep is None else data[: chunk.keep]


def build_evtx(chunks: list[Chunk]) -> bytes:
    """A file header (signature, then zeros) and the chunks, each as its spec states."""
    return b"ElfFile\x00" + bytes(4096 - 8) + b"".join(_chunk_bytes(chunk) for chunk in chunks)


def _event(record_id: int, **overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- values of the printed JSON
    system: dict[str, Any] = {
        "Provider": {"#attributes": {"Name": "Microsoft-Windows-Security-Auditing", "Guid": "X"}},
        "EventID": 4624,
        "Version": 0,
        "Level": 0,
        "Task": 12544,
        "Opcode": 0,
        "Keywords": "0x8020000000000000",
        "TimeCreated": {"#attributes": {"SystemTime": "2020-09-18T05:47:09.769675Z"}},
        "EventRecordID": record_id,
        "Correlation": None,
        "Execution": {"#attributes": {"ProcessID": 640, "ThreadID": 700}},
        "Channel": "Security",
        "Computer": "DESKTOP-1",
        "Security": {"#attributes": {"UserID": "S-1-5-18"}},
    }
    system.update(overrides.pop("system", {}))
    event: dict[str, Any] = {
        "Event": {"#attributes": {"xmlns": "x"}, "System": system, "EventData": {"TargetUserName": "alice", "ProcessId": "0x1f4"}}
    }
    event["Event"].update(overrides)
    return event


def _events(ids: list[int]) -> list[dict[str, Any]]:
    return [_event(record_id) for record_id in ids]


# The stub: ``--version`` answers like evtx_dump; a run records its argv and working directory, then prints what the plan keeps for the file.
_FAKE_EVTX = """
import json, os, sys, time

plan = json.loads(open(os.environ["FAKE_EVTX_PLAN"], encoding="utf-8").read())
args = sys.argv[1:]
if args[:1] == ["--version"]:
    if plan.get("version_fails"):
        sys.stderr.write("version failed\\n")
        raise SystemExit(7)
    print("EVTX Parser 9.9.9")
    raise SystemExit(0)
with open(plan["runs"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": sys.argv, "cwd": os.getcwd(), "dir_listing": sorted(os.listdir("."))}) + "\\n")
name = os.path.basename(args[-1])
file_plan = plan["files"].get(name, plan["files"].get("*", {}))
for line in file_plan.get("lines", []):
    if not isinstance(line, str):
        # As ``evtx_dump -o json --no-indent``: the header number (here EventRecordID, as in a log nobody exported) before the record.
        number = ((line.get("Event") or {}).get("System") or {}).get("EventRecordID") if isinstance(line, dict) else None
        if isinstance(number, int):
            print(f"Record {number}")
    print(line if isinstance(line, str) else json.dumps(line))
    sys.stdout.flush()
for text in file_plan.get("stderr", []):
    sys.stderr.write(text + "\\n")
if file_plan.get("hang"):
    time.sleep(file_plan["hang"])
with open(plan["runs"] + ".done", "a", encoding="utf-8") as handle:
    handle.write(name + "\\n")
raise SystemExit(file_plan.get("exit_code", 0))
"""


def _fake_evtx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, dict[str, Any]], *, version_fails: bool = False
) -> tuple[Path, Path]:
    runs = tmp_path / "evtx-runs.jsonl"
    script = tmp_path / "fake-evtx.py"
    script.write_text(f"#!{sys.executable}\n{_FAKE_EVTX}", encoding="utf-8")
    plan = tmp_path / "evtx-plan.json"
    plan.write_text(json.dumps({"runs": str(runs), "files": files, "version_fails": version_fails}), encoding="utf-8")
    monkeypatch.setenv("FAKE_EVTX_PLAN", str(plan))
    if os.name == "nt":
        launcher = tmp_path / "fake-evtx.bat"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "%~dpn0.py" %*\r\n', encoding="utf-8")
        return launcher, runs
    script.chmod(0o755)
    return script, runs


def _runs(runs: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in runs.read_text(encoding="utf-8").splitlines()] if runs.exists() else []


def _arguments(path: str | None = "A.evtx", **overrides: object) -> dict[str, Any]:
    arguments: dict[str, Any] = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT_ID, "tool": evtx.TOOL}
    if path is not None:
        arguments["path"] = path
    arguments.update(overrides)
    return arguments


def _accept_and_run(  # noqa: PLR0913 -- the files, the stub's plan, the request, and the worker's bounds
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, bytes],
    plan: dict[str, dict[str, Any]],
    *,
    path: str | None = "A.evtx",
    timeout_seconds: float = 30.0,
    max_rows: int = 1000,
    version_fails: bool = False,
) -> tuple[Any, Path, str, Any, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    executable, runs = _fake_evtx(tmp_path, monkeypatch, plan, version_fails=version_fails)
    context, case_dir, root = evidence_case(tmp_path, files)
    give_table(case_dir, root)
    context = _with_tools(context, tmp_path, {"evtx_dump": str(executable)})
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(path)).operation_id
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=timeout_seconds,
        max_rows=max_rows,
    )
    return context, case_dir, operation_id, end, runs


def _result(context: Any, operation_id: str) -> dict[str, Any]:  # noqa: ANN401 -- the tool's context
    return adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump(mode="json")


def _rows(case_dir: Path, operation_id: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in result_jsonl_path(case_dir, operation_id).read_text(encoding="utf-8").splitlines()]


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, bytes],
    plan: dict[str, dict[str, Any]],
    **options: Any,  # noqa: ANN401
) -> tuple[dict[str, Any], list[dict[str, Any]], Path]:
    context, case_dir, operation_id, end, runs = _accept_and_run(tmp_path, monkeypatch, files, plan, **options)
    assert end.end is AdhocJobEnd.COMPLETED, end
    return _result(context, operation_id), _rows(case_dir, operation_id), runs


def _file_entry(result: dict[str, Any], index: int = 0) -> dict[str, Any]:
    return result["coverage"]["files"][index]


# --- MFR-001, MFR-002: the catalog and the switch ---------------------------------------------------------------------------


def test_the_tool_is_declared_for_a_directory_input_and_runs_evtx_dump() -> None:
    from atoami.mcp.adhoc_catalog import ANALYSIS, InputUnit, declaration  # noqa: PLC0415

    declared = declaration(ANALYSIS, evtx.TOOL)
    assert declared is not None
    assert declared.input_unit is InputUnit.FILE
    assert declared.reads_directories
    assert declared.runs_program
    assert declared.external_tool == "evtx_dump"
    assert declared.columns[0] == ("source_file", "text")
    assert declared.columns == evtx.COLUMNS
    assert declared.config_section == "evtx"


def test_the_tool_follows_mcp_adhoc_evtx_and_tools_evtx_dump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _case_dir, root = evidence_case(tmp_path, {"A.evtx": build_evtx([Chunk()])})
    give_table(_case_dir, root)
    _spawn_with(monkeypatch, "idle")
    context.mcp_config.mcp.adhoc.files.max_concurrent = 20
    on = _with_tools(context, tmp_path, {"evtx_dump": "/tools/evtx_dump"})
    assert adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(on, _arguments()).operation_id
    item = adhoc_tools.LIST_ADHOC_TOOLS_TOOL.handler(on, {"tool": evtx.TOOL}).items[0]
    assert (item.available, item.input) == (True, "file_or_directory")

    off = replace(on, mcp_config=on.mcp_config.model_copy(deep=True))
    off.mcp_config.mcp.adhoc.evtx.enabled = False
    assert _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(off, _arguments())).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert adhoc_tools.LIST_ADHOC_TOOLS_TOOL.handler(off, {"tool": evtx.TOOL}).items[0].unavailable_reason == "disabled"

    unset = _with_tools(on, tmp_path, {"hayabusa": "/tools/hayabusa"})
    assert _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(unset, _arguments())).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert adhoc_tools.LIST_ADHOC_TOOLS_TOOL.handler(unset, {"tool": evtx.TOOL}).items[0].unavailable_reason == "tool_not_configured"


# --- MFR-003: the rows --------------------------------------------------------------------------------------------------------


def test_a_record_is_one_row_with_the_values_where_evtx_dump_prints_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-003: attributes come from ``#attributes``, a ``Qualifiers`` EventID from ``#text``, EventData and UserData as JSON text, a missing element as a missing value."""
    events = [
        _event(1),
        _event(2, system={"EventID": {"#attributes": {"Qualifiers": 16384}, "#text": 7036}}),
        _event(3, system={"Execution": None, "Security": None}, UserData={"LogFileCleared": {"SubjectUserName": "bob"}}, EventData=None),
        _event(4, EventData=None),
    ]
    plan = {"*": {"lines": events}}
    result, rows, runs = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 4))])}, plan)
    assert [row["record_id"] for row in rows] == [1, 2, 3, 4]
    first = rows[0]
    assert first["source_file"] == "A.evtx"
    assert (first["timestamp"], first["channel"], first["event_id"], first["provider"], first["computer"]) == (
        "2020-09-18T05:47:09.769675Z",
        "Security",
        4624,
        "Microsoft-Windows-Security-Auditing",
        "DESKTOP-1",
    )
    assert (first["event_level"], first["system_process_id"], first["system_thread_id"], first["user_id"]) == (0, 640, 700, "S-1-5-18")
    assert json.loads(first["event_data"]) == {"TargetUserName": "alice", "ProcessId": "0x1f4"}
    assert first["user_data"] is None
    assert rows[1]["event_id"] == 7036
    assert (rows[2]["system_process_id"], rows[2]["system_thread_id"], rows[2]["user_id"]) == (None, None, None)
    assert json.loads(rows[2]["user_data"]) == {"LogFileCleared": {"SubjectUserName": "bob"}}
    assert rows[3]["event_data"] is None
    assert "level" not in first
    assert "%%" not in json.dumps(rows)
    assert result["tool"]["name"] == "evtx_dump"
    assert result["tool"]["version"] == "9.9.9"
    assert len(_runs(runs)) == 1


def test_the_run_is_one_argv_in_the_job_directory_and_no_output_file_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-015: ``evtx_dump -o json --no-indent <file>``; nothing of the output stays in the job directory but ``result.jsonl``."""
    context, case_dir, operation_id, end, runs = _accept_and_run(
        tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 3))])}, {"*": {"lines": _events([1, 2, 3])}}
    )
    assert end.end is AdhocJobEnd.COMPLETED
    run = _runs(runs)[-1]
    assert run["argv"][1:4] == ["-o", "json", "--no-indent"]
    assert run["argv"][4].endswith("A.evtx")
    assert Path(run["cwd"]).name == job_dir(case_dir, operation_id).name
    assert not (job_dir(case_dir, operation_id) / "output.json").exists()
    assert not (job_dir(case_dir, operation_id) / "output.jsonl").exists()
    assert context is not None


# --- MFR-004, MFR-005, MFR-017, MFR-018, MFR-019: coverage --------------------------------------------------------------------


def test_a_file_that_lost_nothing_has_nothing_missing_and_no_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = [Chunk(numbers=(1, 3)), Chunk(numbers=(4, 6)), Chunk("empty")]
    result, _rows_, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, {"*": {"lines": _events(range(1, 7))}})
    entry = _file_entry(result)
    assert entry["status"] == "readable"
    assert entry["chunks"] == {"positions": 3, "signed": 2, "without_records": 0, "empty": [2], "damaged": [], "partial": []}
    assert entry["records"] == {"reliable": True, "expected": 6, "returned": 6, "missing": 0, "unattributed": 0, "missing_is_lower_bound": True}
    assert result["warnings"] == []
    assert result["coverage"]["summary"]["with_problems"] == 0
    assert entry["rows"] == {"returned": 6, "stored": 6}
    assert entry["tool_messages"] == []


def test_a_page_lost_inside_a_chunk_is_counted_from_the_record_numbers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-005: the chunk states 100 records and ``evtx_dump`` printed 52 (nothing on standard error); the signature is fine."""
    plan = {"*": {"lines": _events(range(1, 53))}}
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 100))])}, plan)
    records = _file_entry(result)["records"]
    assert (records["expected"], records["returned"], records["missing"], records["missing_is_lower_bound"]) == (100, 52, 48, False)
    assert len(rows) == 52
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]
    assert result["coverage"]["summary"]["with_problems"] == 1


def test_a_chunk_lost_between_two_others_is_a_gap_in_the_numbers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = [Chunk(numbers=(1, 100)), Chunk("empty"), Chunk(numbers=(181, 280))]
    plan = {"*": {"lines": _events([*range(1, 101), *range(181, 281)])}}
    result, _rows_, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, plan)
    entry = _file_entry(result)
    assert (entry["records"]["expected"], entry["records"]["missing"], entry["records"]["missing_is_lower_bound"]) == (280, 80, True)
    assert entry["chunks"]["empty"] == [1]
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


def test_the_ends_of_the_numbering_are_not_counted_and_the_count_is_a_lower_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = [Chunk("empty"), Chunk(numbers=(101, 200)), Chunk("empty")]
    result, _rows_, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, {"*": {"lines": _events(range(101, 201))}})
    records = _file_entry(result)["records"]
    assert (records["expected"], records["missing"], records["missing_is_lower_bound"]) == (100, 0, True)
    assert result["warnings"] == []


def test_a_chunk_with_data_and_no_signature_is_damaged_and_empty_is_told_from_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = [Chunk(numbers=(1, 3)), Chunk("damaged"), Chunk("empty")]
    plan = {"*": {"lines": _events([1, 2, 3]), "stderr": ["Failed to parse chunk number 1", "caused by: signature"]}}
    result, _rows_, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, plan)
    entry = _file_entry(result)
    assert (entry["chunks"]["damaged"], entry["chunks"]["empty"]) == ([1], [2])
    assert entry["tool_messages"] == ["Failed to parse chunk number 1", "caused by: signature"]
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


def test_a_signed_chunk_with_no_records_is_not_a_loss_and_not_an_invalid_range(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-017: a healthy empty log (numbers 1 and unset, identifiers unset) and one that mixes it with a used chunk."""
    only, _rows_, _runs_ = _run(tmp_path / "only", monkeypatch, {"A.evtx": build_evtx([Chunk("no_records")])}, {"*": {"lines": []}})
    entry = _file_entry(only)
    assert entry["chunks"]["without_records"] == 1
    assert (entry["records"]["reliable"], entry["records"]["expected"], entry["records"]["missing"]) == (True, 0, 0)
    assert only["warnings"] == []
    mixed, _rows2, _runs2 = _run(
        tmp_path / "mixed", monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 3)), Chunk("no_records")])}, {"*": {"lines": _events([1, 2, 3])}}
    )
    records = _file_entry(mixed)["records"]
    assert (records["reliable"], records["expected"], records["missing"]) == (True, 3, 0)
    assert mixed["warnings"] == []


def test_identifiers_that_are_not_consecutive_are_no_loss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-019: numbers 1..51, identifiers 10, 20, ..., 510; the identifier range is not a count."""
    chunks = [Chunk(numbers=(1, 51), identifiers=(10, 510))]
    result, _rows_, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, {"*": {"lines": _events(range(10, 511, 10))}})
    records = _file_entry(result)["records"]
    assert (records["reliable"], records["expected"], records["returned"], records["missing"]) == (True, 51, 51, 0)
    assert result["warnings"] == []


def test_a_file_cut_inside_its_last_chunk_counts_what_the_header_states(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-018: the last used chunk is cut at 32 KiB; ``evtx_dump`` printed 216 of 278 and said nothing."""
    chunks = [Chunk(numbers=(1, 278), keep=32768)]
    result, _rows_, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, {"*": {"lines": _events(range(1, 217))}})
    entry = _file_entry(result)
    assert entry["chunks"]["partial"] == [0]
    assert (entry["records"]["expected"], entry["records"]["missing"]) == (278, 62)
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


@pytest.mark.parametrize("keep", [8, 32])
def test_a_signature_without_the_fields_that_count_the_records_gives_no_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep: int) -> None:
    chunks = [Chunk(numbers=(1, 3)), Chunk(numbers=(4, 278), keep=keep)]
    result, _rows_, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, {"*": {"lines": _events(range(1, 217))}})
    records = _file_entry(result)["records"]
    assert records["reliable"] is False
    assert records["reason"] == "tail_header_truncated"
    assert "expected" not in records
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


@pytest.mark.parametrize(
    ("chunks", "ids", "reason"),
    [
        pytest.param([Chunk(numbers=(1, 10)), Chunk(numbers=(5, 20))], range(1, 21), "ranges_overlap", id="numbers-overlap"),
        pytest.param(
            [Chunk(numbers=(1, 10), identifiers=(100, 200)), Chunk(numbers=(11, 20), identifiers=(150, 300))],
            [],
            "ranges_overlap",
            id="identifiers-overlap",
        ),
        pytest.param([Chunk(numbers=(10, 1))], [], "range_invalid", id="first-after-last"),
        pytest.param([Chunk(numbers=(1, UNSET))], [], "range_invalid", id="one-end-unset"),
        pytest.param([Chunk(numbers=(1, 3))], [1, 2, 3, 3], "returned_exceeds_expected", id="more-rows-than-the-range"),
        pytest.param([Chunk(numbers=(1, 3))], [1, 2, 99], "record_id_unattributed", id="a-row-in-no-range"),
    ],
)
def test_ranges_that_contradict_each_other_or_the_rows_give_no_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    chunks: list[Chunk],
    ids: Iterable[int],
    reason: str,
) -> None:
    """MFR-016: ``reliable: false`` with the reason, the rows kept, a warning, and ``missing`` never negative."""
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, {"*": {"lines": _events(list(ids))}})
    records = _file_entry(result)["records"]
    assert records["reliable"] is False
    assert records["reason"] == reason
    assert not {"expected", "returned", "missing"} & records.keys()
    assert len(rows) == len(list(ids))
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


def test_a_row_with_no_record_line_is_kept_and_unattributed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [_event(1), json.dumps(_event(2))]
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 2))])}, {"*": {"lines": lines}})
    assert [row["record_id"] for row in rows] == [1, 2]
    records = _file_entry(result)["records"]
    assert (records["reliable"], records["reason"], records["unattributed"]) == (False, "record_id_unattributed", 1)


@pytest.mark.parametrize(("printed", "missing"), [((1, 2, 3), 0), ((1, 3), 1)])
def test_an_exported_log_is_counted_by_its_header_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, printed: tuple[int, ...], missing: int
) -> None:
    """MFR-033: the headers number the records from 1; EventRecordID stays what it was in the source log, or is absent."""
    ids = {1: 631_001, 2: None, 3: 631_003}
    lines = [line for number in printed for line in (f"Record {number}", json.dumps(_event(0, system={"EventRecordID": ids[number]})))]
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 3))])}, {"*": {"lines": lines}})
    assert [row["record_id"] for row in rows] == [ids[number] for number in printed]
    records = _file_entry(result)["records"]
    assert (records["reliable"], records["expected"], records["returned"], records["missing"]) == (True, 3, len(printed), missing)
    assert ("W_ADHOC_INPUT_INCOMPLETE" in json.dumps(result)) == bool(missing)


# --- MFR-006: a file with no header; MFR-022: what a file's failure means ----------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(bytes(4096 + CHUNK), id="zero-header"),
        pytest.param(b"", id="empty"),
        pytest.param(b"PK\x03\x04" + bytes(10_000), id="another-format"),
    ],
)
def test_a_file_named_directly_with_no_header_fails_the_job_and_starts_no_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    _context, case_dir, operation_id, end, runs = _accept_and_run(tmp_path, monkeypatch, {"A.evtx": content}, {"*": {"lines": []}})
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_INPUT_UNPARSEABLE")
    assert not result_jsonl_path(case_dir, operation_id).exists()
    assert _runs(runs) == []
    assert "header" in (_finish_record(case_dir, operation_id)[2] or "")


def test_a_directory_keeps_a_file_with_no_header_in_the_coverage_and_reads_the_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = {"a.evtx": build_evtx([Chunk(numbers=(1, 2))]), "b.evtx": bytes(5000), "c.evtx": build_evtx([Chunk(numbers=(1, 2))])}
    plan = {"a.evtx": {"lines": _events([1, 2])}, "c.evtx": {"lines": _events([1, 2])}}
    result, rows, runs = _run(tmp_path, monkeypatch, files, plan, path=None)
    assert [row["source_file"] for row in rows] == ["a.evtx", "a.evtx", "c.evtx", "c.evtx"]
    assert [entry["source_file"] for entry in result["coverage"]["files"]] == ["b.evtx", "a.evtx", "c.evtx"]
    assert result["coverage"]["files"][0]["status"] == "unparseable"
    assert result["coverage"]["files"][0]["reason"] == "header_magic_missing"
    assert "records" not in result["coverage"]["files"][0]
    assert result["coverage"]["summary"]["unparseable"] == 1
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]
    assert len(_runs(runs)) == 2


def test_a_directory_with_no_readable_file_fails_as_unparseable_or_as_the_tool_failing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _context, case_dir, operation_id, end, _runs_ = _accept_and_run(
        tmp_path / "headers", monkeypatch, {"a.evtx": bytes(5000), "b.evtx": b""}, {"*": {"lines": []}}, path=None
    )
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_INPUT_UNPARSEABLE")
    assert not result_jsonl_path(case_dir, operation_id).exists()
    good = build_evtx([Chunk(numbers=(1, 2))])
    _c, case_dir2, operation_id2, end2, _r = _accept_and_run(
        tmp_path / "tool",
        monkeypatch,
        {"a.evtx": bytes(5000), "b.evtx": good},
        {"b.evtx": {"lines": [], "stderr": ["panic"], "exit_code": 2}},
        path=None,
    )
    assert (end2.end, end2.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert not result_jsonl_path(case_dir2, operation_id2).exists()


def test_a_tool_that_fails_on_one_file_keeps_the_rows_it_printed_and_the_next_file_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = build_evtx([Chunk(numbers=(1, 3))])
    files = {"a.evtx": good, "b.evtx": good, "c.evtx": good}
    plan = {
        "a.evtx": {"lines": _events([1, 2, 3])},
        "b.evtx": {"lines": _events([1, 2]), "stderr": ["Error: record 3 is broken"], "exit_code": 1},
        "c.evtx": {"lines": _events([1, 2, 3])},
    }
    result, rows, _runs_ = _run(tmp_path, monkeypatch, files, plan, path=None)
    assert [row["source_file"] for row in rows].count("b.evtx") == 2
    assert len(rows) == 8
    b_entry = next(entry for entry in result["coverage"]["files"] if entry["source_file"] == "b.evtx")
    assert b_entry["status"] == "tool_failed"
    assert b_entry["message"].startswith("evtx_dump exited with code 1")
    assert "record 3 is broken" in b_entry["message"]
    assert b_entry["records"] == {"reliable": False, "reason": "tool_failed", "unattributed": 0}
    assert b_entry["rows"] == {"returned": 2, "stored": 2}
    assert b_entry["tool_messages"] == ["Error: record 3 is broken"]
    assert result["coverage"]["summary"]["tool_failed"] == 1
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


def test_exit_3_is_a_partial_read_not_a_failure_the_rows_are_kept_and_the_count_says_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """evtx_dump 0.16 and later exits with 3 after writing what it could read of a damaged log (ADR-0255)."""
    good = build_evtx([Chunk(numbers=(1, 3))])
    files = {"a.evtx": good, "b.evtx": good}
    plan = {
        "a.evtx": {"lines": _events([1, 2, 3])},
        "b.evtx": {"lines": _events([1, 2]), "stderr": ["Failed to dump the next record.", "Caused by: bad chunk"], "exit_code": 3},
    }
    result, rows, _runs_ = _run(tmp_path, monkeypatch, files, plan, path=None)
    assert len(rows) == 5
    b_entry = next(entry for entry in result["coverage"]["files"] if entry["source_file"] == "b.evtx")
    assert b_entry["status"] == evtx.READABLE
    assert b_entry["records"]["missing"] == 1  # the count against the file's chunks says how many were not read
    assert b_entry["tool_exit_code"] == 3
    assert b_entry["tool_messages"] == [
        "evtx_dump exited with code 3: some records or chunks could not be read",
        "Failed to dump the next record.",
        "Caused by: bad chunk",
    ]
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


def test_exit_3_is_a_problem_even_when_the_chunk_count_shows_no_loss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = build_evtx([Chunk(numbers=(1, 3))])
    plan = {"a.evtx": {"lines": _events([1, 2, 3]), "stderr": ["Failed to dump the next record."], "exit_code": 3}}
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"a.evtx": good}, plan, path=None)
    assert len(rows) == 3
    entry = _file_entry(result)
    assert entry["status"] == evtx.READABLE
    assert entry["records"]["missing"] == 0  # no loss is invented: the estimate says all three were read
    assert entry["tool_exit_code"] == 3
    assert result["coverage"]["summary"]["with_problems"] == 1  # but the tool said it read the file only in part
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


def test_a_file_named_directly_that_the_tool_fails_on_fails_the_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = build_evtx([Chunk(numbers=(1, 3))])
    _context, case_dir, operation_id, end, _runs_ = _accept_and_run(
        tmp_path / "exit", monkeypatch, {"A.evtx": good}, {"*": {"lines": _events([1]), "stderr": ["boom"], "exit_code": 2}}
    )
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert not result_jsonl_path(case_dir, operation_id).exists()
    _context2, case_dir2, operation_id2, end2, _runs2 = _accept_and_run(
        tmp_path / "json", monkeypatch, {"A.evtx": good}, {"*": {"lines": [_event(1), "this is not json"]}}
    )
    assert (end2.end, end2.error_code) == (AdhocJobEnd.FAILED, "E_SCHEMA_MISMATCH")
    assert not result_jsonl_path(case_dir2, operation_id2).exists()


def test_a_line_that_is_not_json_in_a_directory_is_that_files_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = build_evtx([Chunk(numbers=(1, 3))])
    plan = {"a.evtx": {"lines": [_event(1), "garbage", _event(3)]}, "b.evtx": {"lines": _events([1, 2, 3])}}
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"a.evtx": good, "b.evtx": good}, plan, path=None)
    assert [row["source_file"] for row in rows] == ["a.evtx", "b.evtx", "b.evtx", "b.evtx"]
    entry = next(entry for entry in result["coverage"]["files"] if entry["source_file"] == "a.evtx")
    assert entry["status"] == "tool_failed"
    assert "not a JSON object" in entry["message"]


# --- MFR-020, MFR-023, MFR-015: the files read, and the limits --------------------------------------------------------------


def test_a_directory_reads_the_files_chosen_by_name_in_the_order_of_their_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = build_evtx([Chunk(numbers=(1, 1))])
    files = {
        "z.evtx": good,
        "sub/B.EVTX": good,
        "file.0x1.0x2.DataSectionObject.Security.evtx.dat": good,
        "y.evtx.vacb": good,
        "x.evtx.img": good,
        "z.evtx.bak": good,
        "x.pf": b"not evtx",
    }
    result, rows, runs = _run(tmp_path, monkeypatch, files, {"*": {"lines": _events([1])}}, path=None)
    assert [row["source_file"] for row in rows] == [
        "file.0x1.0x2.DataSectionObject.Security.evtx.dat",
        "sub/B.EVTX",
        "x.evtx.img",
        "y.evtx.vacb",
        "z.evtx",
    ]
    assert result["coverage"]["summary"]["not_selected"] == 2
    assert result["input"]["file_count"] == 5
    assert result["input"]["sha256"] is None
    assert len(_runs(runs)) == 5
    assert directory_input.is_selected("A.EVTX.DAT", directory_input.EVTX_EXTENSION)


def test_reading_goes_on_past_max_rows_and_the_tool_is_not_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-015, MFR-023: 278 records with ``max_rows`` 100: 100 stored, ``returned`` 278 and nothing missing, the stub finished its output."""
    chunks = [Chunk(numbers=(1, 278))]
    result, rows, runs = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, {"*": {"lines": _events(range(1, 279))}}, max_rows=100)
    assert len(rows) == 100
    assert result["truncated"] is True
    assert result["result_count"] == 100
    entry = _file_entry(result)
    assert entry["rows"] == {"returned": 278, "stored": 100}
    assert (entry["records"]["returned"], entry["records"]["missing"]) == (278, 0)
    assert result["warnings"] == []
    assert (runs.parent / (runs.name + ".done")).read_text(encoding="utf-8").splitlines() == ["A.evtx"]
    assert result["coverage"]["summary"]["stored_through"] == "A.evtx"
    assert result["coverage"]["summary"]["unstored_files"] == 1


def test_a_directory_over_max_rows_names_where_the_stored_rows_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = build_evtx([Chunk(numbers=(1, 3))])
    files = dict.fromkeys(("a.evtx", "b.evtx", "c.evtx"), good)
    result, rows, _runs_ = _run(tmp_path, monkeypatch, files, {"*": {"lines": _events([1, 2, 3])}}, path=None, max_rows=4)
    assert [row["source_file"] for row in rows] == ["a.evtx"] * 3 + ["b.evtx"]
    summary = result["coverage"]["summary"]
    assert (summary["stored_through"], summary["unstored_files"]) == ("b.evtx", 2)
    assert [entry["source_file"] for entry in result["coverage"]["files"]] == ["b.evtx", "c.evtx", "a.evtx"]


def test_the_deadline_stops_a_running_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-023: a run that goes past ``timeout_seconds`` ends as ``E_ADHOC_TIMEOUT`` and leaves nothing."""
    good = build_evtx([Chunk(numbers=(1, 1))])
    _context, case_dir, operation_id, end, _runs_ = _accept_and_run(
        tmp_path, monkeypatch, {"A.evtx": good}, {"*": {"lines": _events([1]), "hang": 60}}, timeout_seconds=3.0
    )
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert not result_jsonl_path(case_dir, operation_id).exists()


def test_stderr_lines_are_kept_up_to_one_hundred(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-007."""
    lines = [f"line {index}" for index in range(150)]
    result, _rows_, _runs_ = _run(
        tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 1))])}, {"*": {"lines": _events([1]), "stderr": lines}}
    )
    assert _file_entry(result)["tool_messages"] == lines[:100]


def test_the_job_records_the_program_and_its_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, operation_id, end, _runs_ = _accept_and_run(
        tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 1))])}, {"*": {"lines": _events([1])}}
    )
    assert end.end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, operation_id)
    assert job["tool_version"] == "9.9.9"
    assert job["coverage"]["summary"]["files"] == 1
    assert _finish_record(case_dir, operation_id)[0] == "success"
    assert context is not None


# --- what the header and the output may and may not say ---------------------------------------------------------------------


def test_a_range_no_chunk_could_hold_is_not_counted_whatever_it_claims(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A last record number of 100000 in one 64 KiB chunk would be 99,949 lost records; the range is invalid and no count is given."""
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 100_000))])}, {"*": {"lines": _events(range(1, 52))}})
    records = _file_entry(result)["records"]
    assert (records["reliable"], records["reason"]) == (False, "range_invalid")
    assert len(rows) == 51
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]
    assert evtx.MAX_RECORDS_PER_CHUNK < 100_000
    ok, _rows2, _runs2 = _run(
        tmp_path / "limit", monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, evtx.MAX_RECORDS_PER_CHUNK))])}, {"*": {"lines": []}}
    )
    assert _file_entry(ok)["records"]["missing"] == evtx.MAX_RECORDS_PER_CHUNK


@pytest.mark.parametrize("keep", [40, 47])
def test_a_header_cut_before_the_last_record_position_cannot_tell_an_empty_chunk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep: int) -> None:
    """A signed fragment of 40 to 47 bytes whose identifiers are unset is not taken for a chunk with no records."""
    result, _rows_, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk("no_records", keep=keep)])}, {"*": {"lines": []}})
    entry = _file_entry(result)
    assert entry["chunks"]["without_records"] == 0
    assert (entry["records"]["reliable"], entry["records"]["reason"]) == (False, "tail_header_truncated")
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]


@pytest.mark.parametrize("line", ["[]", '"text"', "42", "null"])
def test_a_line_that_is_json_but_no_object_is_not_a_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str) -> None:
    good = build_evtx([Chunk(numbers=(1, 1))])
    _context, case_dir, operation_id, end, _runs_ = _accept_and_run(tmp_path / "direct", monkeypatch, {"A.evtx": good}, {"*": {"lines": [line]}})
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_SCHEMA_MISMATCH")
    assert not result_jsonl_path(case_dir, operation_id).exists()
    plan = {"a.evtx": {"lines": [line]}, "b.evtx": {"lines": _events([1])}}
    result, rows, _runs2 = _run(tmp_path / "dir", monkeypatch, {"a.evtx": good, "b.evtx": good}, plan, path=None)
    assert [row["source_file"] for row in rows] == ["b.evtx"]
    assert next(entry for entry in result["coverage"]["files"] if entry["source_file"] == "a.evtx")["status"] == "tool_failed"


def test_a_value_that_cannot_be_read_is_a_missing_value_and_the_row_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [
        _event(1, system={"EventID": {"#text": True}}),
        _event(2, system={"Level": "9" * 5000, "EventID": 2**70}),
        _event(3, system={"Execution": {"#attributes": {"ProcessID": True, "ThreadID": "-5"}}}),
    ]
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 3))])}, {"*": {"lines": lines}})
    assert [row["record_id"] for row in rows] == [1, 2, 3]
    assert rows[0]["event_id"] is None
    assert (rows[1]["event_level"], rows[1]["event_id"]) == (None, None)
    assert (rows[2]["system_process_id"], rows[2]["system_thread_id"]) == (None, None)
    assert result["warnings"] == []


def test_the_scan_looks_at_the_deadline_before_each_position_and_no_tool_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file of many positions that has outlasted its deadline is not scanned to its end."""
    calls: list[int] = []

    def check() -> None:
        calls.append(1)
        if len(calls) == 3:
            code, message = "E_ADHOC_TIMEOUT", "the deadline passed during the scan"
            raise AdhocJobFailure(code, message)

    path = tmp_path / "many.evtx"
    path.write_bytes(build_evtx([Chunk("empty") for _ in range(10)]))
    with pytest.raises(AdhocJobFailure):
        evtx.scan(path, check)
    assert len(calls) == 3
    state: dict[str, float] = {"now": 0.0}

    def now() -> float:
        state["now"] += 0.001
        return state["now"]

    real_scan = evtx.scan

    def jumping(file: Path, check: Any) -> evtx.ChunkScan:  # noqa: ANN401 -- the job's own hook
        state["now"] += 10_000.0
        return real_scan(file, check)

    monkeypatch.setattr(file_job.time, "monotonic", now)
    monkeypatch.setattr(evtx, "scan", jumping)
    _c2, case_dir2, operation_id2, end2, runs2 = _accept_and_run(
        tmp_path / "late", monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 1))])}, {"*": {"lines": _events([1])}}, timeout_seconds=600
    )
    assert (end2.end, end2.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert not result_jsonl_path(case_dir2, operation_id2).exists()
    assert _runs(runs2) == []


def test_the_program_is_not_asked_for_its_version_until_a_file_is_read_with_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MFR-025: no file chosen, or every header unreadable, depends on nothing the program does."""
    nothing, rows, runs = _run(tmp_path / "none", monkeypatch, {"notes.txt": b"x"}, {"*": {"lines": []}}, path=None, version_fails=True)
    assert rows == []
    assert nothing["coverage"]["summary"]["files"] == 0
    assert nothing["tool"]["version"] is None
    assert _runs(runs) == []
    _context, _case_dir, _operation_id, end, runs2 = _accept_and_run(
        tmp_path / "headers", monkeypatch, {"a.evtx": bytes(5000)}, {"*": {"lines": []}}, path=None, version_fails=True
    )
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_INPUT_UNPARSEABLE")
    assert _runs(runs2) == []
    # A readable file does need it, and a program that cannot answer fails the job as before.
    _c, _cd, _op, failed, _r = _accept_and_run(
        tmp_path / "needed",
        monkeypatch,
        {"a.evtx": build_evtx([Chunk(numbers=(1, 1))])},
        {"*": {"lines": _events([1])}},
        path=None,
        version_fails=True,
    )
    assert failed.end is AdhocJobEnd.FAILED


def test_a_gap_no_unreadable_position_could_hold_is_not_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Three signed chunks, none lost, the last one's numbers 100,000 on: ``evtx_dump`` printed all it could, and the gap is no loss that was seen."""
    chunks = [Chunk(numbers=(1, 100)), Chunk(numbers=(101, 200)), Chunk(numbers=(100_201, 100_300))]
    plan = {"*": {"lines": _events([*range(1, 201), *range(100_201, 100_301)])}}
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"A.evtx": build_evtx(chunks)}, plan)
    records = _file_entry(result)["records"]
    assert (records["reliable"], records["reason"]) == (False, "gap_unexplained")
    assert len(rows) == 300
    assert result["warnings"] == ["W_ADHOC_INPUT_INCOMPLETE"]
    # The same numbers with one position that holds nothing: its capacity is 2709, so a gap of 80 is a loss, a gap of 3000 is not.
    lost = [Chunk(numbers=(1, 100)), Chunk("empty"), Chunk(numbers=(181, 280))]
    counted, _rows2, _runs2 = _run(
        tmp_path / "lost", monkeypatch, {"A.evtx": build_evtx(lost)}, {"*": {"lines": _events([*range(1, 101), *range(181, 281)])}}
    )
    assert _file_entry(counted)["records"]["missing"] == 80
    too_far = [Chunk(numbers=(1, 100)), Chunk("empty"), Chunk(numbers=(3101, 3200))]
    refused, _rows3, _runs3 = _run(
        tmp_path / "far", monkeypatch, {"A.evtx": build_evtx(too_far)}, {"*": {"lines": _events([*range(1, 101), *range(3101, 3201)])}}
    )
    assert _file_entry(refused)["records"]["reason"] == "gap_unexplained"


def test_a_failed_file_reports_the_unattributed_rows_it_kept_and_its_first_stderr_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = build_evtx([Chunk(numbers=(1, 3))])
    lines = ["the reason comes first"] + [f"trace {index}" for index in range(210)]
    plan = {
        "a.evtx": {"lines": [_event(1, system={"EventRecordID": None})], "stderr": lines, "exit_code": 1},
        "b.evtx": {"lines": _events([1, 2, 3])},
    }
    result, rows, _runs_ = _run(tmp_path, monkeypatch, {"a.evtx": good, "b.evtx": good}, plan, path=None)
    entry = next(entry for entry in result["coverage"]["files"] if entry["source_file"] == "a.evtx")
    assert entry["rows"] == {"returned": 1, "stored": 1}
    assert [row["record_id"] for row in rows if row["source_file"] == "a.evtx"] == [None]
    assert entry["records"] == {"reliable": False, "reason": "tool_failed", "unattributed": 1}
    assert entry["message"].startswith("evtx_dump exited with code 1: the reason comes first; trace 0")
    assert entry["tool_messages"][0] == "the reason comes first"
    direct_ctx, case_dir, operation_id, end, _r = _accept_and_run(
        tmp_path / "direct", monkeypatch, {"A.evtx": good}, {"*": {"lines": [], "stderr": lines, "exit_code": 1}}
    )
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert "the reason comes first" in (_finish_record(case_dir, operation_id)[2] or "")
    assert direct_ctx is not None


# --- QVC-010: a long value of a real file-job result ----------------------------------------------------------------------------


def test_a_long_event_data_is_cut_and_read_again_in_pieces_through_get_adhoc_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """QVC-010 (ADR-0192): ``event_data`` is JSON text, so it is one string; two records long in the same way stay two ``_row`` at the same place."""
    script = "x" * 3000
    events = [_event(1, EventData={"ScriptBlockText": script}), _event(2, EventData={"ScriptBlockText": script}), _event(3)]
    context, _case_dir, operation_id, end, _runs_ = _accept_and_run(
        tmp_path, monkeypatch, {"A.evtx": build_evtx([Chunk(numbers=(1, 3))])}, {"*": {"lines": events}}
    )
    assert end.end is AdhocJobEnd.COMPLETED, end
    whole = json.dumps({"ScriptBlockText": script}, separators=(",", ":"))

    def fetch(**arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
        request = {"case_id": CASE_ID, "operation_id": operation_id, "fields": ["record_id", "event_data"], **arguments}
        return adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, request).model_dump(mode="json")

    first = fetch(limit=2)
    assert [row["_row"] for row in first["items"]] == [0, 1]
    # Both are cut: the JSON text is longer than the default.
    assert all(len(row["event_data"]) == 1024 for row in first["items"])
    assert all(row["_truncated"] == {"/event_data": len(whole)} for row in first["items"])
    assert "W_QUERY_VALUE_TRUNCATED" in first["warnings"]
    assert "_truncated" not in fetch(limit=1, cursor=first["page"]["next_cursor"])["items"][0]
    pieces: list[list[str]] = [[], []]
    for start in range(0, len(whole), 1500):
        page = fetch(limit=2, max_value_chars=1500, value_offset=start)
        assert [row["_row"] for row in page["items"]] == [0, 1]
        for part, row in zip(pieces, page["items"], strict=True):
            part.append(row["event_data"])
    assert ["".join(part) for part in pieces] == [whole, whole]
