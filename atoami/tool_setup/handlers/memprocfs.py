# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MemProcFS setup handler.

A new venv with no packages gets the ``memprocfs`` package made from the files of the release archive
the lock pins (docs/design/11-entrypoints.md「MemProcFSの導入」, ADR-0231). What is recorded is the
venv's Python, not an executable of MemProcFS: the runner and the ad-hoc worker start their driver
script with it, so MemProcFS is never loaded here.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Final

from atoami.config import save_tool_path
from atoami.tool_setup._download import escaping_member_names, extract_tar_checked
from atoami.tool_setup._platform import setup_target, unsupported_host_reason
from atoami.tool_setup._publish import staged_publication
from atoami.tool_setup.base import (
    ExecutionResult,
    PlannedStep,
    SetupAction,
    ToolName,
    ToolSetupHandler,
    emit_setup_log,
    library_loadable,
    run_setup_step,
)
from atoami.tool_setup.lock import ArtifactRecord, record_of
from atoami.tool_setup.replaced import download_pinned_or_replaced
from atoami.tool_setup.uv import create_venv, find_uv

if TYPE_CHECKING:
    from atoami.tool_setup.lock import LockedArtifact, SetupLockSource
    from atoami.tool_setup.settings import SetupToolsSettings


#: The files each release archive gives the ``memprocfs`` package, by lock key (docs/design/11-entrypoints.md「MemProcFSの導入」,
#: ADR-0231): the libraries and the Python binding, the data, what expands compressed memory and reads symbols, YARA, the
#: licences. Nothing else in an archive is installed.
PACKAGE_FILES: Final[dict[str, tuple[str, ...]]] = {
    "windows-x64": (
        "vmm.dll",
        "leechcore.dll",
        "vmmpyc.pyd",
        "memprocfs.py",
        "info.db",
        "dbghelp.dll",
        "symsrv.dll",
        "tinylz4.dll",
        "vmmyara.dll",
        "vcruntime140.dll",
        "LICENSE.txt",
        "license_info_all.txt",
        "license_dbghelp.txt",
        "license_lz4.txt",
        "license_vmmyara.txt",
        "redist_dbghelp.txt",
        "redist_vcruntime.txt",
    ),
    "linux-x86_64": (
        "vmm.so",
        "leechcore.so",
        "vmmpyc.so",
        "memprocfs.py",
        "info.db",
        "libMSCompression.so",
        "libpdbcrust.so",
        "libpdbcrust2.so",
        "vmmyara.so",
        "vmmyara2.so",
        "LICENSE.txt",
        "license_info_all.txt",
        "license_libmscompression.txt",
        "license_libpdbcrust.txt",
        "license_lz4.txt",
        "license_vmmyara.txt",
    ),
}
#: Where MemProcFS keeps the PDBs it downloads, next to its library; without it they go to ``/tmp``.
SYMBOL_CACHE_DIR = "Symbols"
#: In a venv made from another file than the pinned one, what was used and what was pinned (ADR-0285).
REPLACED_PIN_FILE = "atoami-replaced-pin.json"
#: What an executable file of each format starts with.
_MAGIC: Final = {".so": b"\x7fELF", ".dll": b"MZ", ".pyd": b"MZ"}
#: Run by the venv's Python in isolation before the new venv replaces a working one: the LeechCore library with the functions
#: the driver calls, and the binding with the library it loads. No image is opened.
_LOAD_CHECK: Final = """
import ctypes, sys
library = ctypes.CDLL(sys.argv[1])
for name in ("LcCreate", "LcGetOption", "LcRead", "LcClose"):
    getattr(library, name)
import memprocfs
memprocfs.Vmm
"""
#: The OS libraries MemProcFS loads that a minimal Linux host can lack: ``leechcore.so`` needs libusb, and ``vmmyara.so`` and
#: ``libpdbcrust.so`` need OpenSSL 3 (ADR-0210, ADR-0230). The OpenSSL 1.1 of ``vmmyara2.so`` and ``libpdbcrust2.so`` is the
#: fallback and is not checked.
_LIBUSB_SONAME = "libusb-1.0.so.0"
_OPENSSL_SONAMES = ("libcrypto.so.3", "libssl.so.3")
_LIBUSB_NOT_FOUND = (
    f"E_SETUP_LIBUSB_NOT_FOUND: MemProcFS needs the OS library {_LIBUSB_SONAME}, which the dynamic loader cannot load. "
    "Install it with the package manager (`sudo apt install libusb-1.0-0` on Debian and Ubuntu, `sudo dnf install libusb1` on Fedora or RHEL) "
    "and run the command again; the mpfs_* capabilities cannot run without it."
)


def _openssl_not_found(missing: list[str]) -> str:
    """The one OpenSSL 3 requirement, naming what did not load: ``libpdbcrust.so`` needs both, ``vmmyara.so`` libcrypto alone."""
    return (
        f"E_SETUP_LIBCRYPTO_NOT_FOUND: MemProcFS needs OpenSSL 3, and the dynamic loader cannot load {', '.join(missing)}. "
        "libpdbcrust.so (PDB symbols) needs libcrypto.so.3 and libssl.so.3, and vmmyara.so (YARA) needs libcrypto.so.3. Install "
        "it with the package manager (`sudo apt install libssl3t64` on Ubuntu 24.04 and later, `libssl3` on Ubuntu 22.04, "
        "`sudo dnf install openssl-libs` on Fedora or RHEL) and run the command again."
    )


def _read_zip_members(archive_path: Path, names: tuple[str, ...], target_dir: Path) -> None:
    """Write ``names`` of the zip into ``target_dir``, with ``\\`` in member names read as ``/`` (the Windows zip uses it).

    The whole archive is refused when any member would land outside, as the other archives are.
    """
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = {info.filename.replace("\\", "/"): info for info in archive.infolist()}
            if escaping := escaping_member_names(members):
                msg = f"E_SETUP_INSTALL_FAILED: {archive_path.name} could not be unpacked safely: absolute or parent-relative member(s) {escaping}"
                raise RuntimeError(msg)
            target_dir.mkdir(parents=True, exist_ok=True)
            for name in names:
                if name in members:
                    (target_dir / name).write_bytes(archive.read(members[name]))
    except (zipfile.BadZipFile, OSError) as exc:
        msg = f"E_SETUP_INSTALL_FAILED: {archive_path.name} could not be unpacked safely: {exc}"
        raise RuntimeError(msg) from exc


class MemProcFSSetupHandler(ToolSetupHandler):
    """Install MemProcFS from the release archive the lock pins."""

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
        #: Overridable so that every host's refusal can be exercised on any host.
        self._platform = platform
        self._machine = machine

    @property
    def tool(self) -> ToolName:
        return "memprocfs"

    def unavailable_reason(self) -> str | None:
        """Windows x64, or Linux x86_64: the release's aarch64 archive is not verified (ADR-0231)."""
        if (reason := unsupported_host_reason("memprocfs", platform=self._platform, machine=self._machine)) is not None:
            return reason
        target = setup_target("memprocfs", platform=self._platform, machine=self._machine)
        if target.os == "linux" and target.architecture != "x86_64":
            return f"E_SETUP_NOT_IMPLEMENTED: memprocfs install on Linux supports x86_64 only (not {target.architecture})"
        return None

    def _is_linux(self) -> bool:
        return setup_target("memprocfs", platform=self._platform, machine=self._machine).os == "linux"

    def lock_keys(self) -> list[str]:
        return ["linux-x86_64" if self._is_linux() else "windows-x64"]

    def os_requirement_problems(self) -> list[str]:
        """Linux x86_64: libusb and OpenSSL 3, each SONAME loaded as the loader does (ADR-0210, ADR-0230)."""
        if self.unavailable_reason() is not None or not self._is_linux():
            return []
        problems = []
        if not library_loadable(_LIBUSB_SONAME):
            problems.append(_LIBUSB_NOT_FOUND)
        if missing := [soname for soname in _OPENSSL_SONAMES if not library_loadable(soname)]:
            problems.append(_openssl_not_found(missing))
        return problems

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Refresh"

        def describe(records: list[ArtifactRecord]) -> str:
            return f"{verb} MemProcFS {records[0].version} into a new venv from the release archive (SHA-256 {str(records[0].sha256)[:12]})."

        return self.plan_step(action, source=self._settings.memprocfs.release_url, describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("memprocfs", f"{action}: starting")
        # Both are read before the venv is touched: with no uv or no pin there is nothing to undo.
        uv = find_uv()
        key = self.lock_keys()[0]
        archive = self._lock().require("memprocfs", key)
        install_root = tools_root / "memprocfs"
        venv_dir = install_root / "venv"

        # The new venv is made, filled and checked beside the old one, which stays usable until then. A venv made with no
        # packages runs from wherever it is moved to; it is checked again at its final path before it is recorded.
        with staged_publication(venv_dir) as publication:
            staging = publication.path
            emit_setup_log("memprocfs", f"{action}: making a new venv for {venv_dir}")
            create_venv(uv, staging, tool="memprocfs")
            emit_setup_log("memprocfs", f"{action}: placing the package from {archive.url}")
            package, record = self._place_package(archive, key, staging)
            self._check_loads(staging, package, key)
            relative = package.relative_to(staging)

            def _record() -> None:
                self._check_loads(venv_dir, venv_dir / relative, key)
                save_tool_path(config_path, "memprocfs", self._venv_python(venv_dir))

            publication.commit = _record

        venv_python = self._venv_python(venv_dir)

        if record.replaces is not None:
            print(
                f"W_SETUP_PINNED_FILE_REPLACED: memprocfs: {record.replaces['url'].rsplit('/', 1)[-1]} is gone; installed "
                f"{record.url.rsplit('/', 1)[-1]} (SHA-256 {record.sha256}), which AtoAmi has not been tested with",
                file=sys.stderr,
                flush=True,
            )
        emit_setup_log("memprocfs", f"{action}: complete")

        return ExecutionResult(
            tool="memprocfs",
            action=action,
            status="success",
            installed_path=venv_python.as_posix(),
            details=f"version={archive.version}",
            sources={"uv": uv},
            artifacts=[record],
        )

    @staticmethod
    def _place_package(archive: LockedArtifact, key: str, venv_dir: Path) -> tuple[Path, ArtifactRecord]:
        """Make the ``memprocfs`` package of the venv from the pinned archive; everything is checked in a staging directory first."""
        assert archive.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
        assert archive.version is not None  # noqa: S101 -- and a version
        site_packages = [path for pattern in ("lib/python*/site-packages", "Lib/site-packages") for path in venv_dir.glob(pattern)]
        if len(site_packages) != 1:
            msg = f"E_SETUP_INSTALL_FAILED: memprocfs: expected one site-packages directory in {venv_dir}, found {len(site_packages)}"
            raise RuntimeError(msg)
        names = PACKAGE_FILES[key]
        with tempfile.TemporaryDirectory(prefix="atoami-memprocfs-") as temp_dir_raw:
            staging = Path(temp_dir_raw)
            downloaded = staging / ("release.zip" if key.startswith("windows") else "release.tar.gz")
            replacement = download_pinned_or_replaced(archive, key, downloaded, tool="memprocfs")
            unpacked = staging / "unpacked"
            if key.startswith("windows"):
                _read_zip_members(downloaded, names, unpacked)
            else:
                extract_tar_checked(downloaded, unpacked)
            for name in names:
                path = unpacked / name
                if not path.is_file():
                    msg = f"E_SETUP_INSTALL_FAILED: memprocfs: {name} not found in the release archive {archive.url}"
                    raise RuntimeError(msg)
                magic = _MAGIC.get(path.suffix)
                if magic is not None and not path.read_bytes().startswith(magic):
                    msg = f"E_SETUP_INSTALL_FAILED: memprocfs: {name} in the release archive is not an executable file of its format"
                    raise RuntimeError(msg)
            package = site_packages[0] / "memprocfs"
            package.mkdir()
            for name in names:
                shutil.copy2(unpacked / name, package / name)
        (package / SYMBOL_CACHE_DIR).mkdir()
        (package / "__init__.py").write_text("from .memprocfs import *\n", encoding="utf-8")
        # The driver reads the version from the distribution's metadata, as it did from a wheel.
        metadata = site_packages[0] / f"memprocfs-{archive.version}.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text(f"Metadata-Version: 2.1\nName: memprocfs\nVersion: {archive.version}\n", encoding="utf-8")
        record = record_of(key, archive)
        if replacement is not None:
            url, sha256 = replacement
            record = ArtifactRecord(
                name=key, url=url, sha256=sha256, version=archive.version, replaces={"url": archive.url, "sha256": archive.sha256}
            )
            (venv_dir / REPLACED_PIN_FILE).write_text(json.dumps(record.as_json(), indent=2) + "\n", encoding="utf-8")
        return package, record

    def _check_loads(self, venv_dir: Path, package: Path, key: str) -> None:
        """Run ``_LOAD_CHECK`` with the venv's Python, isolated."""
        library = package / ("leechcore.so" if key.startswith("linux") else "leechcore.dll")
        run_setup_step(
            [str(self._venv_python(venv_dir)), "-I", "-c", _LOAD_CHECK, str(library)],
            tool="memprocfs",
            stage="load check",
            failure_message="E_SETUP_INSTALL_FAILED: memprocfs: the installed package does not load",
        )

    @staticmethod
    def _venv_python(venv_dir: Path) -> Path:
        windows_python = venv_dir / "Scripts" / "python.exe"
        if windows_python.exists():
            return windows_python
        posix_python = venv_dir / "bin" / "python"
        if posix_python.exists():
            return posix_python
        return windows_python
