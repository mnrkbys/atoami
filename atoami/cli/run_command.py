# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Case execution CLI command handler."""

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.cli._common import _load_manifest_or_raise
from atoami.cli.background import begin_case_operation
from atoami.cli.case_run import (
    execute_case_schedule,
    require_keep_reason,
    require_scope_arguments,
    resolve_tool_paths,
    scope_description,
    scope_filter,
    scope_not_found_error,
)
from atoami.config import DEFAULT_TOOLS_CONFIG_PATH, current_platform, load_runtime_config
from atoami.core.resolver import has_unextracted_disk_image, resolve_case_tasks
from atoami.runners.catalog import runner_accepted_artifact_types, runner_input_refusal

if TYPE_CHECKING:
    import argparse


def run_case(args: argparse.Namespace) -> int:
    """Handle 'atoami run'."""
    if (rc := require_scope_arguments(args.host_id, args.artifact_id)) is not None:
        return rc
    if (rc := require_keep_reason(args.keep_orphan_sources)) is not None:
        return rc
    operation = begin_case_operation(args)
    if operation is None:
        return 0

    tools_config_path = getattr(args, "tools_config", DEFAULT_TOOLS_CONFIG_PATH)
    case_dir, case_manifest = _load_manifest_or_raise(args.cases_dir, args.case_id)
    runtime_config = load_runtime_config(args.config)

    # A scope naming something the case does not have is the caller's error; reporting it beats executing zero
    # tasks and reporting success. Raised so that the reservation is released with the failure's code on record.
    if (scope_error := scope_not_found_error(case_manifest, args.host_id, args.artifact_id)) is not None:
        raise ValueError(scope_error)

    resolution = resolve_case_tasks(
        case_manifest,
        runtime_config,
        case_dir=case_dir,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=current_platform(),
        runner_input_refusal=runner_input_refusal,
    )
    # A task of the scope that was refused its input (a hibernation file) is a result to record, not a case left unextracted.
    refused = [
        task
        for task in resolution.skipped_tasks
        if task.error_code == "E_TOOL_PLUGIN_UNSUPPORTED" and scope_filter(task, args.host_id, args.artifact_id)
    ]
    if not resolution.runnable_tasks and not refused and has_unextracted_disk_image(case_manifest):
        msg = "E_ARTIFACT_REQUIRES_EXTRACT: disk_image artifacts must be expanded with 'extract' before 'run'"
        raise ValueError(msg)

    scoped = args.host_id is not None
    runnable = [task for task in resolution.runnable_tasks if scope_filter(task, args.host_id, args.artifact_id)]
    skipped = [task for task in resolution.skipped_tasks if scope_filter(task, args.host_id, args.artifact_id)]

    # Without a scope the resolution above only sizes the tool set and the scheduler resolves again from the
    # same manifest; with one, the scheduler runs exactly the tasks selected here. Both reads sit inside the
    # lock window begin_case_operation reserved, so neither can be overtaken by another process's case update.
    return execute_case_schedule(
        operation=operation,
        args=args,
        runtime_config=runtime_config,
        case_manifest=case_manifest,
        tool_paths=resolve_tool_paths(runnable, tools_config_path),
        force=args.force,
        completion_message=f"case run completed{scope_description(args.host_id, args.artifact_id)}",
        resolved_runnable_tasks=runnable if scoped else None,
        resolved_skipped_tasks=skipped if scoped else None,
    )
