# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A task process ends with the process that started it (docs/design/14「14.101」, TPL-001 to TPL-004, TPL-006 and TPL-007)."""

from __future__ import annotations

import contextlib
import ctypes
import os
import select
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


class _Held:
    """A process held by a handle taken while it ran, so that no later process with its PID is ever looked at or killed."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        if sys.platform == "win32":
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._kernel32.OpenProcess.restype = ctypes.c_void_p
            self._kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            self._kernel32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            self._kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
            self._handle = self._kernel32.OpenProcess(0x00100001, False, pid)  # noqa: FBT003 -- SYNCHRONIZE | PROCESS_TERMINATE
            assert self._handle, f"process {pid} could not be opened: {ctypes.get_last_error()}"
        else:
            self._handle = os.pidfd_open(pid)

    def alive(self) -> bool:
        if sys.platform == "win32":
            return self._kernel32.WaitForSingleObject(self._handle, 0) == 0x102  # WAIT_TIMEOUT
        return not select.select([self._handle], [], [], 0)[0]  # a pidfd is readable once its process has ended

    def kill(self) -> None:
        """SIGKILL, or TerminateProcess on Windows: neither lets the process do anything more."""
        if not self.alive():
            return
        if sys.platform == "win32":
            self._kernel32.TerminateProcess(self._handle, 1)
        else:
            with contextlib.suppress(ProcessLookupError):  # it ended, and was reaped, since the check above
                signal.pidfd_send_signal(self._handle, signal.SIGKILL)

    def close(self) -> None:
        if sys.platform == "win32":
            self._kernel32.CloseHandle(self._handle)
        else:
            os.close(self._handle)


def _wait_until(done: object, seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not done():  # type: ignore[operator]
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


class _Driver:
    """The running driver and the processes it reported."""

    def __init__(self, directory: Path, process: subprocess.Popen[bytes]) -> None:
        self.directory = directory
        self.process = process
        self.held: list[_Held] = []

    def hold(self, name: str) -> _Held:
        """Wait for a PID file of the driver and take hold of the process it names, which is still running then."""
        path = self.directory / name
        _wait_until(lambda: path.exists() or self.process.poll() is not None, _START_SECONDS, f"{name} was not written")
        assert path.exists(), (self.directory / "stderr").read_text(encoding="utf-8", errors="replace")
        held = _Held(int(path.read_text(encoding="utf-8")))
        self.held.append(held)
        return held

    def kill_the_parent(self) -> None:
        # The PID the parent reported: on Windows the Popen one may be the virtual environment's launcher.
        self.hold("parent.pid").kill()
        self.process.wait(timeout=_END_SECONDS)


@contextlib.contextmanager
def _driver(scenario: str, directory: Path) -> Iterator[_Driver]:
    """Run the driver with its output in files, and end whatever it left behind."""
    with (directory / "stdout").open("wb") as out, (directory / "stderr").open("wb") as err:
        process = subprocess.Popen([sys.executable, str(_DRIVER), scenario, str(directory)], stdout=out, stderr=err)  # noqa: S603
        driver = _Driver(directory, process)
        try:
            yield driver
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            with contextlib.ExitStack() as cleanup:  # every process is ended and every handle closed, whatever one of them raises
                for held in driver.held:
                    cleanup.callback(held.close)
                    cleanup.callback(held.kill)


@pytest.mark.parametrize("scenario", ["python", "sqlite", "gil"])
def test_a_task_process_ends_when_its_parent_is_killed(tmp_path: Path, scenario: str) -> None:
    with _driver(scenario, tmp_path) as driver:
        child = driver.hold("child.pid")
        time.sleep(1)  # well inside the work, and long enough for a tie that ends a task early to show
        assert child.alive()
        driver.kill_the_parent()
        _wait_until(lambda: not child.alive(), _END_SECONDS, "the task process outlived its parent")
        output = tmp_path / "output"
        written = output.stat().st_size if output.exists() else 0
        time.sleep(0.3)
        assert (output.stat().st_size if output.exists() else 0) == written
        assert not (tmp_path / "returned").exists()


@pytest.mark.parametrize("scenario", ["tool", pytest.param("tool_suspended", marks=windows_only)])
def test_the_tool_of_a_task_process_ends_with_the_parent_too(tmp_path: Path, scenario: str) -> None:
    with _driver(scenario, tmp_path) as driver:
        child = driver.hold("child.pid")
        tool = driver.hold("tool.pid")
        assert child.alive()
        assert tool.alive()
        driver.kill_the_parent()
        _wait_until(lambda: not child.alive() and not tool.alive(), _END_SECONDS, "the task or its tool outlived the parent")


@pytest.mark.parametrize("scenario", ["die_before_tie", "die_during_tie"])
def test_a_parent_that_ends_while_the_task_process_starts_leaves_no_task(tmp_path: Path, scenario: str) -> None:
    with _driver(scenario, tmp_path) as driver:
        child = driver.hold("child.pid")
        driver.kill_the_parent()
        _wait_until(lambda: not child.alive(), _END_SECONDS, "the task process outlived its parent")
        assert not (tmp_path / "entered").exists()


@windows_only
def test_a_job_that_is_gone_starts_no_task_even_while_the_parent_is_reported_alive(tmp_path: Path) -> None:
    with _driver("job_gone", tmp_path) as driver:
        assert driver.process.wait(timeout=_START_SECONDS) == 0
        assert (tmp_path / "stdout").read_text(encoding="utf-8").startswith("raised: BrokenProcessPool")
        assert not (tmp_path / "entered").exists()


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
    with _driver(scenario, tmp_path) as driver:
        assert driver.process.wait(timeout=_START_SECONDS) == 0
        assert (tmp_path / "stdout").read_text(encoding="utf-8").startswith(outcome)
        assert "could not be tied" not in (tmp_path / "stderr").read_text(encoding="utf-8")


def test_a_tie_that_fails_is_logged_and_the_task_runs(tmp_path: Path) -> None:
    with _driver("tie_fails", tmp_path) as driver:
        assert driver.process.wait(timeout=_START_SECONDS) == 0
        assert (tmp_path / "stdout").read_text(encoding="utf-8").startswith("result: done")
        assert "could not be tied to its parent" in (tmp_path / "stderr").read_text(encoding="utf-8")


@windows_only
def test_the_job_of_a_tool_still_limits_and_stops_only_the_tool(tmp_path: Path) -> None:
    with _driver("nested_job", tmp_path) as driver:
        assert driver.process.wait(timeout=_START_SECONDS) == 0
        stdout = (tmp_path / "stdout").read_text(encoding="utf-8")
        assert stdout.startswith('result: [0, 1, "E_TOOL_TIMEOUT'), stdout
