# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Orchestration for setup-tools command."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from atoami.tool_setup.base import os_packages_error, pinned_as_json, setup_logging_context
from atoami.tool_setup.handlers import (
    CapaSetupHandler,
    CyberchefSetupHandler,
    DieSetupHandler,
    EvtxDumpSetupHandler,
    EZToolsSetupHandler,
    FlossSetupHandler,
    HayabusaSetupHandler,
    JunteiSetupHandler,
    MemProcFSSetupHandler,
    PstringsSetupHandler,
    RgSetupHandler,
    SevenZipSetupHandler,
    SpeakeasySetupHandler,
    TesseractSetupHandler,
    Volatility3SetupHandler,
    YaraForgeSetupHandler,
    YaraXSetupHandler,
)
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.requirements import RequirementsSource

if TYPE_CHECKING:
    from atoami.tool_setup.base import ExecutionResult, PlannedStep, SetupAction, ToolName, ToolSetupHandler
    from atoami.tool_setup.settings import SetupToolsSettings


class ToolSetupOrchestrator:
    """Create tool setup plans and dispatch handlers."""

    def __init__(
        self,
        settings: SetupToolsSettings,
        lock_source: SetupLockSource | None = None,
        requirements_source: RequirementsSource | None = None,
        speakeasy_source: RequirementsSource | None = None,
    ) -> None:
        lock_source = SetupLockSource(Path("config/setup-tools.lock.yaml")) if lock_source is None else lock_source
        requirements_source = RequirementsSource(Path("config/volatility3-requirements.txt")) if requirements_source is None else requirements_source
        speakeasy_source = (
            RequirementsSource(Path("config/speakeasy-requirements.txt"), "speakeasy") if speakeasy_source is None else speakeasy_source
        )
        #: Insertion order is the fixed execution order reported by supported_tools().
        self._handlers: dict[ToolName, ToolSetupHandler] = {
            "hayabusa": HayabusaSetupHandler(settings, lock_source),
            "evtx_dump": EvtxDumpSetupHandler(settings, lock_source),
            "pstrings": PstringsSetupHandler(settings, lock_source),
            "rg": RgSetupHandler(settings, lock_source),
            "juntei": JunteiSetupHandler(settings, lock_source),
            "yara_x": YaraXSetupHandler(settings, lock_source),
            "yara_forge": YaraForgeSetupHandler(settings),
            "capa": CapaSetupHandler(settings, lock_source),
            "floss": FlossSetupHandler(settings, lock_source),
            "die": DieSetupHandler(settings, lock_source),
            "cyberchef": CyberchefSetupHandler(settings, lock_source),
            "eztools": EZToolsSetupHandler(settings, lock_source),
            "volatility3": Volatility3SetupHandler(settings, requirements_source),
            "speakeasy": SpeakeasySetupHandler(settings, speakeasy_source),
            "memprocfs": MemProcFSSetupHandler(settings, lock_source),
            "sevenzip": SevenZipSetupHandler(settings, lock_source),
            "tesseract": TesseractSetupHandler(settings, lock_source),
        }

    def supported_tools(self) -> list[ToolName]:
        """Return supported tools in fixed execution order."""
        return list(self._handlers)

    def unavailable_tools(self) -> dict[ToolName, str]:
        """The tools this host cannot install, each with the error ``install`` would raise."""
        return {tool: reason for tool, handler in self._handlers.items() if (reason := handler.unavailable_reason()) is not None}

    def pinned_tools(self) -> dict[ToolName, object]:
        """What the pin names for this host, for each pin-managed tool (``None`` when nothing)."""
        return {tool: pinned_as_json(handler.pinned_view()) for tool, handler in self._handlers.items() if handler.pin_managed}

    def _handler_for(self, tool: ToolName) -> ToolSetupHandler:
        handler = self._handlers.get(tool)
        if handler is None:
            msg = f"E_SETUP_TOOL_UNSUPPORTED: unsupported tool: {tool}"
            raise ValueError(msg)
        return handler

    def plan(self, operation: SetupAction, tools: list[ToolName]) -> list[PlannedStep]:
        """Build a dry-run plan for selected tools."""
        plans: list[PlannedStep] = []
        for tool in tools:
            handler = self._handler_for(tool)
            plans.append(handler.plan_install() if operation == "install" else handler.plan_update())
        return plans

    def execute(
        self,
        operation: SetupAction,
        tools: list[ToolName],
        *,
        tools_root: Path,
        config_path: Path,
        verbose_setup_logs: bool = False,
    ) -> list[ExecutionResult]:
        """Execute setup operation for selected tools."""
        results: list[ExecutionResult] = []
        with setup_logging_context(verbose_setup_logs=verbose_setup_logs):
            self._require_os_packages(tools)
            for tool in tools:
                handler = self._handler_for(tool)
                run = handler.install if operation == "install" else handler.update
                results.append(run(tools_root=tools_root, config_path=config_path))
        return results

    def _require_os_packages(self, tools: list[ToolName]) -> None:
        """Before anything is fetched, stop with everything the targeted tools lack of OS packages (ADR-0210).

        A tool named twice is asked once, in the order of its first mention; a tool this host cannot install is not asked,
        because ``install`` refuses it with ``E_SETUP_NOT_IMPLEMENTED`` anyway.
        """
        handlers = [self._handler_for(tool) for tool in dict.fromkeys(tools)]
        problems = [problem for handler in handlers if handler.unavailable_reason() is None for problem in handler.os_requirement_problems()]
        if (error := os_packages_error(problems)) is not None:
            raise error

    @staticmethod
    def to_json_serializable(steps: list[PlannedStep]) -> list[dict[str, object]]:
        """Convert planned steps into json-safe dicts; ``pinned`` is reported for lock-managed tools only."""
        converted: list[dict[str, object]] = []
        for step in steps:
            item: dict[str, object] = {"tool": step.tool, "action": step.action, "summary": step.summary, "source": step.source}
            if step.pin_managed:
                item["pinned"] = pinned_as_json(step.pinned)
            converted.append(item)
        return converted

    @staticmethod
    def execution_to_json_serializable(results: list[ExecutionResult]) -> list[dict[str, object]]:
        """Convert execution results into json-safe dicts; ``sources`` is reported for tools without a lock only."""
        converted: list[dict[str, object]] = []
        for result in results:
            item: dict[str, object] = {
                "tool": result.tool,
                "action": result.action,
                "status": result.status,
                "installed_path": result.installed_path,
                "details": result.details,
                "artifacts": [record.as_json() for record in result.artifacts],
            }
            if result.sources is not None:
                item["sources"] = result.sources
            converted.append(item)
        return converted
