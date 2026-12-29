# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Setup of a tool released as an archive that holds its executable (under ``<archive name>/`` or at the root): pstrings, ripgrep and YARA-X."""

from __future__ import annotations

import shutil
import tempfile
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from atoami.config import save_tool_path
from atoami.tool_setup._download import download_verified, extract_tar_checked, extract_zip_checked
from atoami.tool_setup._platform import SetupTarget, lock_key, prepare_linux_executable, setup_target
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
    from atoami.tool_setup.lock import ArtifactRecord, SetupLockSource
    from atoami.tool_setup.settings import SetupToolsSettings

_ARCHIVE_SUFFIXES = (".zip", ".tar.gz")


class ArchiveToolSetupHandler(ToolSetupHandler):
    """Install an archive tool from the lock: only its executable is placed, directly under ``<tool>/<version>/``."""

    pin_managed = True

    #: The tool's name in the lock and in ``tools.yaml``, and its executable's file name without ``.exe``.
    name: ToolName
    executable: str
    #: Whether the archive holds the executable under a directory named for the archive (pstrings, ripgrep) or at its root.
    executable_in_archive_dir: bool = True
    #: Linux architectures upstream publishes no build for (``E_SETUP_NOT_IMPLEMENTED``), though the host is otherwise supported.
    unsupported_linux_architectures: frozenset[str] = frozenset()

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
        return self.name

    def _archived_name(self, archive_root: str, executable_name: str) -> str:
        """The executable's file name inside the archive."""
        del archive_root
        return executable_name

    def _release_url(self) -> str:
        """Where ``pin`` finds the tool's releases; shown by ``list`` and ``--dry-run``."""
        raise NotImplementedError

    def _target(self) -> SetupTarget:
        """What the tool is installed for here, refusing a host no build of it runs on."""
        target = setup_target(self.name, platform=self._platform, machine=self._machine)
        if target.os == "linux" and target.architecture in self.unsupported_linux_architectures:
            msg = f"E_SETUP_NOT_IMPLEMENTED: {self.name} has no build for Linux {target.architecture}; upstream does not publish one"
            raise RuntimeError(msg)
        return target

    def unavailable_reason(self) -> str | None:
        """Windows, or Linux on an architecture the tool publishes a build for (11.1「実行環境に応じた取得物」)."""
        try:
            self._target()
        except RuntimeError as exc:
            return str(exc)
        return None

    def lock_keys(self) -> list[str]:
        return [lock_key(self._target())]

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Update to"

        def describe(records: list[ArtifactRecord]) -> str:
            record = records[0]
            assert record.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            return (
                f"{verb} {self.name} {record.version} ({record.name}) from the lock, verify SHA-256 {record.sha256[:12]}, "
                f"and prepare a versioned installation directory. {REMOVAL_NOTICE}"
            )

        return self.plan_step(action, source=self._release_url(), describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log(self.name, f"{action}: starting")
        # Decided before the lock is read, so a host no build runs on is refused first.
        target = self._target()
        key = lock_key(target)
        artifact = self._lock().require(self.name, key)
        version = str(artifact.version)
        asset_name = PurePosixPath(urlparse(artifact.url).path).name
        executable_name = f"{self.executable}.exe" if target.os == "windows" else self.executable

        # The archive holds `<archive name>/<executable>[.exe]`; only the executable is installed, directly under the version.
        archive_root = next((asset_name.removesuffix(suffix) for suffix in _ARCHIVE_SUFFIXES if asset_name.endswith(suffix)), None)
        if archive_root is None:
            msg = f"E_SETUP_INSTALL_FAILED: {self.name} archive {asset_name!r} is neither a .zip nor a .tar.gz"
            raise RuntimeError(msg)

        target_dir = tools_root / self.name / version
        executable_path = target_dir / executable_name

        with (
            removing_older_versions(self.name, config_path, target_dir),
            staged_publication(target_dir) as publication,
            tempfile.TemporaryDirectory(prefix=f"atoami-{self.name}-") as temp_dir_raw,
        ):
            work_dir = Path(temp_dir_raw)
            archive_path = work_dir / asset_name
            emit_setup_log(self.name, f"{action}: downloading {artifact.url}")
            # A failed or mismatching download never reaches publication, so the version
            # already installed at target_dir is not replaced by a bad file.
            assert artifact.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            download_verified(artifact.url, archive_path, expected_sha256=artifact.sha256, tool=self.name)
            emit_setup_log(self.name, f"{action}: extracting {archive_path.name}")
            unpacked = work_dir / "unpacked"
            if asset_name.endswith(".zip"):
                extract_zip_checked(archive_path, unpacked)
            else:
                extract_tar_checked(archive_path, unpacked)

            member = self._archived_name(archive_root, executable_name)
            expected = f"{archive_root}/{member}" if self.executable_in_archive_dir else member
            extracted = unpacked / expected
            if not extracted.is_file():
                msg = f"E_SETUP_INSTALL_FAILED: {self.name} executable not found in {asset_name}; expected={expected}"
                raise RuntimeError(msg)
            staged_executable = publication.path / executable_name
            shutil.move(extracted, staged_executable)
            if target.os == "linux":
                self._check_linux_executable(staged_executable)
            publication.commit = partial(save_tool_path, config_path, self.name, executable_path)
            emit_setup_log(self.name, f"{action}: publishing to {target_dir}")

        emit_setup_log(self.name, f"{action}: complete")

        return ExecutionResult(
            tool=self.name,
            action=action,
            status="success",
            installed_path=executable_path.as_posix(),
            details=f"version={version}",
            artifacts=[record_of(key, artifact)],
        )

    def _check_linux_executable(self, path: Path) -> None:
        """Make it executable, and start it: a glibc older than a gnu build needs fails here (ADR-0029)."""
        prepare_linux_executable(path, tool=self.name)
        run_setup_step(
            [str(path), "--version"],
            tool=self.name,
            stage="version",
            failure_message=f"E_SETUP_INSTALL_FAILED: {self.name} did not start",
        )
