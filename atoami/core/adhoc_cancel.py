# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Asking an ad-hoc job to stop, the same way for ``cancel_analysis`` and ``cancel --operation-id``.

A job holds no case run lock: it is addressed by its own ``operation_id`` (docs/design/07-job-scheduler.md「アドホックジョブのキャンセル」).
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING

from atoami.atomic_io import utc_now_z
from atoami.core import adhoc_jobs
from atoami.core.operation_control import cancel_request_path, clear_cancel_request, request_cancel
from atoami.core.operation_log import read_operation_entries, record_case_operation

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.core.operation_log import OperationEntry


class JobNotRunningError(Exception):
    """The job to cancel is not running; ``state`` is what it is instead."""

    def __init__(self, state: str) -> None:
        super().__init__(state)
        self.state = state


def recorded_job_state(case_dir: Path, operation_id: str, *, operation: str) -> str:
    """The ``state`` of an accepted job as ``get_operation_status`` answers it (docs/mcp/07-tool-catalog.md「状態の導出」)."""
    return _observe_job(case_dir, operation_id, operation=operation)[0]


def _observe_job(case_dir: Path, operation_id: str, *, operation: str) -> tuple[str, list[OperationEntry]]:
    """The job's state and the operation log entries it was derived from.

    The job lock is observed first and the log read after it, both inside the accept lock: a worker publishes its
    finish record before releasing the job lock. A case that carries no accept lock file has never held a job.
    Raises :class:`~atoami.core.operation_log.OperationLogUnreadableError` when the log will not open.
    """
    has_jobs = adhoc_jobs.accept_lock_path(case_dir).exists()
    with adhoc_jobs.accept_lock(case_dir) if has_jobs else contextlib.nullcontext():
        held = has_jobs and adhoc_jobs.job_lock_held(case_dir, operation_id)
        entries = read_operation_entries(case_dir, operation_id)
        ends = [entry for entry in entries if adhoc_jobs.is_job_end(entry, operation)]
        if ends:
            return adhoc_jobs.deciding_end(ends)[0], entries
        return adhoc_jobs.adhoc_job_status(case_dir, operation_id, lock_held=held).state, entries


def ended_job_state(case_dir: Path, operation_id: str, *, operation: str) -> str:
    """How a job whose worker is gone ended, from its end records alone; takes no lock.

    A worker writes its finish record before releasing the job lock, so a record that is not there never will be:
    ``indeterminate``. Raises :class:`~atoami.core.operation_log.OperationLogUnreadableError` when the log will not open.
    """
    ends = [entry for entry in read_operation_entries(case_dir, operation_id) if adhoc_jobs.is_job_end(entry, operation)]
    return adhoc_jobs.deciding_end(ends)[0] if ends else "indeterminate"


def cancel_job(  # noqa: PLR0913 -- the job's address and the actor the request is recorded under
    case_dir: Path, *, case_id: str, operation_id: str, operation: str, actor_username: str, actor_origin: str
) -> str:
    """File the cancellation request of a running job, record it once, and return when it was asked for.

    :class:`JobNotRunningError` without touching anything when the job is not running. Asking twice keeps the first
    request. A request must not outlive the job, so the state is asked again after filing and a job that ended
    meanwhile has its request withdrawn; one that ends after that withdraws it on releasing its own lock.
    """
    state, entries = _observe_job(case_dir, operation_id, operation=operation)
    if state != "running":
        raise JobNotRunningError(state)
    # The target comes from the acceptance record, read before the request is filed: the job can end and be deleted at any
    # moment after it, and nothing that can fail belongs between the request and its record.
    accepted = next((entry for entry in entries if entry.event_type == "operation_accepted"), None)
    if request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username=actor_username):
        record_case_operation(
            case_dir=case_dir,
            case_id=case_id,
            event_type="case_cancel",
            result_status="success",
            actor_username=actor_username,
            actor_origin=actor_origin,
            operation_id=operation_id,
            host_id=None if accepted is None else accepted.host_id,
            artifact_id=None if accepted is None else accepted.artifact_id,
            message="memory job cancellation requested",
        )
        if recorded_job_state(case_dir, operation_id, operation=operation) != "running":
            clear_cancel_request(case_dir, operation_id)
    try:
        payload = json.loads(cancel_request_path(case_dir, operation_id).read_text("utf-8"))
    except (OSError, ValueError):
        payload = {}
    requested_at = payload.get("requested_at")
    return requested_at if isinstance(requested_at, str) else utc_now_z()
