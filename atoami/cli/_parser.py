# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Argparse parser definition for AtoAmi CLI."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import get_args

from atoami.config import (
    DEFAULT_MCP_CONFIG_PATH,
    DEFAULT_RUNTIME_CONFIG_PATH,
    DEFAULT_TOOLS_CONFIG_PATH,
)
from atoami.core.operation_log import ACTOR_ORIGINS
from atoami.extract.profile import DEFAULT_PROFILES_DIR as DEFAULT_EXTRACT_PROFILES_DIR
from atoami.tool_setup.base import ToolName
from atoami.tool_setup.pin import PINNABLE_TOOLS
from atoami.tool_setup.update_rules import RULES_UPDATABLE_TOOLS

DEFAULT_SETUP_CONFIG_PATH = Path("config/setup-tools.yaml")
DEFAULT_SETUP_LOCK_PATH = Path("config/setup-tools.lock.yaml")
DEFAULT_VOLATILITY3_REQUIREMENTS_PATH = Path("config/volatility3-requirements.txt")
DEFAULT_SPEAKEASY_REQUIREMENTS_PATH = Path("config/speakeasy-requirements.txt")
_RUNTIME_CONFIG_HELP = "Path to runtime config.yaml for outputs/capabilities settings."


# ---------------------------------------------------------------------------
# Option groups shared by several subcommands
# ---------------------------------------------------------------------------


def _add_case_target(parser: argparse.ArgumentParser, *, case_id_required: bool = True) -> None:
    """Add the two options every case-scoped subcommand uses to locate its case."""
    parser.add_argument("--case-id", required=case_id_required, help="Case identifier")
    parser.add_argument("--cases-dir", type=Path, default=Path("cases"), help="Base directory containing case manifests")


def _add_runtime_config(parser: argparse.ArgumentParser, *, help_text: str = _RUNTIME_CONFIG_HELP) -> None:
    parser.add_argument("--config", type=Path, default=DEFAULT_RUNTIME_CONFIG_PATH, help=help_text)


def _add_background_options(parser: argparse.ArgumentParser, *, help_text: str) -> None:
    """Add ``--background`` and the internal options its worker is re-invoked with.

    The worker options stay out of ``--help``: ``atoami/cli/background.py``
    appends them when it replays the invocation, so a backgroundable subcommand that
    declared only ``--background`` would fail in background mode alone.
    """
    parser.add_argument("--background", action="store_true", help=help_text)
    parser.add_argument("--_background-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--_operation-id", default=None, help=argparse.SUPPRESS)
    # Which entry point asked for the operation, so that a worker started on a server's behalf records the
    # same origin as the acceptance did. Internal like the option above: it means nothing to a CLI user.
    parser.add_argument("--_actor-origin", choices=sorted(ACTOR_ORIGINS), default=None, help=argparse.SUPPRESS)


def _add_schedule_options(parser: argparse.ArgumentParser) -> None:
    """Add the execution options ``run`` and ``reanalyze`` share (docs/design/07)."""
    parser.add_argument("--tools-config", type=Path, default=DEFAULT_TOOLS_CONFIG_PATH, help="Path to tools config YAML.")
    parser.add_argument(
        "--export-normalized-json",
        dest="export_normalized_json",
        action="store_true",
        default=None,
        help="Export normalized.json compatibility output.",
    )
    parser.add_argument(
        "--no-export-normalized-json",
        dest="export_normalized_json",
        action="store_false",
        help="Disable normalized.json compatibility output.",
    )
    parser.add_argument(
        "--max-workers",
        default=None,
        help="Override concurrency.max_workers. Accepts 'auto' or integer >= 1.",
    )


def _add_confirmation_options(parser: argparse.ArgumentParser, *, noun: str, verb: str) -> None:
    """Add the preview/confirm pair every irreversible subcommand takes (4.4〜4.6節)."""
    parser.add_argument("--dry-run", action="store_true", help=f"Preview {noun} without making changes")
    parser.add_argument("--confirm", action="store_true", help=f"Confirm {noun} (required for actual {verb})")


def _add_setup_config(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--setup-config",
        type=Path,
        default=DEFAULT_SETUP_CONFIG_PATH,
        help="Path to setup tools YAML configuration.",
    )


def _add_setup_lock(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--setup-lock",
        type=Path,
        default=DEFAULT_SETUP_LOCK_PATH,
        help="Path to the setup tools lock (the versions and SHA-256 digests to install).",
    )
    parser.add_argument(
        "--volatility3-requirements",
        type=Path,
        default=DEFAULT_VOLATILITY3_REQUIREMENTS_PATH,
        help="Path to the Volatility 3 requirements file (the packages and wheel hashes to install).",
    )
    parser.add_argument(
        "--speakeasy-requirements",
        type=Path,
        default=DEFAULT_SPEAKEASY_REQUIREMENTS_PATH,
        help="Path to the speakeasy requirements file (the packages and hashes to install).",
    )


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------


def _add_create_case_parser(subparsers: argparse._SubParsersAction) -> None:
    create_case = subparsers.add_parser(
        "create-case",
        help="Create a canonical case manifest (metadata only).",
    )
    _add_case_target(create_case)
    create_case.add_argument(
        "--name",
        required=False,
        help="Case name (default: same as case-id if omitted)",
    )
    create_case.add_argument("--description", default=None, help="Case description (null if omitted)")


def _add_host_parser(subparsers: argparse._SubParsersAction) -> None:
    add_host = subparsers.add_parser(
        "add-host",
        help="Add a host definition to an existing case manifest.",
    )
    _add_case_target(add_host)
    add_host.add_argument("--host-id", default=None, help="Host identifier; auto-assigned if omitted")
    add_host.add_argument("--os", required=True, choices=["windows", "linux"], help="Host operating system")
    add_host.add_argument("--hostname", default=None, help="Hostname; defaults to host_id value if omitted")


def _add_artifact_parser(subparsers: argparse._SubParsersAction) -> None:
    add_artifact = subparsers.add_parser(
        "add-artifact",
        help="Add an artifact to an existing host in case manifest.",
    )
    # --type list only prints the supported types, so it needs no case to work on.
    _add_case_target(add_artifact, case_id_required=False)
    add_artifact.add_argument("--host-id", required=False, help="Target host identifier")
    add_artifact.add_argument("--type", required=True, help="Artifact type or 'list' to show supported types")
    add_artifact.add_argument("--path", required=False, type=Path, help="Artifact input path")
    add_artifact.add_argument("--artifact-id", default=None, help="Optional artifact identifier; auto-assigned if omitted")
    add_artifact.add_argument(
        "--metadata", default=None, help='JSON object of the user-set metadata keys, e.g. \'{"swap_files": {"C:\\\\pagefile.sys": "pagefile.sys"}}\''
    )


def _add_extract_parser(subparsers: argparse._SubParsersAction) -> None:
    extract_cmd = subparsers.add_parser(
        "extract",
        help="Extract artifact files from a registered disk_image into derived artifacts.",
    )
    _add_case_target(extract_cmd)
    extract_cmd.add_argument("--host-id", required=True, help="Target host identifier")
    extract_cmd.add_argument("--artifact-id", required=True, help="disk_image artifact identifier to extract from")
    extract_cmd.add_argument(
        "--partition",
        action="append",
        default=None,
        metavar="KEY",
        help="Restrict extraction to a partition_key (e.g. p2). Repeatable; all partitions if omitted.",
    )
    selection = extract_cmd.add_mutually_exclusive_group()
    selection.add_argument("--profile", default=None, help="Force a named extraction profile instead of auto-detection")
    selection.add_argument(
        "--path",
        action="append",
        default=None,
        metavar="GLOB",
        help="Extract a volume-rooted path glob without a profile. Repeatable. Adds to the recorded ad-hoc set.",
    )
    # Not in the selection group: the withdrawal flags combine with --path, which turns
    # them into a replacement (15.9節). Only their combination with --profile, and with
    # each other, is refused -- _load_extraction_mode reports both.
    withdrawal = extract_cmd.add_mutually_exclusive_group()
    withdrawal.add_argument(
        "--drop-adhoc",
        action="store_true",
        help="Withdraw every recorded ad-hoc pattern before this run. With --path it replaces the recorded set.",
    )
    withdrawal.add_argument(
        "--drop-path",
        action="append",
        default=None,
        metavar="GLOB",
        help="Withdraw one recorded ad-hoc pattern, keeping the rest. Repeatable. Must match a recorded --path value.",
    )
    extract_cmd.add_argument(
        "--list-adhoc",
        action="store_true",
        help="List the recorded ad-hoc patterns and exit without extracting. Values are what --drop-path accepts.",
    )
    extract_cmd.add_argument(
        "--as-artifact-type",
        default=None,
        help="Derived artifact type for --path (default: file_collection).",
    )
    extract_cmd.add_argument(
        "--profiles-dir",
        type=Path,
        default=DEFAULT_EXTRACT_PROFILES_DIR,
        help="Directory containing extraction profile YAML files.",
    )
    extract_cmd.add_argument(
        "--tools-config",
        type=Path,
        default=DEFAULT_TOOLS_CONFIG_PATH,
        help="Path to tools config YAML; the generate target unallocated_strings reads tools.pstrings from it.",
    )
    extract_cmd.add_argument("--force", action="store_true", help="Re-extract even when the manifest is up to date")
    # Not _add_confirmation_options: only --force and --drop-adhoc destroy existing
    # extracted/ output, so the confirmation is tied to those flags rather than to the
    # command (11章).
    extract_cmd.add_argument("--dry-run", action="store_true", help="Preview the extraction without writing anything")
    extract_cmd.add_argument("--confirm", action="store_true", help="Required together with --force or --drop-adhoc")
    _add_background_options(extract_cmd, help_text="Run extraction in the background")


def _add_prune_extracted_parser(subparsers: argparse._SubParsersAction) -> None:
    prune_extracted_p = subparsers.add_parser(
        "prune-extracted",
        help="Delete the materialized files under extracted/, keeping every definition.",
    )
    _add_case_target(prune_extracted_p)
    prune_extracted_p.add_argument("--host-id", required=True, help="Host whose extracted/ store is pruned")
    prune_extracted_p.add_argument(
        "--artifact-id",
        default=None,
        help="disk_image identifier to prune; every disk_image on the host if omitted",
    )
    _add_confirmation_options(prune_extracted_p, noun="prune", verb="prune")


def _add_verify_artifact_parser(subparsers: argparse._SubParsersAction) -> None:
    verify_p = subparsers.add_parser(
        "verify-artifact",
        help="Read every file of the case's artifacts and compare it with the recorded hash, without reusing an earlier verification.",
    )
    _add_case_target(verify_p)
    verify_p.add_argument("--host-id", default=None, help="Verify only this host's artifacts")
    verify_p.add_argument("--artifact-id", default=None, help="Verify only this artifact; requires --host-id")
    _add_background_options(verify_p, help_text="Run the verification in the background")


def _add_export_report_parser(subparsers: argparse._SubParsersAction) -> None:
    export_p = subparsers.add_parser(
        "export-report",
        help="Write a saved report of the investigation record as one self-contained HTML file with its cited observations.",
    )
    _add_case_target(export_p)
    export_p.add_argument("--investigation-id", required=True, help="Investigation whose report is written")
    export_p.add_argument("--report", type=int, default=None, help="Report number; the latest saved report if omitted")
    export_p.add_argument(
        "--output",
        required=True,
        help="HTML file to create; an existing file is not overwritten. On Windows it inherits the folder's permissions, so others who can read the folder can read it",
    )
    export_p.add_argument("--without-records", action="store_true", help="Leave the stored rows of the cited observations out")


def _add_scope_options(parser: argparse.ArgumentParser) -> None:
    """``--host-id`` / ``--artifact-id``: narrow ``run`` and ``reanalyze`` to one host or one artifact."""
    parser.add_argument("--host-id", default=None, help="Optional host filter; narrowing scope to a single host.")
    parser.add_argument("--artifact-id", default=None, help="Optional artifact filter; valid only when --host-id is also provided.")


def _add_keep_orphan_sources(parser: argparse.ArgumentParser) -> None:
    """``--keep-orphan-sources <reason>``: do not clear the rows of sources the configuration no longer enables."""
    parser.add_argument(
        "--keep-orphan-sources",
        default=None,
        metavar="REASON",
        help="Keep the rows of sources that are no longer enabled in config.yaml, and record REASON in the operation log (default: delete them).",
    )


def _add_secrets_option(parser: argparse.ArgumentParser) -> None:
    """``--secrets <path>``: the browser decryption secrets of this run only (docs/design/11-entrypoints.md「ブラウザ復号の秘密ファイル」)."""
    parser.add_argument(
        "--secrets",
        type=Path,
        default=None,
        metavar="PATH",
        help="JSON file outside the case with the Windows passwords and Firefox primary passwords used to decrypt browser values in this run.",
    )


def _add_run_parser(subparsers: argparse._SubParsersAction) -> None:
    run_case = subparsers.add_parser(
        "run",
        help="Run case processing for artifacts defined in the case manifest.",
    )
    _add_case_target(run_case)
    _add_runtime_config(run_case)
    _add_schedule_options(run_case)
    _add_scope_options(run_case)
    _add_keep_orphan_sources(run_case)
    _add_secrets_option(run_case)
    run_case.add_argument(
        "--force",
        action="store_true",
        help="Force re-run even when _meta.json marks the runner as completed.",
    )
    _add_background_options(run_case, help_text="Run case processing in the background")


def _add_cancel_parser(subparsers: argparse._SubParsersAction) -> None:
    cancel_cmd = subparsers.add_parser("cancel", help="Cancel a running case operation or ad-hoc job and wait for cleanup.")
    _add_case_target(cancel_cmd)
    cancel_cmd.add_argument(
        "--operation-id",
        help="Operation ID to stop: an ad-hoc job (listed by 'status'), or the operation that holds the case. The latter when omitted.",
    )


def _add_reanalyze_parser(subparsers: argparse._SubParsersAction) -> None:
    reanalyze_case = subparsers.add_parser(
        "reanalyze",
        help="Force re-run all tasks (or a scoped subset) regardless of prior completion status.",
    )
    _add_case_target(reanalyze_case)
    _add_runtime_config(reanalyze_case)
    _add_schedule_options(reanalyze_case)
    _add_scope_options(reanalyze_case)
    reanalyze_case.add_argument(
        "--capability",
        action="append",
        default=None,
        metavar="NAME",
        help="Narrow the forced scope to this Capability; repeat for more than one. Composes with --host-id/--artifact-id. All Capabilities when omitted.",
    )
    _add_keep_orphan_sources(reanalyze_case)
    _add_secrets_option(reanalyze_case)
    _add_background_options(reanalyze_case, help_text="Run reanalysis in the background")


def _add_status_parser(subparsers: argparse._SubParsersAction) -> None:
    status_case = subparsers.add_parser(
        "status",
        help="Show case progress as a table (default) or as JSON.",
    )
    _add_case_target(status_case)
    _add_runtime_config(
        status_case,
        help_text="Path to runtime config.yaml; used to flag results whose capability is no longer mapped.",
    )
    # Mutually exclusive so `--table --json` is rejected rather than silently resolved.
    output_format = status_case.add_mutually_exclusive_group()
    output_format.add_argument(
        "--table",
        dest="output_format",
        action="store_const",
        const="table",
        help="Render the progress table (default).",
    )
    output_format.add_argument(
        "--json",
        dest="output_format",
        action="store_const",
        const="json",
        help="Render the raw CaseStatus document as JSON.",
    )
    status_case.set_defaults(output_format="table")


def _add_unlock_parser(subparsers: argparse._SubParsersAction) -> None:
    unlock_p = subparsers.add_parser(
        "unlock",
        help="Release a run lock left behind by an abnormally terminated operation.",
    )
    _add_case_target(unlock_p)
    # Not _add_confirmation_options: unlock has nothing to preview, and its confirmation
    # is about the holder having stopped rather than about data being destroyed (7章).
    unlock_p.add_argument("--confirm", action="store_true", help="Confirm the release (required; the holder must be stopped first)")


def _add_purge_withdrawn_parser(subparsers: argparse._SubParsersAction) -> None:
    purge_p = subparsers.add_parser(
        "purge-withdrawn",
        help="Finish a deletion that withdrew its case but could not remove the files.",
    )
    purge_p.add_argument("--operation-id", required=True, help="Operation ID of the deletion that withdrew the case")
    purge_p.add_argument("--cases-dir", type=Path, default=Path("cases"), help="Base directory containing case manifests")
    _add_confirmation_options(purge_p, noun="removal", verb="removal")


def _add_delete_case_parser(subparsers: argparse._SubParsersAction) -> None:
    delete_case_p = subparsers.add_parser(
        "delete-case",
        help="Delete an entire case, including all hosts, artifacts, and results.",
    )
    _add_case_target(delete_case_p)
    _add_confirmation_options(delete_case_p, noun="deletion", verb="delete")


def _add_delete_host_parser(subparsers: argparse._SubParsersAction) -> None:
    delete_host_p = subparsers.add_parser(
        "delete-host",
        help="Delete a host and all its artifacts/results from a case.",
    )
    _add_case_target(delete_host_p)
    delete_host_p.add_argument("--host-id", required=True, help="Host identifier to delete")
    _add_confirmation_options(delete_host_p, noun="deletion", verb="delete")


def _add_delete_adhoc_job_parser(subparsers: argparse._SubParsersAction) -> None:
    delete_adhoc_job_p = subparsers.add_parser(
        "delete-adhoc-job",
        help="Delete ad-hoc job directories (and the results they hold) from a case.",
    )
    _add_case_target(delete_adhoc_job_p)
    delete_adhoc_job_p.add_argument("--operation-id", action="append", required=True, help="Operation ID of the job to delete (repeatable)")
    _add_confirmation_options(delete_adhoc_job_p, noun="deletion", verb="delete")


def _add_delete_artifact_parser(subparsers: argparse._SubParsersAction) -> None:
    delete_artifact_p = subparsers.add_parser(
        "delete-artifact",
        help="Delete an artifact and its results from a host in a case.",
    )
    _add_case_target(delete_artifact_p)
    delete_artifact_p.add_argument("--host-id", required=True, help="Host containing the artifact")
    delete_artifact_p.add_argument("--artifact-id", required=True, help="Artifact identifier to delete")
    _add_confirmation_options(delete_artifact_p, noun="deletion", verb="delete")


def _add_replace_artifact_parser(subparsers: argparse._SubParsersAction) -> None:
    replace_artifact_p = subparsers.add_parser(
        "replace-artifact",
        help="Replace an existing artifact with a new input and re-analyze.",
    )
    _add_case_target(replace_artifact_p)
    replace_artifact_p.add_argument("--host-id", required=True, help="Host containing the artifact to replace")
    replace_artifact_p.add_argument("--artifact-id", required=True, help="Artifact identifier to replace")
    replace_artifact_p.add_argument("--path", required=True, type=Path, help="New artifact input path")
    _add_runtime_config(replace_artifact_p)
    _add_confirmation_options(replace_artifact_p, noun="replacement", verb="replace")


def _add_validate_config_parser(subparsers: argparse._SubParsersAction) -> None:
    validate_config_p = subparsers.add_parser(
        "validate-config",
        help="Validate category-vocabulary consistency across config.yaml and mcp.yaml.",
    )
    _add_runtime_config(validate_config_p)
    validate_config_p.add_argument(
        "--mcp-config",
        type=Path,
        default=DEFAULT_MCP_CONFIG_PATH,
        help="Path to MCP server config YAML (mcp settings and intent-resolution tags).",
    )


def _add_mcp_parser(subparsers: argparse._SubParsersAction) -> None:
    mcp_p = subparsers.add_parser(
        "mcp",
        help="Serve the MCP tools over stdio (default) or loopback-only Streamable HTTP.",
    )
    mcp_p.add_argument(
        "--transport",
        choices=("stdio", "http"),
        default=None,
        help="Transport to serve on (default: mcp.transport of the MCP config, which defaults to stdio).",
    )
    mcp_p.add_argument("--host", default=None, help="Bind address for --transport http; loopback only (default: mcp.http.host).")
    mcp_p.add_argument("--port", type=int, default=None, help="Port for --transport http (default: mcp.http.port, 8765).")
    mcp_p.add_argument("--cases-dir", type=Path, default=None, help="Base directory of the cases to serve (default: mcp.cases_dir).")
    _add_runtime_config(mcp_p)
    mcp_p.add_argument(
        "--mcp-config",
        type=Path,
        default=DEFAULT_MCP_CONFIG_PATH,
        help="Path to MCP server config YAML (mcp settings and intent-resolution tags).",
    )
    mcp_p.add_argument("--tools-config", type=Path, default=DEFAULT_TOOLS_CONFIG_PATH, help="Path to tools config YAML.")


def _add_setup_tools_parser(subparsers: argparse._SubParsersAction) -> None:
    setup_tools = subparsers.add_parser(
        "setup-tools",
        help="Manage installation and updates of external analysis tools.",
    )
    setup_subparsers = setup_tools.add_subparsers(dest="setup_command", required=True)

    setup_list = setup_subparsers.add_parser(
        "list",
        help="List supported setup targets, configured sources, and the targets this host cannot install.",
    )
    _add_setup_config(setup_list)
    _add_setup_lock(setup_list)

    for setup_command_name, help_verb, action_noun in (("install", "Install", "installation"), ("update", "Update", "update")):
        setup_command = setup_subparsers.add_parser(
            setup_command_name,
            help=f"{help_verb} selected tools.",
        )
        _add_setup_config(setup_command)
        _add_setup_lock(setup_command)
        setup_command.add_argument(
            "--tools-config",
            type=Path,
            default=DEFAULT_TOOLS_CONFIG_PATH,
            help="Path to config/tools.yaml to update tools.* entries.",
        )
        setup_command.add_argument(
            "--tools-root",
            type=Path,
            default=Path("tools"),
            help="Root directory where setup-tools installs binaries.",
        )
        setup_command.add_argument(
            "--tool",
            action="append",
            metavar="NAME",
            # Not an argparse `choices=`: that rejects the value with a usage error and
            # exit 2, where the CLI contract for an unsupported tool is
            # E_INPUT_INVALID (11.1節「`setup-tools`仕様」). The handler validates
            # against the same ToolName tuple named here.
            help=f"Tool to {setup_command_name}. Repeat to specify multiple tools. One of: {', '.join(get_args(ToolName))}.",
        )
        setup_command.add_argument(
            "--all",
            action="store_true",
            help=f"{help_verb} all supported tools in fixed order.",
        )
        setup_command.add_argument(
            "--dry-run",
            action="store_true",
            help=f"Show planned steps without executing {action_noun}.",
        )
        setup_command.add_argument(
            "--verbose-setup-logs",
            action="store_true",
            help="Enable verbose per-step setup logs for setup-tools apply mode.",
        )

    setup_update_rules = setup_subparsers.add_parser(
        "update-rules",
        help="Refresh only the rule data of already-installed tools (Hayabusa's rules/, RECmd's BatchExamples/, YARA Forge's latest release).",
    )
    _add_setup_config(setup_update_rules)
    _add_setup_lock(setup_update_rules)
    setup_update_rules.add_argument(
        "--tools-config",
        type=Path,
        default=DEFAULT_TOOLS_CONFIG_PATH,
        help="Path to config/tools.yaml to find the already-installed executables in.",
    )
    setup_update_rules.add_argument(
        "--tool",
        action="append",
        metavar="NAME",
        # Not an argparse `choices=`, for the same reason as install/update (E_INPUT_INVALID, not a usage error).
        help=f"Tool whose rule data to refresh. Repeat to specify multiple tools. One of: {', '.join(RULES_UPDATABLE_TOOLS)}.",
    )
    setup_update_rules.add_argument(
        "--all",
        action="store_true",
        help="Refresh every rule-bearing tool's rule data, in fixed order.",
    )
    setup_update_rules.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned steps without refreshing anything.",
    )
    setup_update_rules.add_argument(
        "--verbose-setup-logs",
        action="store_true",
        help="Enable verbose per-step setup logs for setup-tools apply mode.",
    )

    setup_pin = setup_subparsers.add_parser(
        "pin",
        help="Resolve the latest release of selected tools and record their versions and SHA-256 digests in the lock.",
    )
    _add_setup_config(setup_pin)
    _add_setup_lock(setup_pin)
    setup_pin.add_argument(
        "--tool",
        action="append",
        metavar="NAME",
        # Validated by the handler against PINNABLE_TOOLS, like install and update (E_INPUT_INVALID, not a usage error).
        help=f"Tool to pin. Repeat to specify multiple tools. One of: {', '.join(PINNABLE_TOOLS)}.",
    )
    setup_pin.add_argument("--all", action="store_true", help="Pin every pinnable tool in fixed order.")
    setup_pin.add_argument(
        "--check",
        action="store_true",
        help="Show what would change in the lock without writing it.",
    )
    setup_pin.add_argument(
        "--verbose-setup-logs",
        action="store_true",
        help="Enable verbose per-step setup logs.",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atoami",
        description="Manage investigation cases and process supported artifacts.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    _add_create_case_parser(subparsers)
    _add_host_parser(subparsers)
    _add_artifact_parser(subparsers)
    _add_extract_parser(subparsers)
    _add_prune_extracted_parser(subparsers)
    _add_verify_artifact_parser(subparsers)
    _add_export_report_parser(subparsers)
    _add_run_parser(subparsers)
    _add_reanalyze_parser(subparsers)
    _add_status_parser(subparsers)
    _add_cancel_parser(subparsers)
    _add_unlock_parser(subparsers)
    _add_delete_case_parser(subparsers)
    _add_purge_withdrawn_parser(subparsers)
    _add_delete_host_parser(subparsers)
    _add_delete_adhoc_job_parser(subparsers)
    _add_delete_artifact_parser(subparsers)
    _add_replace_artifact_parser(subparsers)
    subparsers.add_parser("version", help="Show AtoAmi version.")
    _add_validate_config_parser(subparsers)
    _add_mcp_parser(subparsers)
    _add_setup_tools_parser(subparsers)

    return parser
