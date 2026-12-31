# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Shared contracts for tool setup handlers."""

from __future__ import annotations

import subprocess
import sys
from abc import ABC, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar
from ctypes import CDLL
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from atoami.tool_setup.lock import record_of
from atoami.tool_setup.requirements import RequirementsPin

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from pathlib import Path

    from atoami.tool_setup.lock import ArtifactRecord, SetupLockSource
    from atoami.tool_setup.settings import SetupToolsSettings

ToolName = Literal[
    "hayabusa",
    "evtx_dump",
    "pstrings",
    "rg",
    "juntei",
    "yara_x",
    "yara_forge",
    "capa",
    "floss",
    "die",
    "cyberchef",
    "eztools",
    "volatility3",
    "speakeasy",
    "memprocfs",
    "sevenzip",
    "tesseract",
]
SetupAction = Literal["install", "update"]
_VERBOSE_SETUP_LOGS: ContextVar[bool] = ContextVar("verbose_setup_logs", default=False)


@dataclass(frozen=True)
class PlannedStep:
    """A serializable dry-run plan unit."""

    tool: ToolName
    action: SetupAction
    summary: str
    source: str
    #: What the pin names for this host (the lock's artifacts, or Volatility 3's requirements
    #: file), or None when it names nothing (or the tool cannot be installed here). Reported
    #: only for tools that are pin-managed.
    pinned: list[ArtifactRecord] | RequirementsPin | None = None
    pin_managed: bool = False


@dataclass(frozen=True)
class ExecutionResult:
    """A setup execution outcome."""

    tool: ToolName
    action: SetupAction
    status: Literal["success"]
    installed_path: str
    details: str
    #: The artifacts that were verified against the lock and installed (lock-managed tools).
    artifacts: list[ArtifactRecord] = field(default_factory=list)
    #: Where a tool without a lock fetched from; absent for lock-managed tools, which report ``artifacts``.
    sources: dict[str, str] | None = None


def library_loadable(soname: str) -> bool:
    """Whether the dynamic loader can load ``soname`` in this process.

    The SONAME is loaded, as the loader does for the library that needs it, rather than searched for:
    ``ctypes.util.find_library`` is a discovery heuristic that can disagree with the loader in both directions (ADR-0210).
    """
    try:
        CDLL(soname)
    except OSError:
        return False
    return True


def os_packages_error(problems: Sequence[str]) -> RuntimeError | None:
    """The error for the OS requirements a run found missing, or None when none is.

    Each problem is a message that starts with its own ``E_SETUP_*`` code. One is raised as it is; several become
    ``E_SETUP_OS_PACKAGES_MISSING``, which lists each as ``code: message`` (design ch.11「部分失敗」, ADR-0210).
    """
    if not problems:
        return None
    if len(problems) == 1:
        return RuntimeError(problems[0])
    listed = "\n".join(f"- {problem}" for problem in problems)
    return RuntimeError(
        f"E_SETUP_OS_PACKAGES_MISSING: {len(problems)} required OS packages or runtimes are missing, so nothing was installed:\n{listed}"
    )


def pinned_as_json(pinned: list[ArtifactRecord] | RequirementsPin | None) -> object:
    """The JSON form of what ``pinned`` reports: the lock's artifacts as a list, Volatility 3's requirements file as an object."""
    if pinned is None:
        return None
    if isinstance(pinned, RequirementsPin):
        return pinned.as_json()
    return [record.as_json() for record in pinned]


class ToolSetupHandler(ABC):
    """Base class for each tool-specific setup handler."""

    #: Whether ``install`` and ``update`` take what they install from a pin: the setup lock,
    #: or for Volatility 3 its requirements file. ``list`` and ``--dry-run`` report ``pinned``
    #: for these tools only.
    pin_managed: ClassVar[bool] = False

    def __init__(self, settings: SetupToolsSettings, lock_source: SetupLockSource | None = None) -> None:
        self._settings = settings
        self._lock_source = lock_source

    @property
    @abstractmethod
    def tool(self) -> ToolName:
        """Return tool identifier handled by this implementation."""

    @abstractmethod
    def plan_install(self) -> PlannedStep:
        """Return dry-run plan for installation."""

    @abstractmethod
    def plan_update(self) -> PlannedStep:
        """Return dry-run plan for update."""

    def unavailable_reason(self) -> str | None:
        """The ``E_SETUP_NOT_IMPLEMENTED`` message when this host cannot install the tool, else None.

        ``install`` and ``update`` raise it before fetching anything, and ``list`` reports it
        under ``unavailable`` (docs/design/11-entrypoints.md「実行環境による制約」).
        """
        return None

    def os_requirement_problems(self) -> list[str]:
        """What this host lacks of the OS packages the tool needs, checkable without fetching anything; empty when nothing.

        Each item is a message that starts with its own ``E_SETUP_*`` code. ``install`` and ``update`` raise them before
        anything else, and the orchestrator asks every targeted tool first so that all that is missing is reported at once
        (ADR-0210). Only a tool this host can install is asked.
        """
        return []

    def lock_keys(self) -> list[str]:
        """The lock's artifact keys this host installs the tool from (lock-managed tools)."""
        raise NotImplementedError

    def _lock(self) -> SetupLockSource:
        if self._lock_source is None:
            msg = f"{self.tool} reads the setup lock but was given none"
            raise RuntimeError(msg)
        return self._lock_source

    def pinned_records(self) -> list[ArtifactRecord] | None:
        """The lock's artifacts for this host, or None when the tool cannot be installed here or is not pinned.

        ``list`` and ``--dry-run`` report this; ``install`` and ``update`` ask the lock
        for the same keys and fail with ``E_SETUP_NOT_PINNED`` when it has none.
        """
        if not self.pin_managed or self.unavailable_reason() is not None:
            return None
        records = []
        for key in self.lock_keys():
            artifact = self._lock().find(self.tool, key)
            if artifact is None:
                return None
            records.append(record_of(key, artifact))
        return records

    def pinned_view(self) -> list[ArtifactRecord] | RequirementsPin | None:
        """What ``list`` and ``--dry-run`` report as pinned: the lock's artifacts unless the tool says otherwise."""
        return self.pinned_records()

    def not_pinned_message(self) -> str:
        """The ``E_SETUP_NOT_PINNED`` text for this tool."""
        return self._lock().not_pinned_message(self.tool, ", ".join(self.lock_keys()))

    def plan_step(self, action: SetupAction, *, source: str, describe: Callable[[Any], str]) -> PlannedStep:
        """A dry-run step: why the tool cannot be installed, that it is not pinned, or what the pin installs.

        Never fails, so ``--all`` keeps every other tool's plan (design ch.11「出力」).
        """
        if (reason := self.unavailable_reason()) is not None:
            return PlannedStep(tool=self.tool, action=action, summary=f"Cannot be installed on this host: {reason}", source=source, pin_managed=True)
        pinned = self.pinned_view()
        if pinned is None:
            return PlannedStep(tool=self.tool, action=action, summary=f"Not pinned: {self.not_pinned_message()}", source=source, pin_managed=True)
        return PlannedStep(tool=self.tool, action=action, summary=describe(pinned), source=source, pinned=pinned, pin_managed=True)

    def _require_os_packages(self) -> None:
        if (error := os_packages_error(self.os_requirement_problems())) is not None:
            raise error

    def install(self, *, tools_root: Path, config_path: Path) -> ExecutionResult:
        """Perform installation and return execution result."""
        if (reason := self.unavailable_reason()) is not None:
            raise RuntimeError(reason)
        self._require_os_packages()
        return self._install_or_update(action="install", tools_root=tools_root, config_path=config_path)

    def update(self, *, tools_root: Path, config_path: Path) -> ExecutionResult:
        """Perform update and return execution result."""
        if (reason := self.unavailable_reason()) is not None:
            raise RuntimeError(reason)
        self._require_os_packages()
        return self._install_or_update(action="update", tools_root=tools_root, config_path=config_path)

    @abstractmethod
    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        """Fetch the newest release into a new versioned directory and record the tool path.

        Every tool installs and updates the same way, so both entry points land here and
        ``action`` only labels the resulting :class:`ExecutionResult` and progress logs.
        """


@contextmanager
def setup_logging_context(*, verbose_setup_logs: bool) -> Iterator[None]:
    """Temporarily enable/disable verbose setup logging for handlers."""
    token = _VERBOSE_SETUP_LOGS.set(verbose_setup_logs)
    try:
        yield
    finally:
        _VERBOSE_SETUP_LOGS.reset(token)


def is_verbose_setup_logs() -> bool:
    """Return whether verbose setup logging is enabled for current context."""
    return _VERBOSE_SETUP_LOGS.get()


def emit_setup_log(tool: ToolName, message: str) -> None:
    """Emit setup progress log when verbose mode is enabled."""
    if not is_verbose_setup_logs():
        return
    print(f"[setup-tools] {tool}: {message}", file=sys.stderr, flush=True)


def emit_setup_warning(tool: ToolName, message: str) -> None:
    """Emit warning log regardless of verbose mode."""
    print(f"[setup-tools] {tool}: warning: {message}", file=sys.stderr, flush=True)


def emit_setup_info(tool: ToolName, message: str) -> None:
    """Emit informational log regardless of verbose mode."""
    print(f"[setup-tools] {tool}: {message}", file=sys.stderr, flush=True)


def collect_and_maybe_stream_output(*, tool: ToolName, stage: str, lines: Iterable[str]) -> list[str]:
    """Collect subprocess output lines and stream them only in verbose mode."""
    captured: list[str] = []
    for raw_line in lines:
        line = raw_line.rstrip()
        captured.append(line)
        if is_verbose_setup_logs():
            print(f"[setup-tools] {tool} {stage}: {line}", file=sys.stderr, flush=True)
    return captured


#: What Windows reports as the exit code of a process that could not start because a DLL it imports was not found (``STATUS_DLL_NOT_FOUND``,
#: ``0xC0000135``); it names no DLL and prints nothing. Python reads the DWORD unsigned (ADR-0210).
_WINDOWS_DLL_NOT_FOUND = 0xC0000135
_DLL_NOT_FOUND_HINT = (
    "a DLL the tool needs was not found (exit code 0xC0000135); if it is vcruntime140.dll, "
    "install the Microsoft Visual C++ Redistributable 2015-2022 (x64)"
)


def run_setup_step(command: Sequence[str], *, tool: ToolName, stage: str, failure_message: str) -> None:
    """Run one setup subprocess, streaming its output and raising on a non-zero exit.

    ``failure_message`` is prefixed to the tool's own diagnostics so each handler keeps
    its specific ``E_SETUP_*`` wording.
    """
    completed = subprocess.run(  # noqa: S603 -- argv list, shell=False
        list(command),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    collect_and_maybe_stream_output(
        tool=tool,
        stage=stage,
        lines=((completed.stdout or "") + "\n" + (completed.stderr or "")).splitlines(),
    )
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip() or (completed.stdout or "").strip()
        if not detail:
            detail = _DLL_NOT_FOUND_HINT if completed.returncode & 0xFFFFFFFF == _WINDOWS_DLL_NOT_FOUND else "unknown error"
        msg = f"{failure_message}: {detail}"
        raise RuntimeError(msg)
