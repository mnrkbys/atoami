# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Hayabusa setup handler."""

from __future__ import annotations

import tempfile
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from atoami.config import save_tool_path
from atoami.runners.evtx.hayabusa import PROFILE_NAME, PROFILE_YAML, read_rules_commit
from atoami.tool_setup._download import download_verified, extract_zip
from atoami.tool_setup._platform import (
    lock_key,
    prepare_linux_executable,
    setup_target,
    unsupported_host_reason,
)
from atoami.tool_setup._prune import REMOVAL_NOTICE, removing_older_versions
from atoami.tool_setup._publish import staged_publication
from atoami.tool_setup.base import (
    ExecutionResult,
    PlannedStep,
    SetupAction,
    ToolName,
    ToolSetupHandler,
    emit_setup_log,
    emit_setup_warning,
    run_setup_step,
)
from atoami.tool_setup.lock import record_of

if TYPE_CHECKING:
    from atoami.tool_setup.lock import ArtifactRecord, SetupLockSource
    from atoami.tool_setup.settings import SetupToolsSettings


class HayabusaSetupHandler(ToolSetupHandler):
    """Install Hayabusa from the lock."""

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
        return "hayabusa"

    def unavailable_reason(self) -> str | None:
        """Windows, or Linux on an architecture hayabusa publishes a build for (11.1「実行環境に応じた取得物」)."""
        return unsupported_host_reason("hayabusa", platform=self._platform, machine=self._machine)

    def lock_keys(self) -> list[str]:
        return [lock_key(setup_target("hayabusa", platform=self._platform, machine=self._machine))]

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Update to"

        def describe(records: list[ArtifactRecord]) -> str:
            record = records[0]
            assert record.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            return (
                f"{verb} Hayabusa {record.version} ({record.name}) from the lock, verify SHA-256 {record.sha256[:12]}, "
                f"add the {PROFILE_NAME} output profile and prepare a versioned installation directory. {REMOVAL_NOTICE}"
            )

        return self.plan_step(action, source=self._settings.hayabusa.release_url, describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("hayabusa", f"{action}: starting")
        # Decided before the lock is read, so a host no build runs on is refused first.
        target = setup_target("hayabusa", platform=self._platform, machine=self._machine)
        key = lock_key(target)
        artifact = self._lock().require("hayabusa", key)
        version = str(artifact.version)
        asset_name = PurePosixPath(urlparse(artifact.url).path).name

        target_dir = tools_root / "hayabusa" / version

        with (
            removing_older_versions("hayabusa", config_path, target_dir),
            staged_publication(target_dir) as publication,
            tempfile.TemporaryDirectory(prefix="atoami-hayabusa-") as temp_dir_raw,
        ):
            staging = publication.path
            archive_path = Path(temp_dir_raw) / asset_name
            emit_setup_log("hayabusa", f"{action}: downloading {artifact.url}")
            assert artifact.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            download_verified(artifact.url, archive_path, expected_sha256=artifact.sha256, tool="hayabusa")
            emit_setup_log("hayabusa", f"{action}: extracting {archive_path.name}")
            extract_zip(archive_path, staging)

            # Validated inside the block, so a bad archive raises before the staging
            # tree is published and the previously installed version survives.
            emit_setup_log("hayabusa", f"{action}: validating extracted executable")
            if target.os == "linux":
                staged_executable = self._find_linux_executable(staging, asset_name=asset_name)
                # update-rules below is the start-up check: a glibc older than the gnu
                # build needs fails here, before publication (ADR-0029).
                prepare_linux_executable(staged_executable, tool="hayabusa")
            else:
                staged_executable = self._find_hayabusa_executable(staging, asset_name=asset_name)
            self._add_output_profile(staged_executable.parent / "config" / "profiles.yaml")

            # update-rules writes the rule set beside the executable, so it runs against
            # the staging tree: the rules are published with the version they belong to,
            # and a failed fetch is still recoverable (11.1節「冪等性と安全性」).
            emit_setup_log("hayabusa", f"{action}: running update-rules")
            update_rules_result = self._run_update_rules(staged_executable)
            rules_commit = read_rules_commit(staged_executable.parent / "rules")
            if rules_commit is None:
                emit_setup_warning("hayabusa", "could not read the commit update-rules installed; rules_commit is not recorded")

            installed_executable = target_dir / staged_executable.relative_to(staging)
            publication.commit = partial(save_tool_path, config_path, "hayabusa", installed_executable)
            emit_setup_log("hayabusa", f"{action}: publishing to {target_dir}")

        emit_setup_log("hayabusa", f"{action}: complete")

        details = f"version={version}; update-rules={update_rules_result}"
        if rules_commit is not None:
            details += f"; rules_commit={rules_commit}"
        return ExecutionResult(
            tool="hayabusa",
            action=action,
            status="success",
            installed_path=installed_executable.as_posix(),
            details=details,
            artifacts=[record_of(key, artifact)],
        )

    @staticmethod
    def _find_linux_executable(search_root: Path, *, asset_name: str) -> Path:
        """The binary named after the zip, as the Windows one is (without ``.exe``)."""
        expected_name = Path(asset_name).stem
        candidates = sorted(path for path in search_root.rglob(expected_name) if path.is_file())
        if not candidates:
            msg = f"E_SETUP_INSTALL_FAILED: hayabusa executable not found in {search_root}; expected={expected_name}"
            raise RuntimeError(msg)
        return candidates[0]

    @staticmethod
    def _find_hayabusa_executable(search_root: Path, *, asset_name: str) -> Path:
        expected_name = f"{Path(asset_name).stem}.exe".lower()

        # Primary target: exe name mirrors selected Windows zip name.
        exact_candidates = sorted(path for path in search_root.rglob("*.exe") if path.name.lower() == expected_name)
        if exact_candidates:
            return exact_candidates[0]

        # Fallback target: hayabusa-<version>-win-<arch>.exe style names.
        pattern_candidates = sorted(
            path for path in search_root.rglob("*.exe") if path.name.lower().startswith("hayabusa-") and "-win-" in path.name.lower()
        )
        if pattern_candidates:
            return pattern_candidates[0]

        observed = sorted(path.name for path in search_root.rglob("*.exe"))
        observed_sample = ", ".join(observed[:5]) if observed else "none"
        msg = f"E_SETUP_INSTALL_FAILED: hayabusa executable not found in {search_root}; expected={expected_name}; observed_exe={observed_sample}"
        raise RuntimeError(msg)

    @staticmethod
    def _add_output_profile(profiles: Path) -> None:
        """Append the profile ``HayabusaRunner`` names to the distributed profiles, in the file's own line ends (ADR-0268).

        ``profiles`` is in the staging tree of a fresh extraction, so it is added exactly once however often this runs.
        """
        if not profiles.is_file():
            msg = f"E_SETUP_INSTALL_FAILED: hayabusa has no config/profiles.yaml to add the output profile to: {profiles}"
            raise RuntimeError(msg)
        content = profiles.read_bytes()
        newline = b"\r\n" if b"\r\n" in content else b"\n"
        if not content.endswith(b"\n"):
            content += newline
        profiles.write_bytes(content + newline + PROFILE_YAML.encode("utf-8").replace(b"\n", newline))

    @staticmethod
    def _run_update_rules(executable: Path) -> str:
        run_setup_step(
            [str(executable), "update-rules"],
            tool="hayabusa",
            stage="update-rules",
            failure_message="E_SETUP_INSTALL_FAILED: hayabusa update-rules failed",
        )
        return "ok"
