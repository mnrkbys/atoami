# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Host-level CLI command handlers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.cli._common import (
    _case_dir,
    _commit_manifest,
    _directory_size_bytes,
    _extract_error_code,
    _load_manifest_or_raise,
    _remove_directory_with_retry,
    _require_host,
    dry_run_preview,
    print_json,
    refuse_unremovable_adhoc_jobs,
    require_confirm,
    search_results_impact,
    search_results_note,
)
from atoami.core.case import CaseManifest, HostEntry, _next_host_id, require_path_within
from atoami.core.integrity import delete_host_integrity_tables
from atoami.core.manifest_lock import manifest_lock_path
from atoami.core.operation_log import ACTOR_ORIGIN_CLI, current_actor_username, record_case_operation
from atoami.core.output_links import require_no_links
from atoami.core.run_lock import case_run_lock
from atoami.core.spawn import new_operation_id
from atoami.core.store import remove_host_status
from atoami.vocabulary import HostOS

if TYPE_CHECKING:
    import argparse


def _require_new_host_id(manifest: CaseManifest, host_id: str) -> None:
    if any(host.host_id == host_id for host in manifest.hosts):
        msg = f"E_CASE_SCHEMA_INVALID: duplicate host_id: {host_id}"
        raise ValueError(msg)


def add_host(
    args: argparse.Namespace,
) -> int:
    """Handle 'atoami add-host'."""
    operation_id = new_operation_id()
    actor_username = current_actor_username()
    case_dir = _case_dir(args.cases_dir, args.case_id)
    try:
        with case_run_lock(
            case_dir=case_dir,
            case_id=args.case_id,
            operation="add-host",
            operation_id=operation_id,
            actor_username=actor_username,
            write_hosts=[],
        ):
            case_dir, manifest = _load_manifest_or_raise(args.cases_dir, args.case_id)

            host_os = HostOS(args.os)
            if not args.host_id:
                args.host_id = _next_host_id(manifest.hosts, host_os)

            # Default hostname to host_id if not provided (same behavior as create-case --name)
            args.hostname = args.hostname or args.host_id

            _require_new_host_id(manifest, args.host_id)

            # 4.2節: 残存したホストディレクトリは _meta.json の完了判定で旧結果を引き継がせる
            host_result_dir = case_dir / args.host_id
            if host_result_dir.exists():
                msg = f"E_STATE_RESULT_DIR_EXISTS: result directory already exists for {args.host_id}: {host_result_dir}"
                raise ValueError(msg)  # noqa: TRY301 -- deliberate: the enclosing except logs the failure before re-raising

            new_host = HostEntry(host_id=args.host_id, hostname=args.hostname, os=host_os, artifacts=[])

            def add_new_host(fresh: CaseManifest) -> None:
                _require_new_host_id(fresh, new_host.host_id)
                fresh.hosts.append(new_host)
                fresh.hosts.sort(key=lambda item: item.host_id)

            _commit_manifest(args.cases_dir, args.case_id, add_new_host)
            record_case_operation(
                case_dir=case_dir,
                case_id=args.case_id,
                event_type="host_add",
                result_status="success",
                actor_username=actor_username,
                actor_origin=ACTOR_ORIGIN_CLI,
                operation_id=operation_id,
                host_id=args.host_id,
                message="host added",
            )
    except (FileNotFoundError, RuntimeError, ValueError, TypeError) as exc:
        if case_dir.exists():
            error_text = str(exc)
            record_case_operation(
                case_dir=case_dir,
                case_id=args.case_id,
                event_type="host_add",
                result_status="failed",
                actor_username=actor_username,
                actor_origin=ACTOR_ORIGIN_CLI,
                operation_id=operation_id,
                host_id=args.host_id,
                error_code=_extract_error_code(error_text),
                retryable=False,
                message=error_text,
            )
        raise
    return 0


def delete_host(args: argparse.Namespace) -> int:
    """Handle 'atoami delete-host'."""
    operation_id = new_operation_id()
    actor_username = current_actor_username()
    case_dir = _case_dir(args.cases_dir, args.case_id)
    with case_run_lock(
        case_dir=case_dir,
        case_id=args.case_id,
        operation="delete-host",
        operation_id=operation_id,
        actor_username=actor_username,
        write_hosts=[args.host_id],
    ):
        _, manifest = _load_manifest_or_raise(args.cases_dir, args.case_id)
        target_host = _require_host(manifest, args.host_id)

        # 7章「削除する操作との排他」step 2: an active job under the host refuses the request
        # before the preview, and nothing of a job goes until the confirmation requirement is passed.
        if args.dry_run:
            searches = refuse_unremovable_adhoc_jobs(
                case_dir,
                case_id=args.case_id,
                actor_username=actor_username,
                host_id=args.host_id,
                dry_run=True,
            )
            preview = dry_run_preview(
                action="delete-host",
                case_id=args.case_id,
                host_id=args.host_id,
                impact={
                    "would_delete_count": 1,
                    "would_delete_artifact_count": len(target_host.artifacts),
                    "would_delete_bytes": _directory_size_bytes(case_dir / args.host_id),
                    **search_results_impact(searches),
                },
            )
            print_json(preview)
            return 0

        if not args.confirm:
            searches = refuse_unremovable_adhoc_jobs(
                case_dir, case_id=args.case_id, actor_username=actor_username, host_id=args.host_id, dry_run=True
            )
            require_confirm(args, operation="deletion", note=search_results_note(searches))

        # The definition is committed after the removal, under the manifest lock: refused there, it would be too late.
        for path in (manifest_lock_path(case_dir), case_dir / args.host_id):
            require_no_links(case_dir, path)
        refuse_unremovable_adhoc_jobs(
            case_dir,
            case_id=args.case_id,
            actor_username=actor_username,
            host_id=args.host_id,
        )

        # 4.5節: 解析結果の実削除が成功してから case.yaml を書き換える。定義だけ消して
        # 結果が残ると、同じ host_id/artifact_id の再登録時に旧結果が引き継がれる。
        host_result_dir = require_path_within(case_dir, case_dir / args.host_id, label=f"host result directory for {args.host_id}")
        if host_result_dir.exists():
            _remove_directory_with_retry(host_result_dir)
        remove_host_status(case_dir=case_dir, case_id=args.case_id, host_id=args.host_id)
        delete_host_integrity_tables(case_dir, args.host_id)

        def remove_host(fresh: CaseManifest) -> None:
            fresh.hosts.remove(_require_host(fresh, args.host_id))

        _commit_manifest(args.cases_dir, args.case_id, remove_host, inputs_may_be_gone=True)

        record_case_operation(
            case_dir=case_dir,
            case_id=args.case_id,
            event_type="host_delete",
            result_status="success",
            actor_username=actor_username,
            actor_origin=ACTOR_ORIGIN_CLI,
            operation_id=operation_id,
            host_id=args.host_id,
            message="host deleted",
        )
        return 0
