# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The body of a ``speakeasy.emulate`` analysis job (docs/mcp/06-evidence-access.md, section "Emulation", ADR-0200).

The worker (:mod:`atoami.runners.memory.adhoc_worker`) owns what every job shares. This module is what only this tool does
between the start and the finish: run ``speakeasy`` on the one verified file under a memory limit the OS enforces, check the size of
the report it wrote before opening it, and store its events as rows. The emulator is the venv's own program, started with an argv list;
the sample runs only inside it.
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any, Protocol

from atoami.core.adhoc_jobs import job_dir, result_jsonl_path
from atoami.runners.files import speakeasy, table
from atoami.runners.files.file_job import (
    _ANY_EXIT_CODE,
    JobProgress,
    _Deadline,
    _discard_rows,
    _run_bounded,
    _store_rows,
    _tool_executable,
    _tool_version,
    verified_input,
)
from atoami.runners.memory.adhoc import AdhocJobFailure
from atoami.runners.tool_exec import run_tool_to_file_with_exit_code

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from atoami.mcp.evidence_target import EvidenceTarget

#: What the emulator writes in the job directory: the report (kept, as the job's whole output), what it printed, and the version of Unicorn.
REPORT_FILE = "report.json"
#: The zip speakeasy writes the sample's files into (a derivation only).
DROPPED_FILES = "dropped.zip"
STDOUT_FILE = "speakeasy-stdout.log"
STDERR_FILE = "speakeasy-stderr.log"

_E_TOOL_EXEC_FAILED = "E_TOOL_EXEC_FAILED"
_E_TOOL_TIMEOUT = "E_TOOL_TIMEOUT"
_E_ADHOC_TIMEOUT = "E_ADHOC_TIMEOUT"
_E_ADHOC_OUTPUT_TOO_LARGE = "E_ADHOC_OUTPUT_TOO_LARGE"
_E_ADHOC_DUMP_TOO_LARGE = "E_ADHOC_DUMP_TOO_LARGE"
_MIB = 1024 * 1024
_TOO_LARGE = (
    "the report speakeasy wrote is larger than mcp.adhoc.speakeasy.max_report_bytes and was not read; "
    "lower mcp.adhoc.speakeasy.emulation_seconds or narrow the input (a smaller file, or a shellcode's offset)"
)


class SpeakeasyProgress(JobProgress, Protocol):
    """What the worker's run state also holds for this tool: fields added to ``job.json`` at the finish."""

    extra_fields: dict[str, Any]


def run_emulation(  # noqa: PLR0913 -- the job, its artifact and file, the server's tool config and bound, and the worker's two hooks
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    target: EvidenceTarget,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    check_canceled: Callable[[str], None],
    progress: SpeakeasyProgress,
    derivation: bool,
    dropped_files: str | None = None,
) -> Path:
    """Run ``speakeasy`` on the job's file; the path of the report it wrote, which is no larger than ``max_report_bytes``.

    A failure is the job's: the report over its bound (it is removed, and nothing is registered or stored), the emulator dying, or its
    exit code not 0 (``E_TOOL_EXEC_FAILED``), the time (``E_ADHOC_TIMEOUT``). An emulation that ended early on an error is not a failure:
    its report says where.
    """
    job_directory = job_dir(case_dir, operation_id).resolve()
    deadline = _Deadline(timeout_seconds)
    max_memory_mb = int(job["max_memory_mb"])
    max_report = int(job["max_report_bytes"])
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    file = verified_input(target, str(job["path"]), progress)
    tool_path = _tool_executable(tools_config_path, speakeasy.TOOLS_KEY)
    check_canceled("speakeasy was started")
    progress.tool_version = _tool_version(tool_path, speakeasy.TOOLS_KEY, speakeasy.tool_version, job_directory, deadline)
    unicorn = _unicorn_version(tool_path, job_directory, deadline)
    if unicorn is not None:
        progress.extra_fields["unicorn_version"] = unicorn
    report = job_directory / REPORT_FILE
    report.unlink(missing_ok=True)
    command = speakeasy.build_command(
        speakeasy_path=tool_path,
        target=file.resolve(),
        args=args,
        report=REPORT_FILE,
        emulation_seconds=int(job["emulation_seconds"]),
        derivation=derivation,
        dropped_files=dropped_files,
    )
    try:
        _run(command, job_directory, deadline, max_memory_mb)
    except BaseException:
        # Whatever ended the run (an exit code, the time, a stop), a report over the bound is not kept, nor a zip over a derivation's
        # budget; the failure stays the run's own.
        _remove_if_over(report, max_report)
        if derivation and dropped_files is not None:
            _remove_if_over(job_directory / dropped_files, int(job["max_bytes"]))
        raise
    if not report.is_file():
        msg = f"speakeasy wrote no report; it may have been stopped by the memory limit of {max_memory_mb} MiB (mcp.adhoc.speakeasy.max_memory_mb)"
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, msg)
    size = report.stat().st_size
    if size > max_report:
        _remove_if_over(report, max_report)
        details = {"max_report_bytes": max_report, "report_bytes": size}
        raise AdhocJobFailure(_E_ADHOC_DUMP_TOO_LARGE if derivation else _E_ADHOC_OUTPUT_TOO_LARGE, _TOO_LARGE, details)
    return report


def _unicorn_version(tool_path: Path, job_directory: Path, deadline: _Deadline) -> str | None:
    """The version of Unicorn in the emulator's venv (``job.json`` keeps it beside speakeasy's), or ``None`` when it cannot be read."""
    python = next((candidate for candidate in (tool_path.parent / "python.exe", tool_path.parent / "python") if candidate.is_file()), None)
    if python is None:
        return None
    try:
        completed = _run_bounded(
            [str(python), "-I", "-c", "import importlib.metadata as m; print(m.version('unicorn'))"],
            speakeasy.TOOLS_KEY,
            "unicorn version",
            job_directory,
            deadline,
        )
    except RuntimeError:
        return None
    return completed.stdout.strip() or None


def _remove_if_over(report: Path, max_report: int) -> None:
    """Remove the report when it is larger than ``max_report``; a file that is not there, or cannot be measured or removed, is left to the job."""
    with contextlib.suppress(OSError):
        if report.stat().st_size > max_report:
            report.unlink()


def _run(command: list[str], job_directory: Path, deadline: _Deadline, max_memory_mb: int) -> None:
    """Run the command under the memory limit; a non-zero exit is a failure with the head of what it said on standard error."""
    try:
        run = run_tool_to_file_with_exit_code(
            command,
            tool_name="speakeasy emulate",
            stdout_path=job_directory / STDOUT_FILE,
            timeout_seconds=deadline.remaining(),
            accepted_exit_codes=_ANY_EXIT_CODE,
            cwd=job_directory,
            memory_limit_bytes=max_memory_mb * _MIB,
        )
    except RuntimeError as exc:
        text = str(exc)
        if text.startswith(f"{_E_TOOL_TIMEOUT}:"):
            raise AdhocJobFailure(_E_ADHOC_TIMEOUT, text.removeprefix(f"{_E_TOOL_TIMEOUT}:").strip()) from exc
        if text.startswith(f"{_E_TOOL_EXEC_FAILED}:"):
            raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, text.removeprefix(f"{_E_TOOL_EXEC_FAILED}:").strip()) from exc
        raise
    (job_directory / STDERR_FILE).write_text(run.stderr, encoding="utf-8")
    if run.returncode != 0:
        # What the emulator said can name the server's paths: it stays in the job directory, and the failure says only the exit code.
        raise AdhocJobFailure(
            _E_TOOL_EXEC_FAILED, f"speakeasy exited with code {run.returncode}; its standard error is in the job directory ({STDERR_FILE})"
        )


def read_report(report: Path) -> Any:  # noqa: ANN401 -- the parsed JSON document
    """The report as JSON; a report that does not read as JSON is ``E_TOOL_EXEC_FAILED``."""
    try:
        return json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        msg = f"the report speakeasy wrote is not JSON: {exc}"
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, msg) from None


def read_checked_report(report: Path) -> Any:  # noqa: ANN401 -- the parsed JSON document
    """The report as JSON, of the shape :func:`speakeasy.rows` reads; any other is ``E_TOOL_EXEC_FAILED``."""
    document = read_report(report)
    try:
        speakeasy.check_report(document)
    except ValueError as exc:
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, f"the report speakeasy wrote is not one this server reads: {exc}") from None
    return document


def run_analysis(  # noqa: PLR0913 -- the job, its artifact, the server's tool config and bounds, and the worker's two hooks
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    target: EvidenceTarget,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    check_canceled: Callable[[str], None],
    progress: SpeakeasyProgress,
) -> None:
    """An analysis: the events of the report as rows. A job that fails keeps no result, whichever step failed."""
    result_path = result_jsonl_path(case_dir, operation_id)
    try:
        report = run_emulation(
            case_dir,
            operation_id,
            job,
            target,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            check_canceled=check_canceled,
            progress=progress,
            derivation=False,
        )
        document = read_checked_report(report)
        _store_rows(
            speakeasy.rows(document),
            result_path,
            table.result_columns(speakeasy.COLUMNS),
            max_rows=max_rows,
            check_canceled=check_canceled,
            progress=progress,
        )
        # The shared store marks a job truncated when it stops at ``max_rows``; here that is so only if the report has more rows.
        progress.truncated = progress.truncated and speakeasy.row_count(document) > max_rows
    except BaseException:
        _discard_rows(result_path, progress)
        progress.result_bytes = progress.result_sha256 = None
        raise
