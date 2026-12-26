# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A parent process that runs one task through the Scheduler's task process, for the tests to kill.

Run as ``python child_lifetime_driver.py <scenario> <directory>``. The task process is started by the Scheduler itself; only what
the task does is replaced.
"""

from __future__ import annotations

import concurrent.futures
import json
import multiprocessing
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from atoami.core import child_lifetime, scheduler
from atoami.core.operation_control import bind_current_operation, request_cancel
from atoami.runners import tool_exec

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

_ENV = "ATOAMI_TEST_CHILD_LIFETIME"
_real_tie = child_lifetime._tie_to_parent  # noqa: SLF001
_SLEEPER = (
    "import os,sys,time; from pathlib import Path; path = Path(sys.argv[1]); scratch = path.with_suffix('.scratch'); "
    "scratch.write_text(str(os.getpid())); scratch.replace(path); time.sleep(float(sys.argv[2]))"
)


def _publish(directory: Path, name: str, text: str) -> None:
    scratch = directory / f"{name}.tmp"
    scratch.write_text(text, encoding="utf-8")
    scratch.replace(directory / name)


def _sleeper(directory: Path, seconds: float) -> list[str]:
    return [sys.executable, "-c", _SLEEPER, str(directory / "tool.pid"), str(seconds)]


def _wait_for_the_parent_to_end() -> None:
    parent = multiprocessing.parent_process()
    assert parent is not None
    parent.join()


def _delayed_tie(*args: str | None) -> None:
    """The initializer of the task process, with the parent ending, or the tie failing, at a chosen point of it."""
    scenario, directory = os.environ[_ENV].split("|")
    if scenario == "tie_fails":
        if sys.platform == "win32":
            child_lifetime._kernel32.AssignProcessToJobObject = lambda *_args: 0  # noqa: SLF001
        else:
            child_lifetime._PRCTL = lambda *_args: -1  # noqa: SLF001
    elif scenario == "job_gone":
        args = (f"{args[0]}-gone",)  # the parent lives on, as one that has closed its handles and is not yet reported as gone
    elif scenario == "die_before_tie":
        _publish(Path(directory), "child.pid", str(os.getpid()))
        _wait_for_the_parent_to_end()
    elif scenario == "die_during_tie":
        real = child_lifetime._kernel32.AssignProcessToJobObject if sys.platform == "win32" else child_lifetime._PRCTL  # noqa: SLF001

        def after_the_parent(*call: object) -> object:
            _publish(Path(directory), "child.pid", str(os.getpid()))
            _wait_for_the_parent_to_end()
            return real(*call)

        if sys.platform == "win32":
            child_lifetime._kernel32.AssignProcessToJobObject = after_the_parent  # noqa: SLF001
        else:
            child_lifetime._PRCTL = after_the_parent  # noqa: SLF001
    _real_tie(*args)


def _run_forever_writing(directory: Path) -> None:
    with (directory / "output").open("a", encoding="utf-8") as output:
        while True:
            output.write("x")
            output.flush()
            time.sleep(0.01)


def _run_forever_in_sqlite(_directory: Path) -> None:
    endless = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
    sqlite3.connect(":memory:").execute(endless).fetchone()


def _hold_the_gil(directory: Path) -> None:
    sum(range(10**12))  # one call into C that does not release the GIL for hours
    _publish(directory, "returned", "")


def _run_a_tool(directory: Path) -> None:
    tool_exec.run_tool(_sleeper(directory, 600), tool_name="sleeper")


def _run_a_tool_never_claimed(directory: Path) -> None:
    def never_claim(process: subprocess.Popen[bytes], _limit: int | None = None) -> None:
        _publish(directory, "tool.pid", str(process.pid))
        time.sleep(600)

    tool_exec._claim_process_tree = never_claim  # type: ignore[assignment]  # noqa: SLF001
    _run_a_tool(directory)


def _end_normally(_directory: Path) -> str:
    time.sleep(1)
    return "done"


def _fail(_directory: Path) -> None:
    msg = "the task failed"
    raise ValueError(msg)


def _time_out(directory: Path) -> None:
    tool_exec.run_tool(_sleeper(directory, 600), tool_name="sleeper", timeout_seconds=1)


def _cancel(directory: Path) -> None:
    bind_current_operation(case_dir=directory, operation_id="op1")
    request_cancel(case_dir=directory, operation_id="op1", actor_username="tester")
    _run_a_tool(directory)


def _use_a_nested_job(directory: Path) -> str:
    """Run a tool within its memory limit, one over it, and one that times out, and return what came of each."""
    outcomes: list[object] = []
    for size in (50, 400):
        try:
            run = tool_exec.run_tool_to_file_with_exit_code(
                [sys.executable, "-c", f"bytearray({size} << 20)"],
                tool_name="allocate",
                stdout_path=directory / "out",
                memory_limit_bytes=200 << 20,
                accepted_exit_codes=(0, 1),
            )
            outcomes.append(run.returncode)
        except RuntimeError as exc:
            outcomes.append(str(exc))
    try:
        _time_out(directory)
    except RuntimeError as exc:
        outcomes.append(str(exc))
    return json.dumps(outcomes)


_SCENARIOS: dict[str, Callable[[Path], str | None]] = {
    "python": _run_forever_writing,
    "sqlite": _run_forever_in_sqlite,
    "gil": _hold_the_gil,
    "tool": _run_a_tool,
    "tool_suspended": _run_a_tool_never_claimed,
    "normal": _end_normally,
    "failure": _fail,
    "timeout": _time_out,
    "cancel": _cancel,
    "nested_job": _use_a_nested_job,
}


def _task(request: tuple[str, str]) -> str:
    scenario, directory = request[0], Path(request[1])
    _publish(directory, "child.pid", str(os.getpid()))
    _publish(directory, "entered", "")
    run = _SCENARIOS.get(scenario)  # the scenarios of the tie itself run no work
    return (run(directory) if run else None) or "done"


def main() -> None:
    scenario, directory = sys.argv[1], sys.argv[2]
    os.environ[_ENV] = f"{scenario}|{directory}"
    child_lifetime._tie_to_parent = _delayed_tie  # noqa: SLF001
    scheduler._run_runnable_task_worker = _task  # type: ignore[assignment]  # noqa: SLF001
    _publish(Path(directory), "parent.pid", str(os.getpid()))
    # From a thread of a pool, as a parallel run does it.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as threads:
        future = threads.submit(scheduler._run_task_in_own_process, (scenario, directory))  # type: ignore[arg-type]  # noqa: SLF001
        try:
            print(f"result: {future.result()}", flush=True)
        except Exception as exc:  # noqa: BLE001 -- the test reads what the task raised
            print(f"raised: {type(exc).__name__}: {exc}", flush=True)


if __name__ == "__main__":
    main()
