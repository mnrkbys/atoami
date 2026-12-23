# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The memory limit of a run (``run_tool_to_file_with_exit_code(memory_limit_bytes=...)``, ADR-0183, docs/design/14-quality-and-ops.md CCF-013).

Linux sets ``RLIMIT_DATA`` in the child before the exec; a limit that cannot be set stops the run before the tool starts. The
Windows job object's ``ProcessMemoryLimit`` is the same contract and is tested on Windows.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest

from atoami.runners import tool_exec
from atoami.runners.tool_exec import run_tool_to_file_with_exit_code

if TYPE_CHECKING:
    from pathlib import Path

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_DATA is Linux's; the Windows job object is tested below on Windows")

MIB = 1024 * 1024
ALLOCATE = "bytearray(512 * 1024 * 1024); print('ALLOCATED')"
_ANY = range(-(2**31), 2**31)


def _run(tmp_path: Path, code: str, *, limit: int | None) -> tuple[int, str]:
    run = run_tool_to_file_with_exit_code(
        [sys.executable, "-c", code],
        tool_name="probe",
        stdout_path=tmp_path / "out.txt",
        timeout_seconds=60,
        accepted_exit_codes=_ANY,
        memory_limit_bytes=limit,
    )
    return run.returncode, (tmp_path / "out.txt").read_text(encoding="utf-8")


@linux_only
def test_a_run_without_a_limit_is_as_before(tmp_path: Path) -> None:
    assert _run(tmp_path, ALLOCATE, limit=None) == (0, "ALLOCATED\n")


@linux_only
def test_an_allocation_past_the_limit_fails_inside_the_run(tmp_path: Path) -> None:
    """The process cannot take what the limit does not give; the run itself ends normally and reports the exit code."""
    code, output = _run(tmp_path, ALLOCATE, limit=300 * MIB)

    assert code != 0
    assert "ALLOCATED" not in output


@linux_only
def test_a_run_inside_the_limit_is_not_disturbed(tmp_path: Path) -> None:
    assert _run(tmp_path, "bytearray(8 * 1024 * 1024); print('fine')", limit=300 * MIB) == (0, "fine\n")


@linux_only
def test_a_limit_the_kernel_refuses_stops_the_run_before_the_tool_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``E_TOOL_EXEC_FAILED`` and the tool never ran: its output file is empty."""

    class Refusing:
        RLIMIT_DATA = 2

        @staticmethod
        def setrlimit(*_args: object) -> None:
            message = "refused"
            raise ValueError(message)

    monkeypatch.setattr(tool_exec, "_RESOURCE", Refusing)

    with pytest.raises(
        RuntimeError, match=r"^E_TOOL_EXEC_FAILED: probe: the memory limit of \d+ bytes could not be set, so the tool was not started"
    ):
        _run(tmp_path, "print('started')", limit=300 * MIB)

    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == ""


@linux_only
def test_a_platform_that_cannot_limit_memory_refuses_to_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_exec, "_IS_LINUX", False)
    monkeypatch.setattr(tool_exec, "_IS_WINDOWS", False)

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: a memory limit cannot be set on"):
        _run(tmp_path, "print('started')", limit=300 * MIB)


# --- Windows: the job object's process memory limit (the Linux tests above are skipped there, these are skipped elsewhere) ---------------------

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the job object is Windows's")


@windows_only
def test_windows_an_allocation_past_the_job_limit_fails(tmp_path: Path) -> None:
    """CCF-013 on Windows: ``ProcessMemoryLimit`` of the job object stops the process from committing what the limit does not give."""
    code, output = _run_windows(tmp_path, ALLOCATE, limit=300 * MIB)

    assert code != 0
    assert "ALLOCATED" not in output


@windows_only
def test_windows_a_run_inside_the_job_limit_is_not_disturbed(tmp_path: Path) -> None:
    assert _run_windows(tmp_path, "bytearray(8 * 1024 * 1024); print('fine')", limit=300 * MIB) == (0, "fine\n")


@windows_only
def test_windows_a_limit_the_job_refuses_ends_the_run_before_the_tool_is_released(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-013 on Windows: when ``SetInformationJobObject`` fails, the suspended tool is killed and never runs: its output file stays empty."""

    class Refusing:
        def __init__(self, real: object) -> None:
            self._real = real

        def __getattr__(self, name: str) -> object:
            return getattr(self._real, name)

        @staticmethod
        def SetInformationJobObject(*_args: object) -> int:  # noqa: N802 -- the Windows API's name
            return 0

    monkeypatch.setattr(tool_exec, "_kernel32", Refusing(tool_exec._kernel32))  # noqa: SLF001

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: probe: the memory limit could not be set, so the tool was not started"):
        _run_windows(tmp_path, "print('started')", limit=300 * MIB)

    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == ""


def _run_windows(tmp_path: Path, code: str, *, limit: int | None) -> tuple[int, str]:
    return _run(tmp_path, code, limit=limit)
