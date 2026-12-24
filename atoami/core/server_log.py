# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The MCP server's log: stderr, and a file per process in a per-user directory outside the case (ADR-0214).

stderr reaches the MCP client, not the operator, so "the server log has the cause" needs a place an operator can find.
Each process (a ``stdio`` server, the HTTP server, an ad-hoc job's worker) writes ``mcp-server-<pid>.log`` under the
user's state directory: one file per process because ``RotatingFileHandler`` does not coordinate rotation between
processes. Logging is best effort and never stops the process (docs/design/11-entrypoints.md 11.4節).
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import io
import logging
import os
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

APP_DIRECTORY = "atoami"
LOG_PREFIX = "mcp-server-"
#: 5 MiB per file and one backup: 10 MiB per process.
MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 1
#: Log files of processes that are gone are pruned to this many, newest first.
KEEP_DEAD_FILES = 20

_NAME = re.compile(rf"^{re.escape(LOG_PREFIX)}(\d+)\.log(?:\.\d+)?$")
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_STILL_ACTIVE = 259
_ERROR_INVALID_PARAMETER = 87
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def log_directory(environ: Mapping[str, str], home: Path, *, windows: bool) -> Path:
    """The per-user state directory of the log: ``$XDG_STATE_HOME`` (when absolute) or ``~/.local/state``; ``%LOCALAPPDATA%`` on Windows."""
    if windows:
        local = environ.get("LOCALAPPDATA")
        return (Path(local) if local else home / "AppData" / "Local") / APP_DIRECTORY
    state = environ.get("XDG_STATE_HOME")
    base = Path(state) if state and Path(state).is_absolute() else home / ".local" / "state"
    return base / APP_DIRECTORY


def process_is_dead(pid: int) -> bool:
    """Whether ``pid`` is shown to be gone. ``False`` means alive *or not known*: only proof of absence lets a file be pruned.

    On Unix only ``ESRCH`` is proof (``EPERM`` means the process exists). On Windows ``os.kill`` would terminate the process, so
    ``OpenProcess`` and ``GetExitCodeProcess`` answer instead.
    """
    if os.name == "nt":
        return _windows_process_is_dead(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError as exc:
        return exc.errno == errno.ESRCH
    except (OverflowError, ValueError):  # a name that is no pid of this OS: not shown dead, so its file is left alone
        return False
    return False


def _windows_process_is_dead(pid: int) -> bool:  # pragma: no cover -- Windows only
    if not 0 < pid < 2**32:  # no DWORD, so no pid of this OS: not shown dead
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)  # noqa: FBT003 -- the Win32 signature
    if not handle:
        return ctypes.get_last_error() == _ERROR_INVALID_PARAMETER  # type: ignore[attr-defined,unused-ignore]
    try:
        code = ctypes.c_ulong()
        return bool(kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))) and code.value != _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def prune(directory: Path, *, keep: int = KEEP_DEAD_FILES) -> None:
    """Remove the files of processes shown dead beyond the newest ``keep``; a file whose owner is not shown dead is never touched.

    The count is retention for removable files, not a cap on the directory. A removal that fails is ignored.
    """
    removable: list[tuple[float, Path]] = []
    with contextlib.suppress(OSError):
        for path in directory.iterdir():
            match = _NAME.match(path.name)
            if match is None or int(match.group(1)) == os.getpid() or not process_is_dead(int(match.group(1))):
                continue
            with contextlib.suppress(OSError):
                removable.append((path.stat().st_mtime, path))
    for _, path in sorted(removable, reverse=True)[keep:]:
        with contextlib.suppress(OSError):
            path.unlink()


class _PrivateRotatingFileHandler(RotatingFileHandler):
    """A rotating file created ``0600`` where the OS has modes, that warns on stderr once when a write fails and then goes quiet."""

    def __init__(self, filename: Path) -> None:
        self._warned = False
        super().__init__(filename, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8", delay=True)

    def _open(self) -> io.TextIOWrapper:  # type: ignore[type-arg,unused-ignore]
        descriptor = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if os.name == "posix":
                os.fchmod(descriptor, 0o600)  # the mode above applies only to a file created now; a reused pid's older file may be readable
            stream = os.fdopen(descriptor, "ab")
        except BaseException:
            os.close(descriptor)  # not yet owned by a file object: a failing sink must not leak one descriptor per attempt
            raise
        return io.TextIOWrapper(stream, encoding=self.encoding)  # type: ignore[return-value,unused-ignore]

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: ARG002, N802 -- the logging API's own name; the record is dropped
        if not self._warned:
            self._warned = True
            print(f"WARNING: the log file {self.baseFilename} could not be written; logging to stderr only", file=sys.stderr)


def configure_logging(*, directory: Path | None = None) -> Path | None:
    """Log ``WARNING`` and above to stderr and to this process's file; the file's path, or ``None`` when it could not be set up.

    Never raises: a directory or file that cannot be created is one warning on stderr, and the process runs on.
    """
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    try:
        target = directory if directory is not None else log_directory(os.environ, Path.home(), windows=os.name == "nt")
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        prune(target)
        path = target / f"{LOG_PREFIX}{os.getpid()}.log"
        file_handler = _PrivateRotatingFileHandler(path)
        file_handler.setFormatter(logging.Formatter(_FORMAT))
    except (OSError, RuntimeError) as exc:  # RuntimeError: Path.home() with no home
        print(f"WARNING: the server log file could not be set up ({exc}); logging to stderr only", file=sys.stderr)
        return None
    root.addHandler(file_handler)
    return path
