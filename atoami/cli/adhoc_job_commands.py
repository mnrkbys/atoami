# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``delete-adhoc-job``: delete ad-hoc job directories (docs/design/11-entrypoints.md 11.1, docs/design/07-job-scheduler.md「アドホックジョブ」)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.cli._common import _case_dir, dry_run_preview, print_json, require_confirm
from atoami.core.adhoc_jobs import accept_lock, delete_jobs
from atoami.core.operation_log import current_actor_username

if TYPE_CHECKING:
    import argparse


def delete_adhoc_job(args: argparse.Namespace) -> int:
    """Handle 'atoami delete-adhoc-job'.

    Takes no case run lock, so it works while ``run`` or ``extract`` holds one; the job accept lock is what orders it
    against a worker and an acceptance. Every id is checked before anything is removed.
    """
    case_dir = _case_dir(args.cases_dir, args.case_id)
    if not case_dir.is_dir():
        msg = f"E_INPUT_NOT_FOUND: case not found: {args.case_id}"
        raise FileNotFoundError(msg)
    operation_ids = list(dict.fromkeys(args.operation_id))
    if not args.dry_run:
        require_confirm(args, operation="deletion")
    actor_username = current_actor_username()
    with accept_lock(case_dir):
        outcome = delete_jobs(case_dir, case_id=args.case_id, operation_ids=operation_ids, actor_username=actor_username, dry_run=args.dry_run)
    if outcome.missing:
        msg = f"E_INPUT_NOT_FOUND: no ad-hoc job directory for operation(s): {', '.join(outcome.missing)}"
        raise FileNotFoundError(msg)
    if outcome.referenced:
        cited = "; ".join(f"{operation_id} (referenced_by: {', '.join(artifacts)})" for operation_id, artifacts in sorted(outcome.referenced.items()))
        msg = (
            "E_STATE_CONFLICT_RUNNING: ad-hoc job(s) that an active job's input_ref or a registered artifact's derived_from (basis, input_ref) "
            f"points at; wait for the job to end, or delete-artifact the artifact first: {cited}"
        )
        raise RuntimeError(msg)
    if outcome.active or outcome.undeleted:
        blocking = sorted(set(outcome.active + outcome.undeleted))
        msg = f"E_STATE_CONFLICT_RUNNING: ad-hoc job(s) that cannot be deleted now: {', '.join(blocking)}"
        raise RuntimeError(msg)
    if args.dry_run:
        print_json(
            dry_run_preview(
                action="delete-adhoc-job",
                case_id=args.case_id,
                impact={"would_delete_count": len(outcome.deleted), "would_delete_operation_ids": outcome.deleted},
            )
        )
    return 0
