# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``verify-artifact``: read every file of the case's artifacts and compare it with the recorded hash (ADR-0249).

The verification an operation does before it consumes an artifact may take a large file's hash from an earlier verification of at most
24 hours ago (3.3節「検証結果の再利用」). This command never does: it reads every byte, refreshes the records that make later reuse
possible, and says so. It is what bounds the reuse before a report is written.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.cli._common import _case_dir, _case_manifest_path, _extract_error_code, format_error_text, print_json
from atoami.cli.background import _aggregate_warning, begin_case_operation
from atoami.core.case import load_case_manifest, verify_artifact_integrity
from atoami.core.file_stamp import utc_text
from atoami.core.operation_log import append_operation_entry, record_case_operation
from atoami.core.run_lock import case_run_lock

if TYPE_CHECKING:
    import argparse

    from atoami.core.case import ArtifactEntry

#: What a verification of one artifact can fail with without being a mismatch of evidence: the artifact is not there to read.
_NOT_MATERIALIZED = "E_ARTIFACT_NOT_MATERIALIZED"
_VERIFY_FAILURES = (ValueError, TypeError, FileNotFoundError, OSError, RuntimeError)


def _verify_one(artifact: ArtifactEntry, *, case_dir: Any, host_id: str) -> dict[str, Any]:  # noqa: ANN401 -- a Path; Any keeps the helper import-light
    """The verification of one artifact as a result row: ``verified_now`` with its time, ``not_materialized``, or ``failed`` with the code."""
    row: dict[str, Any] = {"host_id": host_id, "artifact_id": artifact.artifact_id, "type": artifact.type.value}
    try:
        verification = verify_artifact_integrity(artifact, case_dir, host_id, reuse=False, warn_link=True)
    except _VERIFY_FAILURES as exc:
        text = format_error_text(exc)
        code = _extract_error_code(text)
        status = "not_materialized" if code == _NOT_MATERIALIZED else "failed"
        return {**row, "status": status, "error_code": code, "message": text}
    warnings = {"warnings": [verification.link_warning]} if verification.link_warning else {}
    return {**row, "status": verification.status, "integrity_verified_at": utc_text(verification.verified_at), **warnings}


def _summary(rows: list[dict[str, Any]], *, verified: int, failed: list[dict[str, Any]], skipped: int) -> str:
    """The finish record's message: the counts, and which artifact failed first and why, since this is all an MCP client sees of the rows."""
    if not rows:
        return "no artifact to verify"
    text = f"{verified} of {len(rows)} artifact(s) verified, {len(failed)} failed, {skipped} not materialized"
    if failed:
        first = failed[0]
        text += f"; first failure: {first['host_id']}/{first['artifact_id']}: {first['message']}"
    return text


def _oldest_verified_at(rows: list[dict[str, Any]]) -> str | None:
    """The oldest ``integrity_verified_at`` among the verified rows: the time the whole answer is as old as (they are all this operation's)."""
    times = [row["integrity_verified_at"] for row in rows if row["status"] == "verified_now"]
    return min(times) if times else None


def verify_artifact(args: argparse.Namespace) -> int:
    """Handle 'atoami verify-artifact'. Exit 0 when every artifact in scope verified (or has nothing to read), 1 otherwise."""
    if args.artifact_id and not args.host_id:
        msg = "E_INPUT_INVALID_ARGUMENT: --artifact-id requires --host-id"
        raise ValueError(msg)
    operation = begin_case_operation(args)
    if operation is None:
        return 0  # handed to a background worker
    case_dir = _case_dir(args.cases_dir, args.case_id)
    with case_run_lock(
        case_dir=case_dir,
        case_id=args.case_id,
        operation="verify-artifact",
        operation_id=operation.operation_id,
        actor_username=operation.actor_username,
        adopt_reservation=operation.adopt_reservation,
        # The tables it refreshes are not a normalized store (docs/design/07-job-scheduler.md 「書き込みスコープ」).
        write_hosts=[],
    ):
        # Before any work, so that an operation that holds the lock but never started cannot read as started (docs/design/09-result-store.md「enum規約」).
        start_warning = append_operation_entry(
            case_dir=case_dir,
            case_id=args.case_id,
            event_type="case_verify_start",
            result_status="success",
            actor_username=operation.actor_username,
            actor_origin=operation.actor_origin,
            operation_id=operation.operation_id,
            host_id=args.host_id,
            artifact_id=args.artifact_id,
            message="verification started",
        )
        if start_warning is not None:
            _aggregate_warning(case_dir=case_dir, case_id=args.case_id, warning=start_warning)
        caught: BaseException | None = None
        try:
            rows, error = _verify_in_scope(args, case_dir)
        except _VERIFY_FAILURES as exc:
            # A definition that cannot be read ends the operation with the reason, not with a start and no end (docs/design/09-result-store.md「enum規約」).
            rows, error, caught = [], format_error_text(exc), exc
        failed = [row for row in rows if row["status"] == "failed"]
        verified = [row for row in rows if row["status"] == "verified_now"]
        skipped = len(rows) - len(failed) - len(verified)
        # The two fields say "everything in scope was read": one artifact not materialized, or none verified, leaves them out.
        stated_at = _oldest_verified_at(rows) if verified and not failed and not skipped else None
        record_case_operation(
            case_dir=case_dir,
            case_id=args.case_id,
            event_type="case_verify",
            result_status="failed" if failed or error else "success",
            actor_username=operation.actor_username,
            actor_origin=operation.actor_origin,
            operation_id=operation.operation_id,
            host_id=args.host_id,
            artifact_id=args.artifact_id,
            error_code=_extract_error_code(error) if error else (failed[0]["error_code"] if failed else None),
            retryable=False if failed or error else None,
            message=error or _summary(rows, verified=len(verified), failed=failed, skipped=skipped),
            details={"results": rows, **({"integrity_status": "verified_now", "integrity_verified_at": stated_at} if stated_at else {})},
        )
    if caught is not None:
        raise caught
    if error:
        raise FileNotFoundError(error)
    print_json({"case_id": args.case_id, "results": rows})
    return 1 if failed else 0


def _verify_in_scope(args: argparse.Namespace, case_dir: Path) -> tuple[list[dict[str, Any]], str | None]:
    """The result rows of the artifacts in scope, and the error text of a scope that matches nothing (no rows then)."""
    manifest_path = _case_manifest_path(args.cases_dir, args.case_id)
    if not manifest_path.exists():
        return [], f"E_INPUT_NOT_FOUND: case manifest not found: {manifest_path}"
    # Evidence that is gone is a result row of the artifact it belongs to, not a reason to read nothing: the inputs are not required here.
    manifest = load_case_manifest(manifest_path, base_dir=Path.cwd(), require_inputs=False)
    hosts = [host for host in manifest.hosts if args.host_id in {None, host.host_id}]
    if args.host_id and not hosts:
        return [], f"E_INPUT_NOT_FOUND: host not found: {args.host_id}"
    rows = [
        _verify_one(artifact, case_dir=case_dir, host_id=host.host_id)
        for host in hosts
        for artifact in host.artifacts
        if args.artifact_id in {None, artifact.artifact_id}
    ]
    if args.artifact_id and not rows:
        return [], f"E_INPUT_NOT_FOUND: artifact not found: {args.artifact_id}"
    return rows, None
