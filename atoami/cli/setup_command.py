# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Setup tools CLI command handler."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast, get_args

from atoami.cli._common import print_json
from atoami.tool_setup.base import ToolName, setup_logging_context
from atoami.tool_setup.handlers import EZToolsSetupHandler
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.orchestrator import ToolSetupOrchestrator
from atoami.tool_setup.pin import PINNABLE_TOOLS, pin_tools
from atoami.tool_setup.requirements import RequirementsSource
from atoami.tool_setup.settings import load_setup_tools_settings
from atoami.tool_setup.update_rules import execute_update_rules, plan_update_rules, validate_tool_names

if TYPE_CHECKING:
    import argparse

    from atoami.tool_setup.base import SetupAction


#: The supported tools in the fixed execution order `--all` uses (11.1節).
SUPPORTED_TOOLS: tuple[ToolName, ...] = get_args(ToolName)


def _resolve_selected_tools(
    *,
    selected: list[str] | None = None,
    install_all: bool = False,
    supported: tuple[ToolName, ...] = SUPPORTED_TOOLS,
) -> list[ToolName]:
    """Resolve which tools to install/update, enforcing the documented selection rule.

    Exactly one of ``--tool`` and ``--all`` is required (11.1節「`setup-tools`仕様」).
    Both together used to resolve silently to every tool, so a run that named one tool
    and also carried ``--all`` installed the other four without saying so. Neither is
    refused with the same code rather than a bare usage error, because an unscoped bulk
    install must not become the default by omission.
    """
    if install_all and selected:
        msg = "E_INPUT_INVALID: --tool and --all are mutually exclusive"
        raise ValueError(msg)
    if install_all:
        return list(supported)
    if not selected:
        msg = "E_INPUT_INVALID: either --tool or --all is required"
        raise ValueError(msg)

    unknown = sorted(set(selected) - set(supported))
    if unknown:
        msg = f"E_INPUT_INVALID: unknown tool(s): {', '.join(unknown)}; supported: {', '.join(supported)}"
        raise ValueError(msg)
    return cast("list[ToolName]", selected)  # every name is in ``supported``, checked above


def setup_tools(args: argparse.Namespace) -> int:
    """Handle 'atoami setup-tools'."""
    settings = load_setup_tools_settings(args.setup_config)
    lock_source = SetupLockSource(args.setup_lock)
    requirements_source = RequirementsSource(args.volatility3_requirements)
    speakeasy_source = RequirementsSource(args.speakeasy_requirements, "speakeasy")
    orchestrator = ToolSetupOrchestrator(settings, lock_source, requirements_source, speakeasy_source)

    if args.setup_command == "pin":
        tools = _resolve_selected_tools(selected=args.tool, install_all=args.all, supported=PINNABLE_TOOLS)
        report = pin_tools(
            tools,
            settings,
            lock_source,
            requirements_source,
            check=args.check,
            verbose_setup_logs=args.verbose_setup_logs,
            speakeasy_source=speakeasy_source,
        )
        print_json(
            {
                "mode": "check" if args.check else "apply",
                "action": "setup-tools-pin",
                "setup_config": str(args.setup_config),
                "setup_lock": str(args.setup_lock),
                "volatility3_requirements": str(args.volatility3_requirements),
                "speakeasy_requirements": str(args.speakeasy_requirements),
                "changed": report.changed,
                "written": report.written,
                "results": [result.as_json() for result in report.results],
            },
        )
        return 0

    if args.setup_command == "list":
        print_json(
            {
                "action": "setup-tools-list",
                "setup_config": str(args.setup_config),
                "setup_lock": str(args.setup_lock),
                "supported_tools": orchestrator.supported_tools(),
                "unavailable": orchestrator.unavailable_tools(),
                "pinned": orchestrator.pinned_tools(),
                "sources": {
                    "hayabusa": settings.hayabusa.release_url,
                    "evtx_dump": settings.evtx_dump.release_url,
                    "pstrings": settings.pstrings.release_url,
                    "rg": settings.rg.release_url,
                    "juntei": settings.juntei.release_url,
                    "yara_x": settings.yara_x.release_url,
                    "yara_forge": settings.yara_forge.release_url,
                    "capa": settings.capa.release_url,
                    "floss": settings.floss.release_url,
                    "die": settings.die.release_url,
                    # Differs by platform: what this host would actually fetch (design ch.11「出力」).
                    "eztools": EZToolsSetupHandler(settings, lock_source).listed_source(),
                    "volatility3": {
                        "pip_package": settings.volatility3.pip_package,
                        "extra_pip_packages": settings.volatility3.extra_pip_packages,
                        "linux_symbols_url": settings.volatility3.linux_symbols_url,
                    },
                    "speakeasy": {
                        "pip_package": settings.speakeasy.pip_package,
                        "extra_pip_packages": settings.speakeasy.extra_pip_packages,
                        "sdist_packages": [item.model_dump() for item in settings.speakeasy.sdist_packages],
                    },
                    "memprocfs": {"release_url": settings.memprocfs.release_url},
                    "sevenzip": settings.sevenzip.release_url,
                    "tesseract": settings.tesseract.release_url,
                },
            },
        )
        return 0

    if args.setup_command == "update-rules":
        tools = validate_tool_names(args.tool, update_all=args.all)
        if args.dry_run:
            print_json(
                {
                    "mode": "dry-run",
                    "action": "setup-tools-update-rules",
                    "setup_config": str(args.setup_config),
                    "setup_lock": str(args.setup_lock),
                    "volatility3_requirements": str(args.volatility3_requirements),
                    "speakeasy_requirements": str(args.speakeasy_requirements),
                    "tools_config": str(args.tools_config),
                    "steps": plan_update_rules(tools, tools_config_path=args.tools_config),
                },
            )
            return 0

        with setup_logging_context(verbose_setup_logs=args.verbose_setup_logs):
            results = execute_update_rules(tools, tools_config_path=args.tools_config, settings=settings)
        print_json(
            {
                "mode": "apply",
                "action": "setup-tools-update-rules",
                "setup_config": str(args.setup_config),
                "setup_lock": str(args.setup_lock),
                "volatility3_requirements": str(args.volatility3_requirements),
                "speakeasy_requirements": str(args.speakeasy_requirements),
                "tools_config": str(args.tools_config),
                "results": results,
            },
        )
        return 0

    if args.setup_command in {"install", "update"}:
        operation: SetupAction = args.setup_command
        tools = _resolve_selected_tools(selected=args.tool, install_all=args.all)
        if args.dry_run:
            plans = orchestrator.plan(operation, tools)
            print_json(
                {
                    "mode": "dry-run",
                    "action": f"setup-tools-{operation}",
                    "setup_config": str(args.setup_config),
                    "setup_lock": str(args.setup_lock),
                    "steps": orchestrator.to_json_serializable(plans),
                },
            )
            return 0

        execute_kwargs: dict[str, Any] = {
            "tools_root": args.tools_root,
            "config_path": args.tools_config,
        }
        if args.verbose_setup_logs:
            execute_kwargs["verbose_setup_logs"] = True

        executions = orchestrator.execute(operation, tools, **execute_kwargs)
        print_json(
            {
                "mode": "apply",
                "action": f"setup-tools-{operation}",
                "setup_config": str(args.setup_config),
                "setup_lock": str(args.setup_lock),
                "tools_config": str(args.tools_config),
                "tools_root": str(args.tools_root),
                "results": orchestrator.execution_to_json_serializable(executions),
            },
        )
        return 0

    msg = f"E_INPUT_INVALID: unknown setup command: {args.setup_command}"
    raise ValueError(msg)
