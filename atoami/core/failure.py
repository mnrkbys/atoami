# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Classifying runner failures against the documented error taxonomy.

Runners signal what went wrong by starting their exception message with the error
code (``E_INPUT_NOT_FOUND: ...``).  This module turns that message back into the
``error_code`` / ``retryable`` pair the scheduler records, so a configuration or
input problem is not re-submitted on every run as if it were a transient tool
failure (docs/design/14-quality-and-ops.md 14.2).
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

logger = logging.getLogger(__name__)

#: Used when the raised message carries no recognizable code, which means the runner
#: hit something it does not model (a bare ``KeyError`` and the like).
DEFAULT_ERROR_CODE = "E_TOOL_EXEC_FAILED"

#: Category -> whether re-running unchanged can succeed (14.2 "カテゴリ定義").
CATEGORY_RETRYABLE = MappingProxyType(
    {
        "CONFIG": False,
        "INPUT": False,
        "RESOLVE": False,
        "TOOL": True,
        "PARSE": True,
        "STORE": True,
        "SYSTEM": False,
        # The host was short of memory (ENOMEM, MemoryError): the same task can succeed once other work has finished (ADR-0186).
        "RESOURCE": True,
        "CANCEL": False,
        "IMAGE": False,
        "EXTRACT": True,
    },
)

#: Codes that deviate from their category default, plus the ones whose prefix is not
#: a category at all (14.2 "既定retryableの例外").
CODE_RETRYABLE = MappingProxyType(
    {
        # The scheduler's serialization contract was broken; a retry hits the same bug.
        "E_STORE_SERIALIZATION_CONTRACT_VIOLATION": False,
        # SYSTEM is not the code's prefix, so the category default cannot supply this: re-running unchanged fails
        # the same way until someone frees space (ADR-0089 decision 2).
        "E_DISK_FULL": False,
        # The tool path itself is wrong, so every retry resolves to the same absence.
        "E_TOOL_NOT_FOUND": False,
        # PARSE defaults to retryable because most parse failures come from a truncated
        # or half-written tool output that a re-run replaces.  A corrupt CIM repository
        # is not that: the bytes are the evidence, and they are the same on every run.
        "E_PARSE_CIM_INVALID_DATABASE": False,
        # Same reason: not one .pf in the directory could be read, and those files are the evidence.
        "E_PARSE_PREFETCH_INVALID": False,
        # Same reason: the hives, the Recycle Bin management files, the RecentFileCache.bcf files, the SRUDB.dat files or the UAL .mdb files are the evidence,
        # and not one of them could be read.
        "E_PARSE_SHELLBAG_HIVE_INVALID": False,
        "E_PARSE_RECYCLE_BIN_INVALID": False,
        "E_PARSE_RECENTFILECACHE_INVALID": False,
        "E_PARSE_ONEDRIVE_INVALID": False,
        "E_PARSE_NOTIFICATION_INVALID": False,
        "E_PARSE_BITS_INVALID": False,
        "E_PARSE_SRUM_DATABASE_INVALID": False,
        "E_PARSE_UAL_DATABASE_INVALID": False,
        "E_EXTRACT_PROFILE_INVALID": False,
        "E_EXTRACT_PATH_TOO_LONG": False,
        # ARTIFACT is not a category: both are INPUT problems needing an operator action.
        "E_ARTIFACT_NOT_MATERIALIZED": False,
        "E_ARTIFACT_REQUIRES_EXTRACT": False,
    },
)

_CODE_PATTERN = re.compile(r"^(E_[A-Z0-9]+(?:_[A-Z0-9]+)*)\s*:")

#: Free space below which the filesystem concerned counts as full (14.2 "容量不足の判定").
#: A constant by design, not a setting (ADR-0089 decision 3).
DISK_FULL_FREE_BYTES = 16 * 1024 * 1024

#: errnos that mean "no space left" (ADR-0089 decision 1).  Windows reports a full disk
#: as ``ENOSPC`` and has no ``EDQUOT``, so the quota errno is looked up optionally.
_DISK_FULL_ERRNOS = frozenset(no for no in (errno.ENOSPC, getattr(errno, "EDQUOT", None)) if no is not None)


def classify_runner_failure(message: str) -> tuple[str, bool]:
    """Return the ``(error_code, retryable)`` pair for a failed runner execution."""
    code = error_code_from_message(message)
    if code is None:
        return DEFAULT_ERROR_CODE, True
    return code, is_retryable(code)


def error_code_from_message(message: str) -> str | None:
    """Extract the leading error code from a runner's exception message."""
    match = _CODE_PATTERN.match(message.strip())
    return match.group(1) if match else None


def is_retryable(code: str) -> bool:
    """Return whether a task failing with ``code`` is re-submitted by a normal re-run.

    An unknown category keeps the permissive default: leaving a task out of the next
    run is the more damaging mistake, since nothing else re-queues it.
    """
    if code in CODE_RETRYABLE:
        return CODE_RETRYABLE[code]
    _, _, remainder = code.partition("_")
    category, _, _ = remainder.partition("_")
    return CATEGORY_RETRYABLE.get(category, True)


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """``exc`` and everything it chains to through ``__cause__`` and ``__context__``, each once (a chain that loops back ends)."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)


def _reports_full_disk(exc: BaseException) -> bool:
    """Whether this one exception, not its chain, says no space is left."""
    if isinstance(exc, OSError) and exc.errno in _DISK_FULL_ERRNOS:
        return True
    return isinstance(exc, sqlite3.Error) and getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL


def is_disk_full(exc: BaseException) -> bool:
    """Return whether ``exc`` or anything it chains to reports a full disk.

    Both ``__cause__`` and ``__context__`` are followed because a runner or a library
    may wrap the space failure in its own exception; visited objects are recorded so
    a chain that loops back terminates (14.2 "容量不足の判定", ADR-0089 decision 1).
    """
    return any(_reports_full_disk(link) for link in _chain(exc))


#: The kinds of place a full disk is reported for (docs/mcp/03-error-model.md「資源」, ADR-0214): the filesystem holding the case,
#: and the server's temporary directory. They are the only two the server writes outside a tool's own private directories.
LOCATION_CASE = "case"
LOCATION_TEMP = "temp"


def temp_directory() -> Path | None:
    """The directory Python's ``tempfile`` creates in, or ``None`` when it finds none (it creates a file to probe, and gives up with ``OSError``)."""
    try:
        return Path(tempfile.gettempdir())
    except OSError:
        return None


#: The directories SQLite tries after ``SQLITE_TMPDIR`` and ``TMPDIR`` on Unix, in its own order.
_SQLITE_UNIX_TEMP_DEFAULTS = ("/var/tmp", "/usr/tmp", "/tmp")  # noqa: S108 -- the names SQLite searches, not a file this code creates


def sqlite_temp_directory(*, windows: bool | None = None) -> Path | None:
    """The directory SQLite spills a temporary B-tree into with ``temp_store = FILE``, or ``None`` when none can be found.

    SQLite's own search, which differs from Python's (ADR-0214): on Unix the first of ``SQLITE_TMPDIR``, ``TMPDIR``, ``/var/tmp``,
    ``/usr/tmp`` and ``/tmp`` that is an existing directory the process can write to; on Windows the Win32 VFS's ``TMP`` before
    ``TEMP`` before ``USERPROFILE``. An unset, missing or unusable preference is skipped, so an environment value alone is not the place.
    """
    if windows is None:
        windows = os.name == "nt"
    if windows:
        preferences: tuple[str | None, ...] = tuple(os.environ.get(name) for name in ("TMP", "TEMP", "USERPROFILE"))
    else:
        preferences = (os.environ.get("SQLITE_TMPDIR"), os.environ.get("TMPDIR"), *_SQLITE_UNIX_TEMP_DEFAULTS)
    for preference in preferences:
        if preference and (candidate := Path(preference)).is_dir() and (windows or os.access(candidate, os.W_OK | os.X_OK)):
            return candidate
    return temp_directory()


#: The directories the PyInstaller bootloader tries after ``TMPDIR``, ``TEMP`` and ``TMP`` on Unix, in its own order.
_PYINSTALLER_UNIX_TEMP_DEFAULTS = ("/tmp", "/var/tmp", "/usr/tmp")  # noqa: S108 -- the names the bootloader searches, not a file this code creates


def pyinstaller_temp_candidates(*, windows: bool | None = None) -> list[Path]:
    """The existing directories a PyInstaller one-file executable tries for its ``_MEI`` directory, in its own order (ADR-0216).

    On Unix ``TMPDIR``, ``TEMP``, ``TMP``, ``/tmp``, ``/var/tmp`` and ``/usr/tmp``; on Windows the Win32 temp path's ``TMP``, ``TEMP``,
    ``USERPROFILE``. These differ from Python's and from SQLite's choices.
    """
    if windows is None:
        windows = os.name == "nt"
    if windows:
        preferences: tuple[str | None, ...] = tuple(os.environ.get(name) for name in ("TMP", "TEMP", "USERPROFILE"))
    else:
        preferences = (*(os.environ.get(name) for name in ("TMPDIR", "TEMP", "TMP")), *_PYINSTALLER_UNIX_TEMP_DEFAULTS)
    return list(dict.fromkeys(Path(preference) for preference in preferences if preference and Path(preference).is_dir()))


def pyinstaller_temp_directory(*, windows: bool | None = None) -> Path | None:
    """The first of :func:`pyinstaller_temp_candidates` where a ``_MEI`` directory can be made, or ``None`` when none works.

    The bootloader moves on from a root where creating its directory fails, whatever the reason (no room for the suffix, no
    permission, no space; verified on both pinned binaries), so a root that fails the same way here is skipped, and with none left
    the root is unknown.
    """
    for candidate in pyinstaller_temp_candidates(windows=windows):
        try:
            made = Path(tempfile.mkdtemp(prefix="_MEI", dir=candidate))
        except OSError:
            continue
        with contextlib.suppress(OSError):
            made.rmdir()
        return candidate
    return None


_PLACE_NAMES = {LOCATION_CASE: "case filesystem", LOCATION_TEMP: "temporary directory"}


def full_disk_message(location: str) -> str:
    """What an investigator is told when ``location`` is full: whose it is to fix, and that the same call succeeds afterwards. No path (ADR-0214)."""
    return (
        f"the server could not write to its {_PLACE_NAMES[location]}, which is full; neither the request nor the evidence is at fault. "
        "The operator of the server has to free space there; the same call succeeds once there is room"
    )


@dataclass(frozen=True)
class FullPlace:
    """The kind of place that is full (``LOCATION_CASE`` or ``LOCATION_TEMP``) and its free bytes (``-1`` when they could not be measured)."""

    location: str
    free_bytes: int


def locate_full_place(
    exc: BaseException, places: Sequence[tuple[str, Path]], *, probed: int = 0, named_only: Sequence[tuple[str, Path]] = ()
) -> FullPlace | None:
    """Which of ``places`` is full when ``exc`` stopped a write, or ``None`` when none is (docs/mcp/03-error-model.md「資源」, ADR-0214).

    ``places`` are ``(location, directory)`` pairs, the first being where the caller was writing; the rest are places the failure may
    name by a file. Space is the cause when the exception chain reports it, or when one of the first ``probed`` places has less than
    ``DISK_FULL_FREE_BYTES`` free (the others are never evidence on their own: a full directory nothing wrote to is not the cause).
    ``named_only`` are places that attribute a failed file by its name and are never measured or chosen otherwise.
    The place is the one whose directory most specifically holds the file a chain's ``ENOSPC`` failed to write, and the space reported
    and logged is that file's (its nearest existing parent), because a directory nested in another can be on another mount; an
    ``ENOSPC`` with no usable name falls to the first place below the threshold; a chain that holds only SQLite's ``SQLITE_FULL``, which
    has no file name, keeps the first place, the call site's. The server's log gets what the response leaves out: the path, its mount
    point and the free bytes.
    """
    chain_full = is_disk_full(exc)
    measured = [(location, directory, *free_space_below_threshold(directory)) for location, directory in places]
    low = next((entry for entry in measured[:probed] if entry[2]), None)
    if not chain_full and low is None:
        return None
    location, directory, _, free_bytes = low or measured[0]
    if chain_full:
        named = _place_named_by(exc, [*places, *named_only])
        errno_full = holds_errno_full_disk(exc)
        if named is not None:
            location, directory = named
            free_bytes = free_space_below_threshold(directory)[1]
        else:
            location, directory, _, free_bytes = next((entry for entry in measured if entry[2]), measured[0]) if errno_full else measured[0]
    logger.error(
        "a full disk stopped a write: location=%s path=%s mount_point=%s free_bytes=%d", location, directory, mount_point(directory), free_bytes
    )
    return FullPlace(location, free_bytes)


def _place_named_by(exc: BaseException, places: Sequence[tuple[str, Path]]) -> tuple[str, Path] | None:
    """``(location, file)`` for the most specific place holding a file an ``ENOSPC`` in the chain failed to write, or ``None``."""
    names = [Path(str(link.filename)) for link in _chain(exc) if isinstance(link, OSError) and _reports_full_disk(link) and link.filename is not None]
    best: tuple[int, str, Path] | None = None
    for location, directory in places:
        root = _resolved(directory)
        for name in names:
            if _resolved(name).is_relative_to(root) and (best is None or len(root.parts) > best[0]):
                best = (len(root.parts), location, name)
    return None if best is None else (best[1], best[2])


def _resolved(path: Path) -> Path:
    """``path`` made absolute and with links resolved where it can be (``/tmp`` is a link to ``/private/tmp`` on macOS)."""
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def mount_point(path: Path) -> Path:
    """The mount point of the filesystem holding ``path``, or the nearest existing parent when ``path`` is not there."""
    current = _resolved(path)
    while not current.exists() and current.parent != current:
        current = current.parent
    while not current.is_mount() and current.parent != current:
        current = current.parent
    return current


def holds_errno_full_disk(exc: BaseException) -> bool:
    """Whether the chain holds an ``OSError`` with ``ENOSPC`` or ``EDQUOT``, as against only SQLite's ``SQLITE_FULL``, which has no file."""
    return any(isinstance(link, OSError) and _reports_full_disk(link) for link in _chain(exc))


def out_of_memory_reason(exc: BaseException) -> str | None:
    """What a host out of memory said, without a path, or ``None`` when ``exc`` and its chain hold no such failure.

    The ``OSError`` (``ENOMEM``) or ``MemoryError`` is looked for in ``exc``, its ``__cause__`` and ``__context__`` (as :func:`is_disk_full` follows
    them). Only the OS's own reason is returned (``Cannot allocate memory``), never ``str(exc)``, which holds the file name an ``OSError`` was given
    and whatever an outer exception wrapped around it (ADR-0186).
    """
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, OSError) and current.errno == errno.ENOMEM:
            return str(current.strerror or os.strerror(errno.ENOMEM))
        if isinstance(current, MemoryError):
            return "out of memory"
        pending.extend(link for link in (current.__cause__, current.__context__) if link is not None)
    return None


def is_out_of_memory(exc: BaseException) -> bool:
    """Return whether ``exc`` or anything it chains to is the host running out of memory (``ENOMEM`` or ``MemoryError``).

    Like a full disk, that is not a property of the evidence: the same call can succeed once other work has finished
    (docs/mcp/03-error-model.md「資源」, ADR-0186).
    """
    return out_of_memory_reason(exc) is not None


def chain_holds_sqlite_error(exc: BaseException) -> bool:
    """Return whether ``exc`` or anything it chains to is an ``sqlite3.Error``.

    The same walk as :func:`is_disk_full` (loop-safe), for the CLI's free-space check,
    which only a SQLite failure triggers -- never a plain ``OSError`` (14.2 "容量不足の判定", ADR-0091 decision 2).
    """
    return any(isinstance(link, sqlite3.Error) for link in _chain(exc))


def free_space_below_threshold(path: Path) -> tuple[bool, int]:
    """Return ``(below_threshold, free_bytes)`` for the filesystem holding ``path``.

    Measures what an unprivileged user can still write, and walks to the nearest
    existing parent when ``path`` itself is not there yet (14.2 "容量不足の判定",
    ADR-0089 decision 3).  Returns ``(False, -1)`` when the space cannot be measured:
    a failed probe is not evidence of a full disk, so nothing is decided from it.
    """
    try:
        target = path
        while not target.exists():
            parent = target.parent
            if parent == target:
                return False, -1
            target = parent
        free = shutil.disk_usage(target).free
    except OSError:
        return False, -1
    return free < DISK_FULL_FREE_BYTES, free


def resource_message(exc: BaseException) -> str:
    """The error text of a failure for want of memory: the code, the OS's reason (no path) and that a re-run can succeed (ADR-0186)."""
    reason = out_of_memory_reason(exc) or "out of memory"
    return f"E_RESOURCE_EXHAUSTED: the host ran out of memory ({reason}); the evidence is unchanged and the task can be run again once other work on the host has finished"


def runner_failure_message(exc: BaseException) -> str:
    """The message a failed runner is reported with: the OS's own reason for a host out of memory (never a path), ``str(exc)`` otherwise."""
    return resource_message(exc) if is_out_of_memory(exc) and not is_disk_full(exc) else str(exc)


def runner_failure_class(exc: BaseException, message: str) -> tuple[str, bool]:
    """The ``(error_code, retryable)`` of a runner failure: its message's class, unless the cause is a full disk or a host out of memory.

    The cause outranks the stage that reported it, and the message keeps the stage visible (ADR-0089 decision 2, ADR-0186).
    """
    if is_disk_full(exc):
        return "E_DISK_FULL", is_retryable("E_DISK_FULL")
    if is_out_of_memory(exc):
        return "E_RESOURCE_EXHAUSTED", is_retryable("E_RESOURCE_EXHAUSTED")
    return classify_runner_failure(message)
