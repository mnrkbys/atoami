# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Launch background CLI workers while preserving the normal command handlers."""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atoami.cli._common import _new_operation_id
from atoami.core.failure import is_disk_full
from atoami.core.operation_control import bind_current_operation, operation_log_dir
from atoami.core.operation_log import ACTOR_ORIGIN_CLI, append_operation_accepted, current_actor_username, record_operation_aborted
from atoami.core.run_lock import read_lock_holder, release_reservation, reserve_run_lock
from atoami.core.store import append_case_warnings

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

logger = logging.getLogger(__name__)

_BACKGROUND_FLAG = "--background"

#: How long the launcher waits for its worker to take over the reservation before
#: reporting the operation without a PID (docs/design/07-job-scheduler.md).
_ADOPTION_WAIT_SECONDS = 5.0
_ADOPTION_POLL_SECONDS = 0.05

#: Grace after the spawned process is seen to have exited, before its reservation is
#: reclaimed. It covers an adoption written in the same instant the process ended.
_EXIT_SETTLE_SECONDS = 1.0

#: Detach the worker from the console it was launched in, so that acting on that
#: terminal no longer stops the operation (docs/design/07-job-scheduler.md
#: 「ワーカーの生存境界」).  Windows routes console control events by console
#: attachment rather than by parent-child relationship, and attachment outlives the
#: launcher, so a worker that inherits the console is still stopped by Ctrl+C,
#: Ctrl+Break and by closing the window long after the launcher has exited.
#: CREATE_NO_WINDOW gives the worker a console of its own and shows no window for it;
#: docs/adr/0016-detach-background-worker-from-console.md records why the more obvious
#: DETACHED_PROCESS is not used.
_DETACHED_SPAWN_KWARGS: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}  # type: ignore[attr-defined,unused-ignore]


@dataclass(frozen=True, slots=True)
class OperationContext:
    """Which case a long-running operation targets, and who is running it."""

    case_id: str
    case_dir: Path
    operation_id: str
    actor_username: str
    #: How the operation was requested (``cli`` unless a server started this worker for an MCP client).
    actor_origin: str
    #: Always true: the lock is reserved before the handler runs, by the launching CLI
    #: for a background worker and by ``begin_case_operation`` for a foreground command.
    adopt_reservation: bool
    #: Set when the acceptance record of a foreground command could not be written. The scheduler clears the
    #: case warnings when it starts, so it takes this one along and re-applies it afterwards.
    acceptance_warning: str | None = None


def _aggregate_warning(*, case_dir: Path, case_id: str, warning: str) -> None:
    """Add ``warning`` to the case warnings, never letting a failure to do so stop the operation.

    The log is best-effort and so is the trace of its failing. A status file that cannot be read or written
    must not turn "the record was lost" into "the command failed", least of all on a path that exists to
    hand a reservation back.
    """
    try:
        append_case_warnings(case_dir=case_dir, case_id=case_id, warnings=[warning])
    except Exception as exc:
        if is_disk_full(exc):
            # A full disk is the outcome 11.1節「容量不足の表示」already tells the investigator about; the
            # traceback would only bury that answer (docs/design/11-entrypoints.md).
            logger.warning("could not add %s to the case warnings of %s: %s", warning, case_id, exc)
        else:
            logger.warning("could not add %s to the case warnings of %s", warning, case_id, exc_info=True)


def _accepted_scope(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """The scope the operation is accepted for: ``--host-id`` / ``--artifact-id`` if it has them, else the whole case."""
    return getattr(args, "host_id", None), getattr(args, "artifact_id", None)


def abort_reservation(  # noqa: PLR0913 -- the case, the operation, the actor and the reason are each needed
    *, case_dir: Path, case_id: str, operation_id: str, actor_username: str, error_code: str, message: str, actor_origin: str = ACTOR_ORIGIN_CLI
) -> bool:
    """Say why a reservation ends without a worker, then release it; ``False`` when it is no longer this operation's reservation.

    The record comes first (docs/design/07-job-scheduler.md「バックグラウンド実行」, 3.6節): released the other
    way round and interrupted in between, the operation would have no reservation and no terminal record, which
    reads as "outcome unknown" for good, whereas a record without a release still reads as a failed start.
    """
    holder = read_lock_holder(case_dir)
    if not holder or holder.get("state") != "reserved" or holder.get("operation_id") != operation_id:
        return False
    try:
        record_operation_aborted(
            case_dir=case_dir,
            case_id=case_id,
            operation_id=operation_id,
            actor_username=actor_username,
            actor_origin=actor_origin,
            error_code=error_code,
            message=message,
        )
    except Exception as exc:
        if is_disk_full(exc):
            # Same answer as _aggregate_warning: the last line the investigator reads must stay the guidance.
            logger.warning("could not record the abort of operation %s: %s", operation_id, exc)
        else:
            logger.warning("could not record the abort of operation %s", operation_id, exc_info=True)
    return release_reservation(case_dir=case_dir, operation_id=operation_id)


def is_background_worker(args: argparse.Namespace) -> bool:
    """Whether this process is the spawned worker rather than the launching CLI."""
    return bool(getattr(args, "_background_worker", False))


def begin_case_operation(args: argparse.Namespace) -> OperationContext | None:
    """Reserve the case and bind this process to the operation, or hand it to a worker.

    None means the work was delegated: this process is the launching CLI and its job
    is done, while the spawned worker re-enters the same handler and gets a context
    of its own.  Binding happens for foreground runs too, so that cancellation
    reaches the same check points either way (docs/design/07-job-scheduler.md).

    The lock is taken here rather than where the schedule finally runs, because
    everything in between reads the case: ``case.yaml``, the task resolution built
    from it, the tool set that resolution needs, and the artifact hashes verified
    before the first runner starts.  A foreground command that read the manifest first
    could have it replaced under the lock by another process and then schedule from
    the copy it read (docs/design/07-job-scheduler.md「取得の順序」).  Reserving, rather
    than holding the lock across the whole handler, keeps one owner for the release:
    the reservation is adopted by the ``case_run_lock`` block the handler reaches, and
    ``atoami/cli/__init__.py`` hands it back if the handler never gets there.
    """
    operation_id = getattr(args, "_operation_id", None) or _new_operation_id()
    actor_username = current_actor_username()
    actor_origin = getattr(args, "_actor_origin", None) or ACTOR_ORIGIN_CLI
    worker = is_background_worker(args)
    acceptance_warning: str | None = None
    if args.background and not worker:
        start_background_operation(args=args, operation_id=operation_id, actor_username=actor_username, actor_origin=actor_origin)
        return None
    case_dir = args.cases_dir / args.case_id
    if not worker:
        # A worker adopts the reservation its launcher already took for this same
        # operation_id; reserving again here would conflict with it.
        reserve_run_lock(
            case_dir=case_dir,
            case_id=args.case_id,
            operation=args.command,
            operation_id=operation_id,
            actor_username=actor_username,
        )
        # Recorded on the namespace so that the release on the way out is the same one
        # a background worker uses, rather than a second mechanism beside it.
        args._operation_id = operation_id  # noqa: SLF001 -- argparse's own dest for --_operation-id
        # Foreground: no handle is handed back before the work, so the acceptance record is best-effort
        # like every other entry (docs/design/03-data-model.md 3.6節 limits the strict rule to a returned
        # ``operation_id``). The record is still made, so the operation reads the same as a background one.
        host_id, artifact_id = _accepted_scope(args)
        acceptance_warning = append_operation_accepted(
            case_dir=case_dir,
            case_id=args.case_id,
            operation=args.command,
            operation_id=operation_id,
            actor_username=actor_username,
            actor_origin=actor_origin,
            host_id=host_id,
            artifact_id=artifact_id,
        )
        if acceptance_warning is not None:
            _aggregate_warning(case_dir=case_dir, case_id=args.case_id, warning=acceptance_warning)
    bind_current_operation(case_dir=case_dir, operation_id=operation_id)
    return OperationContext(
        case_id=args.case_id,
        case_dir=case_dir,
        operation_id=operation_id,
        actor_username=actor_username,
        actor_origin=actor_origin,
        adopt_reservation=True,
        acceptance_warning=acceptance_warning,
    )


@dataclass(frozen=True, slots=True)
class BackgroundLaunch:
    """What a background launch needs, whoever launches it: the CLI's ``--background`` or the MCP server."""

    case_id: str
    case_dir: Path
    operation: str
    operation_id: str
    actor_username: str
    actor_origin: str
    #: The worker's argv, ``--_background-worker`` and ``--_operation-id`` included.
    worker_command: list[str]
    host_id: str | None = None
    artifact_id: str | None = None
    #: The caller's self-declared client name, kept on the acceptance record only (docs/design/03-data-model.md 3.6節).
    actor_client: str | None = None


@dataclass(frozen=True, slots=True)
class BackgroundStarted:
    """The outcome of a launch that handed the reservation to a worker (or is still waiting for it to)."""

    #: The PID the worker recorded when it adopted the reservation, or ``None`` if it had not by the deadline.
    worker_pid: int | None
    log_dir: Path


def start_background_operation(*, args: argparse.Namespace, operation_id: str, actor_username: str, actor_origin: str = ACTOR_ORIGIN_CLI) -> int:
    """Reserve the case then spawn an internal worker for the CLI's ``--background``."""
    host_id, artifact_id = _accepted_scope(args)
    started = launch_background_operation(
        BackgroundLaunch(
            case_id=args.case_id,
            case_dir=args.cases_dir / args.case_id,
            operation=args.command,
            operation_id=operation_id,
            actor_username=actor_username,
            actor_origin=actor_origin,
            worker_command=_worker_command(args=args, operation_id=operation_id),
            host_id=host_id,
            artifact_id=artifact_id,
        )
    )
    pid_field = "" if started.worker_pid is None else f" pid={started.worker_pid}"
    print(f"started {args.command} operation_id={operation_id}{pid_field} logs={started.log_dir}")
    return 0


def launch_background_operation(launch: BackgroundLaunch) -> BackgroundStarted:
    """Reserve the case, record the acceptance, spawn the worker and watch it take the reservation over."""
    case_dir, case_id, operation_id = launch.case_dir, launch.case_id, launch.operation_id
    # The manifest, not the directory: a directory alone can be one `create-case` is
    # still initializing (4.1節). Reserving the run lock inside it would put a
    # reservation, a log directory and a worker into state the creator still owns and
    # discards on failure -- and the worker has no case.yaml to run against anyway.
    if not (case_dir / "case.yaml").exists():
        msg = f"E_INPUT_NOT_FOUND: case directory not found: {case_dir}"
        raise FileNotFoundError(msg)
    reserve_run_lock(
        case_dir=case_dir,
        case_id=case_id,
        operation=launch.operation,
        operation_id=operation_id,
        actor_username=launch.actor_username,
    )
    # The handle is only handed back once the operation can be asked about, and what it is asked
    # from is this record (docs/design/03-data-model.md 3.6節). Unlike every other entry it is not
    # best-effort: a handle whose record was lost would answer "no such operation".
    warning = append_operation_accepted(
        case_dir=case_dir,
        case_id=case_id,
        operation=launch.operation,
        operation_id=operation_id,
        actor_username=launch.actor_username,
        actor_origin=launch.actor_origin,
        actor_client=launch.actor_client,
        host_id=launch.host_id,
        artifact_id=launch.artifact_id,
    )
    if warning is not None:
        # Nothing was accepted, so there is nothing to record as aborted: the reservation just goes.
        release_reservation(case_dir=case_dir, operation_id=operation_id)
        msg = f"E_OPERATION_NOT_ACCEPTED: the acceptance record could not be written, so no operation was started ({warning})"
        raise RuntimeError(msg)
    # Everything from here to the spawn is inside the release scope. Creating the log
    # directory and opening its files can fail on permission, quota or filesystem
    # errors, and a failure left outside this block returned a reservation with no
    # worker behind it -- every state-changing command refused until a manual
    # ``unlock`` (docs/design/07-job-scheduler.md「バックグラウンド実行」).
    spawned: subprocess.Popen[bytes] | None = None
    try:
        log_dir = operation_log_dir(case_dir, operation_id)
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "stdout.log").open("wb") as stdout, (log_dir / "stderr.log").open("wb") as stderr:
            # Deliberately not waited on: the launcher exits while the worker runs.
            # Its PID is not reported either -- see _await_worker_handoff.
            # stdin is closed rather than inherited: the worker runs on a console of
            # its own, where a handle to the launcher's input refers to nothing. For the MCP server
            # that is also the protocol channel, which a worker must never read from or write to.
            spawned = subprocess.Popen(  # noqa: S603 -- argv list built by the launcher itself
                launch.worker_command,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                **_DETACHED_SPAWN_KWARGS,
            )
    except BaseException as exc:
        if spawned is None:
            # Nothing was started, so the reservation is still this process's alone.
            abort_reservation(
                case_dir=case_dir,
                case_id=case_id,
                operation_id=operation_id,
                actor_username=launch.actor_username,
                actor_origin=launch.actor_origin,
                error_code="E_OPERATION_WORKER_SPAWN_FAILED",
                message=f"the worker process could not be started: {exc}",
            )
        else:
            # A worker is running, and closing the log files is what failed. That says
            # nothing about whether the worker will get far enough to release the
            # reservation itself, so the handoff is still watched to its end.
            _await_worker_handoff(launch, worker=spawned)
        raise
    return BackgroundStarted(worker_pid=_await_worker_handoff(launch, worker=spawned), log_dir=log_dir)


def _await_worker_handoff(launch: BackgroundLaunch, *, worker: subprocess.Popen[bytes]) -> int | None:
    """Watch the reservation change hands, and take it back if nobody ever took it.

    Returns the PID the worker recorded when it adopted, or None.  The PID of the
    spawned process is not that of the worker: on Windows both the venv's
    ``Scripts/python.exe`` and the console-script ``.exe`` are relays that start the
    real interpreter as a child and wait for it, so what ``Popen`` reports is a relay.
    ``unlock`` names the lock holder and makes confirming that it has stopped the
    operator's job (docs/design/11-entrypoints.md), so the launch message must not name
    a different process.

    Four outcomes have to be told apart (docs/design/07-job-scheduler.md
    「バックグラウンド実行」):

    - the worker adopted -- report its PID;
    - the lock is gone -- the worker failed before adopting and released its own
      reservation, exactly as it should;
    - the spawned process exited having done neither -- nothing will ever adopt or
      release it, so the launcher takes back the reservation it made;
    - the deadline passed with the process still alive -- a slow start, not a failure.
      The reservation stays with the worker.

    Waiting for the process to exit before reclaiming is what keeps this from racing
    the adoption it is watching for: a process that has exited cannot adopt, and the
    relay's own exit means the interpreter it waited on is gone too.  The reclaim then
    releases only a reservation still recorded for this operation.
    """
    case_dir, operation_id = launch.case_dir, launch.operation_id
    deadline = time.monotonic() + _ADOPTION_WAIT_SECONDS
    exited_at: float | None = None
    while True:
        holder = read_lock_holder(case_dir)
        if holder is None:
            return None
        if holder.get("state") == "running" and holder.get("operation_id") == operation_id:
            pid = holder.get("pid")
            return pid if isinstance(pid, int) else None
        if exited_at is None and worker.poll() is not None:
            exited_at = time.monotonic()
        if exited_at is not None:
            if time.monotonic() - exited_at >= _EXIT_SETTLE_SECONDS:
                abort_reservation(
                    case_dir=case_dir,
                    case_id=launch.case_id,
                    operation_id=operation_id,
                    actor_username=launch.actor_username,
                    actor_origin=launch.actor_origin,
                    error_code="E_OPERATION_WORKER_EXITED_BEFORE_START",
                    message="the worker process exited without adopting or releasing the reservation",
                )
                return None
        elif time.monotonic() >= deadline:
            return None
        time.sleep(_ADOPTION_POLL_SECONDS)


def _worker_command(*, args: argparse.Namespace, operation_id: str) -> list[str]:
    """Re-issue this invocation as a worker, minus the flag that asked for backgrounding.

    The caller's own argv is replayed rather than reassembled from the parsed
    namespace: any new option would otherwise have to be mirrored here as well, and
    forgetting to do so drops it silently in background runs only.
    """
    passthrough = [token for token in args.invoked_argv if not _is_background_flag(token)]
    # The last --secrets wins: the worker gets the absolute path whatever directory it starts in (docs/design/11「ブラウザ復号の秘密ファイル」).
    secrets = getattr(args, "secrets", None)
    absolute_secrets = [] if secrets is None else ["--secrets", str(secrets.absolute())]
    return [sys.executable, "-m", "atoami.cli", *passthrough, *absolute_secrets, "--_background-worker", "--_operation-id", operation_id]


def _is_background_flag(token: str) -> bool:
    """Match ``--background`` and the abbreviations argparse accepts for it."""
    return token.startswith("--") and len(token) > 2 and _BACKGROUND_FLAG.startswith(token)  # noqa: PLR2004 -- "--" alone is a separator, not an abbreviation
