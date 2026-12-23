# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The real speakeasy under the default memory limit (docs/design/14-quality-and-ops.md 14.70 EMU-019).

Outside CI: it needs the speakeasy ``setup-tools install --tool speakeasy`` put under ``tools/`` and is skipped without it. Unicorn reserves a
large private region that ``RLIMIT_DATA`` counts, so a limit that looks generous for a process whose resident memory is 150 MB can still stop
it; this starts the real emulator under the configured default and checks that it gets as far as its first events.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from atoami.config import McpAdhocSpeakeasyConfig
from atoami.runners.files import speakeasy
from atoami.runners.tool_exec import run_tool_to_file_with_exit_code

#: The install under ``tools/``, or the executable named by ``SPEAKEASY_EXECUTABLE`` (an install made elsewhere).
_INSTALLED = (
    [Path(os.environ["SPEAKEASY_EXECUTABLE"])]
    if os.environ.get("SPEAKEASY_EXECUTABLE")
    else sorted((Path(__file__).resolve().parents[1] / "tools" / "speakeasy").glob("venv/bin/speakeasy"))
)

pytestmark = [
    pytest.mark.skipif(not _INSTALLED, reason="speakeasy is not installed (setup-tools install --tool speakeasy)"),
    pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_DATA is set on Linux; the Windows job object is not checked here"),
]

# x64 shellcode: ``xor eax, eax; ret`` is enough for the emulator to start, run and write a report.
_SHELLCODE = bytes.fromhex("31c0c3")


def _run(tmp_path: Path, limit_mb: int) -> tuple[int, Path]:
    sample = tmp_path / "sample.bin"
    sample.write_bytes(_SHELLCODE)
    report = tmp_path / "report.json"
    command = speakeasy.build_command(
        speakeasy_path=_INSTALLED[0].absolute(),
        target=sample,
        args={"format": "shellcode", "arch": "x64"},
        report=str(report),
        emulation_seconds=30,
    )
    run = run_tool_to_file_with_exit_code(
        command,
        tool_name="speakeasy emulate",
        stdout_path=tmp_path / "stdout.log",
        timeout_seconds=120,
        accepted_exit_codes=range(-(2**32), 2**32),
        cwd=tmp_path,
        memory_limit_bytes=limit_mb * 1024 * 1024,
    )
    return run.returncode, report


def _assert_ran(code: int, report: Path) -> None:
    """The emulator exited 0 and its report has a run that executed instructions without an error (the input calls no API, so no event)."""
    assert code == 0
    document = json.loads(report.read_text(encoding="utf-8"))
    speakeasy.check_report(document)
    [run] = document["runs"]
    assert run["instruction_count"] >= 1
    assert not run.get("error")


def test_the_emulator_starts_and_reports_under_the_default_limit(tmp_path: Path) -> None:
    code, report = _run(tmp_path, McpAdhocSpeakeasyConfig().max_memory_mb)

    _assert_ran(code, report)


def test_the_floor_of_the_setting_is_a_limit_it_starts_under(tmp_path: Path) -> None:
    code, report = _run(tmp_path, 3072)

    _assert_ran(code, report)
