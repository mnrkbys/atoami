# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The body of an ad-hoc job that runs a tool on one file of an artifact (docs/mcp/06-evidence-access.md「ジョブの実行」of「ファイルを対象にする解析」).

The worker (:mod:`atoami.runners.memory.adhoc_worker`) owns what every job shares -- the locks, the start
check, ``job.json``'s finish fields and the records. This module is what only a file job does between the start and
the finish: verify the one file, run the tool, and store its rows. The tools are ``yara_x.scan``, and the tools that print one JSON document (``yara_x.pe_*``, ``capa.scan``,
``floss.strings``) whose output is kept as ``output.json`` and read into rows.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from atoami.config import load_tool_path
from atoami.core.adhoc_jobs import job_dir, result_jsonl_path
from atoami.core.integrity import sha256_of_file
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_target import check_relative_path, resolve_inside, unreadable_as_failure, verify_files
from atoami.runners.files import capa, die, directory_input, evtx, floss, pe_info, prefetch, table, yara_rule_sets, yara_x
from atoami.runners.memory.adhoc import AdhocJobFailure, require_job_file
from atoami.runners.tool_exec import require_tool, run_tool, run_tool_streaming, run_tool_to_file_with_exit_code
from atoami.version import get_version

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    from atoami.mcp.evidence_target import EvidenceTarget

#: The failures of a run that went past ``timeout_seconds``: a plain tool run words it as a runner does, the job as the job does.
_E_TOOL_TIMEOUT = "E_TOOL_TIMEOUT"
_E_ADHOC_TIMEOUT = "E_ADHOC_TIMEOUT"
_E_ADHOC_RULES_INVALID = "E_ADHOC_RULES_INVALID"
_E_ADHOC_TOOL_UNAVAILABLE = "E_ADHOC_TOOL_UNAVAILABLE"
_E_INTERNAL = "E_INTERNAL"
_E_EVIDENCE_PATH_INVALID = "E_EVIDENCE_PATH_INVALID"
_E_TOOL_EXEC_FAILED = "E_TOOL_EXEC_FAILED"
_E_ADHOC_INPUT_UNPARSEABLE = "E_ADHOC_INPUT_UNPARSEABLE"
_E_SCHEMA_MISMATCH = "E_SCHEMA_MISMATCH"

#: Where a tool that prints its whole result at the end has it kept, in the job directory (06章「ツールの出力を行にする規則」).
OUTPUT_FILENAME = "output.json"

#: How much of a failed tool's standard error the end of the job keeps.
_MAX_DIAGNOSTIC_CHARS = 2000

#: How many rows a document tool's job stores between two looks at the stop request.
_CANCEL_CHECK_ROWS = 1000

#: Every exit code a run may end with: the job tells a failure from a success by the code itself, not by the run helper.
_ANY_EXIT_CODE = range(-(2**32), 2**32)

#: What ``yr compile`` exits with when it rejects the rules; any other failure is the tool failing to run.
_COMPILE_REJECTED = 1


@dataclass(frozen=True, slots=True)
class _DocumentTool:
    """A tool that prints its whole result at the end as one JSON document: how it is run and how the document becomes rows."""

    #: The tool's key in ``tools.yaml``, the stage its run is named by, and how its ``--version`` is read.
    key: str
    stage: str
    version: Callable[[str], str | None]
    #: The argv for (the executable, the file, the request's ``args``, the tool).
    command: Callable[[Path, Path, dict[str, Any], str], list[str]]
    #: The rows for (the tool, the parsed document, the file the job read).
    rows: Callable[[str, Any, Path], Iterator[dict[str, Any]]]
    columns: Callable[[str], list[dict[str, str]]]


def _pe_rows(tool: str, document: Any, _file: Path) -> Iterator[dict[str, Any]]:  # noqa: ANN401 -- the parsed JSON document
    return pe_info.rows(tool, document)


def _die_rows(tool: str, document: Any, file: Path) -> Iterator[dict[str, Any]]:  # noqa: ANN401 -- the parsed JSON document
    records = die.scan_rows(document) if tool == die.SCAN_TOOL else die.entropy_rows(document, file.stat().st_size)
    return table.convert(tool, die.COLUMNS[tool], records)


def _capa_rows(_tool: str, document: Any, _file: Path) -> Iterator[dict[str, Any]]:  # noqa: ANN401 -- the parsed JSON document
    return table.convert(capa.TOOL, capa.COLUMNS, capa.rows(document))


def _floss_rows(_tool: str, document: Any, _file: Path) -> Iterator[dict[str, Any]]:  # noqa: ANN401 -- the parsed JSON document
    return table.convert(floss.TOOL, floss.COLUMNS, floss.rows(document))


_DOCUMENT_TOOLS: dict[str, _DocumentTool] = {
    **{
        tool: _DocumentTool(
            pe_info.TOOLS_KEY,
            "dump",
            yara_x.tool_version,
            lambda path, file, _args, _tool: pe_info.build_dump_command(yr_path=path, target=file),
            _pe_rows,
            lambda tool: table.result_columns(pe_info.COLUMNS[tool]),
        )
        for tool in pe_info.TOOLS
    },
    **{
        tool: _DocumentTool(
            die.TOOLS_KEY,
            "scan",
            die.tool_version,
            lambda path, file, _args, tool: die.build_command(diec_path=path, target=file, tool=tool),
            _die_rows,
            lambda tool: table.result_columns(die.COLUMNS[tool]),
        )
        for tool in die.TOOLS
    },
    capa.TOOL: _DocumentTool(
        capa.TOOLS_KEY,
        "scan",
        capa.tool_version,
        lambda path, file, args, _tool: capa.build_command(capa_path=path, target=file, args=args),
        _capa_rows,
        lambda _tool: table.result_columns(capa.COLUMNS),
    ),
    floss.TOOL: _DocumentTool(
        floss.TOOLS_KEY,
        "strings",
        floss.tool_version,
        lambda path, file, args, _tool: floss.build_command(floss_path=path, target=file, args=args),
        _floss_rows,
        lambda _tool: table.result_columns(floss.COLUMNS),
    ),
}


class _ToolSession:
    """The program of a tool that has one, found and asked for its version at the first file that needs it and not before.

    A job that reads nothing the program could read (no file chosen, every header unreadable) must not depend on it: it neither
    resolves its path nor starts it (06章「ディレクトリの入力」).
    """

    def __init__(  # noqa: PLR0913, PLR0917 -- the tool, where its path is kept, the deadline, the job directory and the two hooks of the run
        self,
        tool: _MemoryFileTool,
        tools_config_path: Path,
        deadline: _Deadline,
        job_directory: Path,
        progress: JobProgress,
        check_canceled: Callable[[str], None],
    ) -> None:
        self._tool = tool
        self._tools_config_path = tools_config_path
        self._deadline = deadline
        self._job_directory = job_directory
        self._progress = progress
        self._check_canceled = check_canceled
        self._executable: Path | None = None

    def executable(self) -> Path:
        """The program's path; the first call resolves it, checks that a stop was not requested and records its version."""
        if self._executable is None:
            key, version = self._tool.key, self._tool.version
            assert key is not None  # noqa: S101 -- only a tool that has a program asks for it
            assert version is not None  # noqa: S101 -- a tool with a key has the way to read its version
            self._executable = _tool_executable(self._tools_config_path, key)
            self._check_canceled(f"{key} was started")
            self._progress.tool_version = _tool_version(self._executable, key, version, self._job_directory, self._deadline)
        return self._executable


@dataclass(frozen=True, slots=True)
class _FileRun:
    """One file a tool reads, and what its reading shares with the others: the program (if any), the deadline and the job directory."""

    tool: str
    file: Path
    source_file: str
    session: _ToolSession | None
    deadline: _Deadline
    job_directory: Path
    #: The job's look at its deadline and at a stop request; it raises.
    check: Callable[[], None]


class _Reading(Protocol):
    """One file being read by a tool that reports each file: it hands each record to ``emit``, then gives its coverage entry."""

    #: Set when the file could not be read at all (an EVTX with no header, an ``evtx_dump`` that failed); the job decides what it means.
    failure: AdhocJobFailure | None

    def run(self, emit: Callable[[dict[str, Any]], None]) -> None:
        """Read the file, calling ``emit`` for each record in order. A failure of the job itself (deadline, cancellation) is raised."""
        ...

    def finish(self) -> tuple[dict[str, Any], bool]:
        """The tool's part of the file's ``coverage.files[]`` entry, and whether the file is a problem (06章「結果の網羅性」)."""
        ...


@dataclass(frozen=True, slots=True)
class _MemoryFileTool:
    """A tool that reads a file, a directory or all of an artifact and reports each file it read (06章「ディレクトリの入力」, ADR-0185)."""

    #: The extension a directory input selects by (:mod:`atoami.runners.files.directory_input`).
    extension: str
    columns: Callable[[str], tuple[tuple[str, str], ...]]
    #: Start reading one file.
    open: Callable[[_FileRun], _Reading]
    #: The tool's own counts for ``coverage.summary``, from each file's coverage entry.
    summary: Callable[[list[dict[str, Any]]], dict[str, int]]
    #: The key of the program in ``tools.yaml`` and how its ``--version`` is read; ``None`` for a tool the worker runs itself.
    key: str | None = None
    version: Callable[[str], str | None] | None = None


class _PrefetchReading:
    """One ``.pf`` read whole: its rows come from the five tables' record functions; the file cannot fail the job."""

    failure: AdhocJobFailure | None = None

    def __init__(self, run: _FileRun) -> None:
        self._run = run
        self._read = prefetch.read_prefetch_file(run.file)

    def run(self, emit: Callable[[dict[str, Any]], None]) -> None:
        for record in prefetch.records(self._run.tool, self._run.source_file, self._read):
            emit(record)

    def finish(self) -> tuple[dict[str, Any], bool]:
        return prefetch.coverage_entry(self._run.source_file, self._read), prefetch.has_problem(self._read)


def _prefetch_summary(entries: list[dict[str, Any]]) -> dict[str, int]:
    return prefetch.summary_counts([(entry["status"], entry["zero_pages"]) for entry in entries])


class _EvtxReading:
    """One ``.evtx``: its chunks are scanned first, then ``evtx_dump`` runs on it and every record it prints is counted against them."""

    def __init__(self, run: _FileRun) -> None:
        self._run = run
        self.failure: AdhocJobFailure | None = None
        self._scan = evtx.scan(run.file, run.check)
        self._counter = evtx.RecordCounter(self._scan)
        self._status = evtx.READABLE
        self._message: str | None = None
        self._tool_messages: list[str] = []
        #: The tool exited with 3: it read the file only in part, whatever the count of the file's chunks says.
        self._partial = False

    def _keep_line(self, line: str) -> None:
        if len(self._tool_messages) < evtx.MAX_LISTED:
            self._tool_messages.append(line.rstrip("\r\n"))

    def _tool_failure_message(self, text: str) -> str:
        """``evtx_dump exited with code N`` and the first lines it wrote to standard error (the exception keeps only the last ones)."""
        exited = re.search(rf"{evtx.TOOLS_KEY} records exited with code -?\d+", text)
        head = exited.group(0).replace(" records", "") if exited else f"{evtx.TOOLS_KEY} failed"
        lines = "; ".join(line for line in self._tool_messages if line.strip()) or "no message on standard error"
        return f"{head}: {lines}"[:_MAX_DIAGNOSTIC_CHARS]

    def _fail(self, status: str, code: str, message: str) -> None:
        self._status, self._message = status, message
        self.failure = AdhocJobFailure(code, message)

    def run(self, emit: Callable[[dict[str, Any]], None]) -> None:
        run = self._run
        if not self._scan.parseable:
            message = "the EVTX header cannot be read; a file dumped from memory has no header when its first page was not in memory"
            self._fail(evtx.UNPARSEABLE, _E_ADHOC_INPUT_UNPARSEABLE, f"{run.source_file}: {message}")
            return
        session = run.session
        assert session is not None  # noqa: S101 -- the driver gave a tool that has a program its session
        executable = session.executable()
        broken: list[str] = []

        def consume(lines: Iterator[str]) -> bool:
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    broken.append(line[:200])
                    return True
                if not isinstance(event, dict):
                    # JSON, but not the object a record is: the tool's output is not what it prints.
                    broken.append(line[:200])
                    return True
                record = evtx.record_of(event, run.source_file)
                self._counter.add(record["record_id"])
                emit(record)
            return False

        try:
            finished = run_tool_streaming(
                evtx.build_command(evtx_dump_path=executable, target=run.file),
                tool_name=f"{evtx.TOOLS_KEY} records",
                consume=consume,
                timeout_seconds=run.deadline.remaining(),
                timeout_error_code=_E_ADHOC_TIMEOUT,
                cwd=run.job_directory,
                on_stderr_line=self._keep_line,
                accepted_exit_codes=(0, evtx.EXIT_RECORDS_UNREADABLE),
            )
            if finished.returncode == evtx.EXIT_RECORDS_UNREADABLE:
                self._partial = True
                # Not a failure: the records it read were stored. The count against the file's chunks says how many it did not read;
                # the exit is named first among the tool's own messages.
                self._tool_messages.insert(
                    0, f"{evtx.TOOLS_KEY} exited with code {evtx.EXIT_RECORDS_UNREADABLE}: some records or chunks could not be read"
                )
                del self._tool_messages[evtx.MAX_LISTED :]
        except RuntimeError as exc:
            if not str(exc).startswith(f"{_E_TOOL_EXEC_FAILED}:"):
                raise
            self._fail(evtx.TOOL_FAILED, _E_TOOL_EXEC_FAILED, self._tool_failure_message(str(exc)))
        if broken and self.failure is None:
            self._fail(evtx.TOOL_FAILED, _E_SCHEMA_MISMATCH, f"{evtx.TOOLS_KEY} printed a line that is not a JSON object: {broken[0]!r}")

    def finish(self) -> tuple[dict[str, Any], bool]:
        entry: dict[str, Any] = {"status": self._status}
        chunks = evtx.chunks_entry(self._scan) if self._scan.parseable else None
        records: dict[str, Any] | None = None
        if self._status == evtx.UNPARSEABLE:
            entry["reason"] = "header_magic_missing"
        elif self._status == evtx.TOOL_FAILED:
            records = {"reliable": False, "reason": "tool_failed", "unattributed": self._counter.unattributed}
            entry["message"] = self._message
        else:
            records = self._counter.entry()
        if chunks is not None:
            entry["chunks"] = chunks
        if records is not None:
            entry["records"] = records
        entry["tool_messages"] = self._tool_messages
        if self._partial:
            entry["tool_exit_code"] = evtx.EXIT_RECORDS_UNREADABLE
        return entry, evtx.has_problem(self._status, chunks, records, partial=self._partial)


_MEMORY_FILE_TOOLS: dict[str, _MemoryFileTool] = {
    evtx.TOOL: _MemoryFileTool(
        directory_input.EVTX_EXTENSION,
        lambda _tool: evtx.COLUMNS,
        _EvtxReading,
        evtx.summary_counts,
        key=evtx.TOOLS_KEY,
        version=evtx.tool_version,
    ),
    **{
        tool: _MemoryFileTool(directory_input.PREFETCH_EXTENSION, lambda tool: prefetch.COLUMNS[tool], _PrefetchReading, _prefetch_summary)
        for tool in prefetch.TOOLS
    },
}

#: How many entries of ``coverage.files[]`` a result keeps; the counts of ``coverage.summary`` are never cut (06章「結果の網羅性」).
_COVERAGE_FILES = 100


@dataclass(slots=True)
class _FileReport:
    """What one file gave: its coverage entry and how many rows it produced and how many of them were stored."""

    source_file: str
    entry: dict[str, Any]
    problem: bool
    returned: int = 0
    stored: int = 0
    #: Why the file could not be read at all, when it could not (:class:`_Reading`).
    failure: AdhocJobFailure | None = None


def _coverage(tool: _MemoryFileTool, reports: list[_FileReport], not_selected: int) -> dict[str, Any]:
    """The result's ``coverage``: exact counts over every file, and the entries of at most :data:`_COVERAGE_FILES` of them, those with a problem first."""
    stored_through = next((report.source_file for report in reversed(reports) if report.stored), None)
    unstored = [report for report in reports if report.stored < report.returned]
    summary: dict[str, Any] = {
        "files": len(reports),
        "not_selected": not_selected,
        **tool.summary([report.entry for report in reports]),
        "with_problems": sum(1 for report in reports if report.problem),
        "stored_through": stored_through,
        "unstored_files": len(unstored),
    }
    # Files with a problem, then files that kept rows back, then the rest; each in the order of the paths.
    ranked = sorted(
        range(len(reports)), key=lambda index: (0 if reports[index].problem else 1 if reports[index].stored < reports[index].returned else 2, index)
    )
    shown = [reports[index] for index in ranked[:_COVERAGE_FILES]]
    files = [{"source_file": report.source_file, "rows": {"returned": report.returned, "stored": report.stored}, **report.entry} for report in shown]
    return {"summary": summary, "files": files, "files_truncated": len(reports) > _COVERAGE_FILES}


class JobProgress(Protocol):
    """What a run reports as it learns it: the worker's ``_RunState`` holds these and writes them into the finish."""

    tool_version: str | None
    input_sha256: str | None
    rule_set_sha256: str | None
    #: A directory scan's input: set once the files are listed. ``file_count`` and ``total_bytes`` are then what it read.
    scanned_directory: bool
    #: What a tool that reads many files and reports each leaves for the result's ``coverage``; ``None`` for any other.
    coverage: dict[str, Any] | None
    file_count: int
    total_bytes: int
    columns: list[dict[str, str]]
    result_count: int
    truncated: bool
    result_bytes: int | None
    result_sha256: str | None
    #: What the worker also keeps in ``job.json`` at the finish (a referenced input's length).
    extra_fields: dict[str, Any]
    #: The facts a run adds to its finish record (a temporary file that stayed).
    facts: dict[str, Any]


def run_file_job(  # noqa: PLR0913 -- the job, its resolved target, the server's limits, and the worker's hooks
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    target: EvidenceTarget,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> None:
    """Verify the file, then run the tool on it and store its rows in ``result.jsonl``.

    ``yara_x.scan`` compiles the rules and scans with ``yr``; any other tool prints one document, which is kept as
    ``output.json`` and read into rows. ``check_canceled`` raises the job's cancellation failure when a stop was
    requested before the step it is told.
    """
    tool = str(job["tool"])
    memory_file_tool = _MEMORY_FILE_TOOLS.get(tool)
    if memory_file_tool is not None:
        _run_memory_files_job(
            case_dir,
            job,
            target,
            memory_file_tool,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            max_rows=max_rows,
            check_canceled=check_canceled,
            progress=progress,
        )
        return
    document = _DOCUMENT_TOOLS.get(tool)
    if document is None and tool != yara_x.SCAN_TOOL:
        msg = f"{tool!r} is not a tool that runs on one file"
        raise AdhocJobFailure(_E_INTERNAL, msg)
    key = yara_x.TOOLS_KEY if document is None else document.key
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    job_directory = job_dir(case_dir, operation_id)
    if tool == yara_x.SCAN_TOOL:
        start = resolve_inside(target, check_relative_path(str(job["path"])))
        if start.is_dir():
            _run_directory_scan(
                case_dir,
                job,
                target,
                start,
                tools_config_path=tools_config_path,
                timeout_seconds=timeout_seconds,
                max_rows=max_rows,
                check_canceled=check_canceled,
                progress=progress,
            )
            return
    file = verified_input(target, str(job["path"]), progress)
    tool_path = _tool_executable(tools_config_path, key)
    deadline = _Deadline(timeout_seconds)

    check_canceled(f"{key} was started")
    progress.tool_version = _tool_version(tool_path, key, yara_x.tool_version if document is None else document.version, job_directory, deadline)
    if document is not None:
        output = _run_for_document(document.command(tool_path, file, args, tool), key, document.stage, job_directory, deadline)
        _store_rows(
            document.rows(tool, output, file),
            result_jsonl_path(case_dir, operation_id),
            document.columns(tool),
            max_rows=max_rows,
            check_canceled=check_canceled,
            progress=progress,
        )
        return
    yr_path = tool_path
    _compile_rules(yr_path, job, args, job_directory, deadline=deadline, progress=progress)
    check_canceled("the scan was started")
    _scan(
        yara_x.build_scan_command(yr_path=yr_path, target=file),
        case_dir,
        operation_id,
        job_directory,
        timeout_seconds=deadline.remaining(),
        max_rows=max_rows,
        progress=progress,
        path_of=lambda _printed: str(job["path"]),
    )


def _converted(tool: str, columns: tuple[tuple[str, str], ...], record: dict[str, Any]) -> dict[str, Any]:
    """The row of one record; only a record that breaks the columns' classes is ``E_SCHEMA_MISMATCH``, a failure of the reader itself is not."""
    try:
        return next(table.convert(tool, columns, [record]))
    except ValueError as exc:
        raise AdhocJobFailure(_E_SCHEMA_MISMATCH, str(exc).removeprefix(f"{_E_SCHEMA_MISMATCH}: ")) from None


def _require_some_read(reports: list[_FileReport]) -> None:
    """Fail a directory job in which no selected file could be read: with the tool's failure if any file failed in it, else the unreadable header's (06章「ディレクトリの入力」)."""
    failed = [report.failure for report in reports if report.failure is not None]
    if not reports or len(failed) < len(reports):
        return
    tool_failure = next((failure for failure in failed if failure.error_code != _E_ADHOC_INPUT_UNPARSEABLE), None)
    if tool_failure is not None:
        msg = f"none of the {len(reports)} selected files could be read; a tool failed on one: {tool_failure}"
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, msg)
    msg = f"none of the {len(reports)} selected files could be read: none has a readable header"
    raise AdhocJobFailure(_E_ADHOC_INPUT_UNPARSEABLE, msg)


@dataclass(frozen=True, slots=True)
class _Inputs:
    """The files a memory-file job reads, the names it reports them by, how many files the name did not select, and whether one file was named."""

    files: list[Path]
    sources: list[str]
    not_selected: int
    direct: bool


def _memory_file_inputs(  # noqa: PLR0913, PLR0917 -- the target, the job and its tool, the deadline, the cancel hook and the progress
    target: EvidenceTarget,
    job: dict[str, Any],
    tool: _MemoryFileTool,
    deadline: _Deadline,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> _Inputs:
    """Name the files to read and verify them all before the first is read: one file named, or a directory's (or the artifact's) chosen by name."""
    path = str(job["path"])
    start = resolve_inside(target, check_relative_path(path))
    if not start.is_dir():
        return _Inputs([verified_input(target, path, progress)], [path], 0, direct=True)
    progress.scanned_directory = True
    check_canceled("the files were listed")
    root = Path(os.path.realpath(target.root))
    with _as_job_failure(), unreadable_as_failure(target, fallback=start):
        files, not_selected = directory_input.select_files(start, tool.extension)
        progress.file_count = len(files)
        progress.total_bytes = sum(file.stat().st_size for file in files)
    if files:

        def checked() -> None:
            deadline.remaining()
            check_canceled("the files were verified")

        with _as_job_failure():
            verify_files(target, files, checked)
    return _Inputs(files, [file.relative_to(root).as_posix() for file in files], not_selected, direct=False)


def _read_memory_files(  # noqa: PLR0913 -- the inputs, the tool and its run, the target, the bounds and the two hooks
    inputs: _Inputs,
    tool: _MemoryFileTool,
    run: _FileRun,
    target: EvidenceTarget,
    sink: Any,  # noqa: ANN401 -- the open result file
    *,
    max_rows: int,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> list[_FileReport]:
    """Read each file in turn, storing rows up to ``max_rows`` and counting the rest; ``run`` carries the job's shared facts, its file fields are set per file."""
    reports: list[_FileReport] = []
    columns = tool.columns(run.tool)
    for file, source_file in zip(inputs.files, inputs.sources, strict=True):
        run.deadline.remaining()
        check_canceled(f"{source_file} was read")
        report = _FileReport(source_file, entry={}, problem=False)

        def emit(record: dict[str, Any], report: _FileReport = report) -> None:
            report.returned += 1
            if progress.result_count < max_rows:
                sink.write(f"{json.dumps(_converted(run.tool, columns, record), ensure_ascii=False)}\n")
                progress.result_count += 1
                report.stored += 1
            else:
                progress.truncated = True
            if report.returned % _CANCEL_CHECK_ROWS == 0:
                run.deadline.remaining()
                check_canceled("the next rows were read")

        with _as_job_failure(), unreadable_as_failure(target, fallback=file):
            reading = tool.open(replace(run, file=file, source_file=source_file))
            reading.run(emit)
            report.entry, report.problem = reading.finish()
            report.failure = reading.failure
        _fail_for_a_file_named_directly(report, direct=inputs.direct)
        reports.append(report)
    return reports


def _fail_for_a_file_named_directly(report: _FileReport, *, direct: bool) -> None:
    """A file named directly that could not be read is the job's failure; in a directory it is only the file's entry."""
    if direct and report.failure is not None:
        raise report.failure


def _run_memory_files_job(  # noqa: PLR0913 -- the job, its target and tool, the server's limits, and the worker's hooks
    case_dir: Path,
    job: dict[str, Any],
    target: EvidenceTarget,
    tool: _MemoryFileTool,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> None:
    """Read one file, a directory or all of an artifact with a tool that reports each file, and store its rows (06章「ディレクトリの入力」).

    A directory's files are listed by the worker, chosen by name and all verified before the first is read. Rows are stored up to
    ``max_rows``; reading goes on past it so that every file's coverage is decided. The deadline counts from the verification and
    is looked at between files, during a program's run and before the result is published. A file that cannot be read does not fail a
    directory job unless no file could be; a file named directly that cannot be read fails it.
    """
    operation_id, name = str(job["operation_id"]), str(job["tool"])
    job_directory = job_dir(case_dir, operation_id)
    deadline = _Deadline(timeout_seconds)
    result_path = result_jsonl_path(case_dir, operation_id)
    progress.columns = table.result_columns(tool.columns(name))
    inputs = _memory_file_inputs(target, job, tool, deadline, check_canceled, progress)
    session: _ToolSession | None = None
    if tool.key is None or tool.version is None:
        progress.tool_version = get_version()
    else:
        session = _ToolSession(tool, tools_config_path, deadline, job_directory, progress, check_canceled)

    def check() -> None:
        deadline.remaining()
        check_canceled("the file was read")

    run = _FileRun(name, Path(), "", session, deadline, job_directory, check)
    try:
        with result_path.open("w", encoding="utf-8") as sink:
            reports = _read_memory_files(inputs, tool, run, target, sink, max_rows=max_rows, check_canceled=check_canceled, progress=progress)
        _require_some_read(reports)

        # The hash reads the whole result, so the deadline and a stop request are looked at as it reads, and what fails here leaves no result either.
        def hashing() -> None:
            deadline.remaining()
            check_canceled("the result was hashed")

        result_sha256 = sha256_of_file(result_path, hashing)
        progress.coverage = _coverage(tool, reports, inputs.not_selected)
        progress.result_bytes, progress.result_sha256 = result_path.stat().st_size, result_sha256
        # The last look comes after everything the job still does, so that nothing it did can run out unseen before the result is published.
        deadline.remaining()
        check_canceled("the result was published")
    except BaseException:
        _discard_rows(result_path, progress)
        progress.coverage = None
        raise


def _tool_executable(tools_config_path: Path, key: str) -> Path:
    """The tool's path from ``tools.yaml`` as an absolute path, which the job reads from its own directory, and checked to run."""
    # The working directory is the job directory, so a path from tools.yaml that is relative to the server's is made absolute first.
    tool_path = load_tool_path(
        tools_config_path,
        key,
        missing_error=f"E_CONFIG_TOOL_{key.upper()}_REQUIRED: config.tools.{key} is required",
    ).absolute()
    require_tool(tool_path, key)
    return tool_path


def _run_directory_scan(  # noqa: PLR0913 -- the job, its target and start, the server's limits, and the worker's hooks
    case_dir: Path,
    job: dict[str, Any],
    target: EvidenceTarget,
    start: Path,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> None:
    """Scan every regular file below a directory of the artifact, or all of it (06章「ディレクトリの走査」).

    The files are listed by the worker and verified, all of them, before ``yr`` starts; ``yr`` is handed the list and never
    walks. The job's time counts from here, so the verification, which reads what the scan reads, is bounded as well.
    """
    operation_id = str(job["operation_id"])
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    job_directory = job_dir(case_dir, operation_id)
    deadline = _Deadline(timeout_seconds)
    result_path = result_jsonl_path(case_dir, operation_id)
    progress.scanned_directory = True
    progress.columns = [{"name": name, "type": kind} for name, kind in yara_x.COLUMNS]

    def checked() -> None:
        deadline.remaining()
        check_canceled("the files were verified")

    check_canceled("the files were listed")
    root = Path(os.path.realpath(target.root))
    with _as_job_failure(), unreadable_as_failure(target, fallback=start):
        files = yara_rule_sets.scan_targets(start)
        for file in files:
            # The whole line is what ``yr`` reads, so a line break anywhere in it, in a directory's name or above the artifact as well, splits it.
            if any(character in str(file) for character in "\n\r"):
                shown = file.relative_to(root).as_posix()
                msg = f"a file's path holds a line break and cannot be listed for yr: {shown!r}"
                raise AdhocJobFailure(_E_EVIDENCE_PATH_INVALID, msg, {"path": shown})
        progress.file_count = len(files)
        progress.total_bytes = sum(file.stat().st_size for file in files)
    if not files:
        # Nothing to read, so nothing to verify and no ``yr`` to start: the job completes with no rows.
        result_path.write_text("", encoding="utf-8")
        progress.result_bytes, progress.result_sha256 = 0, sha256_of_file(result_path)
        return
    with _as_job_failure():
        verify_files(target, files, checked)
    tool_path = _tool_executable(tools_config_path, yara_x.TOOLS_KEY)
    check_canceled(f"{yara_x.TOOLS_KEY} was started")
    progress.tool_version = _tool_version(tool_path, yara_x.TOOLS_KEY, yara_x.tool_version, job_directory, deadline)
    _compile_rules(tool_path, job, args, job_directory, deadline=deadline, progress=progress)
    (job_directory / yara_x.TARGETS_FILENAME).write_text("".join(f"{file}\n" for file in files), encoding="utf-8")
    check_canceled("the scan was started")
    _scan(
        yara_x.build_scan_command(yr_path=tool_path),
        case_dir,
        operation_id,
        job_directory,
        timeout_seconds=deadline.remaining(),
        max_rows=max_rows,
        progress=progress,
        path_of=lambda printed: _relative_to(root, printed),
    )


@contextlib.contextmanager
def _as_job_failure() -> Iterator[None]:
    """A refusal of the evidence tools, as the job's failure with the same code, message and ``details`` (the finish record keeps them)."""
    try:
        yield
    except ToolFailure as failure:
        error = failure.error_object
        raise AdhocJobFailure(error.error_code, error.message, dict(error.details)) from None


def _relative_to(root: Path, printed: str) -> str:
    """The artifact-relative path of a file ``yr`` printed; one it did not read from the list is a schema mismatch that names no server path."""
    try:
        return Path(printed).relative_to(root).as_posix()
    except ValueError:
        msg = "yr printed a file that is not below the artifact"
        raise ValueError(msg) from None


def verified_input(target: EvidenceTarget, path: str, progress: JobProgress) -> Path:
    """The file the job reads, checked the way ``read_evidence_file`` checks it (ADR-0041), with its own sha256 recorded.

    The table of a trusted artifact checks this one file; otherwise the whole artifact is checked. Either way the sha256
    kept as the job's input is the file's, not the artifact's.
    """
    file = resolve_inside(target, check_relative_path(path))
    with unreadable_as_failure(target, fallback=file):
        if not file.is_file():
            msg = f"{path!r} is no longer a file of artifact {target.artifact_id!r}"
            raise AdhocJobFailure(_E_EVIDENCE_PATH_INVALID, msg)
    progress.input_sha256 = verify_files(target, [file])[file]
    return file


class _Deadline:
    """The one bound of ``timeout_seconds`` on every ``yr`` run of a job: each run gets what the earlier ones left."""

    def __init__(self, timeout_seconds: float) -> None:
        self._timeout_seconds = timeout_seconds
        self._started = time.monotonic()

    def remaining(self) -> float:
        """The seconds left; a stage that finds none is the job's ``E_ADHOC_TIMEOUT``, and it is not started."""
        left = self._timeout_seconds - (time.monotonic() - self._started)
        if left <= 0:
            msg = f"the job exceeded {self._timeout_seconds} seconds"
            raise AdhocJobFailure(_E_ADHOC_TIMEOUT, msg)
        return left


def _run_bounded(  # noqa: PLR0913 -- the command, whose tool it is and what it does, where it runs, and its bounds
    command: list[str], tool_key: str, stage: str, job_directory: Path, deadline: _Deadline, *, accepted_exit_codes: tuple[int, ...] = (0,)
) -> Any:  # noqa: ANN401 -- the completed process
    """A plain run of the tool within what is left of the job's time; its timeout is worded as the job's."""
    try:
        return run_tool(
            command,
            tool_name=f"{tool_key} {stage}",
            timeout_seconds=deadline.remaining(),
            accepted_exit_codes=accepted_exit_codes,
            cwd=job_directory,
        )
    except RuntimeError as exc:
        if str(exc).startswith(f"{_E_TOOL_TIMEOUT}:"):
            raise AdhocJobFailure(_E_ADHOC_TIMEOUT, str(exc).removeprefix(f"{_E_TOOL_TIMEOUT}:").strip()) from exc
        raise


def _run_for_document(command: list[str], tool_key: str, stage: str, job_directory: Path, deadline: _Deadline) -> Any:  # noqa: ANN401 -- the JSON document the tool printed
    """Run a tool that prints its whole result at the end: keep it as ``output.json``, then read it (06章「ツールの出力を行にする規則」).

    An exit code other than 0 is ``E_TOOL_EXEC_FAILED`` with the head of the standard error; the server reads neither the
    code nor the wording. Output that is not JSON is ``E_SCHEMA_MISMATCH``.
    """
    output = job_directory / OUTPUT_FILENAME
    tool_name = f"{tool_key} {stage}"
    try:
        run = run_tool_to_file_with_exit_code(
            command,
            tool_name=tool_name,
            stdout_path=output,
            timeout_seconds=deadline.remaining(),
            accepted_exit_codes=_ANY_EXIT_CODE,
            cwd=job_directory,
        )
    except RuntimeError as exc:
        if str(exc).startswith(f"{_E_TOOL_TIMEOUT}:"):
            raise AdhocJobFailure(_E_ADHOC_TIMEOUT, str(exc).removeprefix(f"{_E_TOOL_TIMEOUT}:").strip()) from exc
        raise
    if run.returncode != 0:
        detail = run.stderr.strip()[:_MAX_DIAGNOSTIC_CHARS] or "no message on standard error"
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, f"{tool_name} exited with code {run.returncode}: {detail}")
    try:
        return json.loads(output.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        msg = f"{tool_name} did not print a JSON document: {exc}"
        raise AdhocJobFailure(_E_SCHEMA_MISMATCH, msg) from None


def _store_rows(  # noqa: PLR0913 -- the rows, where they go, their columns, the bound, and the worker's two hooks
    rows: Iterable[dict[str, Any]],
    result_path: Path,
    columns: list[dict[str, str]],
    *,
    max_rows: int,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> None:
    """Write the rows of a document tool to ``result.jsonl``, stopping at ``max_rows`` (the job completes truncated).

    Rows are converted as they are written, so a document that turns out unreadable midway leaves no ``result.jsonl``. A
    stop request is looked at before the first row, every :data:`_CANCEL_CHECK_ROWS` rows and before the result is published;
    a job that is stopped leaves no ``result.jsonl`` either.
    """
    progress.columns = columns
    try:
        check_canceled("the rows were stored")
        with result_path.open("w", encoding="utf-8") as sink:
            for record in rows:
                sink.write(f"{json.dumps(record, ensure_ascii=False)}\n")
                progress.result_count += 1
                if progress.result_count >= max_rows:
                    progress.truncated = True
                    break
                if progress.result_count % _CANCEL_CHECK_ROWS == 0:
                    check_canceled("the next rows were stored")
        check_canceled("the result was published")
    except ValueError as exc:
        _discard_rows(result_path, progress)
        raise AdhocJobFailure(_E_SCHEMA_MISMATCH, str(exc).removeprefix(f"{_E_SCHEMA_MISMATCH}: ")) from None
    except BaseException:
        _discard_rows(result_path, progress)
        raise
    progress.result_bytes, progress.result_sha256 = result_path.stat().st_size, sha256_of_file(result_path)


def _discard_rows(result_path: Path, progress: JobProgress) -> None:
    """Leave no result of a job that did not complete: no file, and no count of rows that were never published."""
    with contextlib.suppress(OSError):
        result_path.unlink(missing_ok=True)
    progress.result_count = 0
    progress.truncated = False


def _tool_version(tool_path: Path, tool_key: str, parse: Callable[[str], str | None], job_directory: Path, deadline: _Deadline) -> str:
    """The version the tool reports for itself, or ``unknown`` when it cannot be read."""
    completed = _run_bounded([str(tool_path), "--version"], tool_key, "version", job_directory, deadline)
    return parse(completed.stdout) or "unknown"


def _compile_rules(  # noqa: PLR0913 -- the tool, the job, its arguments, where it runs, its bound, and what it reports
    yr_path: Path, job: dict[str, Any], args: dict[str, Any], job_directory: Path, *, deadline: _Deadline, progress: JobProgress
) -> None:
    """Compile the request's ``rules``, or the files of its ``rule_set`` where the operator put them, into ``rules.yarc``.

    ``yr`` rejecting the rules is the job's ``E_ADHOC_RULES_INVALID``. The diagnostic of the request's own rules is kept in the
    failure, which names only the job directory's relative file; the diagnostic of a rule set names the operator's paths, so
    it goes to the worker's standard error (``.operations/<operation_id>/stderr.log``) and the failure names the rule set only
    (06章「規則の集まり」). The sha256 of what was compiled is what a rule set's result is identified by.
    """
    relaxed = bool(args.get("relaxed_re_syntax", False))
    stored = job.get("rule_set")
    if not isinstance(stored, dict):
        (job_directory / yara_x.RULES_FILENAME).write_bytes(args["rules"].encode("utf-8"))
        _compile(yara_x.build_compile_command(yr_path=yr_path, relaxed_re_syntax=relaxed), job_directory, deadline)
        require_job_file(job_directory / yara_x.COMPILED_FILENAME)
        return
    files = yara_rule_sets.rule_files(Path(stored["path"]))
    if not files:
        msg = f"the rule files of rule set {stored['name']!r} are not on this server (antivirus software may have removed them)"
        raise AdhocJobFailure(_E_ADHOC_TOOL_UNAVAILABLE, msg)
    _compile(
        yara_x.build_compile_command(yr_path=yr_path, relaxed_re_syntax=relaxed, rule_files=files),
        job_directory,
        deadline,
        rule_set_name=str(stored["name"]),
        rule_files=files,
    )
    require_job_file(job_directory / yara_x.COMPILED_FILENAME)
    progress.rule_set_sha256 = sha256_of_file(job_directory / yara_x.COMPILED_FILENAME)


def _compile(
    command: list[str], job_directory: Path, deadline: _Deadline, *, rule_set_name: str | None = None, rule_files: Sequence[Path] = ()
) -> None:
    """Run ``yr compile``; a rejection is ``E_ADHOC_RULES_INVALID`` with the diagnostic, or without it for a rule set (``rule_set_name``)."""
    completed = _run_bounded(command, yara_x.TOOLS_KEY, "compile", job_directory, deadline, accepted_exit_codes=(0, _COMPILE_REJECTED))
    if completed.returncode != _COMPILE_REJECTED:
        return
    # ``yr`` exits the same way for a file it cannot open as for a wrong rule.
    if rule_set_name is None:
        require_job_file(job_directory / yara_x.RULES_FILENAME)
        raise AdhocJobFailure(_E_ADHOC_RULES_INVALID, completed.stderr.strip()[: yara_x.MAX_DIAGNOSTIC_CHARS])
    print(completed.stderr, file=sys.stderr)
    for file in rule_files:
        try:
            with file.open("rb") as handle:
                handle.read(1)
        except OSError:
            msg = f"a rule file of rule set {rule_set_name!r} cannot be opened; antivirus software may have removed or blocked it"
            raise AdhocJobFailure(_E_ADHOC_TOOL_UNAVAILABLE, msg) from None
    msg = f"rule set {rule_set_name!r} does not compile; the diagnostic is in the server's operation log"
    raise AdhocJobFailure(_E_ADHOC_RULES_INVALID, msg)


def _scan(  # noqa: PLR0913 -- the command, where the rows go, the two bounds on the run, and what it reports
    command: list[str],
    case_dir: Path,
    operation_id: str,
    job_directory: Path,
    *,
    timeout_seconds: float,
    max_rows: int,
    progress: JobProgress,
    path_of: Callable[[str], str],
) -> None:
    """Run the scan and store its rows; the tool is stopped once ``max_rows`` rows are stored, and the job completes truncated.

    ``path_of`` writes the file ``yr`` printed as the row's ``path``.
    """
    result_path = result_jsonl_path(case_dir, operation_id)
    progress.columns = [{"name": name, "type": kind} for name, kind in yara_x.COLUMNS]

    def consume(lines: Iterator[str]) -> bool:
        with result_path.open("w", encoding="utf-8") as sink:
            for record in yara_x.rows(lines, path_of=path_of):
                sink.write(f"{json.dumps(record, ensure_ascii=False)}\n")
                progress.result_count += 1
                if progress.result_count >= max_rows:
                    progress.truncated = True
                    return True
        return False

    try:
        run_tool_streaming(
            command,
            tool_name=f"{yara_x.TOOLS_KEY} scan",
            consume=consume,
            timeout_seconds=timeout_seconds,
            timeout_error_code=_E_ADHOC_TIMEOUT,
            cwd=job_directory,
        )
    except RuntimeError as exc:
        if str(exc).startswith(f"{_E_TOOL_EXEC_FAILED}:"):
            require_job_file(job_directory / yara_x.COMPILED_FILENAME)
        raise
    if result_path.is_file():
        progress.result_bytes, progress.result_sha256 = result_path.stat().st_size, sha256_of_file(result_path)
