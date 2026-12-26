# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A task process ends with the process that started it (docs/design/14「14.101」, TPL-001 to TPL-004, TPL-006 and TPL-007)."""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.skipif(not (sys.platform == "win32" or sys.platform.startswith("linux")), reason="Windows and Linux only")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows mechanism")

_DRIVER = Path(__file__).with_name("child_lifetime_driver.py")
_END_SECONDS = 10.0
_START_SECONDS = 60.0


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # noqa: FBT003 -- SYNCHRONIZE, not inheritable
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def _kill(pid: int) -> None:
    """SIGKILL, or TerminateProcess on Windows: neither lets the process do anything more."""
    os.kill(pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)


def _wait_until(done: object, seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not done():  # type: ignore[operator]
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


@contextlib.contextmanager
def _driver(scenario: str, directory: Path) -> Iterator[subprocess.Popen[bytes]]:
    """Run the driver with its output in files, and end whatever it left behind."""
    with (directory / "stdout").open("wb") as out, (directory / "stderr").open("wb") as err:
        process = subprocess.Popen([sys.executable, str(_DRIVER), scenario, str(directory)], stdout=out, stderr=err)  # noqa: S603
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            for name in ("child.pid", "tool.pid"):
                if (directory / name).exists():
                    with contextlib.suppress(OSError):
                        _kill(int((directory / name).read_text(encoding="utf-8")))


def _pid(directory: Path, name: str, process: subprocess.Popen[bytes]) -> int:
    path = directory / name
    _wait_until(lambda: path.exists() or process.poll() is not None, _START_SECONDS, f"{name} was not written")
    assert path.exists(), (directory / "stderr").read_text(encoding="utf-8", errors="replace")
    return int(path.read_text(encoding="utf-8"))


def _kill_the_parent(directory: Path, process: subprocess.Popen[bytes]) -> None:
    # The PID the parent reported: on Windows the Popen one may be the virtual environment's launcher.
    _kill(_pid(directory, "parent.pid", process))
    process.wait(timeout=_END_SECONDS)


@pytest.mark.parametrize("scenario", ["python", "sqlite", "gil"])
def test_a_task_process_ends_when_its_parent_is_killed(tmp_path: Path, scenario: str) -> None:
    with _driver(scenario, tmp_path) as process:
        child = _pid(tmp_path, "child.pid", process)
        time.sleep(1)  # well inside the work, and long enough for a tie that ends a task early to show
        assert _alive(child)
        _kill_the_parent(tmp_path, process)
        _wait_until(lambda: not _alive(child), _END_SECONDS, "the task process outlived its parent")
        output = tmp_path / "output"
        written = output.stat().st_size if output.exists() else 0
        time.sleep(0.3)
        assert (output.stat().st_size if output.exists() else 0) == written
        assert not (tmp_path / "returned").exists()


@pytest.mark.parametrize("scenario", ["tool", pytest.param("tool_suspended", marks=windows_only)])
def test_the_tool_of_a_task_process_ends_with_the_parent_too(tmp_path: Path, scenario: str) -> None:
    with _driver(scenario, tmp_path) as process:
        child = _pid(tmp_path, "child.pid", process)
        tool = _pid(tmp_path, "tool.pid", process)
        assert _alive(child)
        assert _alive(tool)
        _kill_the_parent(tmp_path, process)
        _wait_until(lambda: not _alive(child) and not _alive(tool), _END_SECONDS, "the task or its tool outlived the parent")


@pytest.mark.parametrize("scenario", ["die_before_tie", "die_during_tie"])
def test_a_parent_that_ends_while_the_task_process_starts_leaves_no_task(tmp_path: Path, scenario: str) -> None:
    with _driver(scenario, tmp_path) as process:
        child = _pid(tmp_path, "child.pid", process)
        _kill_the_parent(tmp_path, process)
        _wait_until(lambda: not _alive(child), _END_SECONDS, "the task process outlived its parent")
        assert (tmp_path / "child.pid").read_text(encoding="utf-8") == str(child)


@pytest.mark.parametrize(
    ("scenario", "outcome"),
    [
        ("normal", "result: done"),
        ("failure", "raised: ValueError: the task failed"),
        ("timeout", "raised: RuntimeError: E_TOOL_TIMEOUT"),
        ("cancel", "raised: RuntimeError: E_CANCELED_DURING_TOOL_RUN"),
    ],
)
def test_a_task_whose_parent_lives_ends_as_before(tmp_path: Path, scenario: str, outcome: str) -> None:
    with _driver(scenario, tmp_path) as process:
        assert process.wait(timeout=_START_SECONDS) == 0
        assert (tmp_path / "stdout").read_text(encoding="utf-8").startswith(outcome)
        assert "could not be tied" not in (tmp_path / "stderr").read_text(encoding="utf-8")


def test_a_tie_that_fails_is_logged_and_the_task_runs(tmp_path: Path) -> None:
    with _driver("tie_fails", tmp_path) as process:
        assert process.wait(timeout=_START_SECONDS) == 0
        assert (tmp_path / "stdout").read_text(encoding="utf-8").startswith("result: done")
        assert "could not be tied to its parent" in (tmp_path / "stderr").read_text(encoding="utf-8")


@windows_only
def test_the_job_of_a_tool_still_limits_and_stops_only_the_tool(tmp_path: Path) -> None:
    with _driver("nested_job", tmp_path) as process:
        assert process.wait(timeout=_START_SECONDS) == 0
        stdout = (tmp_path / "stdout").read_text(encoding="utf-8")
        assert stdout.startswith('result: [0, 1, "E_TOOL_TIMEOUT'), stdout
