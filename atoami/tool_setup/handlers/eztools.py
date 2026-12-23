# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""EZTools setup handler.

Windows and Linux install the same ``<Tool>.zip`` archives the setup lock names, and Linux
also installs the pinned .NET runtime tarball, into one self-managed root. The runtime is
checked against its SHA-256; an archive has no digest in the lock and is unpacked into a
staging directory, where every ``.exe`` and ``.dll`` must carry an Authenticode signature
and any unsigned code (``.so``, ``.dylib``, an unsigned ``.dll``) must match the lock's
``unsigned_files``, before anything is published (docs/design/11-entrypoints.md「EZ Toolsの導入」,
ADR-0028, ADR-0045, ADR-0046, ADR-0105).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
from ctypes.util import find_library
from typing import TYPE_CHECKING, ClassVar
from uuid import uuid4

from atoami.config import save_tool_paths
from atoami.runners.tool_exec import DOTNET_TOOL_KEY
from atoami.tool_setup import _download, signature
from atoami.tool_setup._download import download_verified, escaping_member_names, extract_zip_checked
from atoami.tool_setup._platform import lock_key, setup_target, unsupported_host_reason
from atoami.tool_setup._publish import recoverable_in_place
from atoami.tool_setup.base import (
    ExecutionResult,
    PlannedStep,
    SetupAction,
    ToolName,
    ToolSetupHandler,
    emit_setup_info,
    emit_setup_log,
    emit_setup_warning,
)
from atoami.tool_setup.lock import ArtifactRecord, record_of

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.tool_setup.lock import LockedArtifact, SetupLockSource
    from atoami.tool_setup.settings import SetupToolsSettings


#: The package that provides libicuuc, named for the operator. .NET refuses to start
#: without it, and ICU-less mode is not an option (ADR-0028).
_ICU_NOT_FOUND = (
    "E_SETUP_ICU_NOT_FOUND: .NET needs the ICU library (libicuuc), which the dynamic linker cannot find. "
    "Install it with the package manager: `sudo apt install libicu78` on Ubuntu 26.04; "
    "`apt-cache search '^libicu[0-9]+$'` names the package on other Debian and Ubuntu releases, "
    "and Fedora or RHEL use `sudo dnf install libicu`. ICU-less (invariant) mode is not used."
)

#: Exit codes of the .NET apphost when no runtime can start it: no installation at all
#: (``CoreHostLibMissingFailure``) and no compatible framework (``FrameworkMissingFailure``).
#: Windows compares them as 32-bit values (Python reports the DWORD unsigned); a Linux
#: exit status is 8 bits, so only the low byte survives: 131 and 150 (ADR-0118).
_DOTNET_MISSING_EXITS = frozenset({0x80008083, 0x80008096})
_DOTNET_MISSING_EXITS_LINUX = frozenset(code & 0xFF for code in _DOTNET_MISSING_EXITS)


def _require_icu() -> None:
    """Stop before anything is fetched when .NET could not start for lack of ICU."""
    if find_library("icuuc") is None:
        raise RuntimeError(_ICU_NOT_FOUND)


class EZToolsSetupHandler(ToolSetupHandler):
    """Install EZ Tools (and, on Linux, the .NET runtime) from the lock."""

    pin_managed = True

    #: ``tools.<key>`` -> ``<Tool>`` in the ``net`` distribution, one per
    #: ``required_tool_key`` of the runners that drive EZ Tools (runners/catalog.py).
    _KNOWN_TOOLS: ClassVar[dict[str, str]] = {
        "recmd": "RECmd",
        "lecmd": "LECmd",
        "jlecmd": "JLECmd",
        "mftecmd": "MFTECmd",
        "amcache_parser": "AmcacheParser",
        "pecmd": "PECmd",
    }

    #: The tools installed on Linux: all but PECmd, which does not run there (design ch.5).
    _LINUX_TOOLS: ClassVar[dict[str, str]] = {key: name for key, name in _KNOWN_TOOLS.items() if key != "pecmd"}

    def __init__(
        self,
        settings: SetupToolsSettings,
        lock_source: SetupLockSource,
        *,
        platform: str | None = None,
        machine: str | None = None,
    ) -> None:
        super().__init__(settings, lock_source)
        #: ``sys.platform`` and ``platform.machine()`` of the host being set up. Parameters
        #: so both the Windows and the Linux paths can be exercised on any host (docs/design/14 STL-015).
        self._platform = sys.platform if platform is None else platform
        self._machine = machine

    @property
    def tool(self) -> ToolName:
        return "eztools"

    def unavailable_reason(self) -> str | None:
        """Windows, or Linux on an architecture hayabusa and evtx_dump are installed for too (11.1「実行環境による制約」)."""
        return unsupported_host_reason("eztools", platform=self._platform, machine=self._machine)

    def _tools(self) -> dict[str, str]:
        """``tools.<key>`` -> ``<Tool>`` installed on this host."""
        return self._LINUX_TOOLS if self._platform == "linux" else self._KNOWN_TOOLS

    def os_requirement_problems(self) -> list[str]:
        """Linux: ICU, which .NET refuses to start without (ADR-0028); Windows has no OS package to check."""
        return [_ICU_NOT_FOUND] if self._platform == "linux" and find_library("icuuc") is None else []

    def lock_keys(self) -> list[str]:
        keys = list(self._tools().values())
        if self._platform == "linux":
            keys.append(f"dotnet-{lock_key(setup_target('eztools', platform=self._platform, machine=self._machine))}")
        return keys

    def listed_source(self) -> dict[str, object]:
        """What ``setup-tools list`` shows: the sources ``pin`` resolves from and the tools this platform installs (design ch.11「出力」)."""
        settings = self._settings.eztools
        listed: dict[str, object] = {"download_base_url": settings.download_base_url}
        if self._platform == "linux":
            listed["dotnet_releases_url"] = settings.dotnet_releases_url
        listed["tools"] = list(self._tools().values())
        return listed

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Refresh"

        def describe(records: list[ArtifactRecord]) -> str:
            tools = ", ".join(self._tools().values())
            runtime = next((record for record in records if record.name.startswith("dotnet-")), None)
            runtime_text = "" if runtime is None else f"the .NET {runtime.version} runtime and "
            return (
                f"{verb} {runtime_text}{tools} from the lock, verifying the runtime's SHA-256 and the Authenticode signature "
                f"({signature.SIGNER_COMMON_NAME}) of every executable before anything is published, then sync RECmd batch files."
            )

        return self.plan_step(action, source=self._settings.eztools.download_base_url, describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        """Install the pinned archives (and on Linux the runtime) into ``<tools_root>/eztools`` (design ch.11).

        The lock is checked before the root is touched (and, on Linux, ICU before that, by the
        up-front OS check), so a missing entry or library leaves nothing to undo. Everything after runs inside the one
        commit boundary: every artifact is fetched, the runtime checked against its SHA-256 and
        every archive's executables against their signatures (in a staging directory) before
        anything is published, and a failure anywhere restores the whole root and records nothing.
        """
        linux = self._platform == "linux"
        # install and update have refused any other platform (unavailable_reason).
        pinned = {key: self._lock().require("eztools", key) for key in self.lock_keys()}

        install_root = tools_root / "eztools"
        run_work_dir = tools_root / "_setup_work" / "eztools" / f"{action}-{uuid4().hex}"
        emit_setup_log("eztools", f"{action}: starting ({'linux' if linux else 'windows'})")
        run_work_dir.mkdir(parents=True, exist_ok=True)
        with recoverable_in_place(install_root) as publication:
            install_root.mkdir(parents=True, exist_ok=True)
            tools_dir = install_root / "net"
            try:
                installed, records = self._fetch_verify_and_place(pinned, install_root, run_work_dir, action)
            finally:
                shutil.rmtree(run_work_dir, ignore_errors=True)
                if run_work_dir.exists():
                    emit_setup_warning("eztools", f"{action}: failed to remove setup workspace -> {run_work_dir}")

            not_files = sorted(key for key, path in installed.items() if not path.is_file())
            if not_files:
                # What is recorded has to be what extraction produced, and a regular file.
                msg = f"E_SETUP_INSTALL_FAILED: {', '.join(not_files)} did not extract as a file under {tools_dir}"
                raise RuntimeError(msg)
            recorded = dict(installed)
            sync_command = [str(installed["recmd"]), "--sync"]
            if linux:
                dotnet_path = install_root / "dotnet" / "dotnet"
                recorded[DOTNET_TOOL_KEY] = dotnet_path
                # RECmd is run from the file this run installed, not found by searching the
                # root: an older copy under another framework folder would sort first.
                sync_command = [str(dotnet_path), str(installed["recmd"]), "--sync"]
            emit_setup_log("eztools", f"{action}: running RECmd batch sync")
            self._sync_recmd(
                sync_command,
                runtimeconfig=installed["recmd"].with_name("RECmd.runtimeconfig.json"),
                linux=linux,
                dotnet_version=pinned[self._runtime_key()].version if linux else None,
            )

            def _record_installed_tools() -> None:
                # One replacement for every key (design ch.11「冪等性と安全性」).
                emit_setup_log("eztools", f"{action}: saving tool paths ({','.join(sorted(recorded))})")
                save_tool_paths(config_path, recorded)

            publication.commit = _record_installed_tools

        emit_setup_log("eztools", f"{action}: complete")
        details = f"updated_tools={','.join(sorted(recorded))}"
        if linux:
            details += f",dotnet={pinned[self._runtime_key()].version}"
        return ExecutionResult(
            tool="eztools",
            action=action,
            status="success",
            installed_path=install_root.as_posix(),
            details=details,
            artifacts=records,
        )

    def _fetch_verify_and_place(
        self,
        pinned: dict[str, LockedArtifact],
        install_root: Path,
        work_dir: Path,
        action: SetupAction,
    ) -> tuple[dict[str, Path], list[ArtifactRecord]]:
        """Fetch and verify everything, then place it; returns each tool's installed file by ``tools.<key>`` and the artifacts to report."""
        linux = self._platform == "linux"
        tools_dir = install_root / "net"
        archives, digests = self._fetch(pinned, work_dir, action)
        # Nothing below touches the root until every executable has passed: a signature that
        # does not verify stops the run here, with the root exactly as it was.
        stagings, summaries = self._verify_archives(archives, pinned, work_dir, action)
        members = {key: self._member(stagings[name], name, ".dll" if linux else ".exe") for key, name in self._tools().items()}
        # Both trees are cleared before anything is unpacked, so one that cannot be cleared
        # stops the run with nothing written. RECmd loads every DLL in Plugins/, and dotnet
        # runs the newest runtime it finds, so neither may be overlaid.
        self._remove_tree(tools_dir / "RECmd")
        if linux:
            self._remove_tree(install_root / "dotnet")
            self._install_dotnet(archives[self._runtime_key()], pinned[self._runtime_key()], install_root / "dotnet")
        installed: dict[str, Path] = {}
        for key, name in self._tools().items():
            emit_setup_log("eztools", f"{action}: publishing {name}")
            # The verified files themselves are placed, not the archive unpacked a second time.
            self._publish_staging(stagings[name], tools_dir)
            installed[key] = tools_dir / members[key]
        records = [
            ArtifactRecord(name=key, url=artifact.url, sha256=digests[key], signature=summaries.get(key))
            if key in digests
            else record_of(key, artifact)
            for key, artifact in pinned.items()
        ]
        return installed, records

    def _runtime_key(self) -> str:
        return self.lock_keys()[-1]

    @staticmethod
    def _fetch(pinned: dict[str, LockedArtifact], work_dir: Path, action: SetupAction) -> tuple[dict[str, Path], dict[str, str]]:
        """Fetch every artifact the lock names; the runtime tarball is checked against its SHA-256 on the way.

        Returns each artifact's local file by lock key, and the SHA-256 computed for each
        archive (it has none in the lock; the digest is reported, not checked). A mismatch on
        the runtime stops the run with nothing unpacked yet (docs/design/11-entrypoints.md「EZ Toolsの導入」).
        """
        archives: dict[str, Path] = {}
        digests: dict[str, str] = {}
        for key, artifact in pinned.items():
            is_runtime = key.startswith("dotnet-")
            target = work_dir / (f"{key}.tar.gz" if is_runtime else f"{key}.zip")
            emit_setup_log("eztools", f"{action}: downloading {artifact.url}")
            if is_runtime and artifact.sha256 is not None:
                download_verified(artifact.url, target, expected_sha256=artifact.sha256, tool="eztools")
            else:
                _download.download_file(artifact.url, target)
                digests[key] = _download.sha256_of_file(target)
            archives[key] = target
        return archives, digests

    def _verify_archives(
        self,
        archives: dict[str, Path],
        pinned: dict[str, LockedArtifact],
        work_dir: Path,
        action: SetupAction,
    ) -> tuple[dict[str, Path], dict[str, signature.SignatureSummary]]:
        """Unpack each archive into its own empty staging directory and verify every executable in it.

        Returns the staging directory and the verified summary of each tool by name. A failure raises
        ``E_SETUP_SIGNATURE_INVALID``, or ``E_SETUP_DIGEST_MISMATCH`` for unsigned code that does not
        match the lock's ``unsigned_files`` (design ch.11「署名の検証」).
        """
        stagings: dict[str, Path] = {}
        summaries: dict[str, signature.SignatureSummary] = {}
        suffixes = (".exe", ".dll")
        for name in self._tools().values():
            staging = work_dir / "staging" / name
            emit_setup_log("eztools", f"{action}: verifying the signatures of {name}.zip")
            extract_zip_checked(archives[name], staging)
            summaries[name] = signature.verify_tree(
                f"{name}.zip",
                staging,
                required=[f"{name}{suffix}" for suffix in suffixes],
                unsigned_files=pinned[name].unsigned_files or {},
            )
            stagings[name] = staging
        return stagings, summaries

    @staticmethod
    def _publish_staging(staging: Path, tools_dir: Path) -> None:
        """Copy the verified staging directory over ``tools_dir``; what is placed is exactly what was verified."""
        try:
            shutil.copytree(staging, tools_dir, dirs_exist_ok=True)
        except (shutil.Error, OSError) as exc:
            msg = f"E_SETUP_INSTALL_FAILED: could not place the verified files from {staging.name} under {tools_dir}: {exc}"
            raise RuntimeError(msg) from exc

    @staticmethod
    def _install_dotnet(tarball: Path, artifact: LockedArtifact, dotnet_dir: Path) -> None:
        """Unpack the verified runtime into ``dotnet_dir`` (already cleared), refusing members that would escape it.

        The old tree is removed first rather than overlaid: its ``host/fxr/<version>`` and
        ``shared/Microsoft.NETCore.App/<version>`` would stay, ``dotnet`` picks the newest,
        and a runtime newer than (or not checked against) the lock could be the one that runs.
        """
        dotnet_dir.mkdir(parents=True)
        escaping: list[str] = []
        try:
            with tarfile.open(tarball) as bundle:
                # An absolute name is refused outright: the "data" filter below would only strip
                # its leading slash, which unpacks it quietly under the wrong name.
                escaping = escaping_member_names(member.name for member in bundle.getmembers())
                if not escaping:
                    # The "data" filter refuses links and special files that point outside the destination.
                    bundle.extractall(dotnet_dir, filter="data")
        except (tarfile.TarError, OSError) as exc:
            msg = f"E_SETUP_INSTALL_FAILED: the .NET runtime archive could not be unpacked safely: {exc}"
            raise RuntimeError(msg) from exc
        if escaping:
            msg = f"E_SETUP_INSTALL_FAILED: the .NET runtime archive could not be unpacked safely: absolute or parent-relative member(s) {escaping}"
            raise RuntimeError(msg)
        if not (dotnet_dir / "dotnet").is_file():
            msg = f"E_SETUP_INSTALL_FAILED: dotnet not found at {dotnet_dir / 'dotnet'} after unpacking the runtime"
            raise RuntimeError(msg)
        framework_dir = dotnet_dir / "shared" / "Microsoft.NETCore.App"
        versions = sorted(path.name for path in framework_dir.iterdir()) if framework_dir.is_dir() else []
        if versions != [artifact.version]:
            msg = f"E_SETUP_INSTALL_FAILED: the runtime archive holds {versions or 'no framework'}, but the lock pins {artifact.version}"
            raise RuntimeError(msg)

    @staticmethod
    def _remove_tree(path: Path) -> None:
        """Remove a tree that is being replaced; a tree that is not there is fine, one that stays is not.

        A file that cannot be removed (locked, read-only) would stay among the new ones and
        could still be loaded, while the run reported success. ``FileNotFoundError`` is no
        exception: ``rmtree`` also raises it for a file inside the tree, leaving the tree in
        place, so absence is judged by looking, before and after.
        """
        if not os.path.lexists(path):
            return
        try:
            shutil.rmtree(path)
        except OSError as exc:
            msg = f"E_SETUP_INSTALL_FAILED: could not remove the previous {path} before replacing it: {exc}"
            raise RuntimeError(msg) from exc
        if os.path.lexists(path):
            msg = f"E_SETUP_INSTALL_FAILED: the previous {path} is still there after it was removed"
            raise RuntimeError(msg)

    @staticmethod
    def _member(staging: Path, name: str, suffix: str) -> str:
        """Return the path (relative to ``staging``) of the file that is ``<name><suffix>``, failing when the archive lacks it."""
        file_name = f"{name}{suffix}".lower()
        members = [path.relative_to(staging).as_posix() for path in staging.rglob("*") if path.is_file() and path.name.lower() == file_name]
        if not members:
            msg = f"E_SETUP_INSTALL_FAILED: {name}{suffix} not found in the unpacked {name}.zip"
            raise RuntimeError(msg)
        return min(members, key=lambda member: (member.count("/"), member))

    @staticmethod
    def _sync_recmd(command: list[str], *, runtimeconfig: Path, linux: bool, dotnet_version: str | None) -> None:
        """Run a RECmd --sync command line; any failure raises, and the caller's commit boundary undoes what the run placed.

        The .NET host's "no runtime" exits are ``E_SETUP_DOTNET_NOT_FOUND`` (ADR-0118
        read them as a warning; ADR-0211 stops). ``linux`` picks the exit-code set and the advice
        text; ``dotnet_version`` is the installed runtime's version for that text when it is
        cheaply known (``install``/``update`` just fetched it), and ``None`` when it is not
        (``setup-tools update-rules``, ADR-0132, never fetches a runtime to learn it from).
        Any other non-zero exit is ``E_SETUP_RECMD_SYNC_FAILED`` with the host's output.
        """
        emit_setup_info("eztools", f"Running RECmd sync: {' '.join(command)}")
        result = subprocess.run(  # noqa: S603 -- argv list, shell=False
            command,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return
        log_lines = ((result.stdout or "") + (result.stderr or "")).strip()
        dotnet_missing = result.returncode in _DOTNET_MISSING_EXITS_LINUX if linux else (result.returncode & 0xFFFFFFFF) in _DOTNET_MISSING_EXITS
        if dotnet_missing:
            framework = json.loads(runtimeconfig.read_text(encoding="utf-8"))["runtimeOptions"]["framework"]
            required = f"{framework['name']} {framework['version']}"
            if linux:
                installed = f"The installed runtime is {dotnet_version}. " if dotnet_version is not None else ""
                advice = (
                    f"{installed}Move `eztools.dotnet_releases_url` in config/setup-tools.yaml to the releases.json "
                    f"of the required major version, run `setup-tools pin --tool eztools`, then `setup-tools update --tool eztools`."
                )
            else:
                major = framework["version"].split(".")[0]
                advice = f"Install it from https://dotnet.microsoft.com/download/dotnet/{major}.0, then run `setup-tools install --tool eztools` (or `update`) again."
            msg = f"E_SETUP_DOTNET_NOT_FOUND: {required} is not available, so RECmd could not start and its batch files were not synced. {advice} Host output: {log_lines}"
            raise RuntimeError(msg)
        emit_setup_warning("eztools", f"RECmd sync failed (exit={result.returncode}): {log_lines}")
        msg = f"E_SETUP_RECMD_SYNC_FAILED: RECmd --sync exited {result.returncode}: {log_lines}"
        raise RuntimeError(msg)
