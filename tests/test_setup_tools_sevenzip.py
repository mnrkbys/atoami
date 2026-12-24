# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools`` for 7-Zip (docs/design/11-entrypoints.md「7-Zipの導入」, ADR-0224, docs/design/14-quality-and-ops.md SZP-014).

Nothing is downloaded or started: the network and ``msiexec`` / ``7z i`` are stand-ins, so both hosts' flows run anywhere.
"""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

from atoami.tool_setup import base, resolve
from atoami.tool_setup.handlers import sevenzip as sevenzip_handler
from atoami.tool_setup.handlers.sevenzip import SevenZipSetupHandler
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.settings import SetupToolsSettings
from tests.setup_lock_support import FakeUpstream, write_lock
from tests.subprocess_support import patch_subprocess

_LINUX_URL = "https://example.invalid/7z2606-linux-x64.tar.xz"
_WINDOWS_URL = "https://example.invalid/7z2606-x64.msi"
_FORMATS = "Formats:\n    7z\n    zip\n    Rar\n    Rar5\n"


def _tar_xz(*names: str) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as archive:
        for name in names:
            data = b"\x7fELF" + name.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _tools(config_path: Path) -> dict[str, str]:
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"] if config_path.exists() else {}


class _Host:
    """``msiexec /a`` (lays ``msi_files`` under its TARGETDIR) and ``<7-Zip> i`` (prints ``formats``), recording every argv."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, formats: str = _FORMATS, returncode: int = 0, msi_files: tuple[str, ...] = ()) -> None:
        self.argvs: list[list[str]] = []
        self._formats = formats
        self._returncode = returncode
        self._msi_files = msi_files
        patch_subprocess(monkeypatch, sevenzip_handler, "run", self._run)
        patch_subprocess(monkeypatch, base, "run", self._run)

    def _run(self, argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.argvs.append(list(argv))
        if argv[0] == "msiexec":
            target = Path(argv[-1].removeprefix("TARGETDIR="))
            for name in self._msi_files:
                (target / "Files" / "7-Zip").mkdir(parents=True, exist_ok=True)
                (target / "Files" / "7-Zip" / name).write_bytes(name.encode())
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, self._returncode, self._formats, "")


def _linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: bytes) -> SevenZipSetupHandler:
    digest = FakeUpstream(monkeypatch).serve(_LINUX_URL, payload)
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"sevenzip": {"linux-x86_64": ("26.06", _LINUX_URL, digest)}})
    return SevenZipSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64")


def test_linux_installs_7zz_and_the_license_and_records_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-014: only ``7zz`` and ``License.txt`` are placed; ``7zz i`` runs on the staged tree; ``tools.sevenzip`` is ``7zz``."""
    handler = _linux(tmp_path, monkeypatch, _tar_xz("7zz", "7zzs", "License.txt", "readme.txt"))
    host = _Host(monkeypatch)
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    result = handler.install(tools_root=tools_root, config_path=config_path)

    installed = tools_root / "sevenzip" / "26.06"
    assert sorted(path.name for path in installed.iterdir()) == ["7zz", "License.txt"]
    assert os.name == "nt" or (installed / "7zz").stat().st_mode & 0o100  # no execute bit on Windows
    assert result.installed_path == (installed / "7zz").as_posix()
    assert _tools(config_path)["sevenzip"] == result.installed_path
    assert [argv[1:] for argv in host.argvs] == [["i"]]
    assert Path(host.argvs[0][0]).parent != installed


def test_windows_takes_the_exe_and_the_dll_out_of_the_msi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-014: an administrative unpack (``msiexec /a``), then ``7z.exe``, ``7z.dll`` and ``License.txt``."""
    digest = FakeUpstream(monkeypatch).serve(_WINDOWS_URL, b"msi")
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"sevenzip": {"windows-x64": ("26.06", _WINDOWS_URL, digest)}})
    host = _Host(monkeypatch, msi_files=("7z.exe", "7z.dll", "License.txt", "7zFM.exe"))
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    result = SevenZipSetupHandler(SetupToolsSettings(), source, platform="win32", machine="AMD64").install(
        tools_root=tools_root, config_path=config_path
    )

    installed = tools_root / "sevenzip" / "26.06"
    assert sorted(path.name for path in installed.iterdir()) == ["7z.dll", "7z.exe", "License.txt"]
    assert result.installed_path == (installed / "7z.exe").as_posix()
    assert _tools(config_path)["sevenzip"] == result.installed_path
    assert host.argvs[0][:2] == ["msiexec", "/a"]
    assert host.argvs[0][2].endswith("7z2606-x64.msi")
    assert host.argvs[0][3] == "/qn"
    assert host.argvs[1][1:] == ["i"]


@pytest.mark.parametrize(
    ("formats", "returncode", "message"),
    [
        ("Formats:\n    7z\n    zip\n", 0, "does not list the Rar5 format"),
        (_FORMATS, 2, "did not start"),
    ],
)
def test_a_build_that_fails_the_check_keeps_what_was_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, formats: str, returncode: int, message: str
) -> None:
    """SZP-014: ``E_SETUP_INSTALL_FAILED``; the previous tree and ``tools.sevenzip`` stay."""
    handler = _linux(tmp_path, monkeypatch, _tar_xz("7zz", "License.txt"))
    _Host(monkeypatch, formats=formats, returncode=returncode)
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    previous = tools_root / "sevenzip" / "26.06"
    previous.mkdir(parents=True)
    (previous / "7zz").write_text("the previous installation", encoding="utf-8")
    config_path.write_text(yaml.safe_dump({"tools": {"sevenzip": (previous / "7zz").as_posix()}}), encoding="utf-8")

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_INSTALL_FAILED: sevenzip .*{message}"):
        handler.install(tools_root=tools_root, config_path=config_path)

    assert (previous / "7zz").read_text(encoding="utf-8") == "the previous installation"
    assert _tools(config_path)["sevenzip"] == (previous / "7zz").as_posix()


def test_an_archive_without_the_executable_publishes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = _linux(tmp_path, monkeypatch, _tar_xz("7zzs", "License.txt"))
    host = _Host(monkeypatch)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: sevenzip 7zz not found"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert not host.argvs
    assert not (tmp_path / "tools" / "sevenzip" / "26.06").exists()


def test_only_windows_and_linux_x86_64_can_install_it() -> None:
    """SZP-014: Linux aarch64 is ``E_SETUP_NOT_IMPLEMENTED`` although upstream has a build (the decision of ADR-0224)."""
    source = SetupLockSource(Path("missing.yaml"))
    for platform, machine, available in [
        ("linux", "x86_64", True),
        ("win32", "AMD64", True),
        ("win32", "x86", False),
        ("win32", "ARM64", False),
        ("linux", "aarch64", False),
        ("darwin", "arm64", False),
    ]:
        reason = SevenZipSetupHandler(SetupToolsSettings(), source, platform=platform, machine=machine).unavailable_reason()
        assert (reason is None) is available, (platform, machine)
        assert available or str(reason).startswith("E_SETUP_NOT_IMPLEMENTED")


@pytest.mark.parametrize("action", ["install", "update"])
@pytest.mark.parametrize("machine", ["x86", "ARM64"])
def test_a_windows_host_that_is_not_x64_is_refused_before_the_lock_is_read(tmp_path: Path, action: str, machine: str) -> None:
    """SZP-014: ``install`` and ``update`` raise what ``list`` reports; the missing lock is never reached."""
    handler = SevenZipSetupHandler(SetupToolsSettings(), SetupLockSource(tmp_path / "missing.yaml"), platform="win32", machine=machine)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_IMPLEMENTED"):
        getattr(handler, action)(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")


def test_pin_chooses_the_msi_and_the_x64_tarball() -> None:
    names = [
        "7z2606-arm64.exe",
        "7z2606-x64.exe",
        "7z2606-x64.msi",
        "7z2606.msi",
        "7z2606-linux-arm64.tar.xz",
        "7z2606-linux-x64.tar.xz",
        "7z2606-linux-x86.tar.xz",
    ]
    release = {"assets": [{"name": name, "browser_download_url": f"https://example.invalid/{name}"} for name in names]}

    assert resolve.select_sevenzip_asset(release, key="windows-x64")["name"] == "7z2606-x64.msi"
    assert resolve.select_sevenzip_asset(release, key="linux-x86_64")["name"] == "7z2606-linux-x64.tar.xz"
    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED"):
        resolve.select_sevenzip_asset({"assets": []}, key="windows-x64")


def test_the_repository_pins_both_files() -> None:
    source = SetupLockSource(Path(__file__).resolve().parents[1] / "config" / "setup-tools.lock.yaml")

    for key, suffix in (("windows-x64", "-x64.msi"), ("linux-x86_64", "-linux-x64.tar.xz")):
        artifact = source.require("sevenzip", key)
        assert artifact.url.endswith(suffix)
        assert artifact.sha256 is not None
        assert str(artifact.version) == "26.06"
