# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Starting the detached worker of an accepted ad-hoc job, and giving up on a job whose worker never starts it.

Acceptance publishes the job (``mcp/adhoc_memory.py``); this module takes it from there
(docs/mcp/06-evidence-access.md「受理の条件」3-4). A start that fails is raised as
:class:`WorkerStartError`, which the accepting side reports in its own terms.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.core.adhoc_jobs import abandon_job, accept_lock, read_job
from atoami.core.operation_control import operation_log_dir
from atoami.core.output_links import require_no_links
from atoami.core.spawn import DETACHED_SPAWN_KWARGS

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

logger = logging.getLogger(__name__)

#: How long the accepting side watches its worker write ``started_at`` (06章「受理の条件」4).
_START_WAIT_SECONDS = 5.0
_START_POLL_SECONDS = 0.1

#: The worker module started detached; it re-validates under the accept lock before it runs.
_WORKER_MODULE = "atoami.runners.memory.adhoc_worker"


@dataclass(frozen=True)
class AcceptedJob:
    """The job's address and the actor its abandonment would be recorded under."""

    case_dir: Path
    case_id: str
    operation_id: str
    actor_username: str
    actor_origin: str


@dataclass(frozen=True)
class StartFailure:
    """Why a worker did not start, as the caller is told."""

    error_code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


class WorkerStartError(Exception):
    """The worker of an accepted job did not start it; :attr:`failure` says why."""

    def __init__(self, failure: StartFailure) -> None:
        super().__init__(f"{failure.error_code}: {failure.message}")
        self.failure = failure


def start_worker(  # noqa: PLR0913 -- the job, the worker's module and the limits it is handed
    job: AcceptedJob,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int | None,
    resource_failure: Callable[[OSError], StartFailure | None],
    module: str = _WORKER_MODULE,
) -> None:
    """Start the job's worker detached and watch it start; a worker that cannot start leaves the records to say so.

    Preparing the worker -- the log directory included -- never recreates anything the case lost while we
    accepted: the directories are made beside an existing case only, and a job found gone is answered as
    gone, because whoever removed it already recorded that (06章「受理の条件」4). ``resource_failure`` says
    whether an ``OSError`` of the preparation was the host's lack of a resource, which is then what the job
    is abandoned for and what the caller is told.
    """
    case_dir = job.case_dir
    try:
        command = [
            sys.executable,
            "-m",
            module,
            "--case-dir",
            str(case_dir),
            "--operation-id",
            job.operation_id,
            "--tools",
            str(tools_config_path),
            "--actor-username",
            job.actor_username,
            "--actor-origin",
            job.actor_origin,
            # The server holds mcp.adhoc, so the worker is handed the two limits it runs under.
            "--timeout-seconds",
            str(float(timeout_seconds)),
            *([] if max_rows is None else ["--max-rows", str(max_rows)]),
        ]
        log_dir = operation_log_dir(case_dir, job.operation_id)
        require_no_links(case_dir, log_dir, tree=True)
        log_dir.parent.mkdir(exist_ok=True)
        log_dir.mkdir()
        with (log_dir / "stdout.log").open("wb") as out, (log_dir / "stderr.log").open("wb") as err:
            worker = subprocess.Popen(command, stdout=out, stderr=err, **DETACHED_SPAWN_KWARGS)  # noqa: S603
    except ValueError as exc:
        # A link in the way of the log directory: the job is expired like any other whose worker will never run.
        _abandon_unstarted_worker(job, error_code="E_CASE_SCHEMA_INVALID", message=str(exc))
        raise WorkerStartError(StartFailure("E_CASE_SCHEMA_INVALID", str(exc))) from exc
    except OSError as exc:
        if _job_gone(case_dir, job.operation_id):
            raise _gone_before_start() from exc
        if (resource := resource_failure(exc)) is not None:
            # The log directory could not be written: a full disk is the operator's to free, not a worker that cannot start (ADR-0214).
            _abandon_unstarted_worker(job, error_code=resource.error_code, message=resource.message)
            raise WorkerStartError(resource) from exc
        _abandon_unstarted_worker(job, error_code="E_OPERATION_WORKER_SPAWN_FAILED", message=f"the worker process could not be started: {exc}")
        raise WorkerStartError(StartFailure("E_OPERATION_WORKER_SPAWN_FAILED", f"the job's worker process could not be started: {exc}")) from exc
    _await_start(job, worker)


def _job_gone(case_dir: Path, operation_id: str) -> bool:
    """Whether the job was expired or deleted outright while we were preparing its worker."""
    job = read_job(case_dir, operation_id)
    return job is None or job.get("abandoned_at") is not None


def _gone_before_start() -> WorkerStartError:
    return WorkerStartError(StartFailure("E_OPERATION_WORKER_EXITED_BEFORE_START", "the job was expired or deleted before its worker started it"))


def _await_start(accepted: AcceptedJob, worker: subprocess.Popen[bytes]) -> None:
    """Watch the job for up to 5 seconds; ``started_at`` is the acceptance the caller keeps believing.

    A job gone or abandoned within the watch was expired or deleted while we waited, and whoever did
    it recorded that -- the acceptance stands and only answers. Past the watch a live worker is
    accepted as-is (06章「受理の条件」4).
    """
    case_dir, operation_id = accepted.case_dir, accepted.operation_id
    deadline = time.monotonic() + _START_WAIT_SECONDS
    while True:
        job = read_job(case_dir, operation_id)
        if job is not None and job.get("started_at") is not None:
            return
        if job is None or job.get("abandoned_at") is not None:
            raise _gone_before_start()
        if worker.poll() is not None:
            # The worker may have started the job and ended in the instant since the read above: that job ran,
            # and its own records answer for it.
            job = read_job(case_dir, operation_id)
            if job is not None and job.get("started_at") is not None:
                return
            _abandon_unstarted_worker(
                accepted, error_code="E_OPERATION_WORKER_EXITED_BEFORE_START", message="the worker process ended without starting the job"
            )
            raise WorkerStartError(StartFailure("E_OPERATION_WORKER_EXITED_BEFORE_START", "the job's worker process ended before the job started"))
        if time.monotonic() >= deadline:
            return
        time.sleep(_START_POLL_SECONDS)


def _abandon_unstarted_worker(accepted: AcceptedJob, *, error_code: str, message: str) -> None:
    """Expire an accepted job whose worker will never run, and record why; both stay best-effort.

    The same two writes the worker's own start check makes when it finds the job expired first
    (06章「受理の条件」4, ADR-0084). Under the accept lock, because removals and starts decide over it.
    """
    case_dir, case_id, operation_id = accepted.case_dir, accepted.case_id, accepted.operation_id
    try:
        with accept_lock(case_dir):
            job = read_job(case_dir, operation_id)
            if job is None or job.get("started_at") is not None:
                return
            abandon_job(
                case_dir,
                case_id=case_id,
                operation_id=operation_id,
                job=job,
                actor_username=accepted.actor_username,
                actor_origin=accepted.actor_origin,
                error_code=error_code,
                message=message,
                now=None,
            )
    except OSError:
        logger.warning("the unstarted worker of operation %s could not be expired in case %s", operation_id, case_id)
