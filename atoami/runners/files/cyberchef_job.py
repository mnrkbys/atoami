# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The body of a ``cyberchef.bake`` job (docs/mcp/06-evidence-access.md「CyberChef」の「ジョブの実行」2-5, ADR-0183).

The worker (:mod:`atoami.runners.memory.adhoc_worker`) owns what every job shares -- the locks, the start check,
``job.json``'s finish fields and the records. This module is what only this tool does between the start and the finish: write the
request and the input into the job directory, run the bundled script under Node.js with the permission model on and a memory limit
the OS enforces, and read what it said. Whatever the way it ends, the four files that held the recipe and the input are gone before
the job is over, and what an error tells the caller is CyberChef's reason without the request's input or arguments.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from atoami.config import load_tool_path
from atoami.core.adhoc_jobs import job_dir, result_jsonl_path
from atoami.core.integrity import sha256_of_file
from atoami.runners.files import carve, cyberchef, table
from atoami.runners.files.cyberchef_files import Item
from atoami.runners.files.cyberchef_ops import INSTALLED_PACKAGE, allowed_operations, sanitise
from atoami.runners.files.file_job import (
    _ANY_EXIT_CODE,
    JobProgress,
    _Deadline,
    _discard_rows,
    _store_rows,
    _tool_executable,
    verified_input,
)
from atoami.runners.memory.adhoc import AdhocJobFailure
from atoami.runners.tool_exec import run_tool_to_file_with_exit_code

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from atoami.mcp.evidence_target import EvidenceTarget

#: The files and the directory the request and the result travel in, in the job directory. All are removed when the job is over.
REQUEST_FILE = "cyberchef-request.json"
INPUT_FILE = "cyberchef-input.bin"
RESULT_FILE = "cyberchef-result.json"
#: The only directory the script may write output to: one file for an output that is bytes or text, numbered files for a list of files.
OUTPUT_DIR = "cyberchef-output"
OUTPUT_FILE = "output.bin"
_TEMPORARY_FILES = (REQUEST_FILE, INPUT_FILE, RESULT_FILE)
#: What Node.js printed, kept in the job directory and never returned to the caller (it can hold the server's paths).
STDOUT_FILE = "cyberchef-stdout.log"
STDERR_FILE = "cyberchef-stderr.log"

_E_TOOL_EXEC_FAILED = "E_TOOL_EXEC_FAILED"
_E_ADHOC_TIMEOUT = "E_ADHOC_TIMEOUT"
_E_ADHOC_OUTPUT_NOT_TEXT = "E_ADHOC_OUTPUT_NOT_TEXT"
_E_ADHOC_OUTPUT_TOO_LARGE = "E_ADHOC_OUTPUT_TOO_LARGE"
_E_ADHOC_DUMP_TOO_LARGE = "E_ADHOC_DUMP_TOO_LARGE"
_NODE_BIN_DIRECTORY = "bin"
_E_ADHOC_TOOL_UNAVAILABLE = "E_ADHOC_TOOL_UNAVAILABLE"
#: The longest CyberChef sentence a failure tells the caller (06章「ジョブの実行」3).
_MAX_REASON_CHARS = 2000
_ERROR_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_E_INTERNAL = "E_INTERNAL"
_E_EVIDENCE_UNREADABLE = "E_EVIDENCE_UNREADABLE"
_E_TOOL_TIMEOUT = "E_TOOL_TIMEOUT"
_MIB = 1024 * 1024
#: The only variables Node.js is given: what Windows needs to start a process. Nothing of the server's own environment goes in, since
#: ``NODE_OPTIONS`` and the like can widen the permissions the command line sets (a network or a file allowance).
_KEPT_ENVIRONMENT = ("SYSTEMROOT", "SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR")


class BakeProgress(JobProgress, Protocol):
    """What the worker's run state also holds for this tool: fields added to ``job.json`` at the finish, and facts the finish record keeps."""

    extra_fields: dict[str, Any]
    facts: dict[str, Any]


@dataclass(frozen=True, slots=True)
class BakeOutput:
    """How a run ended well: whether its output is text or bytes, how many bytes, where it is (until the job is over) and its sha256."""

    kind: Literal["text", "bytes", "files"]
    size: int
    #: The one output file (``text`` and ``bytes``); for ``files`` the directory the items are in.
    path: Path
    sha256: str
    #: The CyberChef dish type the recipe ended in (``List<File>`` is the one that is handled apart).
    dish: str = ""
    #: A list of files written for a derivation: its items, in the list's order (empty for an analysis, which keeps none).
    items: tuple[Item, ...] = ()


def _memory_message(megabytes: int) -> str:
    """What a run that ended without a result says: it does not assert the cause, since a limit hit shows only as the process dying."""
    return (
        f"cyberchef.bake stopped without a result; a memory allocation may have failed under the configured limit of {megabytes} MiB "
        "(mcp.adhoc.cyberchef.max_memory_mb). Narrow the input range or the recipe"
    )


def _installed(tools_config_path: Path) -> Path:
    """The directory CyberChef is installed in, as an absolute path, checked to hold the package."""
    directory = load_tool_path(
        tools_config_path,
        cyberchef.TOOLS_KEY,
        missing_error=f"E_CONFIG_TOOL_{cyberchef.TOOLS_KEY.upper()}_REQUIRED: config.tools.cyberchef is required",
    ).absolute()
    if not (directory / INSTALLED_PACKAGE).is_file():
        msg = "CyberChef is not installed where tools.cyberchef says (setup-tools install --tool cyberchef)"
        raise AdhocJobFailure(_E_ADHOC_TOOL_UNAVAILABLE, msg)
    return directory


def _canonical_names(recipe: list[dict[str, Any]]) -> list[str]:
    """The names CyberChef shows for the recipe's operations; acceptance checked each, so one that is not in the roster is a version mismatch."""
    allowed = allowed_operations()
    try:
        return [allowed[sanitise(operation["op"])] for operation in recipe]
    except KeyError as exc:
        msg = f"the recipe names an operation the roster of this server does not have: {exc.args[0]!r}"
        raise AdhocJobFailure(_E_INTERNAL, msg) from None


def write_input(
    job: dict[str, Any], target: EvidenceTarget | None, destination: Path, progress: BakeProgress, check_canceled: Callable[[str], None]
) -> int:
    """Write the job's input to ``destination`` and return its size: a file range copied from the verified file, or the bytes of the request's value.

    The input's hash is the file's own (as every file job records it), or the value's.
    """
    args = job["args"]
    if "input" in args:
        value = cyberchef.decode_value(args["input"], args.get("input_encoding", "utf8"))
        destination.write_bytes(value)
        progress.input_sha256 = hashlib.sha256(value).hexdigest()
        progress.extra_fields.update(input_offset=0, input_length=len(value))
        return len(value)
    assert target is not None  # noqa: S101 -- a job with a path always has its artifact
    source = verified_input(target, str(job["path"]), progress)
    size = source.stat().st_size
    offset = int(args.get("offset", 0))
    length = size - offset if args.get("length") is None else int(args["length"])
    if offset < 0 or length < 0 or offset + length > size:
        msg = f"the range at offset {offset} of {length} bytes is not inside the file, which is {size} bytes"
        raise AdhocJobFailure(_E_EVIDENCE_UNREADABLE, msg)
    carve.copy_range(source, destination, offset=offset, length=length, check_canceled=check_canceled)
    progress.extra_fields.update(input_offset=offset, input_length=length)
    return length


def _environment() -> dict[str, str]:
    """The environment Node.js runs in: only what it needs to start (see :data:`_KEPT_ENVIRONMENT`)."""
    return {name: os.environ[name] for name in _KEPT_ENVIRONMENT if name in os.environ}


@dataclass(frozen=True, slots=True)
class _Launch:
    """The canonical (resolved) paths of one launch, taken once: what the command allows and runs, and what a sentence's paths are matched against.

    Node.js resolves every module path to its real path before the permission check, so a path reached through a symlink (a ``tools``
    directory linked into the checkout, a linked cases directory, a linked Node.js executable) must be named by its real path; each
    entry still names exactly the one file or directory it did. The aliases (the configured forms) are kept for the redaction only.
    """

    node: Path
    installed: Path
    job_directory: Path
    script: Path
    #: The configured forms (Node.js executable, CyberChef's install, the job directory), for the redaction only.
    aliases: tuple[Path, Path, Path]

    @classmethod
    def of(cls, node: Path, installed: Path, job_directory: Path, job_alias: Path) -> _Launch:
        return cls(
            node.resolve(),
            installed.resolve(),
            job_directory,
            cyberchef.RUNNER_SCRIPT.resolve(),
            (node.absolute(), installed.absolute(), job_alias.absolute()),
        )


def _command(launch: _Launch, max_memory_mb: int) -> list[str]:
    """The Node.js command: the permission model on with exactly the files the job needs, and the V8 heap at half the process limit.

    Readable: the bundled script, CyberChef's directory, the request and the input. Writable: the output directory and the result. No child
    process, no worker thread, no addon (none is allowed, so none is possible).
    """
    node, installed, job_directory, script = launch.node, launch.installed, launch.job_directory, launch.script
    request, source = job_directory / REQUEST_FILE, job_directory / INPUT_FILE
    return [
        str(node),
        f"--max-old-space-size={max_memory_mb // 2}",
        "--permission",
        f"--allow-fs-read={script}",
        f"--allow-fs-read={installed}",
        f"--allow-fs-read={request}",
        f"--allow-fs-read={source}",
        f"--allow-fs-write={job_directory / OUTPUT_DIR}",
        f"--allow-fs-write={job_directory / RESULT_FILE}",
        "--no-warnings",
        str(script),
        "--bake",
        str(request),
        str(installed),
    ]


def _run_node(command: list[str], job_directory: Path, deadline: _Deadline, max_memory_mb: int) -> int:
    """Run the command under the memory limit; the exit code, with Node.js's standard error kept in the job directory."""
    try:
        run = run_tool_to_file_with_exit_code(
            command,
            tool_name="cyberchef bake",
            stdout_path=job_directory / STDOUT_FILE,
            timeout_seconds=deadline.remaining(),
            accepted_exit_codes=_ANY_EXIT_CODE,
            cwd=job_directory,
            memory_limit_bytes=max_memory_mb * _MIB,
            env=_environment(),
        )
    except RuntimeError as exc:
        text = str(exc)
        if text.startswith(f"{_E_TOOL_TIMEOUT}:"):
            raise AdhocJobFailure(_E_ADHOC_TIMEOUT, text.removeprefix(f"{_E_TOOL_TIMEOUT}:").strip()) from exc
        if text.startswith(f"{_E_TOOL_EXEC_FAILED}:"):
            raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, text.removeprefix(f"{_E_TOOL_EXEC_FAILED}:").strip()) from exc
        raise
    (job_directory / STDERR_FILE).write_text(run.stderr, encoding="utf-8")
    return run.returncode


def _result(job_directory: Path, returncode: int, max_memory_mb: int) -> dict[str, Any]:
    """What the script wrote, or the failure of a run that wrote nothing (the process died, which a memory limit looks like)."""
    path = job_directory / RESULT_FILE
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = None
    if not isinstance(result, dict) or returncode != 0:
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, f"{_memory_message(max_memory_mb)} (exit code {returncode})")
    return result


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


def _remove_temporary_files(job_directory: Path) -> int:
    """Remove the three files and the output directory, each attempted whatever happened to the others; how many entries could not be removed."""
    left = 0
    for name in _TEMPORARY_FILES:
        try:
            _unlink(job_directory / name)
        except OSError:
            left += 1
    shutil.rmtree(job_directory / OUTPUT_DIR, ignore_errors=True)
    if (job_directory / OUTPUT_DIR).exists():
        left += sum(1 for _ in (job_directory / OUTPUT_DIR).rglob("*")) or 1
    return left


@contextlib.contextmanager
def run_bake(  # noqa: PLR0913 -- the job, its artifact, the server's tool config and bound, and the worker's two hooks
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    target: EvidenceTarget | None,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    check_canceled: Callable[[str], None],
    progress: BakeProgress,
    derivation: bool,
) -> Iterator[BakeOutput]:
    """Run the recipe on the input and yield how it ended; the four temporary files are removed when the block ends, however it ends.

    A failure is the job's: the output over its bound (``E_ADHOC_OUTPUT_TOO_LARGE``, or ``E_ADHOC_DUMP_TOO_LARGE`` for a derivation),
    a recipe CyberChef rejected (``E_TOOL_EXEC_FAILED`` with its reason), the process dying (the same code, worded without a cause),
    the time (``E_ADHOC_TIMEOUT``). The caller reads the output inside the block (an analysis) or moves it (a derivation).
    """
    job_alias = job_dir(case_dir, operation_id)  # as configured (a relative cases directory stays lexical): only the redaction names it
    job_directory = job_alias.resolve()  # once: every later use, the launch included, is of this path
    deadline = _Deadline(timeout_seconds)
    max_memory_mb = int(job["max_memory_mb"])
    max_output = int(job["max_output_bytes"])
    try:
        node = _tool_executable(tools_config_path, "node")
        installed = _installed(tools_config_path)
        launch = _Launch.of(node, installed, job_directory, job_alias)
        check_canceled("the input was written")
        write_input(job, target, job_directory / INPUT_FILE, progress, check_canceled)
        recipe = job["args"]["recipe"]
        (job_directory / REQUEST_FILE).write_text(
            json.dumps(
                {
                    "recipe": recipe,
                    "operations": _canonical_names(recipe),
                    "input": INPUT_FILE,
                    "output_dir": OUTPUT_DIR,
                    "output": OUTPUT_FILE,
                    "result": RESULT_FILE,
                    "max_output_bytes": max_output,
                    "max_output_files": int(job.get("max_output_files", 1)),
                    "write_list": derivation,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (job_directory / OUTPUT_DIR).mkdir()
        check_canceled("cyberchef was started")
        returncode = _run_node(_command(launch, max_memory_mb), job_directory, deadline, max_memory_mb)
        result = _result(job_directory, returncode, max_memory_mb)
        progress.tool_version = str(result["tool"]) if isinstance(result.get("tool"), str) else None
        yield _outcome(
            job_directory,
            result,
            progress,
            max_memory_mb=max_memory_mb,
            max_output=max_output,
            max_files=int(job.get("max_output_files", 1)),
            derivation=derivation,
            server_paths=_server_paths(launch),
            keep_tool_error="input_ref" not in job,
        )
    finally:
        left = _remove_temporary_files(job_directory)
        if left:
            # Never a clean report over evidence left behind: a job that was ending well ends as a failure; one that was failing keeps its
            # own failure and says in the finish record how many files stayed. The names and contents are not shown.
            progress.facts["temporary_files_left"] = left
            if sys.exc_info()[1] is None:
                msg = (
                    f"{left} temporary file(s) holding the recipe or the input could not be removed from the job directory; "
                    "they stay there until the job is deleted"
                )
                raise AdhocJobFailure(_E_INTERNAL, msg)


def _node_root(node: Path) -> Path:
    return node.parent.parent if node.parent.name == _NODE_BIN_DIRECTORY else node.parent


def _server_paths(launch: _Launch) -> list[tuple[Path, str]]:
    """The server's paths a CyberChef sentence may quote and what each is replaced by: the job directory, CyberChef's and Node.js's installs.

    The canonical paths the process was started with and the configured aliases are both named; they are the ones taken for the launch, so a
    link changed during the job cannot replace the path the process used.
    """
    node_alias, installed_alias, job_alias = launch.aliases
    return [
        (launch.job_directory, "<job>"),
        (job_alias, "<job>"),
        (launch.installed, "<cyberchef>"),
        (installed_alias, "<cyberchef>"),
        (_node_root(launch.node), "<node>"),
        (_node_root(node_alias), "<node>"),
    ]


def _without_server_paths(text: str, paths: list[tuple[Path, str]]) -> str:
    """``text`` with each server path (as written natively, with ``/``, and as a file URL) replaced; the longest first, so a path inside another is whole."""
    forms = [(form, label) for path, label in paths for form in {str(path), path.as_posix(), path.as_uri()}]
    for form, label in sorted(forms, key=lambda item: len(item[0]), reverse=True):
        text = text.replace(form, label)
    return text


def _sentence(raw: object, paths: list[tuple[Path, str]]) -> str:
    """CyberChef's sentence for ``tool_error``: server paths replaced, then at most 2,000 code points, a lone surrogate replaced."""
    text = _without_server_paths(str(raw), paths).encode("utf-8", "replace").decode("utf-8")
    return text[:_MAX_REASON_CHARS]


def _outcome(  # noqa: PLR0913 -- the result, the job's bounds, and the facts the failure records
    job_directory: Path,
    result: dict[str, Any],
    progress: BakeProgress,
    *,
    max_memory_mb: int,
    max_output: int,
    max_files: int,
    derivation: bool,
    server_paths: list[tuple[Path, str]],
    keep_tool_error: bool = True,
) -> BakeOutput:
    """The output of a run that wrote a result, or the failure the result names.

    ``keep_tool_error`` is ``False`` for a job whose input is an ``input_ref``: CyberChef's sentence can quote the input, and no record may hold a referenced value.
    """
    if result.get("ok") is True:
        directory = job_directory / OUTPUT_DIR
        if result.get("type") == "files":
            items = tuple(
                Item(int(entry["index"]), str(entry["name"]), int(entry["size"]), directory / str(int(entry["index"])))
                for entry in result.get("files", [])
            )
            return BakeOutput(kind="files", size=int(result["size"]), path=directory, sha256="", dish="List<File>", items=items)
        output = directory / OUTPUT_FILE
        return BakeOutput(kind=result["type"], size=int(result["size"]), path=output, sha256=sha256_of_file(output), dish=str(result.get("dish", "")))
    kind = result.get("kind")
    if kind == "too_large":
        written = int(result.get("size", 0))
        if derivation:
            msg = f"the recipe's output is {written} bytes, over the limit of {max_output}; narrow the input range or end the recipe with an operation that reduces the output"
            raise AdhocJobFailure(_E_ADHOC_DUMP_TOO_LARGE, msg, {"max_bytes": max_output, "written_bytes": written})
        raise AdhocJobFailure(_E_ADHOC_OUTPUT_TOO_LARGE, cyberchef.TOO_LARGE_MESSAGE, {"max_output_bytes": max_output, "written_bytes": written})
    if kind == "too_many_files":
        count = int(result.get("count", 0))
        msg = (
            f"the recipe's output is a list of {count} items, over the limit of {max_files} (mcp.adhoc.cyberchef.max_output_files); narrow the input"
        )
        raise AdhocJobFailure(_E_ADHOC_DUMP_TOO_LARGE, msg, {"max_files": max_files, "file_count": count})
    if kind == "memory":
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, _memory_message(max_memory_mb))
    if kind == "list_in_the_middle":
        msg = f"{result.get('operation', 'an operation')} produces a list of files, which no later operation of the recipe can take; end the recipe there"
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, msg)
    # The finish record says only the operation and the kind of error: CyberChef's sentence can quote the input or an argument, so it is kept
    # in job.json as ``tool_error`` (deleted with the job), with the server's paths replaced. Node.js's diagnostics and the stack are only in
    # the job directory's standard error file.
    operation = str(result.get("operation", "the recipe"))
    name = str(result.get("error_name", "Error"))
    name = name if _ERROR_NAME.fullmatch(name) else "Error"
    if keep_tool_error:
        progress.extra_fields["tool_error"] = _sentence(result.get("message", ""), server_paths)
    raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, f"{operation}: CyberChef rejected the operation or its arguments ({name})")


def run_analysis(  # noqa: PLR0913 -- the job, its artifact, the server's tool config and bounds, and the worker's two hooks
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    target: EvidenceTarget | None,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    check_canceled: Callable[[str], None],
    progress: BakeProgress,
) -> None:
    """An analysis: the recipe's output as text, in rows of ``line``, ``part`` and ``text``; output that is not text ends the job.

    A job that fails keeps no result, whichever step failed: the rows are discarded also when only the cleanup after them did (a
    published ``result.jsonl`` belongs to a completed job).
    """
    result_path = result_jsonl_path(case_dir, operation_id)
    try:
        with run_bake(
            case_dir,
            operation_id,
            job,
            target,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            check_canceled=check_canceled,
            progress=progress,
            derivation=False,
        ) as output:
            if output.kind != "files":
                progress.facts["output_sha256"] = output.sha256
            if output.kind != "text":
                not_text = cyberchef.NOT_TEXT_LIST_MESSAGE if output.kind == "files" else cyberchef.NOT_TEXT_MESSAGE
                raise AdhocJobFailure(_E_ADHOC_OUTPUT_NOT_TEXT, not_text)  # noqa: TRY301 -- the one handler below discards the rows of any failure
            # Read line by line, ending a line at LF only and translating nothing, so ``max_rows`` and a cancel stop it without the
            # whole output having been split (the Node process's limit does not bound this worker).
            with output.path.open(encoding="utf-8", newline="\n") as handle:
                _store_rows(
                    cyberchef.rows_from_lines(handle),
                    result_path,
                    table.result_columns(cyberchef.ANALYSIS_COLUMNS),
                    max_rows=max_rows,
                    check_canceled=check_canceled,
                    progress=progress,
                )
    except BaseException:
        _discard_rows(result_path, progress)
        progress.result_bytes = progress.result_sha256 = None
        progress.facts.pop("output_sha256", None)
        raise
