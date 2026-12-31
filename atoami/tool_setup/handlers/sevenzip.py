# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""7-Zip setup handler (docs/design/11-entrypoints.md「7-Zipの導入」, ADR-0224).

Linux unpacks the official tar.xz and installs ``7zz``. Windows installs ``7z.exe`` with ``7z.dll`` (``7za.exe`` cannot read RAR),
taken out of the official MSI by an administrative unpack (``msiexec /a``), which installs nothing and needs no privileges.
7-Zip is neither bundled with nor linked into this package; it is only started as a process.
"""

from __future__ import annotations

import platform as host_platform
import shutil
import subprocess
import tempfile
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

from atoami.config import save_tool_path
from atoami.tool_setup._download import download_verified, extract_tar_checked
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

_LICENSE = "License.txt"
#: The installed files of each platform, the first one being the executable ``tools.sevenzip`` records.
_FILES = {"linux": ("7zz", _LICENSE), "windows": ("7z.exe", "7z.dll", _LICENSE)}
#: A format the full build lists and ``7za`` does not: an install without it could not read RAR.
_REQUIRED_FORMAT = "Rar5"
_START_TIMEOUT_SECONDS = 60
_MAX_OUTPUT_CHARS = 500


def unpack_msi(msi: Path, unpacked: Path, names: tuple[str, ...], *, tool: ToolName) -> dict[str, Path]:
    """Unpack 7-Zip's MSI into ``unpacked`` without installing it, and find ``names`` in it (a missing one is not a file)."""
    run_setup_step(
        ["msiexec", "/a", str(msi), "/qn", f"TARGETDIR={unpacked}"],
        tool=tool,
        stage="unpack",
        failure_message=f"E_SETUP_INSTALL_FAILED: {tool} {msi.name} could not be unpacked with msiexec",
    )
    # The MSI lays its files out under its own directory names (Files/7-Zip/), so each is looked up by name.
    return {name: next(iter(sorted(unpacked.rglob(name))), unpacked / name) for name in names}


#: The files of a Windows install, shared with the handler that unpacks another installer with them.
WINDOWS_FILES: Final = ("7z.exe", "7z.dll", _LICENSE)


class SevenZipSetupHandler(ToolSetupHandler):
    """Install 7-Zip from the lock; the MCP ``sevenzip.list`` and ``sevenzip.extract`` need it, ``run`` does not."""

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
        #: ``sys.platform`` and ``platform.machine()`` of the host being set up; parameters so both flows can be exercised on any host.
        self._platform = platform
        self._machine = machine

    @property
    def tool(self) -> ToolName:
        return "sevenzip"

    def _target(self) -> SetupTarget:
        target = setup_target("sevenzip", platform=self._platform, machine=self._machine)
        # setup_target does not look at the architecture on Windows; this tool is pinned for x64 alone there too.
        architecture = target.architecture
        if target.os == "windows":
            machine = (host_platform.machine() if self._machine is None else self._machine).lower()
            architecture = "x86_64" if machine in {"amd64", "x86_64"} else machine
        if architecture != "x86_64":
            msg = f"E_SETUP_NOT_IMPLEMENTED: sevenzip is set up on Windows x64 and Linux x86_64 only, not {target.os} {architecture}"
            raise RuntimeError(msg)
        return target

    def unavailable_reason(self) -> str | None:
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
            return f"{verb} 7-Zip {record.version} ({record.name}) from the lock, verify SHA-256 {record.sha256[:12]}, and place its command line version. {REMOVAL_NOTICE}"

        return self.plan_step(action, source=self._settings.sevenzip.release_url, describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("sevenzip", f"{action}: starting")
        target = self._target()
        key = lock_key(target)
        artifact = self._lock().require("sevenzip", key)
        version = str(artifact.version)
        asset_name = PurePosixPath(urlparse(artifact.url).path).name
        names = _FILES[target.os]
        target_dir = tools_root / "sevenzip" / version
        executable_path = target_dir / names[0]

        with (
            removing_older_versions("sevenzip", config_path, target_dir),
            staged_publication(target_dir) as publication,
            tempfile.TemporaryDirectory(prefix="atoami-sevenzip-") as temp_dir_raw,
        ):
            work_dir = Path(temp_dir_raw)
            archive_path = work_dir / asset_name
            emit_setup_log("sevenzip", f"{action}: downloading {artifact.url}")
            assert artifact.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            download_verified(artifact.url, archive_path, expected_sha256=artifact.sha256, tool="sevenzip")
            emit_setup_log("sevenzip", f"{action}: extracting {archive_path.name}")
            unpacked = work_dir / "unpacked"
            if target.os == "linux":
                extract_tar_checked(archive_path, unpacked)
                found = {name: unpacked / name for name in names}
            else:
                found = unpack_msi(archive_path, unpacked, names, tool="sevenzip")
            if missing := [name for name, path in found.items() if not path.is_file()]:
                msg = f"E_SETUP_INSTALL_FAILED: sevenzip {', '.join(missing)} not found in {asset_name}"
                raise RuntimeError(msg)
            for name, path in found.items():
                shutil.move(path, publication.path / name)
            if target.os == "linux":
                prepare_linux_executable(publication.path / names[0], tool="sevenzip")
            self._check_formats(publication.path / names[0])
            publication.commit = partial(save_tool_path, config_path, "sevenzip", executable_path)
            emit_setup_log("sevenzip", f"{action}: publishing to {target_dir}")

        emit_setup_log("sevenzip", f"{action}: complete")
        return ExecutionResult(
            tool="sevenzip",
            action=action,
            status="success",
            installed_path=executable_path.as_posix(),
            details=f"version={version}",
            artifacts=[record_of(key, artifact)],
        )

    @staticmethod
    def _check_formats(executable: Path) -> None:
        """``7z i`` starts and lists RAR5: a build that cannot start or cannot read RAR is not published."""
        emit_setup_log("sevenzip", "checking that 7-Zip starts and reads RAR")
        try:
            completed = subprocess.run(  # noqa: S603 -- argv list, shell=False
                [str(executable), "i"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=_START_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            msg = f"E_SETUP_INSTALL_FAILED: sevenzip did not start: {exc}"
            raise RuntimeError(msg) from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[:_MAX_OUTPUT_CHARS] or f"exit code {completed.returncode}"
            msg = f"E_SETUP_INSTALL_FAILED: sevenzip did not start: {detail}"
            raise RuntimeError(msg)
        if _REQUIRED_FORMAT not in completed.stdout.split():
            msg = f"E_SETUP_INSTALL_FAILED: sevenzip does not list the {_REQUIRED_FORMAT} format, so it could not read RAR"
            raise RuntimeError(msg)
