# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Detect It Easy (``diec``) setup handler (docs/design/11-entrypoints.md「Detect It Easyの導入」, ADR-0169).

Windows installs the zip the lock pins, whole, because ``diec.exe`` needs the Qt DLLs and the signature database beside it.
Linux has no self-contained build, so nothing is fetched there and the lock is not read: the handler looks for ``diec`` on
``PATH``, checks that it runs, and records its path. A ``diec`` that is missing or does not run stops the command (ADR-0211); nothing was
placed, so nothing is rolled back, and ``tools.die`` is left as it was.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from atoami.config import save_tool_path
from atoami.tool_setup._download import download_verified, extract_zip_checked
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

_WINDOWS_KEY = "windows-x64"
_EXECUTABLE = "diec"
#: How much of what ``diec --version`` printed a warning shows.
_MAX_OUTPUT_CHARS = 500
_UPSTREAM_RELEASES = "https://github.com/horsicq/DIE-engine/releases"


class DieSetupHandler(ToolSetupHandler):
    """Install Detect It Easy's ``diec`` from the lock on Windows, or find it on ``PATH`` on Linux."""

    pin_managed = True

    def __init__(self, settings: SetupToolsSettings, lock_source: SetupLockSource, *, platform: str | None = None) -> None:
        super().__init__(settings, lock_source)
        #: ``sys.platform`` of the host being set up; a parameter so both hosts' flows can be exercised on any host.
        self._platform = sys.platform if platform is None else platform

    @property
    def tool(self) -> ToolName:
        return "die"

    def unavailable_reason(self) -> str | None:
        """Windows and Linux (any architecture on Linux: nothing is fetched there)."""
        if self._platform in {"win32", "linux"}:
            return None
        return f"E_SETUP_NOT_IMPLEMENTED: die install supports Windows and Linux only, not {self._platform}"

    def lock_keys(self) -> list[str]:
        return [_WINDOWS_KEY]

    def pinned_records(self) -> list[ArtifactRecord] | None:
        """What the lock names for Windows; Linux installs nothing from the lock, so it has no pin."""
        return None if self._platform == "linux" else super().pinned_records()

    def _plan(self, action: SetupAction) -> PlannedStep:
        if self._platform == "linux":
            summary = (
                "Look for diec on PATH, check that `diec --version` runs, and record its absolute path as tools.die; "
                "nothing is downloaded and the lock is not read."
            )
            return PlannedStep(tool="die", action=action, summary=summary, source=_UPSTREAM_RELEASES, pin_managed=True)
        verb = "Install" if action == "install" else "Update to"

        def describe(records: list[ArtifactRecord]) -> str:
            record = records[0]
            assert record.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            return f"{verb} Detect It Easy {record.version} ({record.name}) from the lock, verify SHA-256 {record.sha256[:12]}, and unpack it whole. {REMOVAL_NOTICE}"

        return self.plan_step(action, source=self._settings.die.release_url, describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        if self._platform == "linux":
            return self._find_on_path(action, config_path)
        return self._install_windows(action, tools_root, config_path)

    def _install_windows(self, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("die", f"{action}: starting")
        artifact = self._lock().require("die", _WINDOWS_KEY)
        version = str(artifact.version)
        asset_name = PurePosixPath(urlparse(artifact.url).path).name
        target_dir = tools_root / "die" / version
        executable_path = target_dir / f"{_EXECUTABLE}.exe"

        with (
            removing_older_versions("die", config_path, target_dir),
            staged_publication(target_dir) as publication,
            tempfile.TemporaryDirectory(prefix="atoami-die-") as temp_dir_raw,
        ):
            archive_path = Path(temp_dir_raw) / asset_name
            emit_setup_log("die", f"{action}: downloading {artifact.url}")
            assert artifact.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            download_verified(artifact.url, archive_path, expected_sha256=artifact.sha256, tool="die")
            emit_setup_log("die", f"{action}: extracting {archive_path.name}")
            extract_zip_checked(archive_path, publication.path)
            if not (publication.path / f"{_EXECUTABLE}.exe").is_file():
                msg = f"E_SETUP_INSTALL_FAILED: die {_EXECUTABLE}.exe not found in {asset_name}"
                raise RuntimeError(msg)
            # A missing Qt library or an unusable archive fails here, before publication: the installed version and tools.die stay.
            emit_setup_log("die", f"{action}: checking that diec starts")
            run_setup_step(
                [str(publication.path / f"{_EXECUTABLE}.exe"), "--version"],
                tool="die",
                stage="version",
                failure_message="E_SETUP_INSTALL_FAILED: die did not start",
            )
            publication.commit = partial(save_tool_path, config_path, "die", executable_path)
            emit_setup_log("die", f"{action}: publishing to {target_dir}")

        emit_setup_log("die", f"{action}: complete")
        return ExecutionResult(
            tool="die",
            action=action,
            status="success",
            installed_path=executable_path.as_posix(),
            details=f"version={version}",
            artifacts=[record_of(_WINDOWS_KEY, artifact)],
        )

    def os_requirement_problems(self) -> list[str]:
        """Linux: ``diec`` is on ``PATH`` and runs (ADR-0211); Windows installs it from the lock, so there is nothing to check first."""
        if self._platform != "linux":
            return []
        problem = self._probe()[1]
        return [] if problem is None else [problem]

    def _require_os_packages(self) -> None:
        """Nothing to do first: ``_find_on_path`` runs the one probe ``install`` needs and stops with the same errors (ADR-0211)."""

    @staticmethod
    def _probe() -> tuple[Path | None, str | None, str]:
        """Look for ``diec`` on ``PATH`` and run ``diec --version``: its path, the problem message when it is missing or does not run, and its output."""
        found = shutil.which(_EXECUTABLE)
        if found is None:
            missing = (
                f"E_SETUP_DIE_NOT_FOUND: {_EXECUTABLE} was not found on PATH, so die.scan and die.entropy are not available. "
                f"Install Detect It Easy as an OS package (the deb or rpm of the upstream release, {_UPSTREAM_RELEASES}) "
                "and run `setup-tools install --tool die` again, or write its path to tools.die by hand."
            )
            return None, missing, ""
        path = Path(found).absolute()
        try:
            completed = subprocess.run(  # noqa: S603 -- argv list, shell=False
                [str(path), "--version"], check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
            )
            output = ((completed.stdout or "") + "\n" + (completed.stderr or "")).strip()
            runnable = completed.returncode == 0
        except (OSError, subprocess.SubprocessError) as exc:
            output, runnable = str(exc), False
        if not runnable:
            not_runnable = (
                f"E_SETUP_DIE_NOT_RUNNABLE: {path} did not run (`diec --version`): {output[:_MAX_OUTPUT_CHARS] or 'no output'}. "
                "Detect It Easy needs Qt5 (on Ubuntu, install the package libqt5script5); die.scan and die.entropy are not available until it runs."
            )
            return path, not_runnable, output
        return path, None, output

    def _find_on_path(self, action: SetupAction, config_path: Path) -> ExecutionResult:
        """Linux: record the ``diec`` on ``PATH`` when it runs; otherwise stop with an error and leave ``tools.die`` as it is (ADR-0211)."""
        emit_setup_log("die", f"{action}: looking for {_EXECUTABLE} on PATH")
        path, problem, output = self._probe()
        if problem is not None or path is None:
            raise RuntimeError(problem)
        save_tool_path(config_path, "die", path)
        emit_setup_log("die", f"{action}: complete")
        return ExecutionResult(
            tool="die",
            action=action,
            status="success",
            installed_path=path.as_posix(),
            details=f"found on PATH; {output.splitlines()[0] if output else ''}".strip(),
        )
