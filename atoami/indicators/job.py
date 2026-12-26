# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The detached worker of one indicator search (docs/mcp/06「受理・実行・記録」).

Started by ``start_indicator_search`` with ``python -m atoami.indicators.job``, not by hand.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import hashlib
import json
import multiprocessing
import os
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atoami.config import load_tool_path
from atoami.core.adhoc_jobs import (
    WorkerStart,
    accept_lock,
    job_dir,
    job_json_path,
    job_lock_path,
    read_job,
    result_jsonl_path,
    update_job,
    worker_start_check,
)
from atoami.core.child_lifetime import tied_to_this_process
from atoami.core.operation_control import bind_current_operation, clear_cancel_request, raise_if_canceled
from atoami.core.operation_log import append_operation_entry
from atoami.core.server_log import configure_logging
from atoami.indicators.plan import ANALYSIS_RUNNING, build_plan, case_context, observe
from atoami.indicators.result import COLUMNS, assemble
from atoami.indicators.scan import Scanner
from atoami.indicators.sources import CHANGED, Scanned, Unit, scan_unit
from atoami.indicators.values import Indicator
from atoami.mcp.errors import ToolFailure
from atoami.mcp.read_scope import check_write_scope
from atoami.runners.file_lock import try_hold_exclusive
from atoami.runners.memory.adhoc_worker import E_INTERNAL, classify_failure
from atoami.runners.tool_exec import require_tool, run_tool

OPERATION = "indicator_search"
TOOL = "indicator_search"
TIMEOUT_SECONDS = 1800
_WORKERS = 6
_WORK_DIRNAME = "tmp"
_RG = "rg"

#: The scanner of a worker process (set by the pool's initializer).
_scanner: Scanner | None = None


def _start_worker_process(tie: tuple[Any, tuple[Any, ...]], rg: str, values: list[dict[str, Any]], workdir: str, deadline: float) -> None:
    initializer, arguments = tie
    if initializer is not None:
        initializer(*arguments)
    global _scanner  # noqa: PLW0603 -- one per worker process, built once
    indicators = [Indicator.from_json(value) for value in values]
    _scanner = Scanner(Path(rg), indicators, Path(workdir) / str(os.getpid()), deadline=deadline)


def _scan_in_worker(unit: Unit) -> Scanned:
    assert _scanner is not None  # noqa: S101 -- the initializer ran
    return scan_unit(unit, _scanner)


def _scan_all(scanner: Scanner, units: list[Unit]) -> list[Scanned]:
    """Every unit, in parallel when there is more than one; a cancellation or the deadline ends every process before this returns."""
    workers = min(_WORKERS, os.cpu_count() or 1, len(units))
    if workers <= 1:
        return [scan_unit(unit, scanner) for unit in units]
    values = [indicator.to_json() for indicator in scanner.indicators]
    with tied_to_this_process() as tie:
        arguments = ((tie.get("initializer"), tie.get("initargs", ())), str(scanner.rg), values, str(scanner.workdir), scanner.deadline)
        pool = concurrent.futures.ProcessPoolExecutor(
            max_workers=workers, mp_context=multiprocessing.get_context("spawn"), initializer=_start_worker_process, initargs=arguments
        )
        try:
            # The largest files first, so that the last process to finish is not the one that started the largest last.
            order = sorted(range(len(units)), key=lambda index: -_size(units[index]))
            futures = {pool.submit(_scan_in_worker, units[index]): index for index in order}
            results: list[Scanned | None] = [None] * len(units)
            pending = set(futures)
            while pending:
                done, pending = concurrent.futures.wait(pending, timeout=0.5, return_when=concurrent.futures.FIRST_EXCEPTION)
                for future in done:
                    results[futures[future]] = future.result()
                scanner.check()
        finally:
            # Waits for what is running: each process stops at its own next check, so nothing reads on after the job lock is released.
            pool.shutdown(wait=True, cancel_futures=True)
    return [result for result in results if result is not None]


def _size(unit: Unit) -> int:
    try:
        return os.path.getsize(unit.file)  # noqa: PTH202
    except OSError:
        return 0


def _rg_version(rg: Path) -> str | None:
    lines = run_tool([str(rg), "--version"], tool_name=_RG, timeout_seconds=30).stdout.splitlines()
    return lines[0].split()[1] if lines and len(lines[0].split()) > 1 else None


def _search(case_dir: Path, job: dict[str, Any], rg: Path, *, deadline: float, outcome: dict[str, Any]) -> None:
    """Plan, scan, check that nothing changed underneath, and write the result."""
    operation_id = str(job["operation_id"])
    workdir = job_dir(case_dir, operation_id) / _WORK_DIRNAME
    indicators = [Indicator.from_json(value) for value in job["args"]["indicators"]]
    require_tool(rg, _RG)
    outcome["tool_version"] = _rg_version(rg)
    scanner = Scanner(rg, indicators, workdir, deadline=deadline)
    plan = build_plan(case_dir, expected=job["expected"], skips_extraction=bool(job.get("skips_extraction")), check=scanner.check)
    before = [observe(case_dir, unit) for unit in plan.units]
    scanned = _scan_all(scanner, plan.units)

    context = case_context(case_dir)
    records = []
    for unit, item, observed in zip(plan.units, scanned, before, strict=True):
        source = item.source
        # A store that was written, or is being written, while it was read may have answered for neither state.
        if item.reason is None and source.kind != "file" and observe(case_dir, unit) != observed:
            item.hits.clear()
            item.reason = CHANGED
        if item.reason is None and unit.source.kind != "file":
            try:
                check_write_scope(context, case_dir.name, unit.source.host_id)
            except ToolFailure:
                item.hits.clear()
                item.reason = ANALYSIS_RUNNING
        record: dict[str, Any] = {"source": source.to_json(), "file": unit.file, "read": item.read, "reason": item.reason}
        if item.read:
            record["observation"] = observed
            record["unit"] = {"generation": unit.generation, "store_id": unit.store_id}
        records.append(record)
    spellings = [scanner.matcher.spellings_of(index) for index in range(len(indicators))]
    result = assemble(indicators, spellings, scanned, plan.skipped, plan.hosts)
    scanner.check()
    outcome["sources"] = records
    outcome["skipped"] = [[skip.host_id, skip.artifact_id, skip.reason, skip.name] for skip in plan.skipped]
    outcome["coverage"] = result.coverage
    outcome["truncated"] = result.truncated
    outcome["result_count"] = len(result.rows)
    target = result_jsonl_path(case_dir, operation_id)
    partial = target.with_name(f"{target.name}.tmp")
    digest = hashlib.sha256()
    size = 0
    with partial.open("wb") as sink:
        for row in result.rows:
            line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8", errors="replace")
            sink.write(line)
            digest.update(line)
            size += len(line)
    partial.replace(target)
    outcome["result_bytes"], outcome["result_sha256"] = size, digest.hexdigest()


def _record_event(case_dir: Path, job: dict[str, Any], event: str, actor: tuple[str, str], **fields: Any) -> None:  # noqa: ANN401
    with contextlib.suppress(OSError):
        append_operation_entry(
            case_dir=case_dir,
            case_id=case_dir.name,
            event_type=event,
            result_status=fields.pop("result_status", "success"),
            actor_username=actor[0],
            actor_origin=actor[1],
            operation_id=str(job["operation_id"]),
            host_id=None,
            artifact_id=None,
            **fields,
        )


def _finish(case_dir: Path, job: dict[str, Any], actor: tuple[str, str], outcome: dict[str, Any], error: tuple[str, str] | None) -> None:
    fields: dict[str, Any] = {"finished_at": datetime.now(UTC), "columns": COLUMNS, **outcome}
    if error is not None:
        fields = {"finished_at": fields["finished_at"], "tool_version": outcome.get("tool_version"), "error_code": error[0]}
    with contextlib.suppress(FileNotFoundError), accept_lock(case_dir):
        if job_json_path(case_dir, str(job["operation_id"])).is_file():
            update_job(case_dir, str(job["operation_id"]), **fields)
    details = {
        "tool": TOOL,
        "tool_version": outcome.get("tool_version"),
        "indicator_count": len(job["args"]["indicators"]),
        "result_count": None if error else outcome.get("result_count"),
        "truncated": None if error else outcome.get("truncated"),
        "result_sha256": None if error else outcome.get("result_sha256"),
    }
    _record_event(
        case_dir,
        job,
        "indicator_search_finish",
        actor,
        result_status="success" if error is None else "failed",
        error_code=None if error is None else error[0],
        message=None if error is None else error[1],
        details=details,
    )


def _run_locked(case_dir: Path, operation_id: str, *, tools_config_path: Path, actor: tuple[str, str], timeout_seconds: float) -> int:
    bind_current_operation(case_dir=case_dir, operation_id=operation_id)
    with accept_lock(case_dir):
        started = read_job(case_dir, operation_id)
        if started is not None and any(key in started for key in ("started_at", "finished_at")):
            return 0
        start = worker_start_check(case_dir, case_id=case_dir.name, operation_id=operation_id, actor_username=actor[0], actor_origin=actor[1])
    job = read_job(case_dir, operation_id)
    if start is not WorkerStart.STARTED or job is None:
        return 0
    _record_event(case_dir, job, "indicator_search_start", actor)
    outcome: dict[str, Any] = {}
    error: tuple[str, str] | None = None
    workdir = job_dir(case_dir, operation_id) / _WORK_DIRNAME
    try:
        try:
            raise_if_canceled("starting the search")
            rg = load_tool_path(tools_config_path, _RG, missing_error="E_ADHOC_TOOL_UNAVAILABLE")
            _search(case_dir, job, rg, deadline=time.time() + timeout_seconds, outcome=outcome)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001 -- whatever escaped is the job's failure: an unfinished job would be worse
        error = classify_failure(exc, tool=TOOL, case_dir=case_dir)
        if error[0] == E_INTERNAL:
            print(f"indicator search {operation_id} failed: {exc!r}", file=sys.stderr)
    try:
        _finish(case_dir, job, actor, outcome, error)
    except OSError as exc:
        error = classify_failure(exc, tool=TOOL, case_dir=case_dir)
        _record_event(case_dir, job, "indicator_search_finish", actor, result_status="failed", error_code=error[0], message=error[1])
    return 0 if error is None else 1


def run_job(case_dir: Path, operation_id: str, *, tools_config_path: Path, actor: tuple[str, str], timeout_seconds: float = TIMEOUT_SECONDS) -> int:
    """Run the search accepted as ``operation_id``; safe to call twice. 1 only when the job failed."""
    try:
        with try_hold_exclusive(job_lock_path(case_dir, operation_id)) as held:
            if not held:
                return 0
            code = _run_locked(case_dir, operation_id, tools_config_path=tools_config_path, actor=actor, timeout_seconds=timeout_seconds)
    except FileNotFoundError:
        return 0  # the case or the job directory was deleted while this worker was getting here
    clear_cancel_request(case_dir, operation_id)
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m atoami.indicators.job", description="Run one accepted indicator search; started by start_indicator_search."
    )
    parser.add_argument("--case-dir", type=Path, required=True)
    parser.add_argument("--operation-id", required=True)
    parser.add_argument("--tools", type=Path, required=True)
    parser.add_argument("--actor-username", required=True)
    parser.add_argument("--actor-origin", required=True)
    parser.add_argument("--timeout-seconds", type=float, default=TIMEOUT_SECONDS)
    args = parser.parse_args(argv)
    configure_logging()
    try:
        return run_job(
            args.case_dir,
            args.operation_id,
            tools_config_path=args.tools,
            actor=(args.actor_username, args.actor_origin),
            timeout_seconds=args.timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 -- the detached worker's traceback would reach no one
        print(f"indicator search worker for {args.operation_id} ended unexpectedly: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
