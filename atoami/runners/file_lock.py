# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""An exclusive lock between processes on a file, released by the OS when the holder ends, however it ends."""

from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from typing import IO, TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_RETRY_SECONDS = 0.05


def _acquire(handle: IO[bytes]) -> None:
    if sys.platform != "win32":
        import fcntl  # noqa: PLC0415 -- only exists on POSIX

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return
    while not _try_acquire(handle):
        time.sleep(_RETRY_SECONDS)


def _try_acquire(handle: IO[bytes]) -> bool:
    if sys.platform == "win32":
        import msvcrt  # noqa: PLC0415 -- only exists on Windows

        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl  # noqa: PLC0415 -- only exists on POSIX

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _release(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt  # noqa: PLC0415

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    # flock is released when the handle closes


@contextmanager
def exclusive(path: Path, *, create: bool = True) -> Iterator[None]:
    """Hold the lock on ``path`` (never removed) for the block; wait for another holder to let go.

    ``path`` is created if absent, unless ``create`` is False: then an absent file is ``FileNotFoundError``, for a reader that may leave nothing behind.
    """
    with path.open("ab" if create else "r+b") as handle:
        _acquire(handle)
        try:
            yield
        finally:
            _release(handle)


def try_exclusive(path: Path, *, create: bool = True) -> bool:
    """Take the lock on ``path`` (created if absent, unless ``create`` is False) without waiting, then release it and close the handle; report whether it was free.

    The OS drops this lock the moment its holder dies, however it dies, so one no-wait attempt
    answers "is somebody holding this" and nothing stays behind -- which is how ad-hoc job
    directories ask whether their worker is still alive (docs/design/07-job-scheduler.md「アドホックジョブ」).
    The handle closes before returning, so on Windows, where a locked file cannot be deleted,
    a free lock leaves no open handle that would block a later removal.
    """
    with path.open("ab" if create else "r+b") as handle:
        if not _try_acquire(handle):
            return False
        _release(handle)
        return True


@contextmanager
def try_hold_exclusive(path: Path, *, create: bool = True) -> Iterator[bool]:
    """Try the lock on ``path`` (created if absent unless ``create`` is False, never removed) without waiting and hold it for the block.

    Yields whether it was taken.

    ``try_exclusive`` answers "is anybody holding this" but releases before returning, which
    is not what a job worker needs: it must decide once that it owns the job and keep that
    decision true while it works, so a second worker that arrives and gets False never starts
    (docs/mcp/06-evidence-access.md「ジョブの実行」step 1). The block runs either way; with
    False it has the lock for nothing and must write nothing.
    """
    with path.open("ab" if create else "r+b") as handle:
        held = _try_acquire(handle)
        try:
            yield held
        finally:
            if held:
                _release(handle)


@contextmanager
def try_hold_exclusive_current(path: Path) -> Iterator[bool]:
    """Like :func:`try_hold_exclusive`, and ``False`` unless ``path`` still names the file that was locked.

    An open that is followed by the lock can be preempted for long enough for the file to be removed and made again (a case deleted and created
    under the same name): the lock is then held on a file nothing else will ever ask for, so it excludes nobody. After the lock is taken the
    descriptor's file and the path's file are compared; when they differ nothing is held.
    """
    with path.open("ab") as handle:
        locked = _try_acquire(handle)
        try:
            held = locked
            if locked:
                try:
                    current = os.stat(path)  # noqa: PTH116 -- compared with the descriptor's own stat
                    mine = os.fstat(handle.fileno())
                    held = (current.st_dev, current.st_ino) == (mine.st_dev, mine.st_ino)
                except OSError:
                    held = False
            yield held
        finally:
            if locked:
                _release(handle)
