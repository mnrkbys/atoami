# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ad-hoc job worker: inputs verified before the tool runs, rows streamed, the tree stopped, and the finish recorded.

Covers docs/design/14-quality-and-ops.md AHM-009 (worker side), AHM-012, AHM-014, AHM-017 and AHM-018 from the
worker's own seat. The Volatility under test is an executable Python stub, not the ``FakeProcess`` the runner
tests patch: these tests must watch the real process tree of a real run die (docs/design/07-job-scheduler.md
「外部ツールの停止」), which a patched ``Popen`` could only pretend to.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.core.adhoc_jobs import accept_lock, create_job, job_dir, job_lock_path, read_job, result_jsonl_path, update_job
from atoami.core.case import _sha256_for_path
from atoami.core.integrity import sha256_of_file
from atoami.core.operation_control import cancel_request_path, request_cancel
from atoami.core.operation_log import operation_log_path
from atoami.runners import file_lock
from atoami.runners.memory import adhoc_worker
from atoami.runners.memory.adhoc import convert_adhoc_rows
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, AdhocJobResult, run_adhoc_job
from atoami.runners.memory.convert import E_SCHEMA_MISMATCH
from atoami.runners.memory.volatility import PAGING_TABLE_FILE, WORK_DIR_NAME
from tests.mcp_harness import write_case

CASE_ID = "IR-WORKER-001"
HOST_ID = "host-1"
ARTIFACT_ID = "memory_dir-001"
PLUGIN = "windows.memmap.Memmap"
ARGS: dict[str, Any] = {"pid": 4}
ACTOR = "tester"
ORIGIN = "api"
VERSION = "Volatility 3 Framework 2.9.9"

#: The column declaration and one row of ``windows.memmap.Memmap`` typedjsonl, the same shape the conversion tests pin.
HEADER = {
    "columns": [
        {"name": "Offset(V)", "type": "volatility3.framework.renderers.format_hints.Hex"},
        {"name": "Action", "type": "builtins.str"},
        {"name": "CreatedTime", "type": "datetime.datetime"},
        {"name": "Data", "type": "builtins.bytes"},
    ]
}


def _row(index: int) -> list[Any]:
    return [26 + index, "created", "2024-01-02T03:04:05.500Z", "deadbeef"]


#: The stub: answers ``-h`` with its version, prints a header and the planned rows, then fails, waits, or hangs as planned.
_FAKE_VOL = """
import json, os, sys, time

plan = json.loads(open(os.environ["FAKE_VOL_PLAN"], encoding="utf-8").read())
if "-h" in sys.argv[1:]:
    if plan.get("version_fail"):
        raise SystemExit(1)
    print(plan.get("version", "Volatility 3 Framework 2.9.9"))
    raise SystemExit(0)
if plan.get("argvfile"):
    with open(plan["argvfile"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps(sys.argv) + "\\n")
if "coverage" in plan or "coverage_raw" in plan:
    target = next(argument.split("=", 1)[1] for argument in sys.argv if argument.startswith("--coverage-file="))
    with open(target, "w", encoding="utf-8") as handle:
        handle.write(plan["coverage_raw"] if "coverage_raw" in plan else json.dumps(plan["coverage"]))
with open(plan["pidfile"], "w", encoding="utf-8") as handle:
    handle.write(str(os.getpid()))
if plan.get("child"):
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    with open(plan["pidfile"], "a", encoding="utf-8") as handle:
        handle.write(" " + str(child.pid))
if not plan.get("no_header"):
    print(json.dumps(plan.get("header", HEADER)))
    sys.stdout.flush()
for row in plan.get("rows", []):
    print(json.dumps({"depth": 1, "values": row}))
    sys.stdout.flush()
if plan.get("stderr"):
    sys.stderr.write(plan["stderr"])
if plan.get("fail"):
    raise SystemExit(1)
if plan.get("wait_for"):
    deadline = time.monotonic() + 120
    while not os.path.exists(plan["wait_for"]) and time.monotonic() < deadline:
        time.sleep(0.05)
if plan.get("hang"):
    time.sleep(plan["hang"])
"""


def _evidence(tmp_path: Path, *extra_files: str) -> Path:
    """A memory artifact: an image and a page file (plus anything else the test names)."""
    root = tmp_path / "evidence" / ARTIFACT_ID
    root.mkdir(parents=True)
    (root / "mem.raw").write_bytes(b"IMAGE DATA")
    (root / "pagefile.sys").write_bytes(b"PAGE DATA")
    for name in extra_files:
        (root / name).write_bytes(f"EXTRA {name}".encode())
    return root


def _case(tmp_path: Path, root: Path) -> Path:
    artifact = {
        "artifact_id": ARTIFACT_ID,
        "type": "memory_dir",
        "path": str(root),
        "sha256": _sha256_for_path(root),
        "registered_at": "2026-01-01T00:00:00Z",
    }
    return write_case(tmp_path, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact]}])


def _fake_vol(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any]) -> Path:
    """The stub as a real tool the worker starts directly: a shebang script on POSIX, a launcher naming the interpreter on Windows."""
    script = tmp_path / "fake-vol.py"
    if os.name == "nt":
        pytest.skip("the stand-in is a script with a shebang, which Windows does not start")
    script.write_text(f"#!{sys.executable}\n{_FAKE_VOL.replace('HEADER', json.dumps(HEADER))}", encoding="utf-8")
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setenv("FAKE_VOL_PLAN", str(plan_path))
    if os.name == "nt":
        launcher = tmp_path / "fake-vol.bat"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "%~dpn0.py" %*\r\n', encoding="utf-8")
        return launcher
    script.chmod(0o755)
    return script


def _tools(tmp_path: Path, vol: Path) -> Path:
    path = tmp_path / "tools.yaml"
    path.write_text(yaml.safe_dump({"tools": {"volatility3": str(vol)}}), encoding="utf-8")
    return path


def _accept(
    case_dir: Path,
    operation_id: str,
    *,
    accepted_at: datetime | None = None,
    tool: str = PLUGIN,
    args: dict[str, Any] | None = None,
) -> None:
    with accept_lock(case_dir):
        create_job(
            case_dir,
            operation_id=operation_id,
            host_id=HOST_ID,
            artifact_id=ARTIFACT_ID,
            operation="adhoc_analysis",
            tool=tool,
            args=ARGS if args is None else args,
            now=accepted_at or datetime.now(UTC),
        )


def _run(case_dir: Path, operation_id: str, tmp_path: Path, vol: Path, **overrides: object) -> AdhocJobResult:
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=_tools(tmp_path, vol),
        actor_username=ACTOR,
        actor_origin=ORIGIN,
        **{"timeout_seconds": 30.0, "max_rows": 1000, **overrides},
    )


def _entries(case_dir: Path, operation_id: str) -> list[tuple[str, str, str | None, dict[str, Any] | None]]:
    """The operation log of one operation: (event_type, result_status, error_code, details) in insert order."""
    log = operation_log_path(case_dir)
    if not log.exists():
        return []
    with closing(sqlite3.connect(log)) as conn:
        rows = conn.execute(
            "SELECT event_type, result_status, error_code, details FROM operation_entries WHERE operation_id = ? ORDER BY rowid",
            (operation_id,),
        ).fetchall()
    return [(event, status, code, json.loads(stored) if stored else None) for event, status, code, stored in rows]


def _pids(pidfile: Path) -> list[int]:
    if not pidfile.exists():
        return []
    return [int(token) for token in pidfile.read_text(encoding="utf-8").split()]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _gone(pidfile: Path) -> bool:
    """Whether every pid the stub reported is dead; the tree stop confirms asynchronously, so the check waits briefly."""
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if not any(_alive(pid) for pid in _pids(pidfile)):
            return True
        time.sleep(0.05)
    return not any(_alive(pid) for pid in _pids(pidfile))


def _write_table(case_dir: Path, rows: list[list[Any]]) -> None:
    """The paging-file table at the place the analysis run saves it: the artifact's own output directory."""
    saved = case_dir / HOST_ID / ARTIFACT_ID / WORK_DIR_NAME
    saved.mkdir(parents=True, exist_ok=True)
    table = [
        {"columns": [{"name": "Number", "type": "integer"}, {"name": "Name", "type": "string"}, {"name": "Size", "type": "integer"}]},
        *[{"values": row} for row in rows],
    ]
    (saved / PAGING_TABLE_FILE).write_text("".join(f"{json.dumps(line)}\n" for line in table), encoding="utf-8")


def _pagefile_row(number: int = 0, path: str = "\\??\\C:\\pagefile.sys") -> list[Any]:
    return [number, path, 16]


def _memory_case(tmp_path: Path) -> tuple[Path, Path]:
    root = _evidence(tmp_path)
    case_dir = _case(tmp_path, root)
    _write_table(case_dir, [_pagefile_row()])
    return case_dir, root


def test_a_completed_job_stores_the_converted_rows_and_the_finish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-014 + AHM-018: result.jsonl holds exactly what the conversion produces, and start and finish both stand."""
    case_dir, root = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(i) for i in range(3)]})
    _accept(case_dir, "op-1")
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.COMPLETED
    assert result.error_code is None

    expected_columns, expected_rows = convert_adhoc_rows(PLUGIN, [HEADER, *({"depth": 1, "values": _row(i)} for i in range(3))])
    stored = [json.loads(line) for line in result_jsonl_path(case_dir, "op-1").read_text(encoding="utf-8").splitlines()]
    assert stored == list(expected_rows)
    job = read_job(case_dir, "op-1")
    assert job["tool_version"] == VERSION
    assert job["input_sha256"] == sha256_of_file(root / "mem.raw")
    assert job["columns"] == expected_columns
    assert job["result_count"] == 3
    assert job["truncated"] is False
    assert job["finished_at"] is not None
    # AJC-007: the size and the sha256 of result.jsonl are what the finished job says about its result.
    result_file = result_jsonl_path(case_dir, "op-1")
    assert job["result_bytes"] == result_file.stat().st_size
    assert job["result_sha256"] == sha256_of_file(result_file)
    assert "error_code" not in job

    events = _entries(case_dir, "op-1")
    start, finish = events[0], events[-1]
    assert (start[0], start[1]) == ("adhoc_analysis_start", "success")
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "success", None)
    assert finish[3] == {
        "tool": PLUGIN,
        "tool_version": VERSION,
        "input_sha256": job["input_sha256"],
        "result_count": 3,
        "truncated": False,
        "result_sha256": job["result_sha256"],
    }


def test_the_strings_job_gets_the_positions_as_json_lines_and_stores_the_rows_the_plugin_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AHM-014: the worker writes the positions to the job's strings file; the stored rows are the plugin's own, converted."""
    case_dir, _ = _memory_case(tmp_path)
    header = {
        "columns": [
            {"name": "file", "type": "builtins.str"},
            {"name": "file_offset", "type": "builtins.int"},
            {"name": "physical_address", "type": "volatility3.framework.renderers.format_hints.Hex"},
            {"name": "owner", "type": "builtins.str"},
            {"name": "pid", "type": "builtins.int"},
        ]
    }
    absent = {"absent": "NotApplicableValue"}
    rows = [["mem.raw", 4096, 0x1000, "process", 848], ["pagefile.sys", 8, absent, absent, absent]]
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "header": header, "rows": rows})
    positions = [{"file": "mem.raw", "file_offset": 4096}, {"file": "pagefile.sys", "file_offset": 8}]
    _accept(case_dir, "op-1", tool="string_mappings.StringMappings", args={"strings": positions})

    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED

    stored = [json.loads(line) for line in result_jsonl_path(case_dir, "op-1").read_text(encoding="utf-8").splitlines()]
    assert [(row["file"], row["file_offset"], row["owner"], row["pid"]) for row in stored] == [
        ("mem.raw", 4096, "process", 848),
        ("pagefile.sys", 8, None, None),
    ]
    assert (job_dir(case_dir, "op-1") / "strings.jsonl").read_text(encoding="utf-8").splitlines() == [json.dumps(position) for position in positions]


def test_a_position_in_a_file_the_extraction_did_not_scan_fails_the_job_before_volatility_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AHM-004, worker side: the files of the directory are checked again when the job runs."""
    root = _evidence(tmp_path)
    (root / "mem.vmsn").write_bytes(b"snapshot")  # before the registration: the artifact's hash covers it
    case_dir = _case(tmp_path, root)
    _write_table(case_dir, [_pagefile_row()])
    argvfile = tmp_path / "argv.jsonl"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": [], "argvfile": str(argvfile)})
    _accept(case_dir, "op-1", tool="string_mappings.StringMappings", args={"strings": [{"file": "mem.vmsn", "file_offset": 0}]})

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_PARAM_INVALID")
    assert not argvfile.exists(), "Volatility was started"


def test_max_rows_stores_only_that_many_rows_and_stops_the_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-012 (rows): the tool is stopped once the stored rows reach the cap, and truncated says so."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(i) for i in range(10)], "hang": 60})
    _accept(case_dir, "op-1")
    result = _run(case_dir, "op-1", tmp_path, vol, max_rows=3)
    assert result.end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, "op-1")
    assert job["result_count"] == 3
    assert job["truncated"] is True
    stored = [json.loads(line) for line in result_jsonl_path(case_dir, "op-1").read_text(encoding="utf-8").splitlines()]
    assert len(stored) == 3
    assert _gone(pidfile)


def test_a_hung_tool_is_stopped_with_its_children_on_the_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-012 (timeout): E_ADHOC_TIMEOUT ends the job and the whole process tree, children included."""
    if sys.platform == "win32":
        pytest.skip("process-liveness polling here is POSIX-only; the Windows tree stop is covered by the runner tests")
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)], "child": True, "hang": 60})
    _accept(case_dir, "op-1")
    # Long enough for the tool and its child to have started and written their pids on a loaded machine.
    result = _run(case_dir, "op-1", tmp_path, vol, timeout_seconds=5.0)
    assert result.end is AdhocJobEnd.FAILED
    assert result.error_code == "E_ADHOC_TIMEOUT"
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", "E_ADHOC_TIMEOUT")
    assert read_job(case_dir, "op-1")["finished_at"] is not None
    assert _gone(pidfile)


def test_a_cancel_request_before_the_tool_starts_skips_the_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-012 (cancel, before start): the job started but Volatility never ran."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    assert request_cancel(case_dir=case_dir, operation_id="op-1", actor_username=ACTOR)
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.FAILED
    assert result.error_code == "E_CANCELED_BY_USER"
    assert not pidfile.exists()
    events = _entries(case_dir, "op-1")
    assert events[0][0] == "adhoc_analysis_start"
    assert (events[-1][0], events[-1][1], events[-1][2]) == ("adhoc_analysis_finish", "failed", "E_CANCELED_BY_USER")


def test_a_request_filed_after_the_last_check_is_withdrawn_at_the_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """07章: a cancel request must not outlive the job it addressed; releasing the lock withdraws it."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    original = adhoc_worker._execute_job

    def late_request(*args: object, **kwargs: object) -> object:
        outcome = original(*args, **kwargs)
        request_cancel(case_dir=case_dir, operation_id="op-1", actor_username=ACTOR)
        return outcome

    monkeypatch.setattr(adhoc_worker, "_execute_job", late_request)
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.COMPLETED
    assert not cancel_request_path(case_dir, "op-1").exists()


def test_a_cancel_request_during_the_run_stops_the_tool_and_its_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-012 (cancel, during the run): the request reaches the running tool and the tree dies with the job."""
    if sys.platform == "win32":
        pytest.skip("process-liveness polling here is POSIX-only; the Windows tree stop is covered by the runner tests")
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    cancel_file = cancel_request_path(case_dir, "op-1")
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)], "child": True, "wait_for": str(cancel_file), "hang": 60})
    _accept(case_dir, "op-1")
    box: dict[str, Any] = {}

    def worker() -> None:
        box["result"] = _run(case_dir, "op-1", tmp_path, vol)

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline and not pidfile.exists():
        time.sleep(0.05)
    assert pidfile.exists(), "the tool never started"
    assert request_cancel(case_dir=case_dir, operation_id="op-1", actor_username=ACTOR)
    thread.join(timeout=30.0)
    assert not thread.is_alive()
    assert box["result"].end is AdhocJobEnd.FAILED
    assert box["result"].error_code == "E_CANCELED_DURING_TOOL_RUN"
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", "E_CANCELED_DURING_TOOL_RUN")
    assert _gone(pidfile)


def test_a_tampered_page_file_fails_verification_before_the_tool_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-017: the page file goes to Volatility too, so its recorded hash is checked before the tool starts."""
    case_dir, root = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    (root / "pagefile.sys").write_bytes(b"TAMPERED")
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.FAILED
    assert result.error_code == "E_INPUT_HASH_MISMATCH"
    assert not pidfile.exists()
    job = read_job(case_dir, "op-1")
    assert job["input_sha256"] is None
    assert job["result_count"] == 0
    assert job["finished_at"] is not None
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", "E_INPUT_HASH_MISMATCH")


def test_a_job_another_worker_holds_ends_locked_without_touching_anything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-009 (worker side): the job lock is taken without waiting, and a worker that cannot take it records nothing."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    with file_lock.exclusive(job_lock_path(case_dir, "op-1")):
        result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.LOCKED
    assert "started_at" not in read_job(case_dir, "op-1")
    assert _entries(case_dir, "op-1") == []
    assert not pidfile.exists()


def test_a_job_past_the_start_deadline_is_abandoned_and_never_reaches_the_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The start check answers before anything else: an expired job leaves abandoned_at and no adhoc_analysis_start."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)]})
    _accept(case_dir, "op-1", accepted_at=datetime.now(UTC) - timedelta(hours=1))
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.NOT_STARTED
    job = read_job(case_dir, "op-1")
    assert "started_at" not in job
    assert job["abandoned_at"] is not None
    assert not any(event == "adhoc_analysis_start" for event, *_ in _entries(case_dir, "op-1"))
    assert not pidfile.exists()


def test_a_failure_nothing_models_is_the_jobs_failed_finish_not_an_unfinished_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An exception outside the failures the run names ends the job as failed with E_INTERNAL, so its status is not indeterminate."""
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": [_row(0)]})
    _accept(case_dir, "op-1")

    def broken(*_args: object, **_kwargs: object) -> None:
        key = "swap_files"
        raise KeyError(key)

    monkeypatch.setattr(adhoc_worker, "resolve_job_inputs", broken)
    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_INTERNAL")
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", "E_INTERNAL")
    assert read_job(case_dir, "op-1")["finished_at"] is not None


def test_a_worker_repairs_the_record_of_a_job_abandoned_without_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """06章 ジョブの実行 2: abandoned_at without its operation_aborted (a crash between the two) is completed, once, and nothing starts."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    with accept_lock(case_dir):
        update_job(case_dir, "op-1", abandoned_at=datetime.now(UTC))
    assert _entries(case_dir, "op-1") == []

    for _ in range(2):
        assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.NOT_STARTED

    events = _entries(case_dir, "op-1")
    assert [(event, status, code) for event, status, code, _ in events] == [("operation_aborted", "failed", "E_OPERATION_WORKER_EXITED_BEFORE_START")]
    assert not pidfile.exists()


#: The automagic traceback that says this Volatility has no implementation for the plugin (docs/design/08-runner-contract.md).
UNSUPPORTED_STDERR = (
    "Traceback (most recent call last):\n"
    '  File "volatility3/framework/automagic/__init__.py", line 1, in <module>\n'
    "    raise NotImplementedError\n"
    "NotImplementedError: windows.memmap.Memmap has no implementation for this layer\n"
)


def test_a_plugin_volatility_does_not_implement_is_reported_as_unsupported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The traceback rule of 08章 also classifies an ad-hoc run's non-zero exit as E_TOOL_PLUGIN_UNSUPPORTED."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [], "fail": True, "stderr": UNSUPPORTED_STDERR})
    _accept(case_dir, "op-1")
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.FAILED
    assert result.error_code == "E_TOOL_PLUGIN_UNSUPPORTED"
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", "E_TOOL_PLUGIN_UNSUPPORTED")


def test_a_tool_that_cannot_answer_the_version_probe_still_completes_with_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The version is the tool's self-report; nothing to report leaves ``unknown``, not a failure."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)], "version_fail": True})
    _accept(case_dir, "op-1")
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.COMPLETED
    assert read_job(case_dir, "op-1")["tool_version"] == "unknown"


def test_a_deleted_job_directory_ends_as_not_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker that arrives after its job was deleted starts nothing and claims nothing."""
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": []})
    result = _run(case_dir, "op-gone", tmp_path, vol)
    assert result.end is AdhocJobEnd.NOT_STARTED
    assert _entries(case_dir, "op-gone") == []


def test_the_saved_paging_table_puts_each_page_file_at_its_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-017: the swap positions are the table's numbers, read from where the analysis run saves the table."""
    root = _evidence(tmp_path, "swapfile.sys")
    case_dir = _case(tmp_path, root)
    # The number order deliberately opposes the directory order, so a slot mix-up cannot hide.
    _write_table(case_dir, [[1, "\\??\\C:\\pagefile.sys", 16], [0, "\\??\\D:\\swapfile.sys", 8]])
    argvfile = tmp_path / "argv.txt"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": [_row(0)], "argvfile": str(argvfile)})
    _accept(case_dir, "op-1")
    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED
    argv = json.loads(argvfile.read_text(encoding="utf-8").splitlines()[0])
    slot = argv.index("--single-swap-locations")
    assert argv[slot + 1 : slot + 3] == [str(root / "swapfile.sys"), str(root / "pagefile.sys")]


def test_a_rerun_of_a_finished_job_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The job lock alone must not turn a second worker into a second run of the same operation_id."""
    case_dir, _ = _memory_case(tmp_path)
    argvfile = tmp_path / "argv.txt"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": [_row(0)], "argvfile": str(argvfile)})
    _accept(case_dir, "op-1")
    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED
    stored = result_jsonl_path(case_dir, "op-1").read_text(encoding="utf-8")
    events = _entries(case_dir, "op-1")
    job = read_job(case_dir, "op-1")

    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.NOT_STARTED
    assert result_jsonl_path(case_dir, "op-1").read_text(encoding="utf-8") == stored
    assert _entries(case_dir, "op-1") == events
    assert read_job(case_dir, "op-1") == job
    assert len(argvfile.read_text(encoding="utf-8").splitlines()) == 1


def test_a_worker_that_died_after_the_start_is_not_restarted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A started job belongs to the worker that started it; a new worker leaves it to whoever deletes or abandons it."""
    case_dir, _ = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    with accept_lock(case_dir):
        update_job(case_dir, "op-1", started_at=datetime.now(UTC))
    started_at = read_job(case_dir, "op-1")["started_at"]

    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.NOT_STARTED
    assert read_job(case_dir, "op-1")["started_at"] == started_at
    assert _entries(case_dir, "op-1") == []
    assert not pidfile.exists()


def test_the_finish_record_never_outruns_the_job_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-018: get_operation_status reads the finished fields from job.json, so they must exist before the finish does."""
    case_dir, _ = _memory_case(tmp_path)
    seen: list[dict[str, Any]] = []
    real_append = adhoc_worker.append_operation_entry

    def spy(**kwargs: object) -> object:
        if kwargs["event_type"] == "adhoc_analysis_finish":
            seen.append(read_job(case_dir, str(kwargs["operation_id"])))
        return real_append(**kwargs)

    monkeypatch.setattr(adhoc_worker, "append_operation_entry", spy)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": [_row(i) for i in range(3)]})
    _accept(case_dir, "op-ok")
    assert _run(case_dir, "op-ok", tmp_path, vol).end is AdhocJobEnd.COMPLETED

    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "no_header": True, "fail": True, "stderr": UNSUPPORTED_STDERR})
    _accept(case_dir, "op-bad")
    assert _run(case_dir, "op-bad", tmp_path, vol).end is AdhocJobEnd.FAILED

    assert len(seen) == 2
    for job in seen:
        assert job is not None
        assert job["finished_at"] is not None
        assert job["result_count"] >= 0
        assert "columns" in job
        assert "truncated" in job


def test_a_job_whose_metadata_cannot_be_written_does_not_claim_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A finish the job.json refused is not a completed job, whatever the tool itself did."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        msg = "job.json refuses the finish"
        raise PermissionError(msg)

    monkeypatch.setattr(adhoc_worker, "update_job", refuse)
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.FAILED
    assert result.error_code == "E_INTERNAL"
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", "E_INTERNAL")
    job = read_job(case_dir, "op-1")
    assert job is not None
    assert "finished_at" not in job


def test_a_failing_tool_that_never_printed_a_header_reports_its_own_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A consumer's schema complaint must not bury the tool's own failure that caused it."""
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "no_header": True, "fail": True, "stderr": UNSUPPORTED_STDERR})
    _accept(case_dir, "op-1")
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.FAILED
    assert result.error_code == "E_TOOL_PLUGIN_UNSUPPORTED"
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", "E_TOOL_PLUGIN_UNSUPPORTED")


def test_output_broken_at_a_zero_exit_stays_a_schema_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool that exits 0 with output the conversion rejects ends as the documented schema mismatch."""
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "no_header": True, "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    result = _run(case_dir, "op-1", tmp_path, vol)
    assert result.end is AdhocJobEnd.FAILED
    assert result.error_code == E_SCHEMA_MISMATCH
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", E_SCHEMA_MISMATCH)


# --- PEH-014: the coverage a plugin writes to the file the worker names (ADR-0212) ------------------------------------------

PE_HEADERS = "pe_headers.PEHeaders"
COVERAGE = {
    "processes": [
        {
            "pid": 4,
            "process_name": "System",
            "mapped": True,
            "regions": 3,
            "regions_absent": 1,
            "pages_present": 9,
            "unbacked_executable": {"regions": 1, "first_page_absent": 1, "absent": 1},
        }
    ],
    "pids_not_found": [99],
}


def _pe_headers_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], **overrides: object) -> tuple[Path, AdhocJobResult]:
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "argvfile": str(tmp_path / "argv"), **plan})
    _accept(case_dir, "op-1", tool=PE_HEADERS, args={"pid": [4, 99]})
    return case_dir, _run(case_dir, "op-1", tmp_path, vol, **overrides)


def test_a_pe_headers_job_gets_the_coverage_file_name_and_keeps_what_the_plugin_wrote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-014: the worker passes ``--coverage-file`` (an internal option) and stores the file's content as the job's ``coverage``."""
    case_dir, result = _pe_headers_job(tmp_path, monkeypatch, {"rows": [_row(i) for i in range(2)], "coverage": COVERAGE})

    assert result.end is AdhocJobEnd.COMPLETED
    assert read_job(case_dir, "op-1")["coverage"] == COVERAGE
    argv = json.loads((tmp_path / "argv").read_text(encoding="utf-8").splitlines()[0])
    assert f"--coverage-file={job_dir(case_dir, 'op-1') / 'pe_coverage.json'}" in argv
    assert "--pid" in argv


def test_the_coverage_is_kept_for_a_job_cut_at_max_rows_and_for_a_job_with_no_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-014: the file was written before the first row, so a cut job and an empty job both have the whole coverage."""
    case_dir, cut = _pe_headers_job(tmp_path, monkeypatch, {"rows": [_row(i) for i in range(10)], "coverage": COVERAGE, "hang": 60}, max_rows=3)
    assert cut.end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, "op-1")
    assert (job["truncated"], job["result_count"], job["coverage"]) == (True, 3, COVERAGE)

    other = tmp_path / "second"
    other.mkdir()
    case_dir, empty = _pe_headers_job(other, monkeypatch, {"rows": [], "coverage": COVERAGE})
    assert empty.end is AdhocJobEnd.COMPLETED
    assert (read_job(case_dir, "op-1")["result_count"], read_job(case_dir, "op-1")["coverage"]) == (0, COVERAGE)


@pytest.mark.parametrize(
    "plan",
    [
        pytest.param({"rows": [_row(0)]}, id="no-file"),
        pytest.param({"rows": [_row(0)], "coverage_raw": "{not json"}, id="not-json"),
        pytest.param({"rows": [_row(0)], "coverage": {"processes": "x", "pids_not_found": []}}, id="wrong-shape"),
        pytest.param({"rows": [_row(0)], "coverage": {"processes": [{"pid": "4"}], "pids_not_found": []}}, id="pid-not-an-integer"),
        pytest.param(
            {"rows": [_row(0)], "coverage": {"processes": [{"pid": 4}, {"pid": True, "mapped": True, "regions": -1}], "pids_not_found": [{}]}},
            id="nested-garbage",
        ),
        pytest.param({"rows": [_row(0)], "coverage": {**COVERAGE, "extra": 1}}, id="extra-key"),
        pytest.param({"rows": [_row(0)], "coverage": {**COVERAGE, "pids_not_found": []}}, id="a-requested-pid-is-missing"),
        pytest.param({"rows": [_row(0)], "coverage": {**COVERAGE, "pids_not_found": [99, 99]}}, id="a-pid-twice"),
        pytest.param({"rows": [_row(0)], "coverage": {**COVERAGE, "pids_not_found": [4, 99]}}, id="a-pid-in-both-lists"),
        pytest.param({"rows": [_row(0)], "coverage": {**COVERAGE, "pids_not_found": [99, 12345]}}, id="a-pid-that-was-not-requested"),
        pytest.param({"rows": [_row(0)], "coverage": {"processes": [], "pids_not_found": [99, 4]}}, id="not-found-in-the-wrong-order"),
        pytest.param(
            {"rows": [_row(0)], "coverage": {**COVERAGE, "processes": [{**COVERAGE["processes"][0], "regions_absent": 9}]}},
            id="absent-regions-over-the-regions",
        ),
        pytest.param(
            {
                "rows": [_row(0)],
                "coverage": {
                    **COVERAGE,
                    "processes": [{**COVERAGE["processes"][0], "unbacked_executable": {"regions": 1, "first_page_absent": 0, "absent": 1}}],
                },
            },
            id="absent-over-first-page-absent",
        ),
        pytest.param(
            {"rows": [_row(0)], "coverage": {**COVERAGE, "processes": [{**COVERAGE["processes"][0], "mapped": "yes"}]}}, id="mapped-not-a-bool"
        ),
        pytest.param(
            {"rows": [_row(0)], "coverage": {**COVERAGE, "processes": [{"pid": 4, "process_name": "x", "mapped": False, "regions": 1}]}},
            id="unmapped-with-counts",
        ),
    ],
)
def test_a_job_that_otherwise_completed_without_a_valid_coverage_file_is_a_schema_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any]
) -> None:
    """PEH-014: a missing or malformed file is ``E_SCHEMA_MISMATCH``, never a result without its coverage; the finish records the failure."""
    case_dir, result = _pe_headers_job(tmp_path, monkeypatch, plan)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, E_SCHEMA_MISMATCH)
    assert "coverage" not in read_job(case_dir, "op-1")


def test_a_coverage_file_of_an_earlier_attempt_does_not_stand_in_for_this_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": [_row(0)]})
    _accept(case_dir, "op-1", tool=PE_HEADERS, args={"pid": [4]})
    (job_dir(case_dir, "op-1") / "pe_coverage.json").write_text(json.dumps(COVERAGE), encoding="utf-8")

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, E_SCHEMA_MISMATCH)


def test_a_timeout_stays_the_timeout_and_leaves_no_coverage_when_the_file_was_never_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-014: a timeout during enumeration or counting is ``E_ADHOC_TIMEOUT`` whatever the sidecar holds; there is no ``coverage`` to serve."""
    if sys.platform == "win32":
        pytest.skip("process-liveness polling here is POSIX-only; the Windows tree stop is covered by the runner tests")
    case_dir, result = _pe_headers_job(tmp_path, monkeypatch, {"hang": 60}, timeout_seconds=1.0)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert "coverage" not in read_job(case_dir, "op-1")


def test_another_plugin_gets_no_coverage_file_and_has_no_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "argvfile": str(tmp_path / "argv"), "rows": [_row(0)]})
    _accept(case_dir, "op-1")

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.COMPLETED
    assert not any(argument.startswith("--coverage-file") for argument in json.loads((tmp_path / "argv").read_text(encoding="utf-8").splitlines()[0]))
    assert "coverage" not in read_job(case_dir, "op-1")
