# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reanalyze CLI command handler."""

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.cli._common import _load_manifest_or_raise
from atoami.cli.background import begin_case_operation
from atoami.cli.case_run import (
    capability_filter,
    execute_case_schedule,
    require_capability_arguments,
    require_keep_reason,
    require_scope_arguments,
    resolve_tool_paths,
    scope_description,
    scope_filter,
    scope_not_found_error,
)
from atoami.config import DEFAULT_TOOLS_CONFIG_PATH, current_platform, load_runtime_config
from atoami.core.resolver import resolve_case_tasks
from atoami.runners.catalog import runner_accepted_artifact_types, runner_input_refusal

if TYPE_CHECKING:
    import argparse


def reanalyze(args: argparse.Namespace) -> int:
    """Handle 'atoami reanalyze'."""
    target_host_id: str | None = getattr(args, "host_id", None)
    target_artifact_id: str | None = getattr(args, "artifact_id", None)
    target_capabilities: list[str] | None = getattr(args, "capability", None)

    if (rc := require_scope_arguments(target_host_id, target_artifact_id)) is not None:
        return rc
    if (rc := require_capability_arguments(target_capabilities)) is not None:
        return rc
    if (rc := require_keep_reason(getattr(args, "keep_orphan_sources", None))) is not None:
        return rc

    operation = begin_case_operation(args)
    if operation is None:
        return 0

    base_dir = args.cases_dir
    case_id = args.case_id
    tools_config_path = getattr(args, "tools_config", DEFAULT_TOOLS_CONFIG_PATH)

    case_dir, manifest = _load_manifest_or_raise(base_dir, case_id)
    runtime_config = load_runtime_config(args.config)

    # Checked before resolution: a scope naming something the case does not have is the
    # caller's error, and reporting it beats executing zero tasks and reporting success.
    scope_error = scope_not_found_error(manifest, target_host_id, target_artifact_id)
    if scope_error is not None:
        # Raised, not printed: the reservation this command already holds is released with the failure's own
        # code on record, which a bare non-zero return would leave unclassified.
        raise ValueError(scope_error)

    resolution = resolve_case_tasks(
        manifest,
        runtime_config,
        case_dir=case_dir,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=current_platform(),
        runner_input_refusal=runner_input_refusal,
    )
    filtered_runnable = [
        t for t in resolution.runnable_tasks if scope_filter(t, target_host_id, target_artifact_id) and capability_filter(t, target_capabilities)
    ]
    filtered_skipped = [
        t for t in resolution.skipped_tasks if scope_filter(t, target_host_id, target_artifact_id) and capability_filter(t, target_capabilities)
    ]

    return execute_case_schedule(
        operation=operation,
        args=args,
        runtime_config=runtime_config,
        case_manifest=manifest,
        tool_paths=resolve_tool_paths(filtered_runnable, tools_config_path),
        force=True,
        completion_message=f"reanalyze completed{scope_description(target_host_id, target_artifact_id, target_capabilities)}",
        resolved_runnable_tasks=filtered_runnable,
        resolved_skipped_tasks=filtered_skipped,
    )
