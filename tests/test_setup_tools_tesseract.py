# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""Tesseract installed by setup-tools (design 11「Tesseractの導入」, ADR-0310, TES-001 to TES-006)."""

from __future__ import annotations

import io
import os
import stat
import struct
import subprocess
from pathlib import Path

import pytest
import yaml

from atoami.tool_setup import base, resolve
from atoami.tool_setup.handlers import sevenzip as sevenzip_handler
from atoami.tool_setup.handlers import tesseract as tesseract_handler
from atoami.tool_setup.handlers.tesseract import TesseractSetupHandler
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.settings import SetupToolsSettings
from tests.installed_tools import configured_tool
from tests.setup_lock_support import FakeUpstream, write_lock
from tests.subprocess_support import patch_subprocess

_APPIMAGE_URL = "https://example.invalid/tesseract-5.5.6_lept-1.87-x86_64.AppImage"
_INSTALLER_URL = "https://example.invalid/tesseract-ocr-w64-setup-5.5.6.20261219.exe"
_MSI_URL = "https://example.invalid/7z2606-x64.msi"
_DATA_URL = "https://example.invalid/4.1.0/{}.traineddata"
_HEADER_SIZE = 64
#: A minimal ELF header: the section header table is empty and starts at the end of the header, where the file system would begin.
_ELF = b"\x7fELF\x02\x01".ljust(0x28, b"\0") + struct.pack("<Q", _HEADER_SIZE) + b"\0" * 16


class _Node:
    """A node of a SquashFS image: a directory of nodes, a file's bytes, or a link's target."""

    def __init__(self, content: dict[str, _Node] | bytes | str, *, size: int | None = None) -> None:
        self._content = content
        self.size = len(content) if size is None and isinstance(content, bytes) else size

    def is_dir(self) -> bool:
        return isinstance(self._content, dict)

    def is_file(self) -> bool:
        return isinstance(self._content, bytes)

    def is_symlink(self) -> bool:
        return isinstance(self._content, str)

    @property
    def link(self) -> str:
        assert isinstance(self._content, str)
        return self._content

    def listdir(self) -> dict[str, _Node]:
        assert isinstance(self._content, dict)
        return self._content

    def open(self) -> io.BytesIO:
        assert isinstance(self._content, bytes)
        return io.BytesIO(self._content)


def _tree(files: dict[str, _Node]) -> _Node:
    root: dict[str, _Node] = {}
    for path, node in files.items():
        directory = root
        *parents, name = path.split("/")
        for parent in parents:
            directory = directory.setdefault(parent, _Node({})).listdir()
        directory[name] = node
    return _Node(root)


def _image_files() -> dict[str, _Node]:
    return {
        "AppRun": _Node(b"#!/bin/sh\n"),
        "ld-linux-x86-64.so.2": _Node(b"\x7fELFloader"),
        "usr/bin/tesseract": _Node(b"\x7fELFprogram"),
        "usr/lib/libtesseract.so.5.0.5": _Node(b"library"),
        "usr/lib/libtesseract.so.5": _Node("libtesseract.so.5.0.5"),
        "usr/share/doc/tesseract-ocr/LICENSE": _Node(b"licence"),
        "usr/share/doc/tesseract-ocr/AUTHORS": _Node(b"authors"),
        "usr/share/tesseract-ocr/5/tessdata/deu.traineddata": _Node(b"not placed"),
    }


class _Host:
    """``tesseract --version`` and ``--list-langs``, ``msiexec /a`` and ``7z x``, recording every argv."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        version: str = "tesseract 5.5.6",
        languages: tuple[str, ...] = ("eng", "jpn"),
        returncode: int = 0,
    ) -> None:
        self.argvs: list[list[str]] = []
        self._version, self._languages, self._returncode = version, languages, returncode
        for module in (tesseract_handler, sevenzip_handler, base):
            patch_subprocess(monkeypatch, module, "run", self._run)

    def _run(self, argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.argvs.append(list(argv))
        stdout = ""
        if argv[0] == "msiexec":
            target = Path(argv[-1].removeprefix("TARGETDIR=")) / "Files" / "7-Zip"
            target.mkdir(parents=True)
            for name in ("7z.exe", "7z.dll", "License.txt"):
                (target / name).write_bytes(name.encode())
        elif argv[1:3] == ["x", "-y"]:
            target = Path(argv[3].removeprefix("-o"))
            for name in ("tesseract.exe", "libtesseract-5.dll", "lstmtraining.exe", "doc/LICENSE", "doc/AUTHORS", "$PLUGINSDIR/nsDialogs.dll"):
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(name.encode())
        elif argv[1:] == ["--version"]:
            stdout = f"{self._version}\n leptonica-1.87.0\n"
        else:
            stdout = "\n".join(['List of available languages in "x" (2):', *self._languages])
        return subprocess.CompletedProcess(argv, self._returncode, stdout, "")


def _handler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> TesseractSetupHandler:
    upstream = FakeUpstream(monkeypatch)

    def pinned(version: str, url: str, content: bytes) -> tuple[str, str, str]:
        return (version, url, upstream.serve(url, content))

    program = {"linux": ("linux-x86_64", _APPIMAGE_URL, _ELF), "win32": ("windows-x64", _INSTALLER_URL, b"installer")}[platform]
    source = write_lock(
        tmp_path / "setup-tools.lock.yaml",
        {
            "sevenzip": {"windows-x64": pinned("26.06", _MSI_URL, b"msi")},
            "tesseract": {
                program[0]: pinned("5.5.6", program[1], program[2]),
                **{f"tessdata-{name}": pinned("4.1.0", _DATA_URL.format(name), name.encode()) for name in ("eng", "jpn")},
            },
        },
    )
    return TesseractSetupHandler(SetupToolsSettings(), source, platform=platform, machine="x86_64")


def _image(monkeypatch: pytest.MonkeyPatch, files: dict[str, _Node]) -> None:
    root = _tree(files)
    monkeypatch.setattr(tesseract_handler, "SquashFS", lambda _handle: type("Image", (), {"get": lambda _self, _path: root})())


def _files(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file() or path.is_symlink())


def _tools(config_path: Path) -> dict[str, str]:
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"] if config_path.exists() else {}


@pytest.mark.skipif(os.name == "nt", reason="the Linux image holds symbolic links")
def test_linux_places_the_program_its_libraries_and_the_two_languages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TES-001: nothing else of the image is written; both paths are recorded together."""
    handler = _handler(tmp_path, monkeypatch, "linux")
    _image(monkeypatch, _image_files())
    host = _Host(monkeypatch)
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    result = handler.install(tools_root=tools_root, config_path=config_path)

    installed = tools_root / "tesseract" / "5.5.6"
    assert _files(installed) == [
        "AppRun",
        "ld-linux-x86-64.so.2",
        "tessdata/eng.traineddata",
        "tessdata/jpn.traineddata",
        "usr/bin/tesseract",
        "usr/lib/libtesseract.so.5",
        "usr/lib/libtesseract.so.5.0.5",
        "usr/share/doc/tesseract-ocr/AUTHORS",
        "usr/share/doc/tesseract-ocr/LICENSE",
    ]
    assert (installed / "usr/lib/libtesseract.so.5").readlink() == Path("libtesseract.so.5.0.5")
    for name in ("AppRun", "ld-linux-x86-64.so.2", "usr/bin/tesseract"):
        assert (installed / name).stat().st_mode & stat.S_IXUSR
    assert _tools(config_path) == {"tesseract": (installed / "AppRun").as_posix(), "tessdata": (installed / "tessdata").as_posix()}
    assert [record.name for record in result.artifacts] == ["linux-x86_64", "tessdata-eng", "tessdata-jpn"]
    assert [argv[1] for argv in host.argvs] == ["--version", "--list-langs"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"usr/lib/out": _Node("../../AppRun")}, "links outside its directory"),
        ({"usr/lib/absolute": _Node("/etc/passwd")}, "links outside its directory"),
        ({"usr/lib/sub/file": _Node(b"x")}, "is not a regular file"),
        ({"usr/lib/huge": _Node(b"x", size=1 << 30)}, "unpacks to more than"),
        ({"usr/lib/..\\evil": _Node(b"x")}, "not a plain file name"),
        ({"AppRun": _Node("usr/bin/tesseract")}, "is a link where a file was expected"),
    ],
)
def test_an_image_that_is_not_what_was_reviewed_publishes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, _Node], message: str
) -> None:
    """TES-002: ``E_SETUP_INSTALL_FAILED``; nothing is installed or recorded."""
    handler = _handler(tmp_path, monkeypatch, "linux")
    _image(monkeypatch, _image_files() | change)
    host = _Host(monkeypatch)
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_INSTALL_FAILED: tesseract .*{message}"):
        handler.install(tools_root=tools_root, config_path=config_path)

    assert not (tools_root / "tesseract" / "5.5.6").exists()
    assert not config_path.exists()
    assert not host.argvs


def test_a_download_that_is_no_elf_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "image").write_bytes(b"not an AppImage")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: tesseract the AppImage is not"):
        tesseract_handler.unpack_appimage(tmp_path / "image", tmp_path / "out")


def test_windows_unpacks_the_installer_with_the_locked_7zip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TES-003: ``tools.sevenzip`` is not read, the installer is never started, and no training program is placed."""
    handler = _handler(tmp_path, monkeypatch, "win32")
    host = _Host(monkeypatch, version="tesseract v5.5.6.20261219")
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    handler.install(tools_root=tools_root, config_path=config_path)

    installed = tools_root / "tesseract" / "5.5.6"
    assert _files(installed) == [
        "doc/AUTHORS",
        "doc/LICENSE",
        "libtesseract-5.dll",
        "tessdata/eng.traineddata",
        "tessdata/jpn.traineddata",
        "tesseract.exe",
    ]
    assert _tools(config_path) == {"tesseract": (installed / "tesseract.exe").as_posix(), "tessdata": (installed / "tessdata").as_posix()}
    assert [Path(argv[0]).name for argv in host.argvs] == ["msiexec", "7z.exe", "tesseract.exe", "tesseract.exe"]
    assert [record.name for record in handler.pinned_records() or []][-1] == "sevenzip-windows-x64"
    assert host.argvs[1][-1].endswith("tesseract-ocr-w64-setup-5.5.6.20261219.exe")


@pytest.mark.parametrize(
    ("host_options", "message"),
    [
        ({"version": "tesseract 5.5.60"}, "not the locked 5.5.6"),
        ({"languages": ("eng",)}, "does not list the language data of jpn"),
        ({"returncode": 127}, "did not start"),
    ],
)
@pytest.mark.skipif(os.name == "nt", reason="the Linux image holds symbolic links")
def test_a_program_that_fails_the_check_keeps_what_was_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_options: dict[str, object], message: str
) -> None:
    """TES-004: the previous tree and record stay."""
    handler = _handler(tmp_path, monkeypatch, "linux")
    _image(monkeypatch, _image_files())
    _Host(monkeypatch, **host_options)  # type: ignore[arg-type]
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    previous = tools_root / "tesseract" / "5.5.6"
    previous.mkdir(parents=True)
    (previous / "AppRun").write_text("the previous installation", encoding="utf-8")
    config_path.write_text(yaml.safe_dump({"tools": {"tesseract": (previous / "AppRun").as_posix()}}), encoding="utf-8")

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_INSTALL_FAILED: tesseract .*{message}"):
        handler.install(tools_root=tools_root, config_path=config_path)

    assert (previous / "AppRun").read_text(encoding="utf-8") == "the previous installation"
    assert _tools(config_path) == {"tesseract": (previous / "AppRun").as_posix()}


def test_windows_without_the_7zip_pin_fetches_nothing(tmp_path: Path) -> None:
    """TES-005: ``list`` and ``--dry-run`` report what ``install`` would raise."""
    source = write_lock(
        tmp_path / "setup-tools.lock.yaml",
        {"tesseract": {key: ("5.5.6", f"https://example.invalid/{key}", "0" * 64) for key in ("windows-x64", "tessdata-eng", "tessdata-jpn")}},
    )
    handler = TesseractSetupHandler(SetupToolsSettings(), source, platform="win32", machine="AMD64")

    assert handler.pinned_records() is None
    assert "sevenzip" in handler.plan_install().summary
    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_PINNED: .*sevenzip"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")


def test_only_windows_and_linux_x86_64_can_install_it() -> None:
    """TES-005."""
    source = SetupLockSource(Path("missing.yaml"))
    for platform, machine, available in [("linux", "x86_64", True), ("win32", "AMD64", True), ("win32", "ARM64", False), ("linux", "aarch64", False)]:
        reason = TesseractSetupHandler(SetupToolsSettings(), source, platform=platform, machine=machine).unavailable_reason()
        assert (reason is None) is available, (platform, machine)


def test_pin_takes_the_installer_and_the_appimage_of_the_newest_leptonica() -> None:
    """TES-005."""

    def release(*names: str) -> dict[str, object]:
        return {"assets": [{"name": name, "browser_download_url": f"https://example.invalid/{name}"} for name in names]}

    windows = release("tesseract-ocr-w64-setup-5.5.6.20261219.spdx.json", "tesseract-ocr-w64-setup-5.5.6.20261219.exe")
    linux = release("tesseract-5.5.6_lept-1.9-x86_64.AppImage", "tesseract-5.5.6_lept-1.87-x86_64.AppImage")

    assert resolve.select_tesseract_installer(windows)["name"] == "tesseract-ocr-w64-setup-5.5.6.20261219.exe"
    assert resolve.select_tesseract_appimage(linux)["name"] == "tesseract-5.5.6_lept-1.87-x86_64.AppImage"
    for select in (resolve.select_tesseract_installer, resolve.select_tesseract_appimage):
        with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED"):
            select({"assets": []})


def test_the_repository_pins_the_four_files() -> None:
    source = SetupLockSource(Path(__file__).resolve().parents[1] / "config" / "setup-tools.lock.yaml")

    for key in ("windows-x64", "linux-x86_64", "tessdata-eng", "tessdata-jpn"):
        assert source.require("tesseract", key).sha256 is not None


@pytest.mark.parametrize("language", ["eng", "jpn"])
def test_the_installed_tesseract_reads_a_page(tmp_path: Path, language: str) -> None:
    """TES-006: the recorded program loads each language model and writes TSV, one at a time.

    Given several languages, Tesseract goes on when one of them fails to load.
    """
    program, tessdata = configured_tool("tesseract"), configured_tool("tessdata")
    if program is None or tessdata is None or not program.is_file():
        reason = "tools.tesseract and tools.tessdata are not recorded"
        if os.environ.get("ATOAMI_REQUIRE_TESSERACT"):
            pytest.fail(reason)
        pytest.skip(reason)
    width, height = 200, 60
    pixels = bytearray(b"\xff" * (width * height))
    for row in range(15, 45):
        for left in (20, 60, 100, 140):
            pixels[row * width + left : row * width + left + 6] = bytes(6)
    image = tmp_path / "page.pgm"
    image.write_bytes(b"P5\n%d %d\n255\n" % (width, height) + bytes(pixels))

    completed = subprocess.run(  # noqa: S603 -- the tool the configuration names
        [str(program), str(image), "stdout", "-l", language, "--psm", "11", "--tessdata-dir", str(tessdata), "-c", "tessedit_create_tsv=1"],
        check=False,
        capture_output=True,
        timeout=60,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith(b"level\tpage_num\t")
    assert b"Failed loading" not in completed.stderr
