# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Case-level exclusive lock for state-changing operations (docs/design/07-job-scheduler.md).

The serialization contract that keeps ``normalized.sqlite``, ``status.json`` and
``_meta.json`` consistent only holds inside one scheduler process.  Two schedulers
started against the same case would write the same files concurrently, and both
``status.json`` and ``case.yaml`` are read-modify-write over the whole file, so the
slower writer silently discards the other's update.  This lock is what keeps that
second process from starting.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Literal

from atoami.atomic_io import BRIEF_MISSING_WAIT, atomic_write_json, read_text_with_retry, unlink_with_retry, utc_now_z
from atoami.core.failure import is_disk_full
from atoami.core.operation_control import clear_cancel_request

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

RUN_LOCK_FILENAME = "run.lock"

logger = logging.getLogger(__name__)

#: Fields shown when reporting who holds the lock, in the order they are printed.
_HOLDER_FIELDS = ("operation", "pid", "hostname", "actor_username", "acquired_at")


def run_lock_path(case_dir: Path) -> Path:
    """Return the path of the case-level run lock."""
    return case_dir / RUN_LOCK_FILENAME


def read_lock_holder(case_dir: Path) -> dict[str, Any] | None:
    """Return what the lock file records about its holder, or None when unlocked.

    An unreadable or malformed lock file still counts as held and yields an empty
    mapping: the lock is the file's existence, and refusing to treat a damaged one
    as a lock would hand out access the holder still believes it owns.
    """
    try:
        loaded = json.loads(read_text_with_retry(run_lock_path(case_dir), missing_waits=BRIEF_MISSING_WAIT))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def describe_lock_holder(holder: Mapping[str, Any]) -> str:
    """Render a holder mapping as a one-line ``key=value`` summary."""
    known = [f"{field}={holder[field]}" for field in _HOLDER_FIELDS if holder.get(field) is not None]
    return ", ".join(known) if known else "holder unknown"


def _remove_lock(case_dir: Path, checked: Mapping[str, Any]) -> bool:
    """Remove ``run.lock`` while it still records ``checked``; ``False`` when another lock has taken its place.

    A removal is retried only for a lock whose record says which operation it belongs to. A lock that names none (damaged or
    incomplete, which only ``unlock`` brings here) has nothing to tell it from the one another process creates at the same path, so it is removed in one
    attempt, and a refusal is handed back to the operator to try again. The instant between reading the record and removing the
    file is the one :func:`release_reservation` describes, and stays.
    """
    path = run_lock_path(case_dir)
    operation = checked.get("operation_id")
    if not isinstance(operation, str) or not operation.strip():
        try:
            path.unlink(missing_ok=True)
        except PermissionError as exc:
            if sys.platform != "win32":
                raise
            msg = (
                f"E_STATE_CONFLICT_RUNNING: another process has the lock file open, so it was not removed: {path}. "
                "Wait a moment and run 'atoami unlock' again"
            )
            raise RuntimeError(msg) from exc
        return True
    missing = 0

    def look_again() -> Literal["remove", "leave", "wait", "gone"]:
        nonlocal missing
        # One read, with no retry of its own: the waits of the removal are all the time it takes.
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            # Twice in a row: once can be a replacement in progress.
            missing += 1
            return "gone" if missing > 1 else "wait"
        except OSError:
            missing = 0
            return "wait"
        missing = 0
        try:
            holder = json.loads(content)
        except ValueError:
            return "leave"
        return "remove" if holder == checked else "leave"

    return unlink_with_retry(path, look_again=look_again)


def release_run_lock(case_dir: Path) -> dict[str, Any] | None:
    """Remove the lock file and return what it recorded, or None when unlocked.

    This is ``unlock``'s override: it drops whatever is there, without asking whose it
    is, because the operator invokes it precisely when the holder is not coming back.
    A block ending normally releases only its own lock instead
    (:func:`_release_own_run_lock`).
    """
    holder = read_lock_holder(case_dir)
    if holder is None:
        return None
    if not _remove_lock(case_dir, holder):
        msg = "E_STATE_CONFLICT_RUNNING: the case lock was taken by another operation while it was being released; nothing was removed"
        raise RuntimeError(msg)
    return holder


def _lock_payload(
    *, case_id: str, operation: str, operation_id: str, actor_username: str, write_hosts: Sequence[str] | None = None
) -> dict[str, Any]:
    """Build what the lock file records about the process taking it.

    ``write_hosts`` is the write scope (docs/design/07-job-scheduler.md「書き込みスコープ」): the hosts whose
    normalized stores the holder may write. ``None`` leaves the key out, and a missing scope reads as the whole
    case, which is the safe direction for every path that does not say.
    """
    payload = {
        "case_id": case_id,
        "operation": operation,
        "operation_id": operation_id,
        "pid": os.getpid(),
        "hostname": socket.gethostname(),
        "actor_username": actor_username,
        "acquired_at": utc_now_z(),
    }
    if write_hosts is not None:
        payload["write_hosts"] = list(write_hosts)
    return payload


def _create_lock_file(path: Path, payload: Mapping[str, Any]) -> None:
    """Take the lock by creating its file exclusively; FileExistsError means it is held.

    A failure after the exclusive create undoes it. The file's existence *is* the lock,
    so a payload write that fails on a full or read-only filesystem would otherwise
    leave the case locked by an operation that never began, releasable only through
    ``unlock``. The record would also be truncated, so ``unlock`` could not even name
    the holder it is being asked about.
    """
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except OSError as exc:
        if is_disk_full(exc):
            raise _disk_full_error(path, exc) from exc
        raise
    try:
        # Bytes rather than text: os.open() leaves the descriptor in the platform's
        # default translation mode, and a text wrapper over it would write CRLF here
        # on Windows while writing LF everywhere else.
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8") + b"\n")
    except BaseException as exc:
        try:
            path.unlink(missing_ok=True)
        except OSError as cleanup_exc:
            # The write failure stays the reported one; this says what it left behind.
            exc.add_note(f"the lock file created for this attempt could not be removed: {path} ({cleanup_exc}); release it with 'atoami unlock'")
        if isinstance(exc, OSError) and is_disk_full(exc):
            raise _disk_full_error(path, exc) from exc
        raise


def _disk_full_error(path: Path, exc: BaseException) -> RuntimeError:
    """The failure to write the lock on a full disk, in the form every ``E_`` error takes (ADR-0089 decision 5)."""
    return RuntimeError(f"E_DISK_FULL: could not write the case lock {path}: {exc}")


def _conflict_error(*, case_dir: Path, case_id: str) -> RuntimeError:
    """Build the refusal every failed acquisition reports (docs/design/07).

    Reserving and acquiring are the same refusal to the operator -- the case is busy --
    so both name the holder and both say how to get out of it. Worded separately, the
    reservation path told the operator nothing about ``unlock``.
    """
    holder = read_lock_holder(case_dir) or {}
    msg = (
        f"E_STATE_CONFLICT_RUNNING: case {case_id} is locked by another operation "
        f"({describe_lock_holder(holder)}). Wait for it to finish, or release the lock with "
        f"'atoami unlock --case-id {case_id} --confirm' once that process has stopped"
    )
    return RuntimeError(msg)


def _missing_case_error(case_dir: Path) -> FileNotFoundError:
    """Build the refusal for a lock taken against a case directory that is not there."""
    msg = f"E_INPUT_NOT_FOUND: case directory not found: {case_dir}"
    return FileNotFoundError(msg)


#: The operations whose write scope is ``[]`` whatever their arguments: they write the extracted store, the manifest or a verification
#: record and never a normalized store (docs/design/07-job-scheduler.md「書き込みスコープ」). Each of them says so in its own
#: :func:`case_run_lock` call; ``tests/test_run_lock_write_scope.py`` keeps the two in step.
NO_NORMALIZED_WRITE_OPERATIONS = frozenset({"extract", "prune-extracted", "add-host", "add-artifact", "verify-artifact"})


def reserve_run_lock(
    *,
    case_dir: Path,
    case_id: str,
    operation: str,
    operation_id: str,
    actor_username: str,
) -> Path:
    """Reserve the case lock for the process that will adopt it.

    Taken both by the launcher of a background worker and by a foreground command:
    the foreground reserves before it reads case.yaml, so the manifest read, the task
    resolution and the execution all sit inside one lock window
    (docs/design/07-job-scheduler.md「取得の順序」).

    A reservation publishes the write scope only when the operation's name settles it: an operation of
    :data:`NO_NORMALIZED_WRITE_OPERATIONS` writes no normalized store, so ``[]`` is true from the reservation on and a read that
    arrives while the worker is still starting is not refused for a write that will not happen. Every other operation (``run``,
    ``reanalyze``, whose scope the Scheduler narrows, and the ones that name a host in their arguments) reserves the whole case
    and the adopter publishes its own.
    """
    path = run_lock_path(case_dir)
    payload = _lock_payload(
        case_id=case_id,
        operation=operation,
        operation_id=operation_id,
        actor_username=actor_username,
        write_hosts=[] if operation in NO_NORMALIZED_WRITE_OPERATIONS else None,
    )
    payload["state"] = "reserved"
    try:
        _create_lock_file(path, payload)
    except FileExistsError as exc:
        raise _conflict_error(case_dir=case_dir, case_id=case_id) from exc
    except FileNotFoundError as exc:
        raise _missing_case_error(case_dir) from exc
    return path


def release_reservation(*, case_dir: Path, operation_id: str) -> bool:
    """Drop a reservation its worker never adopted; False when there is none to drop.

    A worker can fail before it reaches the lock at all -- an unresolvable case is
    rejected while the task list is still being built. Without this, that failure
    would leave the case locked by a process that is already gone, recoverable only
    through ``unlock``.

    **Only the reservation's current owner may call this.** Reading the holder and
    unlinking the file cannot be made one filesystem operation, so a caller racing
    :func:`adopt_reserved_run_lock` would decide on a reservation and delete a lock
    that had since become a running worker's. There is no such race to lose because
    ownership is never shared: a reservation belongs to the launcher until the worker
    is spawned and to that worker from the spawn onwards, and the two never both hold
    it (docs/design/07-job-scheduler.md「バックグラウンド実行」). The state and
    ``operation_id`` checked below are what keep an owner from releasing a *different*
    operation's lock; they are not a substitute for that handover.

    A cancellation accepted while the operation was still reserved is withdrawn with
    it. The reservation is a cancellable state, so a request can already name this
    operation, and the terminal cleanup in :func:`case_run_lock` is never reached on
    this path: left behind, the request outlives the operation it names
    (docs/design/07-job-scheduler.md「検出経路」).
    """
    holder = read_lock_holder(case_dir)
    if holder is None or holder.get("state") != "reserved" or holder.get("operation_id") != operation_id:
        return False
    if not _remove_lock(case_dir, holder):
        return False
    # After the lock, not before. A ``cancel`` that read this reservation may still be
    # between that read and its write, and is entitled to file the request until the
    # lock is gone, so a withdrawal taken first can miss one filed a moment later.
    # Sweeping afterwards leaves only the window in which ``cancel`` could still see
    # the lock -- and ``cancel`` re-reads it after writing, withdrawing its own request
    # when the holder it read has gone. One of the two is always on the later side of
    # the other, so no ordering of the two leaves the request behind.
    clear_cancel_request(case_dir, operation_id)
    return True


def adopt_reserved_run_lock(*, case_dir: Path, operation_id: str, write_hosts: Sequence[str] | None = None) -> bool:
    """Replace this operation's reservation with the spawned worker's identity.

    A reservation carries no write scope (the whole case) unless the operation's name settles it (:func:`reserve_run_lock`); the adopting
    operation publishes the one it will actually use, or leaves what the reservation said when it does not know yet (``run`` /
    ``reanalyze`` narrow it themselves).
    """
    holder = read_lock_holder(case_dir)
    if holder is None or holder.get("state") != "reserved" or holder.get("operation_id") != operation_id:
        return False
    holder["pid"] = os.getpid()
    holder["hostname"] = socket.gethostname()
    holder["acquired_at"] = utc_now_z()
    holder["state"] = "running"
    if write_hosts is not None:
        holder["write_hosts"] = list(write_hosts)
    try:
        atomic_write_json(run_lock_path(case_dir), holder)
    except OSError as exc:
        # The reservation is left as it was (the replacement is atomic), so the caller can still release it.
        if is_disk_full(exc):
            raise _disk_full_error(run_lock_path(case_dir), exc) from exc
        raise
    return True


def rewrite_write_hosts(*, case_dir: Path, operation_id: str, write_hosts: Sequence[str]) -> bool:
    """Replace the write scope the lock publishes, if the lock is still this operation's.

    Written the way an adoption is: the holder is read, its identity checked, and the file replaced
    atomically, so a reader sees the old scope or the new one and never a half-written file. When the lock
    is not this operation's (released by ``unlock``, or never ours) nothing is written: the file is another
    operation's, and a scope written into it would misdescribe that holder. ``False`` says so.
    """
    holder = read_lock_holder(case_dir)
    if not holder or holder.get("operation_id") != operation_id:
        return False
    holder["write_hosts"] = list(write_hosts)
    atomic_write_json(run_lock_path(case_dir), holder)
    return True


def _release_own_run_lock(*, case_dir: Path, case_id: str, operation_id: str) -> None:
    """Drop the lock this operation took, and only that one.

    ``delete-case`` removes the whole case directory while holding this lock, so the
    case's name is free again before the block ends -- and it still has work to do
    after that, appending its own deletion to the archived log. A case created at the
    same name in that window takes its own lock at the same pathname. Unlinking the
    path unconditionally released *that* lock: a case nobody was holding any more,
    while its holder still believed it owned it. A creation that had pinned the case it
    was about to collide with lost the pin that way, and filed its refusal against
    whichever generation the name held by then (4.1節「衝突相手は、衝突が起きる前から
    押さえる」).

    So the file is released only while it still records this operation. The identity
    is the operation ID, not the pathname, and it survives the reservation being
    adopted by the worker that runs under it.

    Anything else is left where it is. Another operation's lock is not ours to drop,
    and one that cannot be read is not one this can prove it holds -- the same reading
    :func:`read_lock_holder` already takes, where a damaged lock still counts as held.
    A lock nobody is coming back for is what ``unlock`` is for.
    """
    holder = read_lock_holder(case_dir)
    if holder is not None and holder.get("operation_id") == operation_id:
        try:
            _remove_lock(case_dir, holder)
        except OSError:
            _warn_lock_left(case_dir, case_id, "could not be removed, so the case stays locked")
            raise
    elif holder == {}:
        # It may be this operation's, and nothing says so: left in place, and said, so that nobody has to guess why the case stays locked.
        _warn_lock_left(case_dir, case_id, "could not be read, so it was left in place and the case may stay locked")


def _warn_lock_left(case_dir: Path, case_id: str, what: str) -> None:
    """Say that the lock is still there, and what the investigator does about it."""
    logger.warning(
        "the case lock %s %s. Check with 'atoami status --case-id %s' that no operation is running, "
        "then release it with 'atoami unlock --case-id %s --confirm'",
        run_lock_path(case_dir),
        what,
        case_id,
        case_id,
    )


@contextmanager
def case_run_lock(  # noqa: PLR0913 -- case operation identity is explicit at every locking call site
    *,
    case_dir: Path,
    case_id: str,
    operation: str,
    operation_id: str,
    actor_username: str,
    adopt_reservation: bool = False,
    write_hosts: Sequence[str] | None = None,
) -> Iterator[Path]:
    """Hold the case-level state-change lock for the duration of the block.

    Acquire this before reading whatever the operation will rewrite, not after:
    a manifest read before the lock can still be written back over an update another
    process made in between, which is the failure the lock exists to prevent
    (docs/design/07-job-scheduler.md).
    """
    path = run_lock_path(case_dir)
    try:
        _create_lock_file(
            path,
            _lock_payload(case_id=case_id, operation=operation, operation_id=operation_id, actor_username=actor_username, write_hosts=write_hosts),
        )
    except FileExistsError as exc:
        # The one legitimate way to find the lock taken: this worker was spawned by a
        # caller that reserved it on our behalf, so we take over the reservation.
        if not (adopt_reservation and adopt_reserved_run_lock(case_dir=case_dir, operation_id=operation_id, write_hosts=write_hosts)):
            raise _conflict_error(case_dir=case_dir, case_id=case_id) from exc
    except FileNotFoundError as exc:
        raise _missing_case_error(case_dir) from exc

    try:
        yield path
    finally:
        _release_own_run_lock(case_dir=case_dir, case_id=case_id, operation_id=operation_id)
        clear_cancel_request(case_dir, operation_id)
