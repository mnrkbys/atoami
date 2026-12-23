# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Stand-in for the external analysis tools ``tool_exec`` launches.

``tool_exec`` drives every tool through ``subprocess.Popen`` so a cancellation
request can interrupt it mid-run (docs/design/07-job-scheduler.md「検出経路」), so
tests intercept the launch at that level. Faking ``subprocess.run`` instead would
leave the code path the runners actually take untested.
"""

from __future__ import annotations

import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from atoami.runners import tool_exec
from tests.subprocess_support import patch_subprocess

#: What a fake tool reports back: exit code, stdout and stderr. ``run_tool`` reads
#: both as text; ``run_tool_to_file`` streams stdout to a file and decodes stderr,
#: so a handler for it writes the payload itself and returns bytes for stderr.
ToolOutcome = tuple[int, Any, Any]

#: Called with the argv and the stdout target the caller passed.
ToolHandler = Callable[[list[str], Any], ToolOutcome]


class FakeProcess:
    """The part of ``Popen`` that ``tool_exec._wait_for_process`` uses."""

    def __init__(self, args: list[str], outcome: ToolOutcome) -> None:
        self.args = args
        self.returncode, self._stdout, self._stderr = outcome
        self.pid = -1
        # The Windows process handle a job object would be given. A fake has none, so
        # the assignment fails and the run proceeds without a process-tree boundary --
        # the same path as an environment where one cannot be created. Nothing here
        # ever has to be stopped, so no boundary is needed.
        self._handle = None

    def communicate(self, timeout: float | None = None) -> tuple[Any, Any]:
        return self._stdout, self._stderr

    def poll(self) -> int:
        return self.returncode

    def terminate(self) -> None:
        message = "the fake tool has already exited; nothing should have to terminate it"
        raise AssertionError(message)

    kill = terminate


def patch_tool_launch(monkeypatch, handler: ToolHandler) -> list[dict[str, object]]:
    """Route ``tool_exec``'s process launches to ``handler``.

    The handler receives the argv and whatever stdout target the caller passed,
    writes any streamed output itself, and returns ``(returncode, stdout, stderr)``.
    Returns the other ``Popen`` keyword arguments of each launch, in order (``cwd`` among them).
    """
    launches: list[dict[str, object]] = []

    def _fake_popen(command: list[str], *, stdout: IO[bytes] | int, stderr: int, **kwargs: object) -> FakeProcess:
        assert stderr == subprocess.PIPE
        launches.append(kwargs)
        return FakeProcess(command, handler(command, stdout))

    patch_subprocess(monkeypatch, tool_exec, "Popen", _fake_popen)
    return launches


def clean_run() -> subprocess.CompletedProcess[str]:
    """What a stand-in for a tool run returns when the tool exited 0 and printed nothing."""
    return subprocess.CompletedProcess([], 0, "", "")


def python_script_launcher(script: Path, *, python: Path | None = None, relay: bool = False) -> Path:
    """Write an executable that runs ``script`` with ``python`` whatever the working directory, and return its path.

    A stand-in tool written as a Python script is otherwise started as ``python <name>`` and found only when the
    working directory holds it, which does not hold for a tool that runs in the case's raw directory (Hayabusa,
    docs/design/08). The arguments the runner passes (its subcommand included) reach the script unchanged.

    ``relay`` keeps the launcher process alive as the script's parent, as the Windows batch file always does, so that a
    test can use that process graph on POSIX too; a test must not take the script's parent for what started the launcher.
    """
    interpreter = python or Path(sys.executable)
    if sys.platform == "win32":
        launcher = script.with_name(f"{script.name}-launcher.bat")
        launcher.write_text(f'@echo off\r\n"{interpreter}" "{script}" %*\r\nexit /b %ERRORLEVEL%\r\n', encoding="utf-8")
        return launcher
    launcher = script.with_name(f"{script.name}-launcher")
    command = f'"{interpreter}" "{script}" "$@"'
    launcher.write_text(f"#!/bin/sh\n{command}\nexit $?\n" if relay else f"#!/bin/sh\nexec {command}\n", encoding="utf-8")
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    return launcher
