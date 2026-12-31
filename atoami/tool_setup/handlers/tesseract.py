# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""Tesseract setup handler (docs/design/11-entrypoints.md「Tesseractの導入」, ADR-0310).

Neither download is run, installed or mounted to get its files: the Linux AppImage is a SquashFS behind an ELF runtime, read
with ``dissect.squashfs``; the Windows installer is unpacked with the 7-Zip the lock pins, fetched into a temporary directory.
Only the OCR program, its libraries, the licence files and the two languages of the lock are placed. Tesseract is neither
bundled with nor linked into this package; it is only started as a process.
"""

from __future__ import annotations

import io
import platform as host_platform
import shutil
import struct
import subprocess
import tempfile
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, BinaryIO, Final
from urllib.parse import urlparse

from dissect.squashfs import SquashFS

from atoami.config import save_tool_paths
from atoami.tool_setup._download import download_verified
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
from atoami.tool_setup.handlers.sevenzip import WINDOWS_FILES, unpack_msi
from atoami.tool_setup.lock import TESSDATA_KEYS, is_plain_name, record_of

if TYPE_CHECKING:
    from dissect.squashfs.squashfs import INode

    from atoami.tool_setup.lock import ArtifactRecord, LockedArtifact, SetupLockSource
    from atoami.tool_setup.settings import SetupToolsSettings

#: What a Linux install starts, and so makes executable: the script, which starts the program through the bundled loader.
_LINUX_SCRIPT: Final = "AppRun"
_LINUX_PROGRAMS: Final = ("ld-linux-x86-64.so.2", "usr/bin/tesseract")
_LINUX_LIBRARIES: Final = "usr/lib"
_LINUX_DOCUMENTS: Final = ("usr/share/doc/tesseract-ocr/LICENSE", "usr/share/doc/tesseract-ocr/AUTHORS")
#: The AppImage holds about 55 MB; an image that unpacks to far more is not the one that was reviewed.
_MAX_UNPACKED_BYTES: Final = 512 * 1024 * 1024
_ELF_HEADER_SIZE: Final = 64
#: What a Windows install takes from the 7-Zip entry of the lock, and the name ``list`` and ``results[]`` report it under.
_SEVENZIP_KEY: Final = "windows-x64"
_SEVENZIP_RECORD: Final = "sevenzip-windows-x64"
_START_TIMEOUT_SECONDS: Final = 60
_MAX_OUTPUT_CHARS: Final = 500


def _invalid(detail: str) -> RuntimeError:
    return RuntimeError(f"E_SETUP_INSTALL_FAILED: tesseract {detail}")


class _Window(io.RawIOBase):
    """The part of a file from ``offset`` on, as a file of its own."""

    def __init__(self, handle: BinaryIO, offset: int) -> None:
        self._handle, self._offset, self._position = handle, offset, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, position: int, whence: int = io.SEEK_SET) -> int:
        self._position = position if whence == io.SEEK_SET else self._position + position
        return self._position

    def tell(self) -> int:
        return self._position

    def read(self, size: int = -1) -> bytes:
        self._handle.seek(self._offset + self._position)
        data = self._handle.read(size)
        self._position += len(data)
        return data


def _squashfs_offset(handle: BinaryIO) -> int:
    """Where the file system of a type 2 AppImage starts: right after the section header table of its ELF runtime."""
    head = handle.read(_ELF_HEADER_SIZE)
    if len(head) < _ELF_HEADER_SIZE or head[:6] != b"\x7fELF\x02\x01":
        msg = "the AppImage is not a 64-bit little-endian ELF file"
        raise _invalid(msg)
    table = struct.unpack_from("<Q", head, 0x28)[0]
    entry_size, entries = struct.unpack_from("<HH", head, 0x3A)
    return int(table) + entry_size * entries


class _Unpacker:
    """Writes chosen entries of the image under ``target``: regular files, and links to a file of the same directory."""

    def __init__(self, image: SquashFS, target: Path) -> None:
        self._image, self._target, self._written = image, target, 0

    def _node(self, path: str) -> INode:
        node = self._image.get("/")
        for part in path.split("/"):
            children = node.listdir() if node.is_dir() else {}
            if part not in children:
                msg = f"{path} is not in the AppImage"
                raise _invalid(msg)
            node = children[part]
        return node

    def file(self, path: str) -> None:
        node = self._node(path)
        destination = self._target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        if node.is_symlink():
            msg = f"{path} is a link where a file was expected"
            raise _invalid(msg)
        self._write(node, path, destination)

    def directory(self, path: str) -> None:
        """Every entry of ``path``, which holds files and links only."""
        entries = {name: node for name, node in self._node(path).listdir().items() if name not in {".", ".."}}
        destination = self._target / path
        destination.mkdir(parents=True, exist_ok=True)
        for name, node in sorted(entries.items()):
            if not is_plain_name(name):
                msg = f"{path} holds a name that is not a plain file name: {name!r}"
                raise _invalid(msg)
            if node.is_symlink():
                link = node.link
                if not is_plain_name(link) or link not in entries or not entries[link].is_file():
                    msg = f"{path}/{name} links outside its directory: {link!r}"
                    raise _invalid(msg)
                (destination / name).symlink_to(link)
            else:
                self._write(node, f"{path}/{name}", destination / name)

    def _write(self, node: INode, path: str, destination: Path) -> None:
        if not node.is_file():
            msg = f"{path} is not a regular file"
            raise _invalid(msg)
        self._written += node.size or 0
        if self._written > _MAX_UNPACKED_BYTES:
            msg = f"the AppImage unpacks to more than {_MAX_UNPACKED_BYTES} bytes"
            raise _invalid(msg)
        with node.open() as source, destination.open("xb") as handle:
            shutil.copyfileobj(source, handle)


def unpack_appimage(appimage: Path, target: Path) -> None:
    """Write the OCR program, its loader and libraries and the licence files of ``appimage`` under ``target``."""
    with appimage.open("rb") as handle:
        offset = _squashfs_offset(handle)
        try:
            unpacker = _Unpacker(SquashFS(_Window(handle, offset)), target)
            for path in (_LINUX_SCRIPT, *_LINUX_PROGRAMS, *_LINUX_DOCUMENTS):
                unpacker.file(path)
            unpacker.directory(_LINUX_LIBRARIES)
        except RuntimeError:
            raise
        except Exception as exc:  # a damaged image fails in whatever way the parser meets it
            msg = f"could not read the AppImage: {type(exc).__name__}: {exc}"
            raise _invalid(msg) from exc


def place_windows_files(unpacked: Path, target: Path) -> None:
    """The OCR program, the DLLs beside it and the documents of the unpacked installer; the training programs stay behind."""
    program = unpacked / "tesseract.exe"
    documents = unpacked / "doc"
    chosen = [program, *sorted(unpacked.glob("*.dll"))]
    if not program.is_file() or not (documents / "LICENSE").is_file():
        msg = "tesseract.exe or doc/LICENSE not found in the installer"
        raise _invalid(msg)
    chosen.extend(sorted(documents.iterdir()))
    for source in chosen:
        if source.is_symlink() or not source.is_file():
            msg = f"the installer unpacked something that is not a regular file: {source.name}"
            raise _invalid(msg)
        destination = target / source.relative_to(unpacked)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(source, destination)


class TesseractSetupHandler(ToolSetupHandler):
    """Install Tesseract and its language data from the lock; ``rdp_cache_text`` reads with it, and ``run`` does not require it."""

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
        return "tesseract"

    def _target(self) -> SetupTarget:
        target = setup_target("tesseract", platform=self._platform, machine=self._machine)
        # setup_target does not look at the architecture on Windows; this tool is pinned for x64 alone there too.
        architecture = target.architecture
        if target.os == "windows":
            machine = (host_platform.machine() if self._machine is None else self._machine).lower()
            architecture = "x86_64" if machine in {"amd64", "x86_64"} else machine
        if architecture != "x86_64":
            msg = f"E_SETUP_NOT_IMPLEMENTED: tesseract is set up on Windows x64 and Linux x86_64 only, not {target.os} {architecture}"
            raise RuntimeError(msg)
        return target

    def unavailable_reason(self) -> str | None:
        try:
            self._target()
        except RuntimeError as exc:
            return str(exc)
        return None

    def lock_keys(self) -> list[str]:
        return [lock_key(self._target()), *TESSDATA_KEYS]

    def pinned_records(self) -> list[ArtifactRecord] | None:
        """This tool's files and, on Windows, the 7-Zip that unpacks the installer: without its pin nothing can be installed."""
        records = super().pinned_records()
        if records is None or self._target().os != "windows":
            return records
        sevenzip = self._lock().find("sevenzip", _SEVENZIP_KEY)
        return None if sevenzip is None else [*records, record_of(_SEVENZIP_RECORD, sevenzip)]

    def not_pinned_message(self) -> str:
        if super().pinned_records() is None:
            return super().not_pinned_message()
        return self._lock().not_pinned_message("sevenzip", _SEVENZIP_KEY)

    def _plan(self, action: SetupAction) -> PlannedStep:
        verb = "Install" if action == "install" else "Update to"

        def describe(records: list[ArtifactRecord]) -> str:
            program = records[0]
            assert program.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
            return (
                f"{verb} Tesseract {program.version} ({program.name}) with tessdata_fast {records[1].version} (eng, jpn) from the lock, "
                f"verify SHA-256 {program.sha256[:12]}, and unpack it without running the download. {REMOVAL_NOTICE}"
            )

        return self.plan_step(action, source=self._settings.tesseract.release_url, describe=describe)

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _fetch(self, artifact: LockedArtifact, directory: Path, *, action: SetupAction) -> Path:
        """Each download has a directory of its own, so that no later one can overwrite a file that was already verified."""
        directory.mkdir()
        path = directory / PurePosixPath(urlparse(artifact.url).path).name
        emit_setup_log("tesseract", f"{action}: downloading {artifact.url}")
        assert artifact.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
        download_verified(artifact.url, path, expected_sha256=artifact.sha256, tool="tesseract")
        return path

    def _unpack_installer(self, installer: Path, sevenzip: LockedArtifact, work_dir: Path, target: Path, *, action: SetupAction) -> None:
        """With the 7-Zip of the lock, unpacked here: neither ``tools.sevenzip`` nor an earlier install is read."""
        msi = self._fetch(sevenzip, work_dir / "msi", action=action)
        found = unpack_msi(msi, work_dir / "sevenzip", WINDOWS_FILES, tool="tesseract")
        program_dir = work_dir / "7z"
        program_dir.mkdir()
        for name, path in found.items():
            if not path.is_file():
                msg = f"{name} not found in {msi.name}"
                raise _invalid(msg)
            shutil.move(path, program_dir / name)
        unpacked = work_dir / "installer"
        run_setup_step(
            [str(program_dir / "7z.exe"), "x", "-y", f"-o{unpacked}", str(installer)],
            tool="tesseract",
            stage="unpack",
            failure_message=f"E_SETUP_INSTALL_FAILED: tesseract {installer.name} could not be unpacked with 7-Zip",
        )
        place_windows_files(unpacked, target)

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log("tesseract", f"{action}: starting")
        target = self._target()
        artifacts = {key: self._lock().require("tesseract", key) for key in self.lock_keys()}
        sevenzip = self._lock().require("sevenzip", _SEVENZIP_KEY) if target.os == "windows" else None
        version = str(artifacts[lock_key(target)].version)
        target_dir = tools_root / "tesseract" / version
        program_name = "AppRun" if target.os == "linux" else "tesseract.exe"
        program_path = target_dir / program_name

        with (
            removing_older_versions("tesseract", config_path, target_dir),
            staged_publication(target_dir) as publication,
            tempfile.TemporaryDirectory(prefix="atoami-tesseract-") as temp_dir_raw,
        ):
            work_dir = Path(temp_dir_raw)
            download = self._fetch(artifacts[lock_key(target)], work_dir / "program", action=action)
            tessdata = publication.path / "tessdata"
            tessdata.mkdir()
            for key in TESSDATA_KEYS:
                fetched = self._fetch(artifacts[key], work_dir / key, action=action)
                shutil.move(fetched, tessdata / f"{key.removeprefix('tessdata-')}.traineddata")
            emit_setup_log("tesseract", f"{action}: unpacking {download.name}")
            if sevenzip is None:
                unpack_appimage(download, publication.path)
                (publication.path / _LINUX_SCRIPT).chmod(0o755)
                for name in _LINUX_PROGRAMS:
                    prepare_linux_executable(publication.path / name, tool="tesseract")
            else:
                self._unpack_installer(download, sevenzip, work_dir, publication.path, action=action)
            self._check_start(publication.path / program_name, tessdata, version)
            publication.commit = partial(save_tool_paths, config_path, {"tesseract": program_path, "tessdata": target_dir / "tessdata"})
            emit_setup_log("tesseract", f"{action}: publishing to {target_dir}")

        emit_setup_log("tesseract", f"{action}: complete")
        return ExecutionResult(
            tool="tesseract",
            action=action,
            status="success",
            installed_path=program_path.as_posix(),
            details=f"version={version};tessdata={artifacts[TESSDATA_KEYS[0]].version}",
            artifacts=[
                *(record_of(key, artifact) for key, artifact in artifacts.items()),
                *([] if sevenzip is None else [record_of(_SEVENZIP_RECORD, sevenzip)]),
            ],
        )

    @staticmethod
    def _output(command: list[str]) -> list[str]:
        try:
            completed = subprocess.run(  # noqa: S603 -- argv list, shell=False
                command,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=_START_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            msg = f"did not start: {exc}"
            raise _invalid(msg) from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[:_MAX_OUTPUT_CHARS] or f"exit code {completed.returncode}"
            msg = f"did not start: {detail}"
            raise _invalid(msg)
        return (completed.stdout + "\n" + completed.stderr).splitlines()

    def _check_start(self, program: Path, tessdata: Path, version: str) -> None:
        """The program reports the locked version (Windows adds a ``v`` and the build date) and lists both languages."""
        emit_setup_log("tesseract", "checking that Tesseract starts and finds the language data")
        first = next((line.split() for line in self._output([str(program), "--version"]) if line.startswith("tesseract")), [])
        reported = first[1].removeprefix("v") if len(first) > 1 else ""
        if reported != version and not reported.startswith(f"{version}."):
            msg = f"reports version {reported or '(none)'}, not the locked {version}"
            raise _invalid(msg)
        listed = {line.strip() for line in self._output([str(program), "--list-langs", "--tessdata-dir", str(tessdata)])}
        if missing := [language for key in TESSDATA_KEYS if (language := key.removeprefix("tessdata-")) not in listed]:
            msg = f"does not list the language data of {', '.join(missing)}"
            raise _invalid(msg)
