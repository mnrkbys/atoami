# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Case-level CLI command handlers."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import sqlite3
import sys
import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from atoami.atomic_io import utc_now, utc_now_z
from atoami.cli._common import (
    WithdrawalRecord,
    _archive_case_logs,
    _audit_archive_dir,
    _case_dir,
    _directory_size_bytes,
    _extract_error_code,
    _remove_directory_with_retry,
    discard_withdrawal_record,
    dry_run_preview,
    mark_case_withdrawn,
    print_json,
    read_withdrawal_record,
    refuse_unremovable_adhoc_jobs,
    require_confirm,
    require_withdrawal_operation_id,
    search_results_impact,
    search_results_note,
    write_withdrawal_record,
)
from atoami.cli.status_view import render_case_status
from atoami.config import load_runtime_config
from atoami.core.adhoc_cancel import JobNotRunningError, cancel_job, ended_job_state
from atoami.core.adhoc_jobs import JOB_OPERATIONS, job_worker_alive, list_active_jobs
from atoami.core.case import (
    STAGING_DIR_PREFIX,
    WITHDRAWN_DIR_PREFIX,
    CaseManifest,
    load_case_manifest,
    read_recorded_case_id,
    save_case_manifest,
)
from atoami.core.integrity import hold_integrity_lock
from atoami.core.operation_control import cancel_request_path, clear_cancel_request, is_safe_operation_id, request_cancel
from atoami.core.operation_log import (
    ACTOR_ORIGIN_CLI,
    OperationLogUnreadableError,
    accepted_operation_name,
    append_operation_entry,
    current_actor_username,
    has_operation_entry,
    read_operation_entries,
    record_case_operation,
)
from atoami.core.run_lock import case_run_lock, describe_lock_holder, read_lock_holder, release_run_lock
from atoami.core.spawn import new_operation_id
from atoami.core.store import load_case_status
from atoami.version import get_version

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Iterator
    from pathlib import Path

_IS_WINDOWS = sys.platform == "win32"

#: How long `cancel` waits for the worker to stop before reporting a timeout
#: (docs/design/07-job-scheduler.md 「キャンセル完了条件」).
CANCEL_WAIT_SECONDS = 300.0
_CANCEL_POLL_SECONDS = 0.1


class _CaseNameTakenError(FileExistsError):
    """Publication was refused because something already held the case's name."""

    def __init__(self, case_dir: Path, code: int) -> None:
        super().__init__(code, os.strerror(code), str(case_dir))


@contextlib.contextmanager
def _held_case_at_this_name(*, case_dir: Path, case_id: str, actor_username: str, operation_id: str) -> Iterator[bool]:
    """Pin the case already at this name, if there is one, before publication is tried.

    A refusal belongs in the log of the case that caused it, and a case ID can be
    deleted and used again. Reading the directory's identity *after* the refusal cannot
    establish which case that was: the refusal and the read are two lookups of the same
    name, with nothing holding the name in between, so a delete-and-recreate lands
    between them and the refusal is filed against a case that had no part in it.

    There is no filesystem operation that refuses a name and reports what holds it in
    one step. So the counterpart is pinned first instead: its run lock is taken before
    publication is attempted, and ``delete-case`` holds that same lock for its whole
    operation, so it cannot remove the case while this holds it. A refusal that follows
    is then provably by the case being held, without any identity to compare.

    Yields whether such a case is held. False means the name was free when this looked,
    or the case behind it was busy. A collision after that has no counterpart this can
    prove -- it arrived from somewhere this command never held -- and 4.1節 has it
    recorded nowhere rather than against a case that may not be the one.
    """
    if not (case_dir / "case.yaml").exists():
        yield False
        return
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(
                case_run_lock(
                    case_dir=case_dir,
                    case_id=case_id,
                    operation="create-case",
                    operation_id=operation_id,
                    actor_username=actor_username,
                ),
            )
        except (OSError, RuntimeError):
            # Busy, or gone between the look and the lock. Either way there is nothing
            # here this command can hold and afterwards prove it was refused by.
            yield False
            return
        yield True


def _reject_existing_case(
    *,
    case_dir: Path,
    case_id: str,
    actor_username: str,
    operation_id: str,
    record: bool,
) -> ValueError:
    """Build the refusal for a case directory that is already there (4.1節).

    ``record`` says whether the caller is still holding the case that caused the
    refusal. The append happens inside that hold, so the log being written is the held
    case's own -- the directory cannot have been replaced since, and the append cannot
    recreate a path that a deletion removed.

    Recording is best effort, and the refusal is not. The case *is* already there
    whether or not that fact can be written down, so a failure to record is attached to
    the refusal as a note rather than raised in its place: the operator still gets
    ``E_CASE_ALREADY_EXISTS`` -- which is also what the operation is classified by
    (:func:`format_error_text`) -- and learns that the audit entry is missing.
    """
    msg = f"E_CASE_ALREADY_EXISTS: case already exists: {case_id}"
    refusal = ValueError(msg)
    if record:
        try:
            record_case_operation(
                case_dir=case_dir,
                case_id=case_id,
                event_type="case_create",
                result_status="rejected",
                actor_username=actor_username,
                actor_origin=ACTOR_ORIGIN_CLI,
                operation_id=operation_id,
                error_code="E_CASE_ALREADY_EXISTS",
                message=msg,
            )
        except (OSError, RuntimeError) as exc:
            refusal.add_note(f"the rejection could not be recorded in the case's operations log: {exc}")
    return refusal


def _initialize_case(  # noqa: PLR0913 -- the case definition and its audit identity are explicit, not bundled
    *,
    case_dir: Path,
    case_id: str,
    name: str,
    description: str | None,
    actor_username: str,
    operation_id: str,
) -> Path:
    """Write the mandatory ``case_create`` entry and the manifest into a directory.

    Both are completion conditions of ``create-case`` (4.1節): who created the case and
    when is recoverable from no other record in it, so an append that fails cannot be
    downgraded to a warning here the way it is for later operations.

    This runs against the staging directory, not the case's own name, so neither write
    is visible to any other command while it happens -- see :func:`_publish_new_case`.

    The ``sqlite3.Error`` behind a refused append arrives as the ``__cause__`` of the
    refusal: the CLI reads the full disk off the chain (14.2節「容量不足の判定」).
    """
    now = utc_now()
    try:
        append_operation_entry(
            case_dir=case_dir,
            case_id=case_id,
            event_type="case_create",
            result_status="success",
            actor_username=actor_username,
            actor_origin=ACTOR_ORIGIN_CLI,
            operation_id=operation_id,
            message="case created",
            raise_on_error=True,
        )
    except sqlite3.Error as exc:
        detail = str(exc) if exc.args else "unknown error"
        msg = f"E_STATE_AUDIT_LOG_FAILED: could not record case_create for {case_id}: W_OPERATION_LOG_WRITE_FAILED: {detail}"
        raise RuntimeError(msg) from exc
    manifest_path = case_dir / "case.yaml"
    save_case_manifest(
        CaseManifest(
            case_id=case_id,
            name=name,
            # The same operation the case_create entry above was recorded under: the two
            # are written together here and neither is rewritten later (4.1節手順3).
            creation_operation_id=operation_id,
            description=description,
            hosts=[],
            created_at=now,
            updated_at=now,
        ),
        manifest_path,
    )
    return manifest_path


def create_case(
    args: argparse.Namespace,
) -> int:
    """Handle 'atoami create-case'."""
    base_dir = args.cases_dir
    case_id = args.case_id
    name = args.name or case_id
    description = getattr(args, "description", None)

    operation_id = new_operation_id()
    actor_username = current_actor_username()

    case_dir = _case_dir(base_dir, case_id)
    manifest_path = _publish_new_case(
        cases_dir=base_dir,
        case_dir=case_dir,
        case_id=case_id,
        name=name,
        description=description,
        actor_username=actor_username,
        operation_id=operation_id,
    )
    print(f"Case '{case_id}' created at {manifest_path}")
    return 0


def _publish_new_case(  # noqa: PLR0913 -- the case definition and its audit identity are explicit, not bundled
    *,
    cases_dir: Path,
    case_dir: Path,
    case_id: str,
    name: str,
    description: str | None,
    actor_username: str,
    operation_id: str,
) -> Path:
    """Build the case where nothing can reach it, then make it exist in one step (4.1節).

    A case is addressed by its directory: ``delete-case`` resolves one from ``case_id``
    and looks no further, and ``run --background`` reserves the lock before it reads
    anything. So for as long as ``{cases_dir}/{case_id}/`` exists in a half-built state,
    another command can claim it -- claiming a directory this command is still filling,
    and leaving both of them to fail over the wreckage. Nothing this command does
    *inside* that directory can close the window, because the window opens when the
    directory appears.

    So it is built under a name that is refused wherever a ``case_id`` becomes a path
    (:func:`require_addressable_case_id`), and the rename is what makes the case exist:
    the directory appears already carrying its manifest and its mandatory
    ``case_create``, with no earlier state for anyone to find.

    Discarding on failure is safe for the same reason. The staging directory is named
    for this operation and holds nothing anyone else can own, so the cleanup cannot
    reach another command's case, directory or lock.
    """
    staging_dir = cases_dir / f"{STAGING_DIR_PREFIX}{operation_id}"
    staging_dir.mkdir(parents=True)
    try:
        _initialize_case(
            case_dir=staging_dir,
            case_id=case_id,
            name=name,
            description=description,
            actor_username=actor_username,
            operation_id=operation_id,
        )
        _publish_staged_case(
            staging_dir=staging_dir,
            case_dir=case_dir,
            case_id=case_id,
            actor_username=actor_username,
            operation_id=operation_id,
        )
    except BaseException:
        _remove_directory_with_retry(staging_dir)
        raise
    return case_dir / "case.yaml"


#: ``RENAME_NOREPLACE`` for Linux' ``renameat2``, ``RENAME_EXCL`` for macOS'
#: ``renameatx_np``. Both mean the same thing: fail rather than replace.
_RENAME_NOREPLACE = 0x1
_RENAME_EXCL = 0x4

#: Errno values that mean the kernel or the filesystem has no no-replace rename,
#: rather than that this particular rename was refused.
_NO_REPLACE_UNSUPPORTED = frozenset({errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP})


def _no_replace_call_spec() -> tuple[str, int]:
    """The C entry point and flag this platform spells a no-replace rename with."""
    if sys.platform == "darwin":
        return "renameatx_np", _RENAME_EXCL
    return "renameat2", _RENAME_NOREPLACE


def _resolve_no_replace_entry() -> tuple[Callable[..., int], int] | None:
    """Bind the platform's no-replace rename, or None when the C library has none."""
    import ctypes  # noqa: PLC0415 -- POSIX-only, and not worth importing on Windows

    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except (OSError, TypeError):
        # No C library to ask -- which is the same answer as one that has no
        # no-replace rename: this platform cannot publish safely.
        return None
    name, flag = _no_replace_call_spec()
    try:
        entry = getattr(libc, name)
    except AttributeError:
        return None
    entry.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    entry.restype = ctypes.c_int
    return entry, flag


def _open_directory(path: Path) -> int:
    """Open a directory, to name the rename's operands relative to it."""
    return os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))


def _close_directory(descriptor: int) -> None:
    """Release a descriptor taken by :func:`_open_directory`."""
    os.close(descriptor)


def _no_replace_renamer() -> Callable[[Path, Path], int] | None:
    """Resolve the platform's atomic no-replace rename, or None if it has none.

    Returns a callable that renames and reports ``0`` or an errno.

    The operands are named by a descriptor on their own directory plus a base name,
    never by path against ``AT_FDCWD``. That constant is not the same number on every
    platform -- Linux says -100 and macOS says -2 -- and the paths reaching here are
    whatever the caller passed, which for the default ``--cases-dir`` is relative. A
    directory this process opened is unambiguous on both counts.
    """
    import ctypes  # noqa: PLC0415 -- POSIX-only, and not worth importing on Windows

    resolved = _resolve_no_replace_entry()
    if resolved is None:
        return None
    entry, flag = resolved

    def _rename_no_replace(source: Path, destination: Path) -> int:
        try:
            source_fd = _open_directory(source.parent)
        except OSError as exc:
            return exc.errno or errno.EIO
        try:
            try:
                destination_fd = _open_directory(destination.parent)
            except OSError as exc:
                return exc.errno or errno.EIO
            try:
                ctypes.set_errno(0)
                if entry(source_fd, os.fsencode(source.name), destination_fd, os.fsencode(destination.name), flag) == 0:
                    return 0
                return ctypes.get_errno()
            finally:
                _close_directory(destination_fd)
        finally:
            _close_directory(source_fd)

    return _rename_no_replace


def _unsupported_publication_error(case_dir: Path) -> RuntimeError:
    """The refusal for a platform that cannot publish without risking what is there."""
    msg = (
        f"E_STATE_PUBLISH_UNSUPPORTED: this kernel or filesystem cannot rename without replacing an existing "
        f"directory, so {case_dir} cannot be published without risking a directory that is already there"
    )
    return RuntimeError(msg)


#: How many times publication is attempted while Windows keeps answering with an error
#: that neither says the name is taken nor leaves anything at the name to prove it.
#: Small, because a genuine permission problem answers the same way every time and is
#: only reported once the budget runs out.
_AMBIGUOUS_PUBLISH_ATTEMPTS = 4

#: The first pause between those attempts; each subsequent one doubles.
_AMBIGUOUS_PUBLISH_BACKOFF_SECONDS = 0.05


def _publish_on_windows(*, staging_dir: Path, case_dir: Path) -> None:
    """Publish on Windows, where an occupied name has more than one spelling (4.1節).

    Windows returns the same "the destination is an existing directory" as
    ERROR_ALREADY_EXISTS in most orderings and as ERROR_ACCESS_DENIED in others, the
    latter arriving here as ``PermissionError``. Treating only the first as a collision
    made the same race reach the operator as ``E_CASE_ALREADY_EXISTS`` on one run and
    as a traceback on the next.

    So for an error that does not itself say the name is taken, the destination is
    looked at -- but only ever to *establish* a collision, never to rule one out. Its
    presence settles the question: a rename onto an occupied name could not have
    succeeded whatever the error meant, so this is sound even for a real permission
    problem. Its absence settles nothing, and must not be read as "no collision": the
    case that caused the error can be deleted between the two lookups, and concluding
    from the gap would put a collision that was already there back on the operator's
    screen as a raw ``PermissionError``.

    An absence therefore ends the attempt, not the operation: publication is simply
    tried again. If the name really did come free, the retry publishes -- the case
    arrived, was deleted, and this one was created, which is a correct order for all
    three. If the counterpart is still there, the retry establishes the collision. If
    the error was a real permission problem, every retry fails the same way and the
    last one is raised as itself. Retrying is free of consequence because a failed
    rename leaves the staging directory exactly where it was.

    A pathological creator/deleter racing on the same name can exhaust the budget; what
    is left then is a raw error, not damaged state.
    """
    last_attempt = _AMBIGUOUS_PUBLISH_ATTEMPTS - 1
    for attempt in range(_AMBIGUOUS_PUBLISH_ATTEMPTS):
        try:
            staging_dir.rename(case_dir)
        except FileExistsError as exc:
            raise _CaseNameTakenError(case_dir, errno.EEXIST) from exc
        except OSError as exc:
            if case_dir.exists():
                raise _CaseNameTakenError(case_dir, errno.EEXIST) from exc
            if attempt == last_attempt:
                raise
        else:
            return
        time.sleep(_AMBIGUOUS_PUBLISH_BACKOFF_SECONDS * 2**attempt)


def _publish_atomically(*, staging_dir: Path, case_dir: Path) -> None:
    """Make the finished case appear at its own name, complete, in one step (4.1節).

    The case's name never holds anything but a finished case: this rename is the only
    thing that ever puts something there, which is why the case is built elsewhere.

    The rename is also the exclusivity, and it has to be so at the filesystem level.
    A mutex among the processes running this code would only exclude those; a directory
    written straight into the cases root by an operator or another producer takes part
    in no such agreement, and its ownership, ACLs and extended attributes are not ours
    to discard. Windows' rename refuses any existing destination already, though not
    always with the same error (:func:`_publish_on_windows`). POSIX ``rename(2)`` is
    specified to *replace* an empty destination directory, so the no-replace form of
    the call is used there instead.

    Raises ``FileExistsError`` when the name is taken, and refuses to publish at all
    where no no-replace rename exists -- silently replacing is not the safer default.
    """
    if _IS_WINDOWS:
        _publish_on_windows(staging_dir=staging_dir, case_dir=case_dir)
        return
    renamer = _no_replace_renamer()
    if renamer is None:
        raise _unsupported_publication_error(case_dir)
    code = renamer(staging_dir, case_dir)
    if code == 0:
        return
    if code in {errno.EEXIST, errno.ENOTEMPTY}:
        raise _CaseNameTakenError(case_dir, code)
    if code in _NO_REPLACE_UNSUPPORTED:
        raise _unsupported_publication_error(case_dir)
    raise OSError(code, os.strerror(code), str(case_dir))


def _publish_staged_case(*, staging_dir: Path, case_dir: Path, case_id: str, actor_username: str, operation_id: str) -> None:
    """Publish the finished case, or refuse because its name is taken.

    A collision, once established, is never taken back. Looking at the destination
    again can settle that the name is taken, never that it is free: a ``delete-case``
    finishing in between would make the second look say the name is free, and the
    collision the filesystem already established would reach the operator as a
    traceback rather than as ``E_CASE_ALREADY_EXISTS`` (:func:`_publish_on_windows`).

    Any case already at the name is held across the attempt, so that a refusal can be
    recorded in the log of the case that caused it rather than in whatever holds the
    name by the time the record is written (:func:`_held_case_at_this_name`).
    """
    with _held_case_at_this_name(
        case_dir=case_dir,
        case_id=case_id,
        actor_username=actor_username,
        operation_id=operation_id,
    ) as holding_the_case:
        try:
            _publish_atomically(staging_dir=staging_dir, case_dir=case_dir)
        except _CaseNameTakenError as exc:
            raise _reject_existing_case(
                case_dir=case_dir,
                case_id=case_id,
                actor_username=actor_username,
                operation_id=operation_id,
                record=holding_the_case,
            ) from exc


def _withdraw_case_directory(*, cases_dir: Path, case_dir: Path, operation_id: str) -> Path:
    """Take the case out of the namespace in one step, so it can be dismantled (4.7節).

    Deletion is publication run backwards. A case exists from the moment its directory
    carries the case's name, so it stops existing the moment the directory leaves it --
    and until then it must stay whole. Emptying it in place broke that: ``rmtree``
    unlinks ``run.lock`` along with everything else, and from that unlink until the
    final ``rmdir`` the case's name held a directory nothing was holding. A creation
    that had seen ``case.yaml`` a moment earlier could take a lock there, and the lock
    it planted made the ``rmdir`` fail -- leaving a case with no manifest, no logs, and
    no way to create one at that name again.

    Renaming closes the window rather than narrowing it: there is no instant at which
    the name holds a case that has been started on. Whoever looks either finds the case
    intact and locked by this deletion, or finds nothing at all.

    The destination is this operation's own name under the cases root, which no
    ``case_id`` resolves to (:func:`require_addressable_case_id`), so nothing can reach
    the tree while it is being taken apart, and nothing else can be reached by mistake.
    """
    withdrawn_dir = cases_dir / f"{WITHDRAWN_DIR_PREFIX}{operation_id}"
    case_dir.rename(withdrawn_dir)
    return withdrawn_dir


def _case_delete_impact(cases_dir: Path, case_id: str) -> dict[str, object]:
    """Summarise what deleting the case would destroy (11.2節「dry-runレスポンス要素」)."""
    case_dir = _case_dir(cases_dir, case_id)
    try:
        manifest = load_case_manifest(case_dir / "case.yaml")
    except (OSError, ValueError):
        # 定義が壊れたケースこそ削除対象になるため、読めなくてもdry-runは続行する
        host_count: int | None = None
        artifact_count: int | None = None
    else:
        host_count = len(manifest.hosts)
        artifact_count = sum(len(host.artifacts) for host in manifest.hosts)
    return {
        "would_delete_count": 1,
        "would_delete_host_count": host_count,
        "would_delete_artifact_count": artifact_count,
        "would_delete_bytes": _directory_size_bytes(case_dir),
    }


def _require_deletable_case(case_dir: Path, case_id: str) -> None:
    """Refuse to delete a directory that is not the case it was asked to delete (4.7節).

    ``--confirm`` establishes that the operator meant to delete something; it says
    nothing about what the composed path actually points at. Deletion is recursive and
    irreversible, so the target has to carry the marker that makes it a case, and, when
    that marker is readable, name the case that was requested.

    An unreadable ``case.yaml`` is not a refusal: a case whose definition is damaged is
    exactly the one that needs deleting, and ``_case_delete_impact`` already tolerates
    it for the same reason.

    The recorded identity is read on its own rather than through
    :func:`load_case_manifest`, because that loader refuses a manifest naming another
    case (3.2節) and so reports the impostor this guard exists to catch as though the
    definition were merely damaged -- the one reading under which deletion proceeds.
    """
    manifest_path = case_dir / "case.yaml"
    if not manifest_path.is_file():
        msg = f"E_INPUT_NOT_FOUND: not a case directory (no case.yaml): {case_dir}"
        raise FileNotFoundError(msg)
    recorded_case_id = read_recorded_case_id(manifest_path)
    if recorded_case_id is None:
        return
    if recorded_case_id != case_id:
        msg = f"E_CASE_SCHEMA_INVALID: {case_dir} holds case {recorded_case_id!r}, not {case_id!r}"
        raise ValueError(msg)


def delete_case(
    args: argparse.Namespace,
) -> int:
    """Handle 'atoami delete-case'."""
    operation_id = new_operation_id()
    actor_username = current_actor_username()
    case_dir = _case_dir(args.cases_dir, args.case_id)

    if not case_dir.exists():
        msg = f"E_INPUT_NOT_FOUND: case_id not found: {args.case_id}"
        raise FileNotFoundError(msg)
    _require_deletable_case(case_dir, args.case_id)

    with case_run_lock(
        case_dir=case_dir,
        case_id=args.case_id,
        operation="delete-case",
        operation_id=operation_id,
        actor_username=actor_username,
    ):
        timestamp = utc_now().strftime("%Y%m%dT%H%M%SZ")

        # 7章「削除する操作との排他」step 2 for the whole case: an active job refuses the request
        # before the preview, and no job is removed or abandoned until the confirmation requirement
        # is passed. The sweep's own log entries land in the audit archive the withdrawal below keeps.
        if args.dry_run:
            searches = refuse_unremovable_adhoc_jobs(
                case_dir,
                case_id=args.case_id,
                actor_username=actor_username,
                dry_run=True,
            )
            preview = dry_run_preview(
                action="delete-case",
                case_id=args.case_id,
                extra={"audit_archive_dir": str(_audit_archive_dir(args.cases_dir, args.case_id, timestamp, operation_id))},
                impact={**_case_delete_impact(args.cases_dir, args.case_id), **search_results_impact(searches)},
            )
            print_json(preview)
            return 0

        if not args.confirm:
            searches = refuse_unremovable_adhoc_jobs(case_dir, case_id=args.case_id, actor_username=actor_username, dry_run=True)
            require_confirm(args, operation="deletion", note=search_results_note(searches))

        refuse_unremovable_adhoc_jobs(
            case_dir,
            case_id=args.case_id,
            actor_username=actor_username,
        )

        # 4.7節-1: 監査ログをケース外へ退避する。退避に失敗した場合は削除を実行しない
        try:
            archive_dir = _archive_case_logs(cases_dir=args.cases_dir, case_id=args.case_id, timestamp=timestamp, operation_id=operation_id)
        except OSError as exc:
            msg = f"E_STATE_AUDIT_ARCHIVE_FAILED: could not archive case logs: {exc}"
            _log_case_delete_failure(
                case_dir=case_dir, case_id=args.case_id, actor_username=actor_username, operation_id=operation_id, error_text=msg
            )
            raise RuntimeError(msg) from exc

        # 4.7節-2: 撤去の記録を先に置く。これは撤去の完了条件であり、監査への追記とは別に永続化する
        # 4.7節-3: 退避と記録が終わってから、ケース名から外すことで削除を成立させる
        try:
            record = write_withdrawal_record(
                cases_dir=args.cases_dir, operation_id=operation_id, case_id=args.case_id, archive_generation=archive_dir.name
            )
            with hold_integrity_lock(
                case_dir
            ):  # a refresh of the integrity table that is writing finishes before the directory leaves its name (ADR-0253)
                withdrawn_dir = _withdraw_case_directory(cases_dir=args.cases_dir, case_dir=case_dir, operation_id=operation_id)
        except OSError as exc:
            # Nothing has been destroyed: the case is still whole under its own name,
            # so the copy taken for a deletion that did not happen is discarded rather
            # than left to be mistaken for a generation that was deleted, and so is the
            # record of a withdrawal that never took place.
            leftover_record = discard_withdrawal_record(args.cases_dir, operation_id)
            if leftover_record is not None:
                print(
                    _intact_case_record_warning(cases_dir=args.cases_dir, case_id=args.case_id, operation_id=operation_id, reason=leftover_record),
                    file=sys.stderr,
                )
            shutil.rmtree(archive_dir, ignore_errors=True)
            error_text = str(exc)
            _log_case_delete_failure(
                case_dir=case_dir,
                case_id=args.case_id,
                actor_username=actor_username,
                operation_id=operation_id,
                error_text=error_text,
            )
            raise

        # 4.7節-4: ケース名から外れた事実を記録へ確定させてから、ツリーを消す。ここで失敗しても
        # ツリーは撤去先に丸ごと残るため、失うのは1回の再試行だけである
        try:
            mark_case_withdrawn(cases_dir=args.cases_dir, record=record)
        except OSError as exc:
            raise _incomplete_purge_error(
                cases_dir=args.cases_dir,
                archive_dir=archive_dir,
                withdrawn_dir=withdrawn_dir,
                case_id=args.case_id,
                actor_username=actor_username,
                operation_id=operation_id,
                failure=f"the withdrawal of {withdrawn_dir} could not be recorded as taken: {exc}",
            ) from exc

        # 4.7節-5: ここから先、ケースの履歴は退避先にしかない。撤去したツリーを消せなくても
        # 退避物は消さない。ただし消えていない以上、削除は完了していない
        try:
            _remove_directory_with_retry(withdrawn_dir)
        except OSError as exc:
            raise _incomplete_purge_error(
                cases_dir=args.cases_dir,
                archive_dir=archive_dir,
                withdrawn_dir=withdrawn_dir,
                case_id=args.case_id,
                actor_username=actor_username,
                operation_id=operation_id,
                failure=f"{withdrawn_dir} could not be removed: {exc}",
            ) from exc

        # 4.7節-6: 削除の完了は退避先の履歴で確定させ、記録の後始末はそのあとに行う。
        # ここだけ record_case_operation を使わない。ケースは既に消えており、追記が失敗しても
        # 警告を集約する status.json が存在しないため。失敗は stderr のログにのみ現れる
        unrecorded = append_operation_entry(
            case_dir=archive_dir,
            case_id=args.case_id,
            event_type="case_delete",
            result_status="success",
            actor_username=actor_username,
            actor_origin=ACTOR_ORIGIN_CLI,
            operation_id=operation_id,
            message="case deleted; audit logs archived",
            details={"audit_archive_dir": str(archive_dir)},
        )
        print(f"Case '{args.case_id}' deleted successfully. Audit logs archived to {archive_dir}")
        _finish_withdrawal_record(
            cases_dir=args.cases_dir,
            case_id=args.case_id,
            operation_id=operation_id,
            archive_dir=archive_dir,
            unrecorded=unrecorded,
        )
        return 0


def _finish_withdrawal_record(*, cases_dir: Path, case_id: str, operation_id: str, archive_dir: Path, unrecorded: str | None) -> None:
    """Drop the record of a completed deletion, or keep it if nothing recorded it (4.7節).

    The record is spent only once the archive holds the completion. Dropping it after
    an append that failed leaves a case that is gone, a history that does not say so,
    and nothing left to say it from -- the same evidence loss as dropping the record of
    a deletion interrupted before the append.

    So a failed append keeps the record and says so. ``purge-withdrawn`` then finds a
    withdrawal whose tree is gone and whose completion is unrecorded, and finishes the
    history rather than the bytes.
    """
    if unrecorded is not None:
        print(
            f"WARNING: case {case_id!r} was deleted but the completion could not be recorded in {archive_dir}: "
            f"{unrecorded}. Its withdrawal record has been kept so the entry can still be added; run "
            f"'atoami purge-withdrawn --operation-id {operation_id} --cases-dir {cases_dir} --confirm'",
            file=sys.stderr,
        )
        return
    leftover_record = discard_withdrawal_record(cases_dir, operation_id)
    if leftover_record is not None:
        print(_completed_deletion_record_warning(cases_dir=cases_dir, operation_id=operation_id, reason=leftover_record), file=sys.stderr)


def _completed_deletion_record_warning(*, cases_dir: Path, operation_id: str, reason: str) -> str:
    """Report a withdrawal record that outlived the deletion it recorded (4.7節).

    Dropping the record is the last step of a deletion and the only one whose failure
    destroys nothing: the tree is gone and the archive says so. What is left is a file
    that authorises finishing a deletion already finished, so this is a warning next to
    a completed deletion rather than a failure of it -- the caller can still tell from
    the result that the data is gone.
    """
    return (
        f"WARNING: the withdrawal record for operation {operation_id} could not be removed from {cases_dir}: {reason}. "
        f"The deletion itself is complete; drop the record with 'atoami purge-withdrawn "
        f"--operation-id {operation_id} --cases-dir {cases_dir} --confirm'"
    )


def _intact_case_record_warning(*, cases_dir: Path, case_id: str, operation_id: str, reason: str) -> str:
    """Report a withdrawal record left behind by a deletion that never withdrew (4.7節).

    The same leftover file, on the other side of the rename, means the opposite thing.
    Here the deletion failed before the case left its name: the case is whole, nothing
    was archived, and nothing was removed. Reporting it with the wording used after a
    completed deletion told the operator the case was gone while they still had it,
    which is the one direction a recovery decision must never be wrong in.
    """
    return (
        f"WARNING: case {case_id!r} was not deleted and is intact, but the withdrawal record operation "
        f"{operation_id} wrote before the attempt could not be removed from {cases_dir}: {reason}. Drop the record "
        f"with 'atoami purge-withdrawn --operation-id {operation_id} --cases-dir {cases_dir} --confirm'"
    )


def _incomplete_purge_error(  # noqa: PLR0913 -- every operand of the record is explicit
    *,
    cases_dir: Path,
    archive_dir: Path,
    withdrawn_dir: Path,
    case_id: str,
    actor_username: str,
    operation_id: str,
    failure: str,
) -> RuntimeError:
    """Report a deletion that withdrew the case but could not remove its bytes (4.7節).

    The two halves of a deletion are recorded apart because they can end apart. The
    case is out of the namespace -- nothing addresses it and the name is free again --
    but its analysis results, raw output, normalized databases and extracted evidence
    are all still on disk. Calling that a success told an automated caller the data was
    gone while it was not, and it sat under a name no command accepts, so nothing could
    finish the job either.

    So the deletion fails, saying which operation withdrew what and how to finish it,
    and the archive -- the only place the case's history still is -- records the same.
    """
    msg = (
        f"E_STATE_CASE_PURGE_INCOMPLETE: case {case_id!r} was withdrawn and is no longer addressable, but the "
        f"deletion did not finish: {failure}. Its audit history is archived at {archive_dir}. Finish the deletion "
        f"with 'atoami purge-withdrawn --operation-id {operation_id} --cases-dir {cases_dir} --confirm' "
        f"once whatever holds the files has stopped"
    )
    refusal = RuntimeError(msg)
    warning = append_operation_entry(
        case_dir=archive_dir,
        case_id=case_id,
        event_type="case_delete",
        result_status="failed",
        actor_username=actor_username,
        actor_origin=ACTOR_ORIGIN_CLI,
        operation_id=operation_id,
        error_code="E_STATE_CASE_PURGE_INCOMPLETE",
        retryable=True,
        message=msg,
        details={
            "audit_archive_dir": str(archive_dir),
            "withdrawn": True,
            "withdrawn_dir": str(withdrawn_dir),
            "deletion_failure": failure,
        },
    )
    if warning is not None:
        # Appending is best effort and this refusal is not, so a failed write is a note
        # rather than a replacement. The recovery it points at is unaffected: what
        # authorises that is the withdrawal record, written before the case moved.
        refusal.add_note(f"the incomplete deletion could not be recorded in {archive_dir}: {warning}")
    return refusal


def purge_withdrawn(args: argparse.Namespace) -> int:
    """Handle 'atoami purge-withdrawn' (4.7節・11.1節).

    Finishes a deletion that withdrew its case but could not remove the bytes. This is
    the counterpart of ``unlock``: what an operation could not complete is recovered by
    an explicit operator command naming that operation, not by a sweep that decides for
    itself which leftovers are nobody's.
    """
    operation_id = require_withdrawal_operation_id(args.operation_id)

    cases_dir = args.cases_dir
    withdrawn_dir = cases_dir / f"{WITHDRAWN_DIR_PREFIX}{operation_id}"

    # Ownership: the record the withdrawal wrote before the case left its name. It is
    # durable and is written ahead of the move, so every withdrawn tree has one --
    # including the ones whose deletion could not write its failure down.
    recorded = read_withdrawal_record(cases_dir, operation_id)
    if recorded is None:
        if not withdrawn_dir.is_dir():
            msg = f"E_INPUT_NOT_FOUND: no withdrawn case directory for operation {operation_id}: {withdrawn_dir}"
            raise FileNotFoundError(msg)
        msg = (
            f"E_STATE_WITHDRAWN_UNRECORDED: no usable record of a withdrawal by operation {operation_id} exists under "
            f"{cases_dir}, so {withdrawn_dir} cannot be shown to be a withdrawn case whose deletion this would "
            f"be finishing"
        )
        raise RuntimeError(msg)
    case_id = recorded.case_id
    archive_dir = recorded.archive_dir(cases_dir)

    if not withdrawn_dir.is_dir():
        return _finish_withdrawal_without_its_tree(args, recorded=recorded, archive_dir=archive_dir)

    if not archive_dir.is_dir():
        # Completing a deletion means appending it to the history the withdrawal put
        # aside. With that archive gone there is nothing to append to, and creating one
        # here would put a lone completion beside a case whose deletion is recorded
        # nowhere. The tree stays; what is wrong is the account of it, not the bytes.
        msg = (
            f"E_STATE_WITHDRAWN_UNRECORDED: the withdrawal by operation {operation_id} names audit archive "
            f"{archive_dir}, which is not there, so completing the deletion of case {case_id!r} cannot be recorded "
            f"where the rest of its history is. {withdrawn_dir} is left as it is"
        )
        raise RuntimeError(msg)

    if args.dry_run:
        print_json(
            dry_run_preview(
                action="purge-withdrawn",
                case_id=case_id,
                extra={"audit_archive_dir": str(archive_dir), "withdrawn_dir": str(withdrawn_dir)},
                impact={"would_delete_count": 1, "would_delete_bytes": _directory_size_bytes(withdrawn_dir)},
            ),
        )
        return 0

    require_confirm(args, operation="purge")
    try:
        _remove_directory_with_retry(withdrawn_dir)
    except OSError as exc:
        # The condition that needed recovering often has not gone away. Reported as the
        # same domain failure the deletion reported, so a retry that fails the same way
        # reaches the caller as a return code rather than as a traceback.
        raise _incomplete_purge_error(
            cases_dir=cases_dir,
            archive_dir=archive_dir,
            withdrawn_dir=withdrawn_dir,
            case_id=case_id,
            actor_username=current_actor_username(),
            operation_id=operation_id,
            failure=f"{withdrawn_dir} could not be removed: {exc}",
        ) from exc
    unrecorded = append_operation_entry(
        case_dir=archive_dir,
        case_id=case_id,
        event_type="case_delete",
        result_status="success",
        actor_username=current_actor_username(),
        actor_origin=ACTOR_ORIGIN_CLI,
        operation_id=operation_id,
        message="withdrawn case directory removed; deletion complete",
        details={"audit_archive_dir": str(archive_dir), "withdrawn_dir": str(withdrawn_dir), "recovered": True},
    )
    print(f"Withdrawn directory for operation {operation_id!r} removed. Deletion of case {case_id!r} is complete.")
    _finish_withdrawal_record(cases_dir=cases_dir, case_id=case_id, operation_id=operation_id, archive_dir=archive_dir, unrecorded=unrecorded)
    return 0


def _finish_withdrawal_without_its_tree(args: argparse.Namespace, *, recorded: WithdrawalRecord, archive_dir: Path) -> int:
    """Finish a withdrawal whose tree is no longer there (4.7節).

    An absent tree means one of two opposite things, and the record's phase is what
    separates them. Before the rename, nothing was archived and nothing was removed:
    the case is whole under its own name and the record describes an attempt that did
    not happen, so only the record goes.

    After the rename, the tree existed and is gone: the case really was deleted. That
    the completion reached the archive is a separate question -- an interruption
    between removing the tree and appending the entry leaves no trace in either -- so
    it is asked of the archive and answered there. Treating this as a spent leftover
    dropped the record without recording anything, which destroyed the last durable
    evidence that the deletion had happened at all.
    """
    cases_dir = args.cases_dir
    operation_id = recorded.operation_id
    case_id = recorded.case_id
    withdrawn_dir = cases_dir / f"{WITHDRAWN_DIR_PREFIX}{operation_id}"

    if not recorded.case_has_left_its_name:
        if args.dry_run:
            _preview_recordless_purge(case_id=case_id, withdrawn_dir=withdrawn_dir, extra={"case_withdrawn": False})
            return 0
        require_confirm(args, operation="purge")
        _drop_finished_record(cases_dir=cases_dir, operation_id=operation_id)
        print(
            f"Case {case_id!r} was never withdrawn by operation {operation_id!r}: only the record written before the "
            f"attempt remained, and it has been removed."
        )
        return 0

    if not archive_dir.is_dir():
        msg = (
            f"E_STATE_WITHDRAWN_UNRECORDED: the withdrawal by operation {operation_id} names audit archive "
            f"{archive_dir}, which is not there, so the deletion of case {case_id!r} cannot be shown to be recorded "
            f"and its record is kept"
        )
        raise RuntimeError(msg)
    if args.dry_run:
        try:
            recorded_already = has_operation_entry(case_dir=archive_dir, event_type="case_delete", result_status="success", operation_id=operation_id)
        except OperationLogUnreadableError as exc:
            msg = (
                f"E_STATE_WITHDRAWN_UNRECORDED: whether the deletion of case {case_id!r} by operation {operation_id} "
                f"is recorded could not be established: {exc}. Its record is kept"
            )
            raise RuntimeError(msg) from exc
        _preview_recordless_purge(
            case_id=case_id,
            withdrawn_dir=withdrawn_dir,
            extra={"audit_archive_dir": str(archive_dir), "case_withdrawn": True, "deletion_recorded": recorded_already},
        )
        return 0

    require_confirm(args, operation="purge")
    # Whether the completion is already there is not asked separately: two recoveries
    # of the same withdrawal would both read its absence and both write it, giving one
    # deletion two completions. The append carries its own condition instead, so the
    # archive ends with exactly one either way.
    unrecorded = append_operation_entry(
        case_dir=archive_dir,
        case_id=case_id,
        event_type="case_delete",
        result_status="success",
        actor_username=current_actor_username(),
        actor_origin=ACTOR_ORIGIN_CLI,
        operation_id=operation_id,
        message="withdrawn case directory was already removed; deletion recorded on recovery",
        details={"audit_archive_dir": str(archive_dir), "withdrawn_dir": str(withdrawn_dir), "recovered": True},
        only_if_absent=True,
    )
    if unrecorded is not None:
        msg = (
            f"E_STATE_CASE_PURGE_INCOMPLETE: case {case_id!r} was deleted by operation {operation_id}, but the "
            f"completion could not be recorded in {archive_dir}: {unrecorded}. Its record is kept so this can be "
            f"retried"
        )
        raise RuntimeError(msg)
    _drop_finished_record(cases_dir=cases_dir, operation_id=operation_id)
    print(f"Deletion of case {case_id!r} by operation {operation_id!r} is recorded as complete; its record has been removed.")
    return 0


def _preview_recordless_purge(*, case_id: str, withdrawn_dir: Path, extra: dict[str, object]) -> None:
    """Preview a recovery that has no tree to remove (11.2節「dry-runレスポンス要素」)."""
    print_json(
        dry_run_preview(
            action="purge-withdrawn",
            case_id=case_id,
            extra={"withdrawn_dir": str(withdrawn_dir), "withdrawn_dir_present": False, **extra},
            impact={"would_delete_count": 0, "would_delete_bytes": 0},
        ),
    )


def _drop_finished_record(*, cases_dir: Path, operation_id: str) -> None:
    """Remove a record with nothing left to authorise, or fail saying it is still there."""
    leftover_record = discard_withdrawal_record(cases_dir, operation_id)
    if leftover_record is not None:
        msg = (
            f"E_STATE_CASE_PURGE_INCOMPLETE: nothing is left of the withdrawal by operation {operation_id} except its "
            f"record, and that could not be removed from {cases_dir}: {leftover_record}"
        )
        raise RuntimeError(msg)


def unlock_case(args: argparse.Namespace) -> int:
    """Handle 'atoami unlock' (7章「ケース実行ロック」).

    Releasing a lock whose holder is still running lets a second writer into the
    case, so this never decides on its own that the holder is gone: it prints who
    holds the lock and requires ``--confirm``.
    """
    operation_id = new_operation_id()
    actor_username = current_actor_username()
    case_dir = _case_dir(args.cases_dir, args.case_id)

    if not case_dir.exists():
        msg = f"E_INPUT_NOT_FOUND: case_id not found: {args.case_id}"
        raise FileNotFoundError(msg)

    holder = read_lock_holder(case_dir)
    if holder is None:
        print(f"Case '{args.case_id}' holds no run lock.")
        return 0

    description = describe_lock_holder(holder)
    if not args.confirm:
        msg = f"E_INPUT_CONFIRM_REQUIRED: case {args.case_id} is locked ({description}); pass --confirm to release it once that process has stopped"
        raise RuntimeError(msg)

    release_run_lock(case_dir)
    record_case_operation(
        case_dir=case_dir,
        case_id=args.case_id,
        event_type="run_lock_released",
        result_status="success",
        actor_username=actor_username,
        actor_origin=ACTOR_ORIGIN_CLI,
        operation_id=operation_id,
        message=f"run lock released ({description})",
        details={"released_holder": holder},
    )
    print(f"Released the run lock on case '{args.case_id}' ({description}).")
    return 0


def cancel_case(args: argparse.Namespace) -> int:
    """Request cancellation and wait until the owning worker releases its lock.

    ``--operation-id`` names what to stop: an ad-hoc job, or the operation that holds the case run lock.
    """
    case_dir = _case_dir(args.cases_dir, args.case_id)
    if not case_dir.exists():
        msg = f"E_INPUT_NOT_FOUND: case_id not found: {args.case_id}"
        raise FileNotFoundError(msg)
    named: str | None = args.operation_id
    # The ID is checked before it can become part of a path; one that cannot names no job and only ever fails to match the holder.
    if named is not None and named not in {".", ".."} and is_safe_operation_id(named):
        operation = _accepted_operation(case_dir, named)
        if operation in JOB_OPERATIONS:
            return _cancel_adhoc_job(case_dir=case_dir, case_id=args.case_id, operation_id=named, operation=operation)
    holder = read_lock_holder(case_dir)
    if holder is None:
        msg = f"E_STATE_NOT_RUNNING: case {args.case_id} has no running operation"
        raise RuntimeError(msg)
    if named is not None and holder.get("operation_id") != named:
        msg = f"E_OPERATION_NOT_CURRENT: operation {named!r} is not the operation that holds case {args.case_id}"
        raise RuntimeError(msg)
    # The ID also has to be one a request can be addressed to. A lock carrying an ID
    # that cannot become a file name is as uncancelable as one naming an operation
    # that takes no cancellation, and reporting it as the same state conflict is what
    # keeps the CLI on its error contract instead of failing with a bare ValueError
    # from the path builder (docs/design/07-job-scheduler.md「検出経路」).
    if not is_cancelable_holder(holder):
        msg = f"E_STATE_CONFLICT_RUNNING: case {args.case_id} lock cannot be canceled ({describe_lock_holder(holder)})"
        raise RuntimeError(msg)
    operation_id = holder["operation_id"]
    file_cancel_request(
        case_dir=case_dir,
        case_id=args.case_id,
        operation_id=operation_id,
        actor_username=current_actor_username(),
        actor_origin=ACTOR_ORIGIN_CLI,
    )
    _wait_for_lock_release(case_dir=case_dir, case_id=args.case_id, operation_id=named)
    print(f"Canceled operation {operation_id} for case '{args.case_id}'.")
    return 0


def _accepted_operation(case_dir: Path, operation_id: str) -> str | None:
    try:
        return accepted_operation_name(read_operation_entries(case_dir, operation_id))
    except OperationLogUnreadableError as exc:
        msg = f"E_INTERNAL: the operations log of this case could not be read: {exc}"
        raise RuntimeError(msg) from exc


def _cancel_adhoc_job(*, case_dir: Path, case_id: str, operation_id: str, operation: str) -> int:
    """Stop one ad-hoc job and wait for its worker, then say how the job ended (7章「アドホックジョブのキャンセル」)."""
    try:
        cancel_job(
            case_dir,
            case_id=case_id,
            operation_id=operation_id,
            operation=operation,
            actor_username=current_actor_username(),
            actor_origin=ACTOR_ORIGIN_CLI,
        )
    except JobNotRunningError as exc:
        msg = f"E_STATE_NOT_RUNNING: operation {operation_id!r} is not running; it is {exc.state}"
        raise RuntimeError(msg) from exc
    except OperationLogUnreadableError as exc:
        msg = f"E_INTERNAL: the operations log of this case could not be read: {exc}"
        raise RuntimeError(msg) from exc
    deadline = time.monotonic() + CANCEL_WAIT_SECONDS
    while job_worker_alive(case_dir, operation_id):
        if time.monotonic() >= deadline:
            # No `unlock` here: a job holds no run lock.
            msg = (
                f"E_STATE_CANCEL_TIMEOUT: operation {operation_id} of case {case_id} did not end within {CANCEL_WAIT_SECONDS:.0f} seconds. "
                f"The cancellation request stays in effect; check it with 'atoami status --case-id {case_id}'"
            )
            raise RuntimeError(msg)
        time.sleep(_CANCEL_POLL_SECONDS)
    try:
        state = ended_job_state(case_dir, operation_id, operation=operation)
    except (OSError, OperationLogUnreadableError):
        state = "indeterminate"
    if state == "canceled":
        print(f"Canceled operation {operation_id} for case '{case_id}'.")
        return 0
    # The request came too late, or the job ignores it from here on (a derivation that began to promote its output).
    print(f"Operation {operation_id} for case '{case_id}' ended before the cancellation took effect: {state}.")
    return 0


def is_cancelable_holder(holder: dict[str, Any]) -> bool:
    """Whether the lock's holder is an operation a cancellation request can be addressed to."""
    operation_id = holder.get("operation_id")
    return isinstance(operation_id, str) and is_safe_operation_id(operation_id) and holder.get("operation") in {"run", "extract", "reanalyze"}


def file_cancel_request(*, case_dir: Path, case_id: str, operation_id: str, actor_username: str, actor_origin: str) -> str:
    """File the cancellation request addressed to ``operation_id``, record it, and return when it was asked for.

    The request is addressed by path to one operation, so a handle that is out of date cannot stop another one.
    A request that already stands is accepted as is (asking twice is not an error).
    """
    requested = request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username=actor_username)
    if requested:
        record_case_operation(
            case_dir=case_dir,
            case_id=case_id,
            event_type="case_cancel",
            result_status="success",
            actor_username=actor_username,
            actor_origin=actor_origin,
            operation_id=operation_id,
            message="case cancellation requested",
        )
    if not _still_held_by(case_dir=case_dir, operation_id=operation_id):
        # The holder was read before the request existed, so the operation can have
        # ended in between -- a reservation dropped before it was adopted, a worker
        # finishing on its own. The request is then addressed to nobody, and the
        # operation that would have withdrawn it is already gone
        # (docs/design/07-job-scheduler.md「検出経路」).
        clear_cancel_request(case_dir, operation_id)
    return _requested_at(case_dir, operation_id)


def _requested_at(case_dir: Path, operation_id: str) -> str:
    """The time recorded in the operation's request file; now, if the request was withdrawn already."""
    try:
        return str(json.loads(cancel_request_path(case_dir, operation_id).read_text(encoding="utf-8"))["requested_at"])
    except (OSError, ValueError, KeyError):
        return utc_now_z()


def _still_held_by(*, case_dir: Path, operation_id: str) -> bool:
    """Return whether the operation the request was addressed to still holds the lock."""
    holder = read_lock_holder(case_dir)
    return holder is not None and holder.get("operation_id") == operation_id


def _wait_for_lock_release(*, case_dir: Path, case_id: str, operation_id: str | None) -> None:
    """Wait for the worker to finish cancelling, but never indefinitely.

    A lock left behind by a crashed worker is not reclaimed automatically
    (docs/design/07-job-scheduler.md), so waiting on one would never return. The
    cancellation request itself stays in effect after this gives up. With ``operation_id`` the wait ends as soon as
    that operation no longer holds the lock; a lock that cannot be read, or that names no usable ``operation_id``,
    names nobody and is waited on.
    """
    deadline = time.monotonic() + CANCEL_WAIT_SECONDS
    while (holder := read_lock_holder(case_dir)) is not None and not _handed_over(holder, operation_id):
        if time.monotonic() >= deadline:
            msg = (
                f"E_STATE_CANCEL_TIMEOUT: case {case_id} did not release its lock within {CANCEL_WAIT_SECONDS:.0f} seconds "
                f"({describe_lock_holder(holder)}). The cancellation request stays in effect; if that process has stopped, "
                f"release the lock with 'atoami unlock --case-id {case_id} --confirm'"
            )
            raise RuntimeError(msg)
        time.sleep(_CANCEL_POLL_SECONDS)


def _handed_over(holder: dict[str, Any], operation_id: str | None) -> bool:
    """Whether the lock names another operation than the one waited for; never when the wait is not for one operation."""
    current = holder.get("operation_id")
    return operation_id is not None and isinstance(current, str) and is_safe_operation_id(current) and current != operation_id


def _log_case_delete_failure(*, case_dir: Path, case_id: str, actor_username: str, operation_id: str, error_text: str) -> None:
    """Record a failed case deletion into the still-present case log (4.7節)."""
    record_case_operation(
        case_dir=case_dir,
        case_id=case_id,
        event_type="case_delete",
        result_status="failed",
        actor_username=actor_username,
        actor_origin=ACTOR_ORIGIN_CLI,
        operation_id=operation_id,
        error_code=_extract_error_code(error_text),
        retryable=False,
        message=error_text,
    )


def status_case(args: argparse.Namespace) -> int:
    """Handle 'atoami status'."""
    base_dir = args.cases_dir
    case_id = args.case_id

    case_dir = _case_dir(base_dir, case_id)
    case_manifest_path = case_dir / "case.yaml"
    if not case_manifest_path.exists():
        msg = f"E_INPUT_NOT_FOUND: case manifest not found: {case_manifest_path}"
        raise FileNotFoundError(msg)

    state = load_case_status(case_dir, case_id)
    listing = list_active_jobs(case_dir)
    if listing.failure is not None:
        print(f"warning: active ad-hoc jobs could not be checked: {listing.failure}", file=sys.stderr)
    for operation_id, reason in listing.unchecked.items():
        print(f"warning: ad-hoc job {operation_id} could not be checked: {reason}", file=sys.stderr)
    if args.output_format == "json":
        # Not part of CaseStatus: the jobs are what is running now, and status.json never holds them.
        print_json({**state.model_dump(mode="json"), "adhoc_jobs": [asdict(job) for job in listing.jobs]})
        return 0

    manifest = load_case_manifest(case_manifest_path)
    print(render_case_status(state, manifest, load_runtime_config(args.config), adhoc_jobs=listing.jobs, now=utc_now()))
    return 0


def show_version(_args: argparse.Namespace) -> int:
    """Handle 'atoami version'."""

    print(get_version())
    return 0
