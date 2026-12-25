# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Launching the external analysis tools a runner drives.

Every tool is started with an argv list and ``shell=False`` so no command string
is ever assembled: that avoids argument injection, and it needs no shell script,
which a Windows host that enforces AppLocker (PowerShell in Constrained Language
Mode) may refuse to run.
"""

from __future__ import annotations

import collections
import contextlib
import ctypes
import errno
import importlib
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from atoami.core.operation_control import current_operation_canceled

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
    from pathlib import Path
    from typing import IO

_IS_WINDOWS = sys.platform == "win32"
_IS_LINUX = sys.platform.startswith("linux")

if _IS_WINDOWS:
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]

    class _JobObjectBasicAccountingInformation(ctypes.Structure):
        """``JOBOBJECT_BASIC_ACCOUNTING_INFORMATION``; only ``ActiveProcesses`` is read."""

        _fields_ = (
            ("TotalUserTime", ctypes.c_int64),
            ("TotalKernelTime", ctypes.c_int64),
            ("ThisPeriodTotalUserTime", ctypes.c_int64),
            ("ThisPeriodTotalKernelTime", ctypes.c_int64),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        )

    class _ThreadEntry32(ctypes.Structure):
        """``THREADENTRY32``; the tool's only thread is found by its owning process."""

        _fields_ = (
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ThreadID", wintypes.DWORD),
            ("th32OwnerProcessID", wintypes.DWORD),
            ("tpBasePri", wintypes.LONG),
            ("tpDeltaPri", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
        )

    class _JobObjectBasicLimitInformation(ctypes.Structure):
        """``JOBOBJECT_BASIC_LIMIT_INFORMATION``; only ``LimitFlags`` is set."""

        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class _IoCounters(ctypes.Structure):
        """``IO_COUNTERS``; a member of the extended limit structure, never read."""

        _fields_ = tuple(
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        )

    class _JobObjectExtendedLimitInformation(ctypes.Structure):
        """``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``."""

        _fields_ = (
            ("BasicLimitInformation", _JobObjectBasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
    _CREATE_SUSPENDED = 0x00000004
    _TH32CS_SNAPTHREAD = 0x00000004
    _THREAD_SUSPEND_RESUME = 0x0002
    _RESUME_THREAD_FAILED = 0xFFFFFFFF
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    # Declared rather than left to ctypes' defaults: an undeclared restype is a C int,
    # which truncates a 64-bit HANDLE into an unusable one without any error.
    _kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD)
    _kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Thread32First.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ThreadEntry32))
    _kernel32.Thread32First.restype = wintypes.BOOL
    _kernel32.Thread32Next.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ThreadEntry32))
    _kernel32.Thread32Next.restype = wintypes.BOOL
    _kernel32.OpenThread.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenThread.restype = wintypes.HANDLE
    _kernel32.ResumeThread.argtypes = (wintypes.HANDLE,)
    _kernel32.ResumeThread.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL

#: How long a single wait slice drains the tool's pipes before cancellation and the
#: timeout are re-checked.
_WAIT_SLICE_SECONDS = 0.1

#: Grace between asking the tool's process tree to stop and forcing it.
_TERMINATE_GRACE_SECONDS = 5.0

#: Bound on the OS tree-termination command itself. It walks the tree, so it is not
#: instantaneous, but waiting on it without a bound makes a refused termination
#: indistinguishable from a slow one and never returns.
_TREE_STOP_TIMEOUT_SECONDS = 30.0

#: Last bound on draining the pipes after the direct child was force-killed. A
#: descendant that inherited them holds the write end open, so EOF may never arrive
#: and this is what keeps the wait finite (docs/design/07「キャンセル完了条件」).
_FINAL_DRAIN_SECONDS = 5.0

#: Bound on waiting for the tree to actually empty out after it was told to stop.
#: Termination is asynchronous, so a process leaves its job or its group a moment
#: after it is killed.
_STOP_CONFIRM_SECONDS = 5.0

#: Linux: ``prctl(PR_SET_PDEATHSIG, ...)``, resolved here because the child that uses it
#: runs between ``fork`` and ``exec``, where loading a library is not safe.
_PR_SET_PDEATHSIG = 1
_PRCTL: Any = ctypes.CDLL(None, use_errno=True).prctl if _IS_LINUX else None

#: Linux: the ``resource`` module, imported here for the same reason (the forked child sets ``RLIMIT_DATA`` with it).
_RESOURCE: Any = importlib.import_module("resource") if _IS_LINUX else None

#: A memory limit that could not be set is a failure of the run, never a run without it: the tool is not started (ADR-0183).
_E_TOOL_EXEC_FAILED = "E_TOOL_EXEC_FAILED"

#: What a Windows venv's ``python.exe`` says when the Python it was made from is gone. uv's launcher (for a Python uv manages) reports
#: any failed start, so only "file not found" and "path not found" (os error 2 and 3) count: antivirus software stopping it does not.
_BASE_PYTHON_GONE: Final = re.compile(r"No Python at |error: uv trampoline failed to spawn Python child process\s.*\(os error [23]\)", re.DOTALL)


def _tree_spawn_kwargs(memory_limit_bytes: int | None = None) -> dict[str, Any]:
    """The ``Popen`` arguments that place a tool in a boundary and tie it to this worker.

    ``memory_limit_bytes`` is the most memory the tool's process may have (``RLIMIT_DATA`` on Linux: the data segment and the private
    writable mappings; a job object's process memory limit on Windows, set in :func:`_tree_boundary`). A platform that can do neither
    refuses here, so the tool is not started without the limit it was asked to run under.

    POSIX: give the tool its own session so its PID doubles as its process group ID and
    killpg reaches the children it spawned; ``setsid`` runs in the child before the exec,
    so the group owns the tool from its first instruction.  On Linux the child also asks
    for SIGKILL when this worker ends (docs/design/07「外部ツールの停止」, ADR-0081).
    Windows has no equivalent of the session at creation time, so the tool is created
    suspended and only released once the job object holds it -- see :func:`_tree_boundary`.
    """
    if _IS_WINDOWS:
        return {"creationflags": _CREATE_SUSPENDED}
    if not _IS_LINUX:
        if memory_limit_bytes is not None:
            msg = f"{_E_TOOL_EXEC_FAILED}: a memory limit cannot be set on {sys.platform}, so the tool was not started"
            raise RuntimeError(msg)
        return {"start_new_session": True}
    return {"start_new_session": True, "preexec_fn": _die_with_parent(os.getpid(), memory_limit_bytes)}


def _die_with_parent(parent_pid: int, memory_limit_bytes: int | None = None) -> Callable[[], None]:
    """A ``preexec_fn`` that makes the child die with the worker that is starting it.

    The signal follows the thread that created the child, so the starting thread must
    wait for the tool (it does).  The worker may already be gone by the time the request
    lands, in which case the signal is never sent: the changed parent says so, and the
    child ends instead of running the tool unattended.  Only a ``prctl`` and a ``setrlimit`` resolved before
    the fork and ``getppid`` are used, as nothing else is safe in a forked child.

    With ``memory_limit_bytes`` the child also sets ``RLIMIT_DATA`` to it, before the exec; a limit the kernel refuses raises in the
    child, so ``Popen`` fails and the tool is never started without it.
    """
    prctl, sigkill = _PRCTL, signal.SIGKILL  # type: ignore[attr-defined,unused-ignore]
    setrlimit = _RESOURCE.setrlimit if memory_limit_bytes is not None else None
    rlimit_data = _RESOURCE.RLIMIT_DATA if memory_limit_bytes is not None else None

    def _bind() -> None:
        prctl(_PR_SET_PDEATHSIG, sigkill)
        if os.getppid() != parent_pid:
            os._exit(1)
        if setrlimit is not None:
            setrlimit(rlimit_data, (memory_limit_bytes, memory_limit_bytes))

    return _bind


#: ``config/tools.yaml`` key of the .NET runtime a ``.dll`` tool is launched through, and
#: the failure when a run needs it but it is unset (docs/design/05「run時のtools必須条件」).
DOTNET_TOOL_KEY = "dotnet"
DOTNET_REQUIRED_ERROR = f"E_CONFIG_TOOL_DOTNET_REQUIRED: config.tools.{DOTNET_TOOL_KEY} is required"

#: The runtime for the runner currently executing; BaseRunner.run sets it for the span of
#: one ``_run`` so no runner carries its own ``.dll`` branch (docs/design/08「外部ツールの起動」).
_DOTNET_HOST: ContextVar[Path | None] = ContextVar("dotnet_host", default=None)

#: Set over the parent's environment for a ``.dll`` tool. .NET formats dates with its
#: culture, calendar and time separator included, and on Linux takes that culture from
#: ``LC_ALL``, ``LC_MESSAGES`` and ``LANG``; ``C.UTF-8`` is the invariant culture, with
#: ICU still loaded (docs/design/08「.NETツールのカルチャ」, ADR-0033).
_DOTNET_ENVIRONMENT = {"LC_ALL": "C.UTF-8"}


def is_dotnet_assembly(tool_path: Path | str) -> bool:
    """Whether a tool path names a framework-dependent .NET assembly rather than an executable."""
    return str(tool_path).lower().endswith(".dll")


@contextlib.contextmanager
def dotnet_host(dotnet_path: Path | None) -> Iterator[None]:
    """Launch ``.dll`` tools through ``dotnet_path`` for the duration of the block."""
    token = _DOTNET_HOST.set(dotnet_path)
    try:
        yield
    finally:
        _DOTNET_HOST.reset(token)


def _launch_argv(command: Sequence[str]) -> list[str]:
    """Return the argv to spawn: ``[dotnet, <dll>, ...]`` for a ``.dll`` tool, else ``command``.

    A ``.dll`` cannot be executed directly on any platform, so the rule depends on the
    path alone, never on the platform (docs/design/05「EZ ToolsのLinuxでの実行」).
    """
    argv = list(command)
    if not argv or not is_dotnet_assembly(argv[0]):
        return argv
    dotnet_path = _DOTNET_HOST.get()
    if dotnet_path is None:
        # `run` checks this before the case is locked; this is the backstop for a caller
        # that reaches a runner without going through it.
        msg = f"{DOTNET_REQUIRED_ERROR} to launch {argv[0]}"
        raise ValueError(msg)
    require_tool(dotnet_path, DOTNET_TOOL_KEY)
    return [str(dotnet_path), *argv]


def _launch_env(command: Sequence[str]) -> dict[str, str] | None:
    """Return the environment to spawn with: the parent's, with the culture pinned for a ``.dll`` tool.

    None, which inherits the parent's environment unchanged, for every other tool.
    """
    if not command or not is_dotnet_assembly(command[0]):
        return None
    return {**os.environ, **_DOTNET_ENVIRONMENT}


def require_tool(tool_path: Path, tool_name: str) -> None:
    """Raise the documented E_TOOL_NOT_FOUND error when the executable is absent."""
    if not tool_path.exists():
        msg = f"E_TOOL_NOT_FOUND: {tool_name} executable not found: {tool_path}"
        raise FileNotFoundError(msg)


def require_input_dir(input_path: Path, label: str) -> None:
    """Raise the documented E_INPUT_NOT_FOUND error when the input directory is absent."""
    if not input_path.exists() or not input_path.is_dir():
        msg = f"E_INPUT_NOT_FOUND: {label} not found or not directory: {input_path}"
        raise FileNotFoundError(msg)


def require_input_path(input_path: Path, label: str) -> None:
    """Raise E_INPUT_NOT_FOUND when the input is neither a readable file nor a directory.

    For runners whose capability accepts both a single-file and a directory artifact
    type (docs/design/08-runner-contract.md, "単一ファイル型と対のディレクトリ型を
    両方受理する場合"). Which of the two it is decides the tool's input switch, so the
    check cannot commit to either shape.
    """
    if not input_path.exists():
        msg = f"E_INPUT_NOT_FOUND: {label} not found: {input_path}"
        raise FileNotFoundError(msg)
    if not input_path.is_file() and not input_path.is_dir():
        msg = f"E_INPUT_NOT_FOUND: {label} is neither a file nor a directory: {input_path}"
        raise FileNotFoundError(msg)


def run_tool(  # noqa: PLR0913 -- the command and its five keyword options
    command: Sequence[str],
    *,
    tool_name: str,
    timeout_seconds: float | None = None,
    accepted_exit_codes: Collection[int] = (0,),
    cwd: Path | None = None,
    keep_line_ends: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run an external tool and translate an exit other than ``accepted_exit_codes`` into E_TOOL_EXEC_FAILED.

    The completed process is returned so callers can still inspect stdout/stderr
    for their own diagnostics (RECmd reports them when its output file is missing).
    A caller that accepts more than 0 reads ``returncode`` to tell what it got
    (the EZ Tools that walk a directory accept 1, docs/design/08「EZ Toolsの終了コード」).

    The tool runs in the parent's working directory unless ``cwd`` is given. Only a tool that writes side files there
    needs one (Hayabusa's error log, docs/design/08「Hayabusaの起動」); a relative executable is then read against it,
    so pass the command with absolute paths.

    Text mode turns ``\\r\\n`` and a lone ``\\r`` into ``\\n``. With ``keep_line_ends`` the output is decoded as it was
    written, so a ``\\r`` inside a file name the tool printed stays one (ADR-0242).
    """
    text_mode: dict[str, Any] = {} if keep_line_ends else {"text": True, "encoding": "utf-8", "errors": "replace"}
    process = subprocess.Popen(  # noqa: S603 -- argv list, shell=False; see module docstring
        _launch_argv(command),
        env=_launch_env(command),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **text_mode,
        **_tree_spawn_kwargs(),
    )
    with _tree_boundary(process, tool_name) as tree:
        completed = _wait_for_process(process, tree=tree, tool_name=tool_name, timeout_seconds=timeout_seconds)
    if keep_line_ends:
        completed = subprocess.CompletedProcess(
            completed.args,
            completed.returncode,
            _decoded(completed.stdout),
            _decoded(completed.stderr),
        )
    _raise_for_returncode(
        completed.returncode,
        tool_name=tool_name,
        detail=completed.stderr,
        fallback_detail=completed.stdout,
        accepted_exit_codes=accepted_exit_codes,
    )
    return completed


def _decoded(output: bytes | str | None) -> str:
    """A pipe's output as text, decoded as UTF-8 without touching line ends."""
    return output.decode("utf-8", "replace") if isinstance(output, bytes) else output or ""


def run_tool_with_input(
    command: Sequence[str],
    chunks: Iterable[bytes],
    *,
    tool_name: str,
    timeout_seconds: float | None = None,
) -> None:
    """Run an external tool that reads its input from standard input, feeding it ``chunks``; an exit other than 0 is E_TOOL_EXEC_FAILED.

    The chunks are written by a thread of their own, and the tool's stdout and stderr are drained by two more, so this thread only
    supervises: cancellation and the timeout are checked every slice however long a write or a read of the input blocks, and stop
    the tool's whole process tree (E_CANCELED_DURING_TOOL_RUN), as for :func:`run_tool`. That ends a write blocked on a tool that
    stopped reading. A tool that exits before it has read everything is not an error of its own: the writing stops and its exit
    code and stderr say what happened. A failure of ``chunks`` itself stops the tool and is raised; standard input is not closed
    then, so that the tool cannot take the input it got for the whole of it.
    """
    process = subprocess.Popen(  # noqa: S603 -- argv list, shell=False; see module docstring
        _launch_argv(command),
        env=_launch_env(command),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **_tree_spawn_kwargs(),
    )
    stderr_chunks: list[bytes] = []
    stdout_chunks: list[bytes] = []
    feed_failures: list[BaseException] = []
    threads = [
        threading.Thread(target=_pump_bytes, args=(process.stdout, stdout_chunks), daemon=True),
        threading.Thread(target=_pump_bytes, args=(process.stderr, stderr_chunks), daemon=True),
    ]
    feeder = threading.Thread(target=_feed, args=(process.stdin, chunks, feed_failures), daemon=True)
    for thread in (*threads, feeder):
        thread.start()
    deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
    with _tree_boundary(process, tool_name) as tree:
        try:
            _supervise(process, feeder, feed_failures, threads, tree=tree, tool_name=tool_name, deadline=deadline, timeout_seconds=timeout_seconds)
        except BaseException:
            if process.poll() is None:
                _terminate_process_tree(process, tree, readers=threads)
            raise
        finally:
            with contextlib.suppress(BrokenPipeError, OSError, ValueError):
                if process.stdin is not None:
                    process.stdin.close()
            for thread in threads:
                thread.join(timeout=_FINAL_DRAIN_SECONDS)
    _raise_for_returncode(
        process.returncode,
        tool_name=tool_name,
        detail=b"".join(stderr_chunks).decode("utf-8", errors="replace"),
        fallback_detail=b"".join(stdout_chunks).decode("utf-8", errors="replace"),
    )


class ToolLaunchError(RuntimeError):
    """A tool that could not be started at all."""


@contextlib.contextmanager
def tool_output_chunks(command: Sequence[str], *, tool_name: str, chunk_size: int = 1024 * 1024) -> Iterator[Iterator[bytes]]:
    """Run an external tool whose standard output is read as it is produced; an exit other than 0 raises where the reading ends.

    The caller bounds the run: leaving the block stops the tool's process tree if it is still there, which also ends a read
    blocked on it. The iterator is meant to feed :func:`run_tool_with_input`, whose supervision cancels and times out the pair.
    """
    try:
        process = subprocess.Popen(  # noqa: S603 -- argv list, shell=False; see module docstring
            _launch_argv(command),
            env=_launch_env(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **_tree_spawn_kwargs(),
        )
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise  # a full disk is the operation's failure, not this tool's
        msg = f"E_TOOL_EXEC_FAILED: {tool_name} could not be started: {exc}"
        raise ToolLaunchError(msg) from exc
    stderr_chunks: list[bytes] = []
    drain = threading.Thread(target=_pump_bytes, args=(process.stderr, stderr_chunks), daemon=True)
    drain.start()

    def chunks() -> Iterator[bytes]:
        assert process.stdout is not None  # noqa: S101 -- the pipe was requested
        while chunk := process.stdout.read(chunk_size):
            yield chunk
        returncode = process.wait()
        drain.join(timeout=_FINAL_DRAIN_SECONDS)
        _raise_for_returncode(returncode, tool_name=tool_name, detail=b"".join(stderr_chunks).decode("utf-8", errors="replace"), fallback_detail="")

    with _tree_boundary(process, tool_name) as tree:
        try:
            yield chunks()
        finally:
            if process.poll() is None:
                _terminate_process_tree(process, tree)
            drain.join(timeout=_FINAL_DRAIN_SECONDS)


def _supervise(  # noqa: PLR0913 -- the run, its feeder, and the facts the stop check needs
    process: subprocess.Popen[bytes],
    feeder: threading.Thread,
    feed_failures: list[BaseException],
    readers: Sequence[threading.Thread],
    *,
    tree: int | None,
    tool_name: str,
    deadline: float | None,
    timeout_seconds: float | None,
) -> None:
    """Wait for the tool to exit, in slices, raising when the input failed, the run was canceled or its time is up."""
    while True:
        if feed_failures:
            raise feed_failures[0]
        try:
            process.wait(timeout=_WAIT_SLICE_SECONDS)
        except subprocess.TimeoutExpired:
            _stop_if_due(process, tree=tree, tool_name=tool_name, deadline=deadline, timeout_seconds=timeout_seconds, readers=readers)
            continue
        break
    feeder.join(timeout=_FINAL_DRAIN_SECONDS)
    if feed_failures:
        raise feed_failures[0]


def _pump_bytes(pipe: IO[bytes] | None, chunks: list[bytes]) -> None:
    """Collect one of the tool's output pipes whole, so that it never blocks on a full pipe."""
    try:
        if pipe is not None:
            chunks.append(pipe.read())
    except (OSError, ValueError):
        pass


def _feed(stdin: IO[bytes] | None, chunks: Iterable[bytes], failures: list[BaseException]) -> None:
    """Write ``chunks`` to the tool's standard input and close it.

    A tool that has gone ends the writing quietly (its exit says why): only the write and the close are read that way. Whatever
    advancing ``chunks`` raises, of any kind, goes to ``failures`` with standard input left open, because closing it would tell the
    tool that the input so far was all of it.
    """
    if stdin is None:  # pragma: no cover -- the pipe was requested
        return
    try:
        iterator = iter(chunks)
    except BaseException as exc:  # noqa: BLE001 -- an iterable may open its source here; handed to the supervising thread, which raises it
        failures.append(exc)
        return
    while True:
        try:
            chunk = next(iterator)
        except StopIteration:
            break
        except BaseException as exc:  # noqa: BLE001 -- handed to the supervising thread, which raises it
            failures.append(exc)
            return
        try:
            stdin.write(chunk)
        except (BrokenPipeError, OSError, ValueError):
            break
    with contextlib.suppress(BrokenPipeError, OSError, ValueError):
        stdin.close()


def _stop_if_due(  # noqa: PLR0913 -- the run, the facts the stop check needs and what drains it
    process: subprocess.Popen[bytes],
    *,
    tree: int | None,
    tool_name: str,
    deadline: float | None,
    timeout_seconds: float | None,
    readers: Sequence[threading.Thread],
) -> None:
    """Stop the tool's tree and raise when the run was canceled or its time is up."""
    if current_operation_canceled():
        survivors = _terminate_process_tree(process, tree, readers=readers)
        msg = _with_survivors(f"E_CANCELED_DURING_TOOL_RUN: cancellation requested while {tool_name} was running", survivors)
        raise RuntimeError(msg)
    if deadline is not None and time.monotonic() >= deadline:
        survivors = _terminate_process_tree(process, tree, readers=readers)
        raise _timeout_error(tool_name=tool_name, timeout_seconds=timeout_seconds, survivors=survivors)


#: How much of its standard error a piped run keeps: the first lines say what failed, and a hostile input can make a tool print without end.
PIPED_STDERR_BYTES = 64 * 1024
_PIPED_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True)
class PipedToolRun:
    """How a piped run ended: its exit code, the start of its standard error, and whether the consumer asked for it to be stopped."""

    returncode: int
    stderr: bytes
    stopped_early: bool


def run_tool_piped(  # noqa: PLR0913 -- the command, what it reads and who takes its output, and the bounds on the run
    command: Sequence[str],
    *,
    tool_name: str,
    stdin_data: bytes,
    consume: Callable[[bytes], bool],
    timeout_seconds: float | None = None,
    cwd: Path | None = None,
    memory_limit_bytes: int | None = None,
    env: Mapping[str, str] | None = None,
    on_stderr: Callable[[bytes], None] | None = None,
) -> PipedToolRun:
    """Run a tool that is given ``stdin_data`` and hand its standard output, as bytes, to ``consume`` while it runs.

    For a tool whose output must be bounded as it arrives, or whose input must not be on its command line (a password). ``consume``
    gets each chunk and returns ``False`` to have the whole process tree stopped. No exit code is an error here: the caller reads
    ``returncode``. Cancellation, the timeout and the memory limit are those of :func:`run_tool_to_file_with_exit_code`; what
    ``consume`` raises stops the tool and is raised. ``on_stderr`` gets every chunk of standard error as it arrives, beyond what is kept.
    """
    try:
        process = subprocess.Popen(  # noqa: S603 -- argv list, shell=False; see module docstring
            _launch_argv(command),
            env=_launch_env(command) if env is None else dict(env),
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **_tree_spawn_kwargs(memory_limit_bytes),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if memory_limit_bytes is None:
            raise
        msg = (
            f"{_E_TOOL_EXEC_FAILED}: {tool_name}: the memory limit of {memory_limit_bytes} bytes could not be set, so the tool was not started: {exc}"
        )
        raise RuntimeError(msg) from exc
    stderr_chunks: list[bytes] = []
    failures: list[BaseException] = []
    stop = threading.Event()
    threads = [
        threading.Thread(target=_pump_consumer, args=(process.stdout, consume, stop, failures), daemon=True),
        threading.Thread(target=_pump_head, args=(process.stderr, stderr_chunks, PIPED_STDERR_BYTES, on_stderr, failures), daemon=True),
        threading.Thread(target=_feed, args=(process.stdin, [stdin_data], failures), daemon=True),
    ]
    for thread in threads:
        thread.start()
    deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
    with _tree_boundary(process, tool_name, memory_limit_bytes) as tree:
        try:
            stopped_early = _await_piped(
                process, threads[:2], stop, failures, tree=tree, tool_name=tool_name, deadline=deadline, timeout_seconds=timeout_seconds
            )
        except BaseException:
            stop.set()
            if process.poll() is None:
                _terminate_process_tree(process, tree, readers=threads[:2])
            raise
        finally:
            for thread in threads:
                thread.join(timeout=_FINAL_DRAIN_SECONDS)
    if failures:
        raise failures[0]
    return PipedToolRun(returncode=process.returncode, stderr=b"".join(stderr_chunks), stopped_early=stopped_early or stop.is_set())


def _await_piped(  # noqa: PLR0913 -- the run, its readers and the facts the stop check needs
    process: subprocess.Popen[bytes],
    readers: Sequence[threading.Thread],
    stop: threading.Event,
    failures: list[BaseException],
    *,
    tree: int | None,
    tool_name: str,
    deadline: float | None,
    timeout_seconds: float | None,
) -> bool:
    """Wait for the tool and then for both readers to take what it left in the pipes; whether the tool was stopped for the consumer.

    Standard output and standard error are read to their ends within the run's time: a result is never settled on part of either.
    """
    stopped_early = False
    while process.poll() is None or any(reader.is_alive() for reader in readers):
        if failures:
            raise failures[0]
        if stop.is_set() and process.poll() is None:
            stopped_early = True
            _terminate_process_tree(process, tree, readers=readers)
        if process.poll() is None:
            try:
                process.wait(timeout=_WAIT_SLICE_SECONDS)
            except subprocess.TimeoutExpired:
                _stop_if_due(process, tree=tree, tool_name=tool_name, deadline=deadline, timeout_seconds=timeout_seconds, readers=readers)
            continue
        # The tool has exited; the rest of its output is still read within the run's time, and a cancel is still noticed.
        pending = next((reader for reader in readers if reader.is_alive()), None)
        if pending is None:
            continue
        pending.join(timeout=_WAIT_SLICE_SECONDS)
        if pending.is_alive():
            _stop_if_due(process, tree=tree, tool_name=tool_name, deadline=deadline, timeout_seconds=timeout_seconds, readers=readers)
    return stopped_early


def _pump_consumer(pipe: IO[bytes] | None, consume: Callable[[bytes], bool], stop: threading.Event, failures: list[BaseException]) -> None:
    """Hand each chunk of ``pipe`` to ``consume``; once it has asked to stop or failed, the rest is read and dropped so the tool can end."""
    if pipe is None:  # pragma: no cover -- the pipe was requested
        return
    while True:
        try:
            chunk = pipe.read1(_PIPED_CHUNK_BYTES)  # type: ignore[attr-defined]  # a buffered pipe
        except (OSError, ValueError):
            return
        if not chunk:
            return
        if stop.is_set() or failures:
            continue
        try:
            if not consume(chunk):
                stop.set()
        except BaseException as exc:  # noqa: BLE001 -- handed to the supervising thread, which raises it
            failures.append(exc)


def _pump_head(
    pipe: IO[bytes] | None, chunks: list[bytes], limit: int, on_chunk: Callable[[bytes], None] | None, failures: list[BaseException]
) -> None:
    """Keep the first ``limit`` bytes of ``pipe``, hand every chunk to ``on_chunk``, and drain the rest, so that the tool never blocks on it."""
    kept = 0
    try:
        while pipe is not None and (chunk := pipe.read(_PIPED_CHUNK_BYTES)):
            if on_chunk is not None and not failures:
                try:
                    on_chunk(chunk)
                except BaseException as exc:  # noqa: BLE001 -- handed to the supervising thread, which raises it
                    failures.append(exc)
            if kept < limit:
                chunks.append(chunk[: limit - kept])
                kept += len(chunks[-1])
    except (OSError, ValueError):
        pass


@dataclass(frozen=True)
class FileToolRun:
    """A tool run that streamed its stdout to a file: the exit code and the captured stderr."""

    returncode: int
    stderr: str


def run_tool_to_file(
    command: Sequence[str],
    *,
    tool_name: str,
    stdout_path: Path,
    timeout_seconds: float | None = None,
) -> str:
    """Run a tool that writes its result to stdout, streaming it straight to a file.

    Volatility renders to stdout and a single plugin can emit hundreds of megabytes,
    so the output must never be buffered in the worker's memory the way
    ``capture_output=True`` would (docs/design/08-runner-contract.md).  Returns the
    captured stderr for diagnostics.
    """
    return run_tool_to_file_with_exit_code(command, tool_name=tool_name, stdout_path=stdout_path, timeout_seconds=timeout_seconds).stderr


def run_tool_to_file_with_exit_code(  # noqa: PLR0913 -- the command, where its output goes, the two bounds on the run and its working directory
    command: Sequence[str],
    *,
    tool_name: str,
    stdout_path: Path,
    timeout_seconds: float | None = None,
    accepted_exit_codes: Collection[int] = (0,),
    cwd: Path | None = None,
    memory_limit_bytes: int | None = None,
    env: Mapping[str, str] | None = None,
) -> FileToolRun:
    """``run_tool_to_file`` for a caller that accepts more than exit code 0 and needs to know which it got.

    ``memory_limit_bytes`` bounds the tool's process (see :func:`_tree_spawn_kwargs`); when it cannot be set the tool is not started and
    the run fails with ``E_TOOL_EXEC_FAILED``. ``env`` is the whole environment the tool runs in, for a caller that must not hand it
    what the server's own holds (``NODE_OPTIONS`` can widen Node.js's permissions); without it the tool gets the usual one.
    """
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    with stdout_path.open("wb") as stdout_file:
        process = _start_with_limit(command, tool_name=tool_name, cwd=cwd, stdout=stdout_file, memory_limit_bytes=memory_limit_bytes, env=env)
        with _tree_boundary(process, tool_name, memory_limit_bytes) as tree:
            completed = _wait_for_process(process, tree=tree, tool_name=tool_name, timeout_seconds=timeout_seconds)

    stderr_text = completed.stderr.decode("utf-8", errors="replace") if completed.stderr else ""
    _raise_for_returncode(completed.returncode, tool_name=tool_name, detail=stderr_text, accepted_exit_codes=accepted_exit_codes)
    return FileToolRun(returncode=completed.returncode, stderr=stderr_text)


def _start_with_limit(  # noqa: PLR0913 -- the command, where it runs, where its output goes, its limit and its environment
    command: Sequence[str],
    *,
    tool_name: str,
    cwd: Path | None,
    stdout: IO[bytes],
    memory_limit_bytes: int | None,
    env: Mapping[str, str] | None,
) -> subprocess.Popen[bytes]:
    """Start the tool with its output to ``stdout``; with a memory limit, a start that fails because the limit could not be set is that failure."""
    try:
        return subprocess.Popen(  # noqa: S603 -- argv list, shell=False; see module docstring
            _launch_argv(command),
            env=_launch_env(command) if env is None else dict(env),
            cwd=cwd,
            stdout=stdout,
            stderr=subprocess.PIPE,
            **_tree_spawn_kwargs(memory_limit_bytes),
        )
    except subprocess.SubprocessError as exc:
        if memory_limit_bytes is None:
            raise
        msg = (
            f"{_E_TOOL_EXEC_FAILED}: {tool_name}: the memory limit of {memory_limit_bytes} bytes could not be set, so the tool was not started: {exc}"
        )
        raise RuntimeError(msg) from exc


@dataclass(frozen=True)
class StreamedToolRun:
    """How a :func:`run_tool_streaming` run ended: the exit code, the captured stderr, and whether the consumer stopped the tool."""

    returncode: int
    stderr: str
    stopped_early: bool


#: How many stdout lines wait between the tool and its consumer; more would grow the worker's
#: memory instead of slowing the tool down (docs/design/08-runner-contract.md).
_STREAM_QUEUE_LINES = 256

#: The queue token that says the stdout pump reached EOF.
_STREAM_END = object()


def run_tool_streaming(  # noqa: PLR0913 -- the command, the consumer, and the three bounds on the run are separate facts
    command: Sequence[str],
    *,
    tool_name: str,
    consume: Callable[[Iterator[str]], bool],
    timeout_seconds: float | None = None,
    timeout_error_code: str = "E_TOOL_TIMEOUT",
    between_lines: Callable[[], None] | None = None,
    on_stderr_line: Callable[[str], None] | None = None,
    cwd: Path | None = None,
    accepted_exit_codes: Collection[int] = (0,),
) -> StreamedToolRun:
    """Run a tool and hand its stdout to ``consume`` line by line while the tool runs.

    ``run_tool`` and ``run_tool_to_file`` see the output only after the tool exited, so neither
    can answer an ad-hoc job's "stop the tool once the stored rows reached max_rows"
    (docs/mcp/06-evidence-access.md「ジョブの実行」). Here ``consume`` receives each stdout line
    as it arrives and returns whether it wants the tool stopped; the whole tree is then stopped
    and the run reports ``stopped_early`` instead of failing that kill as E_TOOL_EXEC_FAILED.

    Cancellation and the timeout bite between the lines the way ``_wait_for_process`` slices its
    wait, and the stop is the whole-tree stop of docs/design/07-job-scheduler.md「外部ツールの
    停止」. ``timeout_error_code`` lets an ad-hoc job report E_ADHOC_TIMEOUT where a runner
    reports E_TOOL_TIMEOUT; any other non-zero exit still raises E_TOOL_EXEC_FAILED with the
    stderr detail.

    ``between_lines`` runs at every one of those points -- after each line and after each wait slice that brought none --
    for a caller that must look at something other than the output while the tool runs (the size of what a dump job
    has written, docs/mcp/06-evidence-access.md「書き出しの上限」). An exception it raises ends the run the way an
    exception of ``consume`` does: the tool is stopped and the exception propagates.

    ``accepted_exit_codes`` are the exits that are not failures (default 0), as for :func:`run_tool`.

    ``on_stderr_line`` receives each stderr line as it arrives, for a caller that wants a few lines out of a stream too big to
    keep (Volatility at ``-vv``); stderr is then not kept whole, only its last lines for the failure detail.

    The tool runs in the parent's working directory unless ``cwd`` is given, as for :func:`run_tool`.
    """
    process = subprocess.Popen(  # noqa: S603 -- argv list, shell=False; see module docstring
        _launch_argv(command),
        env=_launch_env(command),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **_tree_spawn_kwargs(),
    )
    with _tree_boundary(process, tool_name) as tree:
        return _consume_stream(
            process,
            tree=tree,
            tool_name=tool_name,
            consume=consume,
            timeout_seconds=timeout_seconds,
            timeout_error_code=timeout_error_code,
            between_lines=between_lines,
            on_stderr_line=on_stderr_line,
            accepted_exit_codes=accepted_exit_codes,
        )


def _consume_stream(  # noqa: C901, PLR0913, PLR0915 -- the streamed run is one state machine: pumps, consumer, and the waits between them
    process: subprocess.Popen[str],
    *,
    tree: int | None,
    tool_name: str,
    consume: Callable[[Iterator[str]], bool],
    timeout_seconds: float | None,
    timeout_error_code: str,
    between_lines: Callable[[], None] | None,
    on_stderr_line: Callable[[str], None] | None = None,
    accepted_exit_codes: Collection[int] = (0,),
) -> StreamedToolRun:
    """Drive one streamed run: the two reader threads, the consumer, and the cancel/timeout checks between its lines."""
    lines: queue.Queue[Any] = queue.Queue(maxsize=_STREAM_QUEUE_LINES)
    stderr_chunks: list[str] = []
    #: What the caller's stderr callback raised, for the run to stop the tool and fail with.
    callback_failures: list[BaseException] = []
    threads = [
        threading.Thread(target=_pump_to_queue, args=(process.stdout, lines), daemon=True),
        threading.Thread(
            target=_pump_to_list if on_stderr_line is None else _pump_stderr_lines,
            args=(process.stderr, stderr_chunks) if on_stderr_line is None else (process.stderr, stderr_chunks, on_stderr_line, callback_failures),
            daemon=True,
        ),
    ]
    for thread in threads:
        thread.start()
    deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
    #: Set the moment the run abandons the tool, so the stop below classifies the tool's exit instead of replacing it.
    abandoned: dict[str, str] = {}

    def stop() -> str | None:
        return _stop_stream(process, tree, threads, lines)

    def fail_for_callback() -> None:
        """Stop the tool and raise what the stderr callback raised, if it raised anything."""
        if callback_failures:
            abandoned["reason"] = "stderr callback failed"
            _stop_and_reap(process, stop)
            raise callback_failures[0]

    def break_between_lines() -> None:
        """Look for the reasons to abandon the tool; they hold until the stream ends, not until the direct child exits.

        A dead child says nothing about the tool: a descendant that inherited stdout can hold the
        pipe open indefinitely, and a check that stopped at ``poll()`` would wait it out past any
        deadline (docs/design/07-job-scheduler.md「外部ツールの停止」).
        """
        fail_for_callback()
        if _stream_finished(threads, lines):
            return
        if current_operation_canceled():
            abandoned["reason"] = "canceled"
            msg = _with_survivors(f"E_CANCELED_DURING_TOOL_RUN: cancellation requested while {tool_name} was running", _stop_and_reap(process, stop))
            raise RuntimeError(msg) from None
        if deadline is not None and time.monotonic() >= deadline:
            abandoned["reason"] = "timed out"
            msg = _with_survivors(f"{timeout_error_code}: {tool_name} exceeded {timeout_seconds} seconds", _stop_and_reap(process, stop))
            raise RuntimeError(msg) from None
        if between_lines is not None:
            between_lines()

    def stream_lines() -> Iterator[str]:
        while True:
            try:
                item = lines.get(timeout=_WAIT_SLICE_SECONDS)
            except queue.Empty:
                break_between_lines()
                continue
            if item is _STREAM_END:
                return
            yield item
            break_between_lines()

    try:
        stopped_early = consume(stream_lines())
    except BaseException:
        # The tool's own exit answers a consumer that failed, and only the exit it reached on its
        # own does: after the stop below every exit code belongs to a tree this worker killed, and
        # that would bury what the consumer actually rejected.
        exited = process.poll()
        if exited is None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                exited = process.wait(timeout=_WAIT_SLICE_SECONDS)
        _stop_and_reap(process, stop)
        if not abandoned and exited is not None and exited not in accepted_exit_codes:
            _raise_for_returncode(exited, tool_name=tool_name, detail="".join(stderr_chunks), accepted_exit_codes=accepted_exit_codes)
        raise
    if stopped_early:
        returncode = _collect_stopped_run(process, threads, stop=stop)
    else:
        returncode = _finish_stream(
            process,
            threads,
            tool_name=tool_name,
            timeout_error_code=timeout_error_code,
            timeout_seconds=timeout_seconds,
            deadline=deadline,
            stop=stop,
            between_lines=between_lines,
            callback_failures=callback_failures,
        )
    fail_for_callback()
    stderr_text = "".join(stderr_chunks)
    if not stopped_early:
        _raise_for_returncode(returncode, tool_name=tool_name, detail=stderr_text, accepted_exit_codes=accepted_exit_codes)
    return StreamedToolRun(returncode=returncode, stderr=stderr_text, stopped_early=stopped_early)


def _collect_stopped_run(
    process: subprocess.Popen[str],
    threads: list[threading.Thread],
    *,
    stop: Callable[[], str | None],
) -> int:
    """Reap a run the consumer ended on purpose: the early stop is the plan here, not a failure.

    The consumer stopped the tool because it had read what it came for, so the deadline and
    cancellation do not classify anything anymore; the only thing left is to give the stopped
    tree its grace and collect the exit.
    """
    stop()
    _threads_drained(threads)
    try:
        return process.wait(timeout=_TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        stop()
        return process.wait()


def _finish_stream(  # noqa: PLR0913 -- the finish needs the same coordinates the stream ran under
    process: subprocess.Popen[str],
    threads: list[threading.Thread],
    *,
    tool_name: str,
    timeout_error_code: str,
    timeout_seconds: float | None,
    deadline: float | None,
    stop: Callable[[], str | None],
    between_lines: Callable[[], None] | None = None,
    callback_failures: list[BaseException] | None = None,
) -> int:
    """Wait out the tool's streams and exit under the same deadline and cancellation that guard its lines.

    stdout's EOF is the consumer's, not the run's: a tool can close its stdout and keep working,
    and a descendant can inherit stderr alone, so neither a drained queue nor ``poll()`` on the
    direct child ends the run. The finish stays armed until both pumps end and the process is
    reaped; without a configured deadline the termination grace bounds it instead. ``between_lines``
    keeps running here too, and what it raises stops the tree before it propagates.
    """
    finish_deadline = deadline if deadline is not None else time.monotonic() + _TERMINATE_GRACE_SECONDS
    while True:
        if callback_failures:
            _stop_and_reap(process, stop)
            raise callback_failures[0]
        if current_operation_canceled():
            msg = _with_survivors(
                f"E_CANCELED_DURING_TOOL_RUN: cancellation requested while {tool_name} was finishing", _stop_and_reap(process, stop)
            )
            raise RuntimeError(msg) from None
        if deadline is not None and time.monotonic() >= deadline:
            msg = _with_survivors(f"{timeout_error_code}: {tool_name} exceeded {timeout_seconds} seconds", _stop_and_reap(process, stop))
            raise RuntimeError(msg) from None
        if between_lines is not None:
            # The caller's look goes on while the tool is reaped: a tool that closed its stdout can still be writing.
            try:
                between_lines()
            except BaseException:
                _stop_and_reap(process, stop)
                raise
        if process.poll() is not None and not any(thread.is_alive() for thread in threads):
            return process.wait()
        if time.monotonic() >= finish_deadline:
            stop()
            return process.wait()
        time.sleep(_WAIT_SLICE_SECONDS)


def _stop_and_reap(process: subprocess.Popen[str], stop: Callable[[], str | None]) -> str | None:
    """Stop the tree and collect the direct child's exit: a stop that leaves a zombie leaves a survivor."""
    survivors = stop()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=_FINAL_DRAIN_SECONDS)
    return survivors


def _stream_finished(threads: list[threading.Thread], out_lines: queue.Queue[Any]) -> bool:
    """Whether the stdout pump has ended and its EOF has reached the consumer."""
    return not any(thread.is_alive() for thread in threads) and out_lines.empty()


def _pump_to_queue(pipe: IO[str] | None, out_lines: queue.Queue[Any]) -> None:
    """Copy the tool's stdout into the queue line by line; EOF is reported as ``_STREAM_END`` whatever happens."""
    try:
        if pipe is not None:
            for line in pipe:
                out_lines.put(line)
    except (OSError, ValueError):
        pass
    finally:
        out_lines.put(_STREAM_END)


def _pump_to_list(pipe: IO[str] | None, chunks: list[str]) -> None:
    """Collect the tool's stderr whole for the caller's diagnostics."""
    if pipe is not None:
        chunks.append(pipe.read())


#: How many of its last stderr lines a streamed run keeps for a failure's detail when the caller takes the lines itself.
_STDERR_TAIL_LINES = 200


def _pump_stderr_lines(pipe: IO[str] | None, chunks: list[str], on_line: Callable[[str], None], failures: list[BaseException]) -> None:
    """Hand the tool's stderr to ``on_line`` line by line and keep only its last lines for the caller's diagnostics.

    What ``on_line`` raises is not this thread's to handle: it is put in ``failures`` for the run to stop the tool with, and the
    pipe is read on without handing lines over, so that the tool is never blocked on a full pipe while the run is stopping it.
    """
    tail: collections.deque[str] = collections.deque(maxlen=_STDERR_TAIL_LINES)
    try:
        if pipe is not None:
            for line in pipe:
                tail.append(line)
                if failures:
                    continue
                try:
                    on_line(line)
                except Exception as exc:  # noqa: BLE001 -- whatever the caller's callback raised is the run's failure
                    failures.append(exc)
    except (OSError, ValueError):
        pass
    finally:
        chunks.append("".join(tail))


def _threads_drained(threads: list[threading.Thread]) -> bool:
    """Whether both reader threads finished, which after a tool that exited normally is immediate."""
    deadline = time.monotonic() + _TERMINATE_GRACE_SECONDS
    while time.monotonic() < deadline and any(thread.is_alive() for thread in threads):
        time.sleep(_WAIT_SLICE_SECONDS)
    return not any(thread.is_alive() for thread in threads)


def _stop_stream(process: subprocess.Popen[str], tree: int | None, threads: list[threading.Thread], out_lines: queue.Queue[Any]) -> str | None:
    """Stop the streamed tool's whole tree, as :func:`_terminate_process_tree` does, but draining through the queue.

    ``communicate`` cannot do the draining here: the pump feeds a queue whose consumer may have
    walked away with the tool still producing, and a pump blocked on a full queue never reaches
    the EOF that confirms the stop.
    """
    stop_failure = _request_tree_stop(process, tree)
    drained = _pumps_drained(threads, out_lines, _TERMINATE_GRACE_SECONDS)
    if not drained:
        if _IS_WINDOWS:
            process.kill()
        else:
            _signal_group(process, signal.SIGKILL)  # type: ignore[attr-defined,unused-ignore]
        drained = _pumps_drained(threads, out_lines, _FINAL_DRAIN_SECONDS)
    # ``_drained_within`` reaps the direct child as a side effect of draining (``communicate``); this drain reads
    # a queue instead, so collect the child here. An exited leader nobody has waited for keeps its process group
    # alive to the membership test, and the check below would call a tree that is gone "still has members".
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=_FINAL_DRAIN_SECONDS)
    return _unconfirmed_survivors(process, tree, stop_failure=stop_failure, drained=drained)


def _pumps_drained(threads: list[threading.Thread], out_lines: queue.Queue[Any], timeout_seconds: float) -> bool:
    """Whether both pumps ended, eating queued lines so a pump blocked on a full queue can finish."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline and any(thread.is_alive() for thread in threads):
        with contextlib.suppress(queue.Empty):
            out_lines.get_nowait()
    return not any(thread.is_alive() for thread in threads)


def _raise_for_returncode(
    returncode: int,
    *,
    tool_name: str,
    detail: str,
    fallback_detail: str = "",
    accepted_exit_codes: Collection[int] = (0,),
) -> None:
    """Translate an exit that is not accepted into the documented E_TOOL_EXEC_FAILED failure.

    The Worker classifies a runner failure by this prefix, so both ``run_tool`` and
    ``run_tool_to_file`` have to word it identically (docs/design/14-quality-and-ops.md
    14.2).  ``fallback_detail`` is stdout, consulted only by the caller that captures
    it: a tool that reports its error there and exits quietly would otherwise fail with
    no diagnostic at all.
    """
    if returncode in accepted_exit_codes:
        return
    text = detail.strip() or fallback_detail.strip() or "unknown error"
    msg = f"E_TOOL_EXEC_FAILED: {tool_name} exited with code {returncode}: {text}"
    if _BASE_PYTHON_GONE.match(text):
        msg += " (run `atoami setup-tools install --tool <name>` again, for volatility3, speakeasy or memprocfs, whichever this is)"
    raise RuntimeError(msg)


def _timeout_error(*, tool_name: str, timeout_seconds: float | None, survivors: str | None) -> RuntimeError:
    """Build the documented E_TOOL_TIMEOUT failure (docs/design/14-quality-and-ops.md)."""
    return RuntimeError(_with_survivors(f"E_TOOL_TIMEOUT: {tool_name} exceeded {timeout_seconds} seconds", survivors))


def _with_survivors(message: str, survivors: str | None) -> str:
    """Append what the stop could not confirm, keeping the error code at the front.

    The whole tree being gone is a cancellation completion condition
    (docs/design/07「キャンセル完了条件」), so a stop that could not establish it must say
    so where the operator reads the failure. It goes in the message rather than an
    exception note because the scheduler records a runner failure as ``str(exc)``, and
    the leading code -- all that ``classify_runner_failure`` reads -- is unaffected.
    """
    return message if survivors is None else f"{message}; {survivors}"


def _wait_for_process(
    process: subprocess.Popen[bytes] | subprocess.Popen[str],
    *,
    tree: int | None,
    tool_name: str,
    timeout_seconds: float | None,
) -> subprocess.CompletedProcess:
    """Wait in short slices so a case-level cancellation request interrupts the tool.

    ``communicate`` rather than ``poll`` because the pipes must keep draining while
    we wait: a tool that fills the OS pipe buffer would otherwise block on write and
    never reach the exit that ``poll`` is watching for.  Repeated calls after a
    ``TimeoutExpired`` resume the same drain, which is what makes the slicing safe.
    """
    deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
    while True:
        try:
            stdout, stderr = process.communicate(timeout=_WAIT_SLICE_SECONDS)
        except subprocess.TimeoutExpired:
            if current_operation_canceled():
                survivors = _terminate_process_tree(process, tree)
                msg = _with_survivors(f"E_CANCELED_DURING_TOOL_RUN: cancellation requested while {tool_name} was running", survivors)
                raise RuntimeError(msg) from None
            if deadline is not None and time.monotonic() >= deadline:
                survivors = _terminate_process_tree(process, tree)
                raise _timeout_error(tool_name=tool_name, timeout_seconds=timeout_seconds, survivors=survivors) from None
            continue
        return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)


@contextlib.contextmanager
def _tree_boundary(
    process: subprocess.Popen[bytes] | subprocess.Popen[str], tool_name: str, memory_limit_bytes: int | None = None
) -> Iterator[int | None]:
    """Hold the tool and its descendants in one killable, countable set for the run.

    On Windows that set is a job object: a process a job owns cannot leave it, and its
    children join it, so the job can both terminate the whole tree in one call and say
    how many of its processes are still alive.  That last part is the point.  The pipes
    cannot answer it -- a descendant that redirected its own stdio to ``NUL``, or simply
    closed it, lets them reach EOF while it keeps running -- and neither can
    ``taskkill``, which walks parent links that a re-parented descendant no longer has.

    The tool is created suspended (see ``_tree_spawn_kwargs``) and released only once
    the job holds it, so there is no instant in which it could spawn a descendant
    outside the boundary.  Assigning after it was already running left exactly that
    window, and a descendant that escaped through it was invisible to both the job and
    the pipes -- the stop then reported success with the descendant still alive.

    Yields the job handle, or None when no boundary could be established: POSIX, where
    the process group serves the same role, or a Windows environment that refused the
    job.  A None yield means the stop has nothing authoritative to ask, and it says so
    rather than reading completion off the pipes.

    ``memory_limit_bytes`` is the job's process memory limit. A limit that cannot be set (no job, or the job refused it) ends the run
    before the suspended tool is released: it is killed and the run fails, since a tool must not run without the limit it was asked
    to run under.
    """
    if not _IS_WINDOWS:
        yield None
        return
    job = _claim_process_tree(process, memory_limit_bytes)
    if memory_limit_bytes is not None and job is None:
        process.kill()
        process.wait()
        msg = f"{_E_TOOL_EXEC_FAILED}: {tool_name}: the memory limit could not be set, so the tool was not started"
        raise RuntimeError(msg)
    try:
        _release_suspended_tool(process, tool_name)
        yield job
    finally:
        if job is not None:
            _kernel32.CloseHandle(job)


def _claim_process_tree(process: subprocess.Popen[bytes] | subprocess.Popen[str], memory_limit_bytes: int | None = None) -> int | None:
    """Put the still-suspended tool into a job object, or return None if it cannot be (or the memory limit asked for cannot be set on it)."""
    job = _kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    if not _kill_on_close(job, memory_limit_bytes) and memory_limit_bytes is not None:
        _kernel32.CloseHandle(job)
        return None
    # _handle, not OpenProcess(pid): the pid could already name a different process by
    # the time we look it up, and this handle is the one CreateProcess returned.
    if not _kernel32.AssignProcessToJobObject(job, process._handle):  # type: ignore[union-attr]  # noqa: SLF001 -- subprocess exposes the Windows process handle only here
        _kernel32.CloseHandle(job)
        return None
    return job


def _kill_on_close(job: int, memory_limit_bytes: int | None = None) -> bool:
    """Make closing the job's last handle kill everything in it (ADR-0081), and give each process in it a memory limit when one is asked for.

    The worker is the only holder of the handle, and it is not inheritable, so the
    job -- and the tool in it -- ends with the worker.  A refusal is not fatal for the tie to the worker: the job
    still bounds and counts the tree, and only the tie is lost; for a memory limit the caller decides, from the result.
    """
    limits = _JobObjectExtendedLimitInformation()
    limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if memory_limit_bytes is not None:
        limits.BasicLimitInformation.LimitFlags |= _JOB_OBJECT_LIMIT_PROCESS_MEMORY
        limits.ProcessMemoryLimit = memory_limit_bytes
    return bool(_kernel32.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)))


def _release_suspended_tool(process: subprocess.Popen[bytes] | subprocess.Popen[str], tool_name: str) -> None:
    """Let the tool begin running, now that its process tree has an owner.

    A tool that cannot be resumed would never run and never exit, so it is killed here
    rather than left to be discovered as a timeout much later.

    A process that has already exited is left alone: a suspended one cannot reach an
    exit on its own, so there is nothing here to release and the exit it did reach is
    the caller's to report.
    """
    if process.poll() is not None or _resume_process(process.pid):
        return
    process.kill()
    process.wait()
    msg = f"E_TOOL_EXEC_FAILED: {tool_name} could not be resumed after its process tree was claimed"
    raise RuntimeError(msg)


def _resume_process(pid: int) -> bool:
    """Resume the single thread a freshly created, suspended process has.

    ``subprocess`` closes the thread handle ``CreateProcess`` returned, so the thread is
    found by walking the system thread list for the one this process owns.
    """
    snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if snapshot == _INVALID_HANDLE_VALUE:
        return False
    try:
        entry = _ThreadEntry32()
        entry.dwSize = ctypes.sizeof(entry)
        found = _kernel32.Thread32First(snapshot, ctypes.byref(entry))
        while found:
            if entry.th32OwnerProcessID == pid:
                return _resume_thread(entry.th32ThreadID)
            found = _kernel32.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    return False


def _resume_thread(thread_id: int) -> bool:
    """Drop one suspend count from the named thread."""
    handle = _kernel32.OpenThread(_THREAD_SUSPEND_RESUME, False, thread_id)  # noqa: FBT003 -- bInheritHandle is a Win32 positional parameter
    if not handle:
        return False
    try:
        return _kernel32.ResumeThread(handle) != _RESUME_THREAD_FAILED
    finally:
        _kernel32.CloseHandle(handle)


def _terminate_process_tree(
    process: subprocess.Popen[bytes] | subprocess.Popen[str], tree: int | None, *, readers: Sequence[threading.Thread] | None = None
) -> str | None:
    """Stop the tool and everything it spawned (docs/design/07-job-scheduler.md 「外部ツールの停止」).

    Analysis tools start children of their own, and a surviving grandchild keeps a
    handle on the artifact it was reading, so stopping only the direct child would
    leave the case un-rerunnable while reporting cancellation as complete.

    Returns None once the tree is confirmed empty, or a description of what could not
    be confirmed.  Every wait here is bounded: the tool's descendants inherit its
    stdout/stderr, so after a tree termination that did not take, the pipes never
    reach EOF and an unbounded drain would leave cancellation unable to finish at all.

    A run whose output pipes are read by its own threads names them in ``readers``: they are what drains, and
    ``communicate`` must not be used beside them. It would also flush a standard input the feeding thread has closed,
    which can raise ``ValueError``.
    """
    stop_failure = _request_tree_stop(process, tree)
    drained = _drained_within(process, _TERMINATE_GRACE_SECONDS, readers)
    if not drained:
        if _IS_WINDOWS:
            process.kill()
        else:
            _signal_group(process, signal.SIGKILL)  # type: ignore[attr-defined,unused-ignore]
        drained = _drained_within(process, _FINAL_DRAIN_SECONDS, readers)
    return _unconfirmed_survivors(process, tree, stop_failure=stop_failure, drained=drained)


def _unconfirmed_survivors(
    process: subprocess.Popen[bytes] | subprocess.Popen[str],
    tree: int | None,
    *,
    stop_failure: str | None,
    drained: bool,
) -> str | None:
    """Say what the stop could not establish, or None when the tree is confirmed empty.

    Where a boundary exists it is the only thing consulted, because it answers the
    question the completion condition actually asks -- is anything the tool started
    still running -- and the pipes do not.  It can be trusted on its own because the
    tool was inside it before it ran: nothing the tool spawned is outside the count.

    Without a boundary, EOF is the only evidence available, and it is not enough on its
    own: a stop the OS refused is reported as unconfirmed even when the pipes closed,
    since nothing then showed the tree gone.
    """
    remaining = _tree_population(process, tree)
    if remaining == 0:
        return None
    if remaining is None and drained and stop_failure is None:
        return None
    survivors = _remnant_description(process, remaining)
    return survivors if stop_failure is None else f"{survivors} ({stop_failure})"


def _remnant_description(process: subprocess.Popen[bytes] | subprocess.Popen[str], remaining: int | None) -> str:
    """Word what is left over the way the boundary that reported it can support."""
    if remaining is None:
        return f"the process tree of pid {process.pid} could not be confirmed stopped and may still be running"
    if _IS_WINDOWS:
        return f"{remaining} process(es) of the job object holding pid {process.pid} are still running"
    return f"the process group of pid {process.pid} still has members after the stop"


def _tree_population(process: subprocess.Popen[bytes] | subprocess.Popen[str], tree: int | None) -> int | None:
    """Poll the boundary until it is empty, returning how many processes are left.

    None means there is no boundary to ask, or asking it failed -- not that the tree is
    empty.  Termination is asynchronous, so an emptying job or group needs a moment;
    the poll is what distinguishes "still shutting down" from "still running".
    """
    if tree is None and _IS_WINDOWS:
        return None
    deadline = time.monotonic() + _STOP_CONFIRM_SECONDS
    while True:
        remaining = _job_active_processes(tree) if _IS_WINDOWS else _process_group_population(process)
        if remaining is None or remaining == 0 or time.monotonic() >= deadline:
            return remaining
        time.sleep(_WAIT_SLICE_SECONDS)


def _job_active_processes(job: int | None) -> int | None:
    """How many processes the job still holds, or None when it could not be queried."""
    if job is None:
        return None
    info = _JobObjectBasicAccountingInformation()
    if not _kernel32.QueryInformationJobObject(job, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION, ctypes.byref(info), ctypes.sizeof(info), None):
        return None
    return int(info.ActiveProcesses)


def _process_group_population(process: subprocess.Popen[bytes] | subprocess.Popen[str]) -> int | None:
    """Whether the tool's process group still has members; 0 once it is empty.

    Signal 0 delivers nothing and only reports whether a group exists to deliver to, so
    this is a membership test rather than a count -- 1 stands for "not empty".  The tool
    leads its own session (see ``_tree_spawn_kwargs``), so the group holds exactly the
    tree, and a member that closed its stdio is still in it.
    """
    try:
        os.killpg(process.pid, 0)  # type: ignore[attr-defined,unused-ignore]
    except ProcessLookupError:
        return 0
    except OSError:
        return None
    return 1


def _request_tree_stop(process: subprocess.Popen[bytes] | subprocess.Popen[str], tree: int | None) -> str | None:
    """Ask the tool's whole tree to stop; return why the request could not be delivered.

    ``TerminateJobObject`` reaches every process the job owns whatever their parent
    links now say, and the job has owned them since before the tool ran, so a successful
    job termination leaves nothing for a parent-link walk to add.  ``taskkill /F /T`` is
    the fallback for the cases where there is no job, or where the job refused: it can
    itself be refused -- a tool running at a privilege this process cannot reach -- and
    it is not instantaneous, so both its exit status and its own runtime are bounded and
    checked.

    The diagnostic is kept rather than raised: a non-zero exit also means "already
    gone", and only the confirmation afterwards can tell the two apart.
    """
    if not _IS_WINDOWS:
        _signal_group(process, signal.SIGTERM)
        return None
    if tree is not None and _kernel32.TerminateJobObject(tree, 1):
        return None
    job_failure = None if tree is None else "the job object holding the tool refused to terminate"
    return job_failure or _run_taskkill(process)


def _run_taskkill(process: subprocess.Popen[bytes] | subprocess.Popen[str]) -> str | None:
    """Walk the tool's tree by parent link; return why the walk could not be delivered."""
    try:
        completed = subprocess.run(  # noqa: S603 -- argv list, shell=False; see module docstring
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],  # noqa: S607 -- resolved from PATH; part of the OS, not a configured tool
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=_TREE_STOP_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return f"taskkill did not finish within {_TREE_STOP_TIMEOUT_SECONDS:.0f} seconds"
    except OSError as exc:
        return f"taskkill could not be started: {exc}"
    if completed.returncode == 0:
        return None
    detail = (completed.stderr or "").strip() or (completed.stdout or "").strip() or "no output"
    return f"taskkill exited with code {completed.returncode}: {detail}"


def _drained_within(
    process: subprocess.Popen[bytes] | subprocess.Popen[str], timeout_seconds: float, readers: Sequence[threading.Thread] | None
) -> bool:
    """Whether the tool's pipes reached EOF within the grace, resuming the same drain, and the tool was reaped."""
    deadline = time.monotonic() + timeout_seconds
    try:
        if readers is None:
            process.communicate(timeout=timeout_seconds)
            return True
        for reader in readers:
            reader.join(timeout=max(0.0, deadline - time.monotonic()))
        # An unreaped leader keeps its process group alive to the membership test that follows.
        process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        return False
    return not any(reader.is_alive() for reader in readers)


def _signal_group(process: subprocess.Popen[bytes] | subprocess.Popen[str], signal_number: int) -> None:
    """Signal the tool's whole process group; it leads its own session (see _tree_spawn_kwargs)."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal_number)  # type: ignore[attr-defined,unused-ignore]


def require_tool_output(output_path: Path, tool_name: str, *, detail: str | None = None) -> None:
    """Raise the documented E_TOOL_OUTPUT_MISSING error when the tool wrote nothing."""
    if output_path.exists() and output_path.is_file():
        return
    suffix = "" if detail is None else f" ({detail})"
    msg = f"E_TOOL_OUTPUT_MISSING: {tool_name} output not found: {output_path}{suffix}"
    raise RuntimeError(msg)
