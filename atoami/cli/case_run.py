# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Shared machinery for the two commands that execute a case schedule.

``run`` and ``reanalyze`` differ only in what they select and in what they report;
the tool resolution, the ``--host-id`` / ``--artifact-id`` scope and the completion
logging around ``run_case_schedule`` are the same contract for both
(docs/design/07-job-scheduler.md, docs/design/11-entrypoints.md 11.1節).
"""

from __future__ import annotations

import contextlib
import sqlite3
import sys
from typing import TYPE_CHECKING

from atoami.cli._common import _extract_error_code, with_full_disk_code
from atoami.config import load_tool_path, parse_max_workers
from atoami.core.case import find_artifact_or_none, find_host_or_none
from atoami.core.failure import is_disk_full
from atoami.core.operation_log import record_case_operation
from atoami.core.run_lock import case_run_lock
from atoami.core.scheduler import get_required_tools_for_runners, run_case_schedule
from atoami.runners.tool_exec import DOTNET_REQUIRED_ERROR, DOTNET_TOOL_KEY, is_dotnet_assembly
from atoami.vocabulary import Capability

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable
    from pathlib import Path

    from atoami.cli.background import OperationContext
    from atoami.config import RuntimeConfig
    from atoami.core.case import CaseManifest
    from atoami.core.resolver import ResolvedRunTask, SkippedRunTask


def resolve_tool_paths(tasks: Iterable[ResolvedRunTask], tools_config_path: Path) -> dict[str, Path]:
    """Resolve the external tool paths the given tasks need, failing fast when one is unset.

    A tool missing from ``tools.yaml`` is reported with the runner's own
    ``missing_tool_error`` (for example ``E_CONFIG_TOOL_HAYABUSA_REQUIRED``) rather
    than the bare tool key, so the message names the setting to fix (docs/design/07).
    """
    tasks = list(tasks)
    required_tools = get_required_tools_for_runners({task.runner_name for task in tasks})
    tool_paths = {
        tool_key: load_tool_path(tools_config_path, tool_key, missing_error=missing_error) for tool_key, missing_error in required_tools.items()
    }
    # A .dll tool is launched through tools.dotnet, which is required only then
    # (docs/design/05-configuration.md「run時のtools必須条件」).
    if any(is_dotnet_assembly(path) for path in tool_paths.values()):
        tool_paths[DOTNET_TOOL_KEY] = load_tool_path(tools_config_path, DOTNET_TOOL_KEY, missing_error=DOTNET_REQUIRED_ERROR)
    # The strings extraction reads a hibernation file with MemProcFS where it is set; without it, that file alone is left out.
    if any(task.capability == Capability("binary_strings") for task in tasks):
        with contextlib.suppress(OSError, TypeError, ValueError):
            tool_paths.setdefault("memprocfs", load_tool_path(tools_config_path, "memprocfs", missing_error="E_CONFIG_TOOL_MEMPROCFS_REQUIRED"))
    # OCR uses the user's own Tesseract where it is named; without these keys it is looked for on PATH (design 10.19).
    if any(task.capability == Capability("rdp_cache_text") for task in tasks):
        for tool_key in ("tesseract", "tessdata"):
            with contextlib.suppress(OSError, TypeError, ValueError):
                tool_paths[tool_key] = load_tool_path(tools_config_path, tool_key, missing_error=tool_key)
    return tool_paths


def scope_filter(
    task: ResolvedRunTask | SkippedRunTask,
    host_id: str | None,
    artifact_id: str | None,
) -> bool:
    """Return True when the task matches the requested scope.

    Rules:
      - whole case:  no filters -> include everything
      - host scope:  --host-id only          -> include matching host tasks
      - artifact scope: both args            -> include only that host x artifact pair
    """
    if not host_id and not artifact_id:
        return True
    if artifact_id and not host_id:
        # Should never reach here; validation rejects this in the handler
        return False
    match_host = task.host_id == host_id
    if artifact_id:
        return match_host and task.artifact_id == artifact_id
    return match_host


def capability_filter(task: ResolvedRunTask | SkippedRunTask, capabilities: list[str] | None) -> bool:
    """Return True when ``task``'s Capability is in ``capabilities``, or when no filter was given.

    Independent of, and composable with, :func:`scope_filter`: ``reanalyze --capability`` narrows the
    forced scope by Capability name on top of any ``--host-id``/``--artifact-id`` (docs/design/11-entrypoints.md
    「`reanalyze`」, ADR-0130). ``run`` does not use this -- the differential run already limits itself to
    what is out of date, so a filter on top of it would narrow a decision already made correctly, not do
    new work the way it does for ``reanalyze``'s unconditional force.
    """
    return not capabilities or str(task.capability) in capabilities


def scope_not_found_error(manifest: CaseManifest, host_id: str | None, artifact_id: str | None) -> str | None:
    """Return the message for the first scope identifier case.yaml does not define.

    The manifest is the authority here, not the resolved task list: an artifact whose
    type maps to no capability (``disk_image``, ``file_collection``) produces neither a
    runnable nor a skipped task, so a host holding only those would look missing.
    """
    if host_id is None:
        return None
    host = find_host_or_none(manifest, host_id)
    if host is None:
        return f"E_INPUT_NOT_FOUND: host_id not found: {host_id}"
    if artifact_id is not None and find_artifact_or_none(host, artifact_id) is None:
        return f"E_INPUT_NOT_FOUND: artifact_id not found: {artifact_id}"
    return None


def require_scope_arguments(host_id: str | None, artifact_id: str | None) -> int | None:
    """Refuse ``--artifact-id`` without ``--host-id``; returns the exit code to stop with, or ``None``.

    Checked before anything is launched: an unusable combination of options is the caller's own error, and a
    background worker would only bury it in a log file.
    """
    if artifact_id is not None and host_id is None:
        print("ERROR: E_INPUT_INVALID: --artifact-id requires --host-id", file=sys.stderr)
        return 1
    return None


def require_capability_arguments(capabilities: list[str] | None) -> int | None:
    """Refuse a ``--capability`` name outside the ``Capability`` vocabulary; returns the exit code to stop with, or ``None``.

    A fixed vocabulary (``atoami.vocabulary.Capability``), not a per-case registered identifier,
    so this needs no manifest and runs before anything is launched, the same as :func:`require_scope_arguments`
    (docs/design/11-entrypoints.md「`reanalyze`」, ADR-0130). The CLI reuses its own broad ``E_INPUT_NOT_FOUND``
    family for an unregistered identifier (``--host-id``, ``--artifact-id``, ``--drop-path``'s pattern) rather
    than a dedicated code, matching MCP's own choice of its own established ``E_QUERY_CAPABILITY_NOT_FOUND`` for
    the same mistake on its own surface -- the two are deliberately different, not inconsistent (ADR-0130).
    """
    if not capabilities:
        return None
    known = {item.value for item in Capability}
    for name in capabilities:
        if name not in known:
            print(f"ERROR: E_INPUT_NOT_FOUND: capability not found: {name}", file=sys.stderr)
            return 1
    return None


def require_keep_reason(reason: str | None) -> int | None:
    """Refuse ``--keep-orphan-sources`` with no reason; returns the exit code to stop with, or ``None``.

    The reason is what the operation log records for rows that are kept, so keeping them without one is not accepted
    (docs/design/08-runner-contract.md「Runner構成変更時のクリーンアップ規約」).
    """
    if reason is not None and not reason.strip():
        print("ERROR: E_INPUT_INVALID: --keep-orphan-sources requires a reason", file=sys.stderr)
        return 1
    return None


def execute_case_schedule(  # noqa: PLR0913 -- these are exactly the inputs run and reanalyze differ in
    *,
    operation: OperationContext,
    args: argparse.Namespace,
    runtime_config: RuntimeConfig,
    case_manifest: CaseManifest,
    tool_paths: dict[str, Path],
    force: bool,
    completion_message: str,
    resolved_runnable_tasks: list[ResolvedRunTask] | None = None,
    resolved_skipped_tasks: list[SkippedRunTask] | None = None,
) -> int:
    """Execute the schedule and record its outcome, identically for both commands.

    A CLI flag overrides config.yaml for both settings, and a failure is logged before
    it propagates so the operation log holds an entry for every run that started
    (docs/design/07-job-scheduler.md). Passing ``resolved_runnable_tasks`` skips the
    scheduler's own resolution, which is how ``reanalyze`` narrows the scope.
    """
    export_normalized_json = runtime_config.export_normalized_json if args.export_normalized_json is None else args.export_normalized_json
    max_workers = runtime_config.max_workers if args.max_workers is None else parse_max_workers(args.max_workers, error_prefix="E_INPUT_INVALID")

    locked = False
    try:
        # The lock is held here, not inside the scheduler, so that the end of the run is recorded before it is
        # released: a reader that sees the lock gone must find the end record already there
        # (docs/design/07-job-scheduler.md「バックグラウンド実行」, docs/design/09-result-store.md「enum規約」).
        with case_run_lock(
            case_dir=operation.case_dir,
            case_id=operation.case_id,
            operation="reanalyze" if force else "run",
            operation_id=operation.operation_id,
            actor_username=operation.actor_username,
            adopt_reservation=operation.adopt_reservation,
        ):
            locked = True
            try:
                canceled = run_case_schedule(
                    case_id=operation.case_id,
                    case_dir=operation.case_dir,
                    case_manifest=case_manifest,
                    tool_paths=tool_paths,
                    capability_mapping=runtime_config,
                    export_normalized_json=export_normalized_json,
                    force=force,
                    actor_username=operation.actor_username,
                    actor_origin=operation.actor_origin,
                    operation_id=operation.operation_id,
                    max_workers=max_workers,
                    resolved_runnable_tasks=resolved_runnable_tasks,
                    resolved_skipped_tasks=resolved_skipped_tasks,
                    startup_warnings=[operation.acceptance_warning] if operation.acceptance_warning else None,
                    lock_held=True,
                    scope_host_id=getattr(args, "host_id", None),
                    scope_artifact_id=getattr(args, "artifact_id", None),
                    keep_orphan_sources=getattr(args, "keep_orphan_sources", None),
                    secrets_path=getattr(args, "secrets", None),
                )
            except (FileNotFoundError, RuntimeError, ValueError) as exc:
                record_case_run_failure(operation, with_full_disk_code(str(exc), exc))
                raise
            except (OSError, sqlite3.Error) as exc:
                # A bare space error that leaked from the run's own bookkeeping -- orphan-source
                # cleanup whose status.json write filled the disk is one -- must still end the
                # case_run_complete as failed rather than escape unrecorded (DSK-008, ADR-0089).
                if not is_disk_full(exc):
                    raise
                record_case_run_failure(operation, f"E_DISK_FULL: {exc}")
                raise
            if canceled:
                # The run ended because it was asked to; recording it as a success would make the operation read
                # as completed. The command itself still exits 0, as ``cancel`` expects.
                _append_case_run_entry(
                    operation, result_status="failed", message="case run canceled by user", error_code="E_CANCELED_BY_USER", retryable=False
                )
            else:
                record_case_run_success(operation, completion_message)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        if not locked:
            # Taking the lock failed (it is held by someone else, or the reservation is gone): nothing ran. Once the
            # lock was held, the end was recorded inside it and a second record after its release would contradict it.
            record_case_run_failure(operation, with_full_disk_code(str(exc), exc))
        raise
    except (OSError, sqlite3.Error) as exc:
        if not is_disk_full(exc):
            raise
        if not locked:
            record_case_run_failure(operation, f"E_DISK_FULL: {exc}")
        raise
    return 0


def record_case_run_success(operation: OperationContext, message: str) -> None:
    """Log the completion of a case run."""
    _append_case_run_entry(operation, result_status="success", message=message)


def record_case_run_failure(operation: OperationContext, error_text: str) -> None:
    """Log a failed case run, classifying the error from its message prefix."""
    _append_case_run_entry(
        operation,
        result_status="failed",
        message=error_text,
        error_code=_extract_error_code(error_text),
        retryable=False,
    )


def _append_case_run_entry(
    operation: OperationContext,
    *,
    result_status: str,
    message: str,
    error_code: str | None = None,
    retryable: bool | None = None,
) -> None:
    """Record how the run ended, for both the foreground and the background form."""
    record_case_operation(
        case_dir=operation.case_dir,
        case_id=operation.case_id,
        event_type="case_run_complete",
        result_status=result_status,
        actor_username=operation.actor_username,
        actor_origin=operation.actor_origin,
        operation_id=operation.operation_id,
        error_code=error_code,
        retryable=retryable,
        message=message,
    )


def scope_description(host_id: str | None, artifact_id: str | None, capabilities: list[str] | None = None) -> str:
    """Render the requested scope for the completion log entry."""
    scope = "" if host_id is None else f"; host={host_id}"
    scope = scope if artifact_id is None else f"{scope}; artifact={artifact_id}"
    return scope if not capabilities else f"{scope}; capability={','.join(capabilities)}"
