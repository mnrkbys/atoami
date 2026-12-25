# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""speakeasy setup handler.

The venv is made to match ``config/speakeasy-requirements.txt`` in two steps (docs/design/
11-entrypoints.md「speakeasyの導入」, ADR-0200): every wheel with ``uv pip sync --require-hashes
--only-binary :all:``, then the packages allowed a source distribution (``lznt1``) built from
that distribution, hash-checked, without build isolation and in a new empty uv cache. Nothing is
resolved at install time. The venv is checked against the file with ``uv pip freeze`` at the end.
"""

from __future__ import annotations

import platform
import sys
import tempfile
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from packaging.markers import InvalidMarker, Marker, UndefinedComparison, UndefinedEnvironmentName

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
from atoami.tool_setup.requirements import (
    Requirement,
    RequirementsFile,
    check_sdist_packages,
    normalized_name,
    render_requirements,
)
from atoami.tool_setup.uv import (
    build_from_source,
    check_venv,
    create_venv,
    find_uv,
    installed_packages,
    marker_environment,
    remove_venv_without_python,
    sync_venv,
)

if TYPE_CHECKING:
    from atoami.tool_setup.requirements import RequirementsPin, RequirementsSource
    from atoami.tool_setup.settings import SetupToolsSettings


def _applies(requirement: Requirement, environment: dict[str, str]) -> bool:
    """Whether the requirement's environment marker holds in ``environment``, the variables of the venv's own interpreter."""
    if not requirement.marker:
        return True
    try:
        return Marker(requirement.marker).evaluate({**environment, "extra": ""})
    except (InvalidMarker, UndefinedComparison, UndefinedEnvironmentName):
        return False


def host_platform() -> str:
    """The platform this command runs on, as ``uv`` names the platforms the pin covers (anything else is returned as ``<system>-<machine>``)."""
    machine = platform.machine().lower()
    if sys.platform == "win32":
        return "x86_64-pc-windows-msvc" if machine in {"amd64", "x86_64"} else f"windows-{machine}"
    if sys.platform.startswith("linux"):
        return {"x86_64": "x86_64-unknown-linux-gnu", "aarch64": "aarch64-unknown-linux-gnu", "arm64": "aarch64-unknown-linux-gnu"}.get(
            machine, f"linux-{machine}"
        )
    return f"{sys.platform}-{machine}"


def mismatch_with_file(installed: list[str], file: RequirementsFile, environment: dict[str, str]) -> list[str]:
    """What differs between the venv's packages (``name==version``) and the file for this environment; empty when they are the same."""
    expected = {(normalized_name(item.name), item.version) for item in file.requirements if _applies(item, environment)}
    actual = {(normalized_name(name), version) for name, _, version in (entry.partition("==") for entry in installed)}
    return [f"missing {name}=={version}" for name, version in sorted(expected - actual)] + [
        f"unexpected {name}=={version}" for name, version in sorted(actual - expected)
    ]


class SpeakeasySetupHandler(ToolSetupHandler):
    """Install speakeasy from its requirements file."""

    pin_managed = True

    def __init__(self, settings: SetupToolsSettings, requirements: RequirementsSource) -> None:
        super().__init__(settings)
        self._requirements = requirements

    @property
    def tool(self) -> ToolName:
        return "speakeasy"

    def pinned_view(self) -> RequirementsPin | None:
        file = self._requirements.load()
        return None if file is None else file.as_pin()

    def not_pinned_message(self) -> str:
        return self._requirements.not_pinned_message()

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Refresh"

        def describe(pin: RequirementsPin) -> str:
            return (
                f"{verb} {', '.join(pin.packages)} into the venv with uv, from {pin.requirements} (SHA-256 {pin.sha256[:12]}), "
                "checking every hash and building only the reviewed source distributions."
            )

        return self.plan_step(action, source=", ".join(self._settings.speakeasy.requirement_specs()), describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("speakeasy", f"{action}: starting")
        # Every check comes before the venv is touched: with no uv or no usable requirements file there is nothing to undo.
        uv = find_uv()
        requirements = self._requirements.require()
        host = host_platform()
        if host in requirements.unsupported_environments:
            msg = (
                f"E_SETUP_UNSUPPORTED_PLATFORM: speakeasy cannot be installed on {host}: {requirements.path} says a package of it has no wheel "
                "there (Unicorn's, for Linux aarch64)"
            )
            raise RuntimeError(msg)
        wheels, built = check_sdist_packages(requirements, self._settings.speakeasy.sdist_packages)
        install_root = tools_root / "speakeasy"
        venv_dir = install_root / "venv"

        with recoverable_in_place(venv_dir) as publication:
            install_root.mkdir(parents=True, exist_ok=True)
            emit_setup_log("speakeasy", f"{action}: ensuring venv at {venv_dir}")
            self._ensure_venv(uv, venv_dir)
            venv_python = self._venv_python(venv_dir)
            emit_setup_log("speakeasy", f"{action}: installing the wheels from {requirements.path}")
            sync_venv(uv, venv_python, render_requirements(wheels).encode("utf-8"), source=requirements.path, tool="speakeasy")
            if built:
                emit_setup_log("speakeasy", f"{action}: building {', '.join(item.name for item in built)} from source")
                # A new empty cache each time: uv may reuse a wheel it built from the same sdist in another build environment.
                with tempfile.TemporaryDirectory(prefix="atoami-speakeasy-build-") as cache_dir:
                    build_from_source(
                        uv,
                        venv_python,
                        render_requirements(built).encode("utf-8"),
                        names=[item.name for item in built],
                        cache_dir=Path(cache_dir),
                        source=requirements.path,
                        tool="speakeasy",
                    )
            installed = installed_packages(uv, venv_python, tool="speakeasy")
            check_venv(uv, venv_python, tool="speakeasy")
            if differences := mismatch_with_file(installed, requirements, marker_environment(venv_python, tool="speakeasy")):
                msg = f"E_SETUP_INSTALL_FAILED: speakeasy: the venv does not match {requirements.path}: {'; '.join(differences)}"
                raise RuntimeError(msg)
            emit_setup_log("speakeasy", f"{action}: resolving entrypoint")
            entrypoint = self._resolve_entrypoint(venv_dir)
            publication.commit = partial(save_tool_path, config_path, "speakeasy", entrypoint)

        emit_setup_log("speakeasy", f"{action}: complete")

        return ExecutionResult(
            tool="speakeasy",
            action=action,
            status="success",
            installed_path=entrypoint.as_posix(),
            details=f"packages={','.join(installed)}; built_from_source={','.join(item.name for item in built) or 'none'}",
            sources={"requirements": requirements.path.as_posix(), "requirements_sha256": requirements.sha256, "uv": uv},
        )

    @staticmethod
    def _ensure_venv(uv: str, venv_dir: Path) -> None:
        remove_venv_without_python(venv_dir, tool="speakeasy")
        if SpeakeasySetupHandler._venv_python(venv_dir).exists():
            return
        create_venv(uv, venv_dir, tool="speakeasy")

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
        for candidate in (venv_dir / "Scripts" / "speakeasy.exe", venv_dir / "bin" / "speakeasy"):
            if candidate.is_file():
                return candidate
        msg = f"E_SETUP_INSTALL_FAILED: speakeasy entrypoint not found under {venv_dir}"
        raise RuntimeError(msg)
