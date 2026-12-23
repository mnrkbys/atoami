# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""evtx_dump setup handler."""

from __future__ import annotations

from functools import partial
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from atoami.config import save_tool_path
from atoami.tool_setup._download import download_verified
from atoami.tool_setup._platform import lock_key, prepare_linux_executable, setup_target, unsupported_host_reason
from atoami.tool_setup._prune import REMOVAL_NOTICE, removing_older_versions
from atoami.tool_setup._publish import staged_publication
from atoami.tool_setup.base import (
    ExecutionResult,
    PlannedStep,
    SetupAction,
    ToolName,
    ToolSetupHandler,
    emit_setup_log,
    run_setup_step,
)
from atoami.tool_setup.lock import record_of

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.tool_setup.lock import ArtifactRecord, SetupLockSource
    from atoami.tool_setup.settings import SetupToolsSettings


class EvtxDumpSetupHandler(ToolSetupHandler):
    """Install evtx_dump from the lock."""

    pin_managed = True

    def __init__(
        self,
        settings: SetupToolsSettings,
        lock_source: SetupLockSource,
        *,
        platform: str | None = None,
        machine: str | None = None,
    ) -> None:
        super().__init__(settings, lock_source)
        #: ``sys.platform`` and ``platform.machine()`` of the host being set up; parameters
        #: so every platform's selection can be exercised on any host (docs/design/14 STL-020).
        self._platform = platform
        self._machine = machine

    @property
    def tool(self) -> ToolName:
        return "evtx_dump"

    def unavailable_reason(self) -> str | None:
        """Windows, or Linux on an architecture evtx_dump publishes a build for (11.1「実行環境に応じた取得物」)."""
        return unsupported_host_reason("evtx_dump", platform=self._platform, machine=self._machine)

    def lock_keys(self) -> list[str]:
        return [lock_key(setup_target("evtx_dump", platform=self._platform, machine=self._machine))]

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Update to"

        def describe(records: list[ArtifactRecord]) -> str:
            record = records[0]
            assert record.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            return (
                f"{verb} evtx_dump {record.version} ({record.name}) from the lock, verify SHA-256 {record.sha256[:12]}, "
                f"and prepare a versioned installation directory. {REMOVAL_NOTICE}"
            )

        return self.plan_step(action, source=self._settings.evtx_dump.release_url, describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("evtx_dump", f"{action}: starting")
        # Decided before the lock is read, so a host no build runs on is refused first.
        target = setup_target("evtx_dump", platform=self._platform, machine=self._machine)
        key = lock_key(target)
        artifact = self._lock().require("evtx_dump", key)
        version = str(artifact.version)
        asset_name = PurePosixPath(urlparse(artifact.url).path).name

        # Named after the tool, like every other versioned installation
        # (docs/design/11-entrypoints.md「配置とバージョン」).
        target_dir = tools_root / "evtx_dump" / version

        executable_path = target_dir / asset_name

        with removing_older_versions("evtx_dump", config_path, target_dir), staged_publication(target_dir) as publication:
            emit_setup_log("evtx_dump", f"{action}: downloading {artifact.url}")
            # A failed or mismatching download stays in the staging tree, so the version
            # already installed at target_dir is not replaced by a bad file.
            assert artifact.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            download_verified(artifact.url, publication.path / asset_name, expected_sha256=artifact.sha256, tool="evtx_dump")
            if target.os == "linux":
                self._check_linux_executable(publication.path / asset_name)
            publication.commit = partial(save_tool_path, config_path, "evtx_dump", executable_path)
            emit_setup_log("evtx_dump", f"{action}: publishing to {target_dir}")

        emit_setup_log("evtx_dump", f"{action}: complete")

        return ExecutionResult(
            tool="evtx_dump",
            action=action,
            status="success",
            installed_path=executable_path.as_posix(),
            details=f"version={version}",
            artifacts=[record_of(key, artifact)],
        )

    @staticmethod
    def _check_linux_executable(path: Path) -> None:
        """Make it executable, and start it: a glibc older than the gnu build needs fails here (ADR-0029)."""
        prepare_linux_executable(path, tool="evtx_dump")
        run_setup_step(
            [str(path), "--version"],
            tool="evtx_dump",
            stage="version",
            failure_message="E_SETUP_INSTALL_FAILED: evtx_dump did not start",
        )
