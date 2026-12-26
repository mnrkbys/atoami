# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Ties a task process to the process that started it, so the kernel ends it when that process ends (docs/design/07「並列化の方針」, ADR-0280).

The job object definitions are shared with ``atoami.runners.tool_exec``, which ties each external tool to its worker the same way
(ADR-0081).
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import multiprocessing
import os
import signal
import sys
import uuid
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"
_IS_LINUX = sys.platform.startswith("linux")

#: Linux: the ``prctl`` option that names the signal a process gets when the thread that created it ends.
PR_SET_PDEATHSIG = 1
_PRCTL: Any = ctypes.CDLL(None, use_errno=True).prctl if _IS_LINUX else None

#: How long a task process that could not tie itself waits to see whether its parent is ending: Windows closes a process's handles,
#: and with them the job, a moment before it reports the process as gone.
_PARENT_END_WAIT_SECONDS = 1.0

if _IS_WINDOWS:
    from ctypes import wintypes

    class JobObjectBasicLimitInformation(ctypes.Structure):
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

    class JobObjectExtendedLimitInformation(ctypes.Structure):
        """``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``."""

        _fields_ = (
            ("BasicLimitInformation", JobObjectBasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_ASSIGN_PROCESS = 0x0001
    _ERROR_FILE_NOT_FOUND = 2

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    _kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.OpenJobObjectW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel32.OpenJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.GetCurrentProcess.argtypes = ()
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL


@contextlib.contextmanager
def tied_to_this_process() -> Iterator[dict[str, Any]]:
    """Yield the ``ProcessPoolExecutor`` arguments whose processes end when this one does.

    The pool must be shut down inside the block: on Windows, leaving it closes the job and ends whatever is still in it. On Linux
    the tie follows the thread that submits to the pool, which must therefore wait for the task.
    """
    if not _IS_WINDOWS:
        yield {"initializer": _tie_to_parent} if _IS_LINUX else {}
        return
    name = f"atoami-task-{uuid.uuid4().hex}"
    job = _create_kill_on_close_job(name)
    try:
        yield {"initializer": _tie_to_parent, "initargs": (name if job else None,)}
    finally:
        if job:
            _kernel32.CloseHandle(job)


def _create_kill_on_close_job(name: str) -> int | None:
    """Create the named job that this process alone holds, or None when Windows refuses it (the task process is then told so)."""
    job = _kernel32.CreateJobObjectW(None, name)
    if not job:
        return None
    limits = JobObjectExtendedLimitInformation()
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not _kernel32.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)):
        _kernel32.CloseHandle(job)
        return None
    return job


def _tie_to_parent(job_name: str | None = None) -> None:
    """The initializer of a task process. It never raises: a tie that fails leaves the task to run, unless the parent is gone."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return
    if _IS_LINUX:
        tied = _PRCTL(PR_SET_PDEATHSIG, signal.SIGKILL) == 0
        # If the parent ended before the prctl, no signal will come. The PID is the one it had when it spawned this process, and a
        # dying parent closes its pipes a moment before this process is handed to another, so both are asked.
        if os.getppid() != parent.pid or not parent.is_alive():
            os._exit(1)
    else:
        tied = _join_job(job_name)
    if tied:
        return
    parent.join(_PARENT_END_WAIT_SECONDS)
    if not parent.is_alive():
        os._exit(1)
    logger.warning("this task process could not be tied to its parent and would outlive it if the parent were killed")


def _join_job(name: str | None) -> bool:
    """Put this process into the parent's job, keeping no handle: one held here would keep the job open past the parent.

    ``name`` is None when the parent could not create the job. A job it did create and that is gone ends this process: the parent
    holds it until this process has ended, so only a parent that is ending has let it go, even if it is not yet reported as gone.
    """
    if name is None:
        return False
    job = _kernel32.OpenJobObjectW(_JOB_OBJECT_ASSIGN_PROCESS, False, name)  # noqa: FBT003 -- bInheritHandle of the Windows API
    if not job:
        if ctypes.get_last_error() == _ERROR_FILE_NOT_FOUND:  # type: ignore[attr-defined,unused-ignore]
            os._exit(1)
        return False
    try:
        return bool(_kernel32.AssignProcessToJobObject(job, _kernel32.GetCurrentProcess()))
    finally:
        _kernel32.CloseHandle(job)
