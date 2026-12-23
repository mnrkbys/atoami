# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Node.js and CyberChef setup handler (docs/design/11-entrypoints.md「CyberChefの導入」, ADR-0183).

Two things are installed together: the Node.js archive the lock pins (verified by SHA-256), and CyberChef with its packages from the
repository's ``package-lock.json`` (verified by npm against each package's integrity hash). ``tools.node`` and ``tools.cyberchef`` are
recorded in one step after both are in place and the launch check has passed; any failure leaves the existing installation and
records as they were.
"""

from __future__ import annotations

import json
import os
import platform as host_platform
import re
import shutil
import subprocess
import tempfile
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from atoami.config import save_tool_paths
from atoami.runners.files.cyberchef import RUNNER_SCRIPT
from atoami.tool_setup._download import download_verified, extract_tar_checked, extract_zip_checked
from atoami.tool_setup._platform import SetupTarget, lock_key, prepare_linux_executable, setup_target
from atoami.tool_setup._prune import REMOVAL_NOTICE, removing_older_versions
from atoami.tool_setup._publish import staged_publications
from atoami.tool_setup.base import (
    ExecutionResult,
    PlannedStep,
    SetupAction,
    ToolName,
    ToolSetupHandler,
    emit_setup_log,
    library_loadable,
)
from atoami.tool_setup.lock import is_plain_name, record_of

if TYPE_CHECKING:
    from atoami.tool_setup.lock import ArtifactRecord, SetupLockSource
    from atoami.tool_setup.settings import SetupToolsSettings

#: The directory of ``package.json`` and ``package-lock.json`` that fix CyberChef and its packages (a repository path, like the lock's).
DEFAULT_PACKAGE_DIR = Path("config/cyberchef")

#: The one local rewrite cyberchef's own install script makes that its Node API needs: ``.mjs`` on ``crypto-api``'s relative imports.
#: The script's other half (``fixSnackBarMarkup.mjs``) is for the browser, and ``npx grunt`` itself would fetch a package outside the lock.
_CRYPTO_API_FIX = Path("node_modules", "cyberchef", "src", "core", "config", "scripts", "fixCryptoApiImports.mjs")
_NODE_FLAGS = ("--no-warnings", "--no-deprecation")
#: ``platform.machine()`` of a Windows x64 host.
_WINDOWS_X64_MACHINES = frozenset({"amd64", "x86_64"})
_STEP_TIMEOUT_SECONDS = 1800
_MAX_DETAIL_CHARS = 2000

_NETWORK = re.compile(
    r"ENOTFOUND|EAI_AGAIN|ECONNREFUSED|ECONNRESET|ETIMEDOUT|ENETUNREACH|EHOSTUNREACH|network|FETCH_ERROR|request to .* failed", re.IGNORECASE
)


#: The OS library the Linux x86_64 build of Node.js loads and a minimal host can lack (ADR-0210); read from that binary's ``NEEDED`` entries.
_LIBATOMIC_SONAME = "libatomic.so.1"
_LIBATOMIC_NOT_FOUND = (
    f"E_SETUP_LIBATOMIC_NOT_FOUND: Node.js needs the OS library {_LIBATOMIC_SONAME}, which the dynamic loader cannot load. "
    "Install it with the package manager (`sudo apt install libatomic1` on Debian and Ubuntu, `sudo dnf install libatomic` on Fedora or RHEL) "
    "and run the command again; cyberchef.bake cannot run without it."
)


class CyberchefSetupHandler(ToolSetupHandler):
    """Install Node.js from the lock and CyberChef from ``package-lock.json``; the MCP ``cyberchef.bake`` needs them, ``run`` does not."""

    pin_managed = True

    def __init__(
        self,
        settings: SetupToolsSettings,
        lock_source: SetupLockSource,
        *,
        platform: str | None = None,
        machine: str | None = None,
        package_dir: Path | None = None,
    ) -> None:
        super().__init__(settings, lock_source)
        #: ``sys.platform`` and ``platform.machine()`` of the host being set up; parameters so every platform can be exercised on any host.
        self._platform = platform
        self._machine = machine
        self._package_dir = DEFAULT_PACKAGE_DIR if package_dir is None else package_dir

    @property
    def tool(self) -> ToolName:
        return "cyberchef"

    def _target(self) -> SetupTarget:
        """What this host installs for: Windows x64, or Linux x86_64 or aarch64 (11.1「実行環境による制約」).

        The shared ``setup_target`` does not look at the Windows architecture (older tools run on any of them), but the project targets
        only ``windows-x64`` for this tool, so the other Windows architectures are refused here.
        """
        target = setup_target("cyberchef", platform=self._platform, machine=self._machine)
        if target.os == "windows":
            machine = host_platform.machine() if self._machine is None else self._machine
            if machine.lower() not in _WINDOWS_X64_MACHINES:
                msg = f"E_SETUP_NOT_IMPLEMENTED: cyberchef install on Windows supports x64 only, not {machine!r}"
                raise RuntimeError(msg)
        return target

    def unavailable_reason(self) -> str | None:
        """Windows, or Linux on x86_64 or aarch64 (11.1「実行環境による制約」)."""
        try:
            self._target()
        except RuntimeError as exc:
            return str(exc)
        return None

    def os_requirement_problems(self) -> list[str]:
        """Linux x86_64: the ``libatomic`` that the lock's Node.js loads; the aarch64 build was not inspected, and Windows has no such package."""
        target = self._target()
        if target.os == "linux" and target.architecture == "x86_64" and not library_loadable(_LIBATOMIC_SONAME):
            return [_LIBATOMIC_NOT_FOUND]
        return []

    def lock_keys(self) -> list[str]:
        return [lock_key(self._target())]

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Update to"

        def describe(records: list[ArtifactRecord]) -> str:
            record = records[0]
            assert record.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            return (
                f"{verb} Node.js {record.version} ({record.name}) from the lock, verify SHA-256 {record.sha256[:12]}, unpack it, then install "
                f"CyberChef and its packages from {self._package_dir / 'package-lock.json'} with `npm ci --omit=dev --ignore-scripts` "
                f"and check that it starts. {REMOVAL_NOTICE}"
            )

        return self.plan_step(action, source=self._settings.cyberchef.node_dist_url, describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _cyberchef_version(self) -> str:
        """The exact version ``package.json`` pins for ``cyberchef``; the files must both be there."""
        package_json = self._package_dir / "package.json"
        for path in (package_json, self._package_dir / "package-lock.json"):
            if not path.is_file():
                msg = f"E_SETUP_INSTALL_FAILED: {path} is missing; it is part of the repository (docs/design/11-entrypoints.md「CyberChefの導入」)"
                raise RuntimeError(msg)
        try:
            version = json.loads(package_json.read_text(encoding="utf-8"))["dependencies"]["cyberchef"]
        except (ValueError, KeyError, TypeError) as exc:
            msg = f"E_SETUP_INSTALL_FAILED: {package_json} does not pin cyberchef under dependencies"
            raise RuntimeError(msg) from exc
        if not isinstance(version, str) or not is_plain_name(version) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            msg = f"E_SETUP_INSTALL_FAILED: {package_json} must pin cyberchef to an exact version, not {version!r}"
            raise RuntimeError(msg)
        return version

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("cyberchef", f"{action}: starting")
        # Decided before the lock is read, so a host no build runs on is refused first.
        target = self._target()
        key = lock_key(target)
        artifact = self._lock().require("cyberchef", key)
        node_version = str(artifact.version)
        cyberchef_version = self._cyberchef_version()
        asset_name = PurePosixPath(urlparse(artifact.url).path).name
        archive_root = next((asset_name.removesuffix(suffix) for suffix in (".zip", ".tar.xz") if asset_name.endswith(suffix)), None)
        if archive_root is None:
            msg = f"E_SETUP_INSTALL_FAILED: cyberchef archive {asset_name!r} is neither a .zip nor a .tar.xz"
            raise RuntimeError(msg)

        node_dir = tools_root / "node" / node_version
        cyberchef_dir = tools_root / "cyberchef" / cyberchef_version
        node_executable = node_dir / ("node.exe" if target.os == "windows" else "bin/node")

        # The temporary directory is entered first, so it is removed after the publication has committed, and a failure to remove it
        # (npm's cache is large) is not reported as a failed setup once ``tools.yaml`` has been written.
        with (
            removing_older_versions("cyberchef", config_path, node_dir),
            removing_older_versions("cyberchef", config_path, cyberchef_dir),
            tempfile.TemporaryDirectory(prefix="atoami-cyberchef-", ignore_cleanup_errors=True) as temp_dir_raw,
            staged_publications(node_dir, cyberchef_dir) as group,
        ):
            work_dir = Path(temp_dir_raw)
            # The steps run with a staging directory as their working directory, so what they are given is absolute even when
            # ``tools_root`` was given relative (the default is ``tools``); what is recorded stays as given, like the other tools'.
            node_stage, cyberchef_stage = (path.absolute() for path in group.paths)
            archive_path = work_dir / asset_name
            emit_setup_log("cyberchef", f"{action}: downloading {artifact.url}")
            assert artifact.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            download_verified(artifact.url, archive_path, expected_sha256=artifact.sha256, tool="cyberchef")
            emit_setup_log("cyberchef", f"{action}: extracting {archive_path.name}")
            unpacked = work_dir / "unpacked"
            (extract_zip_checked if asset_name.endswith(".zip") else extract_tar_checked)(archive_path, unpacked)
            top = unpacked / archive_root
            if not (top / ("node.exe" if target.os == "windows" else "bin/node")).is_file():
                msg = f"E_SETUP_INSTALL_FAILED: node was not found in {asset_name}; expected={archive_root}/{node_executable.relative_to(node_dir).as_posix()}"
                raise RuntimeError(msg)
            for child in top.iterdir():
                shutil.move(child, node_stage / child.name)
            staged_node = node_stage / node_executable.relative_to(node_dir)
            if target.os == "linux":
                prepare_linux_executable(staged_node, tool="cyberchef")
            self._check_node(staged_node, node_version)
            # CyberChef is built and checked with the staged Node.js; neither tree is published before both pass, and both tools
            # are recorded in one step after both are in place (docs/design/11-entrypoints.md「失敗は既存の配置を壊さない」).
            self._build_cyberchef(staged_node, cyberchef_stage, cyberchef_version, work_dir)
            group.commit = partial(save_tool_paths, config_path, {"node": node_executable, "cyberchef": cyberchef_dir})
            emit_setup_log("cyberchef", f"{action}: publishing to {node_dir} and {cyberchef_dir}")

        emit_setup_log("cyberchef", f"{action}: complete")
        return ExecutionResult(
            tool="cyberchef",
            action=action,
            status="success",
            installed_path=cyberchef_dir.as_posix(),
            details=f"node={node_version};cyberchef={cyberchef_version}",
            artifacts=[record_of(key, artifact)],
        )

    def _check_node(self, node: Path, version: str) -> None:
        """The unpacked Node.js starts and is the version the lock names."""
        output = self._run([str(node), "--version"], cwd=None, env=None, failure="E_SETUP_INSTALL_FAILED: node did not start")
        if output.strip() != f"v{version}":
            msg = f"E_SETUP_INSTALL_FAILED: node reports {output.strip()!r}, not v{version} as the lock names"
            raise RuntimeError(msg)

    def _build_cyberchef(self, node: Path, staging: Path, version: str, work_dir: Path) -> None:
        """Install CyberChef into ``staging`` with ``node``'s npm, apply the one import fix, and check that it starts."""
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(self._package_dir / name, staging / name)
        # npm's first line is `#!/usr/bin/env node`: the installed Node.js has to be first on PATH, or `env` finds none (or another one).
        env = {**os.environ, "PATH": os.pathsep.join([str(node.parent), os.environ.get("PATH", "")]), "npm_config_update_notifier": "false"}
        npm_cli = self._npm_cli(node)
        emit_setup_log("cyberchef", "npm ci --omit=dev --ignore-scripts")
        self._run(
            [
                str(node),
                str(npm_cli),
                "ci",
                "--omit=dev",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--cache",
                str(work_dir / "npm-cache"),
            ],
            cwd=staging,
            env=env,
            failure="E_SETUP_INSTALL_FAILED: npm ci failed",
            classify=True,
        )
        fix = staging / _CRYPTO_API_FIX
        if not fix.is_file():
            msg = f"E_SETUP_INSTALL_FAILED: cyberchef {version} does not contain {_CRYPTO_API_FIX.as_posix()}; the install cannot be completed"
            raise RuntimeError(msg)
        self._run(
            [str(node), *_NODE_FLAGS, str(fix)],
            cwd=staging,
            env=env,
            failure="E_SETUP_INSTALL_FAILED: the crypto-api import fix failed",
        )
        emit_setup_log("cyberchef", "checking that CyberChef starts")
        output = self._run(
            [str(node), *_NODE_FLAGS, str(RUNNER_SCRIPT), "--version", str(staging)],
            cwd=staging,
            env=env,
            failure="E_SETUP_INSTALL_FAILED: CyberChef did not start",
        )
        if output.strip() != f"cyberchef {version}":
            msg = f"E_SETUP_INSTALL_FAILED: the launch check printed {output.strip()!r}, not 'cyberchef {version}'"
            raise RuntimeError(msg)

    @staticmethod
    def _npm_cli(node: Path) -> Path:
        """npm's entry script inside the unpacked Node.js (``lib/node_modules`` on Linux, ``node_modules`` beside ``node.exe`` on Windows)."""
        root = node.parent if node.name == "node.exe" else node.parent.parent / "lib"
        return root / "node_modules" / "npm" / "bin" / "npm-cli.js"

    @staticmethod
    def _run(command: list[str], *, cwd: Path | None, env: dict[str, str] | None, failure: str, classify: bool = False) -> str:
        """Run one step; its output on success, ``E_SETUP_*`` with the head of its diagnostics on failure."""
        try:
            completed = subprocess.run(  # noqa: S603 -- argv list, shell=False
                command,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=cwd,
                env=env,
                timeout=_STEP_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            msg = f"{failure}: {exc}"
            raise RuntimeError(msg) from exc
        if completed.returncode == 0:
            return completed.stdout or ""
        detail = ((completed.stderr or "").strip() or (completed.stdout or "").strip() or "unknown error")[:_MAX_DETAIL_CHARS]
        # An npm integrity failure is an install failure (14章 CCF-011); only a network that cannot be reached is a failed download.
        msg = f"E_SETUP_DOWNLOAD_FAILED: {failure.partition(': ')[2]}: {detail}" if classify and _NETWORK.search(detail) else f"{failure}: {detail}"
        raise RuntimeError(msg)
