# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Volatility 3 setup handler.

The venv is made to match ``config/volatility3-requirements.txt`` with ``uv pip sync
--require-hashes --only-binary :all:`` (docs/design/11-entrypoints.md「Volatility 3の導入」,
ADR-0045). Nothing is resolved at install time: ``setup-tools pin --tool volatility3`` decided
the versions and recorded the wheel hashes.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from atoami.config import save_tool_path
from atoami.tool_setup._publish import recoverable_in_place
from atoami.tool_setup.base import (
    ExecutionResult,
    PlannedStep,
    SetupAction,
    ToolName,
    ToolSetupHandler,
    emit_setup_log,
)
from atoami.tool_setup.uv import create_venv, find_uv, installed_packages, remove_venv_without_python, sync_venv

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.tool_setup.requirements import RequirementsPin, RequirementsSource
    from atoami.tool_setup.settings import SetupToolsSettings


class Volatility3SetupHandler(ToolSetupHandler):
    """Install Volatility 3 from its requirements file."""

    pin_managed = True

    def __init__(self, settings: SetupToolsSettings, requirements: RequirementsSource) -> None:
        super().__init__(settings)
        self._requirements = requirements

    @property
    def tool(self) -> ToolName:
        return "volatility3"

    def pinned_view(self) -> RequirementsPin | None:
        file = self._requirements.load()
        return None if file is None else file.as_pin()

    def not_pinned_message(self) -> str:
        return self._requirements.not_pinned_message()

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Refresh"

        def describe(pin: RequirementsPin) -> str:
            return (
                f"{verb} {', '.join(pin.packages)} into the venv with uv, from {pin.requirements} "
                f"(SHA-256 {pin.sha256[:12]}), checking every wheel's hash."
            )

        return self.plan_step(action, source=", ".join(self._settings.volatility3.requirement_specs()), describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("volatility3", f"{action}: starting")
        # Both checks come before the venv is touched: with no uv or no usable requirements file there is nothing to undo.
        uv = find_uv()
        requirements = self._requirements.require()
        install_root = tools_root / "volatility3"
        venv_dir = install_root / "venv"

        # A venv records its own absolute path in pyvenv.cfg and its scripts, so it cannot be
        # built elsewhere and moved into place. The existing venv is copied aside instead and
        # restored to this same path if any step fails (docs/design/11-entrypoints.md「配置とバージョン」).
        with recoverable_in_place(venv_dir) as publication:
            install_root.mkdir(parents=True, exist_ok=True)
            emit_setup_log("volatility3", f"{action}: ensuring venv at {venv_dir}")
            self._ensure_venv(uv, venv_dir)
            emit_setup_log("volatility3", f"{action}: syncing the venv to {requirements.path}")
            venv_python = self._venv_python(venv_dir)
            sync_venv(uv, venv_python, requirements.raw, source=requirements.path)
            installed = installed_packages(uv, venv_python)
            emit_setup_log("volatility3", f"{action}: resolving entrypoint")
            entrypoint = self._resolve_entrypoint(venv_dir)
            publication.commit = partial(save_tool_path, config_path, "volatility3", entrypoint)

        emit_setup_log("volatility3", f"{action}: complete")

        return ExecutionResult(
            tool="volatility3",
            action=action,
            status="success",
            installed_path=entrypoint.as_posix(),
            details=f"packages={','.join(installed)}; linux_symbols=deferred:{self._settings.volatility3.linux_symbols_url}",
            sources={"requirements": requirements.path.as_posix(), "requirements_sha256": requirements.sha256, "uv": uv},
        )

    @staticmethod
    def _ensure_venv(uv: str, venv_dir: Path) -> None:
        remove_venv_without_python(venv_dir)
        if Volatility3SetupHandler._venv_python(venv_dir).exists():
            return
        create_venv(uv, venv_dir)

    @staticmethod
    def _venv_python(venv_dir: Path) -> Path:
        windows_python = venv_dir / "Scripts" / "python.exe"
        if windows_python.exists():
            return windows_python
        posix_python = venv_dir / "bin" / "python"
        if posix_python.exists():
            return posix_python
        return windows_python

    @staticmethod
    def _resolve_entrypoint(venv_dir: Path) -> Path:
        candidates = [
            venv_dir / "Scripts" / "vol.exe",
            venv_dir / "Scripts" / "vol.py",
            venv_dir / "Scripts" / "vol",
            venv_dir / "bin" / "vol",
            venv_dir / "bin" / "vol.py",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        msg = f"E_SETUP_INSTALL_FAILED: volatility3 entrypoint not found under {venv_dir}"
        raise RuntimeError(msg)
