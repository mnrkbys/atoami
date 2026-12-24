# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""EZ Tools from the setup lock, on Windows and on Linux (14章 STL-006, STL-011, STL-012, STL-015..STL-019, STL-026..STL-029, STL-035, STL-047..STL-049).

Nothing is downloaded or run: ``download_file`` serves bytes by URL, and the one
subprocess an install starts (``RECmd --sync``), the ICU lookup and the Authenticode
verification of a file (which has its own tests) are replaced.
"""

# ruff: noqa: S101

from __future__ import annotations

import io
import os
import shutil
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

from atoami import config as _config
from atoami.tool_setup import signature
from atoami.tool_setup.handlers import eztools
from atoami.tool_setup.handlers.eztools import EZToolsSetupHandler
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.settings import SetupToolsSettings
from tests.setup_lock_support import (
    EZ_BASE_URL,
    EZ_TOOL_NAMES,
    EZ_ZIP_MEMBERS,
    FakeUpstream,
    dotnet_tarball,
    ez_zip,
    eztools_lock,
    sha256_of,
    write_lock,
)
from tests.subprocess_support import patch_subprocess

if TYPE_CHECKING:
    from collections.abc import Callable

_EZ_MODULE = "atoami.tool_setup.handlers.eztools"
_LINUX_TOOLS = ("RECmd", "LECmd", "JLECmd", "MFTECmd", "AmcacheParser")
_LINUX_KEYS = ("recmd", "lecmd", "jlecmd", "mftecmd", "amcache_parser", "dotnet")
_WINDOWS_KEYS = ("pecmd", "recmd", "lecmd", "jlecmd", "mftecmd", "amcache_parser")
_RUNTIME_URL = {"linux-x86_64": "dotnet-runtime-10.0.14-linux-x64.tar.gz", "linux-aarch64": "dotnet-runtime-10.0.14-linux-arm64.tar.gz"}


class _Host:
    """The ICU lookup, the staging extractions, the publications, the signature check and the one process an eztools install starts, with what each was asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, icu: str | None = "libicuuc.so.78") -> None:
        from atoami.tool_setup._download import extract_zip_checked  # noqa: PLC0415

        self.upstream = FakeUpstream(monkeypatch)
        self.commands: list[list[str]] = []
        #: The archives unpacked into a staging directory (done before the signatures are checked).
        self.extractions: list[Path] = []
        #: The staging directories whose verified files were placed under net/ (nothing is, until every signature has passed).
        self.published: list[Path] = []
        self.tar_extractions: list[Path] = []
        #: Every executable the signature check was asked about, in order.
        self.verified: list[Path] = []
        #: File names the fake check refuses as unsigned (a file whose content starts with ``unsigned`` is refused too).
        self.unsigned: set[str] = set()
        #: Called with the file just verified; a test changes things under the install's feet here.
        self.after_verify: Callable[[Path], None] | None = None
        self.sync_fails = False
        #: The exit code of the sync when it is not the plain 0 / 1 that ``sync_fails`` selects.
        self.sync_exit: int | None = None
        monkeypatch.setattr(f"{_EZ_MODULE}.find_library", lambda name: icu if name == "icuuc" else None)
        patch_subprocess(monkeypatch, eztools, "run", self._run)
        monkeypatch.setattr(signature, "verify_file", self._verify)

        def _extract(archive: Path, target: Path) -> None:
            self.extractions.append(archive)
            extract_zip_checked(archive, target)

        monkeypatch.setattr(f"{_EZ_MODULE}.extract_zip_checked", _extract)
        real_publish = EZToolsSetupHandler._publish_staging  # noqa: SLF001

        def _publish(staging: Path, tools_dir: Path) -> None:
            self.published.append(staging)
            real_publish(staging, tools_dir)

        monkeypatch.setattr(EZToolsSetupHandler, "_publish_staging", staticmethod(_publish))
        real_open = tarfile.open

        def _open(name: Path | None = None, *args: object, **kwargs: object) -> tarfile.TarFile:
            # Only an install opening a runtime archive by path counts; the fixtures build theirs in memory.
            if name is not None:
                self.tar_extractions.append(Path(str(name)))
            return real_open(name, *args, **kwargs)  # type: ignore[call-overload]

        monkeypatch.setattr(f"{_EZ_MODULE}.tarfile.open", _open)

    def _verify(self, path: Path) -> signature.FileSignature:
        self.verified.append(path)
        if path.name in self.unsigned or path.read_bytes().startswith(b"unsigned"):
            raise signature.SignatureFailure("unsigned")  # noqa: EM101 -- a failure kind, not a message
        if self.after_verify is not None:
            self.after_verify(path)
        return signature.FileSignature(signer=signature.SIGNER_COMMON_NAME, signed_at=datetime(2026, 5, 1, tzinfo=UTC))

    def _run(self, command: list[str], **_kwargs: object) -> object:
        self.commands.append(list(command))
        failed = self.sync_fails or self.sync_exit is not None
        code = self.sync_exit if self.sync_exit is not None else int(self.sync_fails)
        return type("Completed", (), {"returncode": code, "stdout": "", "stderr": "sync refused" if failed else ""})()


def _handler(source: SetupLockSource, platform: str = "linux", machine: str = "x86_64") -> EZToolsSetupHandler:
    return EZToolsSetupHandler(SetupToolsSettings(), source, platform=platform, machine=machine)


def _tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()} if root.exists() else {}


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> _Host:
    return _Host(monkeypatch)


# ---------------------------------------------------------------------------
# STL-035 / STL-015 / STL-017: both platforms install the pinned archives, and only those
# ---------------------------------------------------------------------------


def test_windows_installs_the_six_pinned_zips_without_the_downloader_script(tmp_path: Path, host: _Host) -> None:
    """STL-035: no Get-ZimmermanTools, no PowerShell; the same net/ layout, PECmd included."""
    source = eztools_lock(tmp_path, host.upstream)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    result = _handler(source, "win32").install(tools_root=tools_root, config_path=config_path)

    root = tools_root / "eztools"
    assert host.upstream.requests == [f"{EZ_BASE_URL}{name}.zip" for name in EZ_TOOL_NAMES]
    assert host.commands == [[str(root / "net" / "RECmd" / "RECmd.exe"), "--sync"]]
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"] == {
        "pecmd": (root / "net" / "PECmd.exe").as_posix(),
        "recmd": (root / "net" / "RECmd" / "RECmd.exe").as_posix(),
        "lecmd": (root / "net" / "LECmd.exe").as_posix(),
        "jlecmd": (root / "net" / "JLECmd.exe").as_posix(),
        "mftecmd": (root / "net" / "MFTECmd.exe").as_posix(),
        "amcache_parser": (root / "net" / "AmcacheParser.exe").as_posix(),
    }
    assert [record.name for record in result.artifacts] == list(EZ_TOOL_NAMES)
    assert all(record.version is None for record in result.artifacts)
    assert result.sources is None
    assert not (root / "dotnet").exists(), "Windows uses the operator's own .NET runtime"
    assert (root / "net" / "RECmd" / "BatchExamples" / "DFIRBatch.reb").is_file()


def test_linux_installs_the_pinned_runtime_and_the_five_dlls_but_not_pecmd(tmp_path: Path, host: _Host) -> None:
    """STL-015 / STL-017 / STL-018 / STL-035: the Linux path on any host, through the platform parameter."""
    source = eztools_lock(tmp_path, host.upstream)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    config_path.write_text("tools:\n  pecmd: C:/Tools/eztools/net/PECmd.exe\n", encoding="utf-8")

    result = _handler(source).install(tools_root=tools_root, config_path=config_path)

    root = tools_root / "eztools"
    assert host.upstream.requests == [f"{EZ_BASE_URL}{name}.zip" for name in _LINUX_TOOLS] + [
        f"https://example.invalid/{_RUNTIME_URL['linux-x86_64']}"
    ]
    assert host.commands == [[str(root / "dotnet" / "dotnet"), str(root / "net" / "RECmd" / "RECmd.dll"), "--sync"]]
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"] == {
        # The Windows entry is left as it was: Linux neither fetches nor records PECmd.
        "pecmd": "C:/Tools/eztools/net/PECmd.exe",
        "recmd": (root / "net" / "RECmd" / "RECmd.dll").as_posix(),
        "lecmd": (root / "net" / "LECmd.dll").as_posix(),
        "jlecmd": (root / "net" / "JLECmd.dll").as_posix(),
        "mftecmd": (root / "net" / "MFTECmd.dll").as_posix(),
        "amcache_parser": (root / "net" / "AmcacheParser.dll").as_posix(),
        "dotnet": (root / "dotnet" / "dotnet").as_posix(),
    }
    assert [record.name for record in result.artifacts] == [*_LINUX_TOOLS, "dotnet-linux-x86_64"]
    assert result.artifacts[-1].version == "10.0.14"
    assert result.sources is None
    assert os.name == "nt" or (root / "dotnet" / "dotnet").stat().st_mode & 0o111 == 0o111  # no execute bit on Windows
    assert not any((tools_root / "_setup_work" / "eztools").iterdir())


@pytest.mark.parametrize(
    ("machine", "environment"),
    [("x86_64", "linux-x86_64"), ("AMD64", "linux-x86_64"), ("aarch64", "linux-aarch64"), ("arm64", "linux-aarch64")],
)
def test_linux_installs_the_runtime_pinned_for_the_host_architecture(tmp_path: Path, host: _Host, machine: str, environment: str) -> None:
    """11.1節「EZ Toolsの導入」: the tarball is the one for the architecture judged here."""
    source = eztools_lock(tmp_path, host.upstream)

    _handler(source, machine=machine).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert host.upstream.requests[-1] == f"https://example.invalid/{_RUNTIME_URL[environment]}"
    assert sum(url.endswith(".tar.gz") for url in host.upstream.requests) == 1


def test_one_visible_replacement_of_tools_yaml_per_install(tmp_path: Path, host: _Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-012: the keys become visible together, on both platforms."""
    source = eztools_lock(tmp_path, host.upstream)
    real_replace = _config.replace_with_retry  # noqa: SLF001
    for platform, keys in (("win32", _WINDOWS_KEYS), ("linux", _LINUX_KEYS)):
        publishes: list[Path] = []

        def _counting(tmp_source: Path, destination: Path, publishes: list[Path] = publishes) -> None:
            publishes.append(destination)
            real_replace(tmp_source, destination)

        monkeypatch.setattr(_config, "replace_with_retry", _counting)
        config_path = tmp_path / f"{platform}.yaml"

        _handler(source, platform).install(tools_root=tmp_path / platform, config_path=config_path)

        assert sorted(yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"]) == sorted(keys)
        assert publishes == [config_path], f"the group must become visible once, not {len(publishes)} times"


# ---------------------------------------------------------------------------
# STL-016 / STL-021 / STL-028: what stops before anything is fetched
# ---------------------------------------------------------------------------


def test_linux_stops_before_fetching_anything_when_icu_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-016: the error names the package; nothing is downloaded and no tree is left behind."""
    host = _Host(monkeypatch, icu=None)
    source = eztools_lock(tmp_path, host.upstream)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_ICU_NOT_FOUND") as raised:
        _handler(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert "libicu78" in str(raised.value)
    assert host.upstream.requests == []
    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


@pytest.mark.parametrize("machine", ["riscv64", "armv7l", "i686"])
@pytest.mark.parametrize("action", ["install", "update"])
def test_linux_refuses_an_architecture_before_the_lock_is_read(tmp_path: Path, host: _Host, machine: str, action: str) -> None:
    """STL-021 for eztools: the same architectures as hayabusa and evtx_dump, refused ahead of the lock (which does not exist here)."""
    source = SetupLockSource(tmp_path / "missing.lock.yaml")

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_NOT_IMPLEMENTED: eztools .*'{machine}'"):
        getattr(_handler(source, machine=machine), action)(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert host.upstream.requests == []
    assert host.commands == []
    assert not (tmp_path / "tools").exists()
    assert not (tmp_path / "tools.yaml").exists()


@pytest.mark.parametrize(
    ("platform", "machine", "omit"),
    [
        ("win32", "AMD64", "PECmd"),
        ("win32", "AMD64", "RECmd"),
        ("linux", "x86_64", "MFTECmd"),
        ("linux", "x86_64", "dotnet-linux-x86_64"),
        # The aarch64 runtime is missing even though the x86_64 one is pinned.
        ("linux", "aarch64", "dotnet-linux-aarch64"),
    ],
)
def test_a_lock_missing_any_needed_artifact_is_refused_before_anything_is_fetched(
    tmp_path: Path, host: _Host, platform: str, machine: str, omit: str
) -> None:
    """STL-028: E_SETUP_NOT_PINNED, and not even the artifacts that are pinned are fetched."""
    source = eztools_lock(tmp_path, host.upstream, omit=(omit,))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_PINNED") as raised:
        _handler(source, platform, machine).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert omit in str(raised.value)
    assert "setup-tools pin --tool eztools" in str(raised.value)
    assert host.upstream.requests == []
    assert not (tmp_path / "tools").exists()
    assert not (tmp_path / "tools.yaml").exists()


def test_linux_does_not_need_pecmd_pinned(tmp_path: Path, host: _Host) -> None:
    """PECmd does not run on Linux, so a lock without it installs there."""
    source = eztools_lock(tmp_path, host.upstream, omit=("PECmd",))

    _handler(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert not any("PECmd" in url for url in host.upstream.requests)


# ---------------------------------------------------------------------------
# STL-026 / STL-027: a runtime that does not match stops everything before anything is published
# ---------------------------------------------------------------------------

_RUNTIME_X86_URL = f"https://example.invalid/{_RUNTIME_URL['linux-x86_64']}"


def _install_then_change(
    tmp_path: Path, host: _Host, platform: str, changed_url: str, *, machine: str = "x86_64"
) -> tuple[Callable[[], None], dict[str, bytes], bytes, list[str]]:
    """Install once, then make upstream serve different bytes at ``changed_url``; return the retry and the state to compare."""
    source = eztools_lock(tmp_path, host.upstream)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    _handler(source, platform, machine).install(tools_root=tools_root, config_path=config_path)
    state = (_tree(tools_root), config_path.read_bytes(), sorted(path.name for path in tmp_path.iterdir()))
    host.upstream.files[changed_url] = b"replaced upstream"
    host.extractions.clear()
    host.published.clear()
    host.tar_extractions.clear()
    host.verified.clear()
    host.commands.clear()
    return (lambda: _handler(source, platform, machine).update(tools_root=tools_root, config_path=config_path)), *state


def test_a_runtime_that_does_not_match_stops_the_run_before_anything_is_published(tmp_path: Path, host: _Host) -> None:
    """STL-026 / STL-027: the runtime is the one artifact with a digest; the archives that were fetched are neither verified nor placed."""
    retry, tree_before, config_before, names_before = _install_then_change(tmp_path, host, "linux", _RUNTIME_X86_URL)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH") as raised:
        retry()

    assert _RUNTIME_X86_URL in str(raised.value)
    assert sha256_of(b"replaced upstream") in str(raised.value)
    assert "setup-tools pin --tool eztools" in str(raised.value)
    assert host.published == [], "an archive was placed although the runtime did not match"
    assert host.tar_extractions == [], "the runtime was unpacked although it did not match"
    assert host.commands == []
    assert _tree(tmp_path / "tools") == tree_before
    assert (tmp_path / "tools.yaml").read_bytes() == config_before
    assert sorted(path.name for path in tmp_path.iterdir()) == names_before


def test_a_first_install_that_fails_the_runtime_digest_leaves_no_root_and_no_record(tmp_path: Path, host: _Host) -> None:
    """STL-027: with no previous root, "as it was" is no root at all."""
    source = eztools_lock(tmp_path, host.upstream)
    host.upstream.files[_RUNTIME_X86_URL] = b"something else"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH"):
        _handler(source, "linux").install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert host.published == []
    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


def test_the_runtime_is_the_only_artifact_checked_against_a_digest(tmp_path: Path, host: _Host) -> None:
    """An archive the vendor replaced is not a digest mismatch: its signatures decide (ADR-0046)."""
    source = eztools_lock(tmp_path, host.upstream)
    host.upstream.files[f"{EZ_BASE_URL}LECmd.zip"] = ez_zip("LECmd", b"replaced by the vendor")

    _handler(source, "win32").install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert (tmp_path / "tools" / "eztools" / "net" / "LECmd.exe").read_bytes() == b"replaced by the vendor"


# ---------------------------------------------------------------------------
# STL-047 / STL-048 / STL-049: an archive is verified by signature, in staging, before anything is published
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_only_the_executables_are_verified_at_any_depth_and_the_data_files_are_placed(tmp_path: Path, host: _Host, platform: str) -> None:
    """STL-047: every .exe and .dll (RECmd's Plugins included) is checked; .runtimeconfig.json and .reb are not."""
    source = eztools_lock(tmp_path, host.upstream)

    _handler(source, platform).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    names = [path.name for path in host.verified]
    assert "RegistryPlugin.A.dll" in names, "a plugin DLL under RECmd/Plugins is verified too"
    assert all(path.suffix.lower() in {".exe", ".dll"} for path in host.verified)
    tools = _LINUX_TOOLS if platform == "linux" else EZ_TOOL_NAMES
    assert sorted(name for name in names if name != "RegistryPlugin.A.dll") == sorted(
        f"{tool}{suffix}" for tool in tools for suffix in (".exe", ".dll")
    )
    root = tmp_path / "tools" / "eztools" / "net"
    assert (root / "RECmd" / "BatchExamples" / "DFIRBatch.reb").is_file()
    assert (root / "LECmd.runtimeconfig.json").is_file()


@pytest.mark.parametrize(
    ("platform", "tool", "refused"),
    [
        ("win32", "LECmd", "LECmd.exe"),
        ("win32", "RECmd", "RegistryPlugin.A.dll"),  # a plugin of the first archive, verified before the rest
        ("linux", "AmcacheParser", "AmcacheParser.dll"),  # the last archive Linux fetches
        ("linux", "RECmd", "RECmd.dll"),
    ],
)
def test_a_file_without_a_valid_signature_stops_the_run_before_anything_is_published(
    tmp_path: Path, host: _Host, platform: str, tool: str, refused: str
) -> None:
    """STL-047 / STL-048: one refused file, in any archive, leaves the root, tools.yaml and the work directory as they were."""
    source = eztools_lock(tmp_path, host.upstream)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    _handler(source, platform).install(tools_root=tools_root, config_path=config_path)
    tree_before, config_before = _tree(tools_root), config_path.read_bytes()
    host.upstream.files[f"{EZ_BASE_URL}{tool}.zip"] = ez_zip(tool, b"v2")  # the vendor's new build
    host.unsigned.add(refused)
    for clear in (host.extractions, host.published, host.tar_extractions, host.verified, host.commands):
        clear.clear()

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID") as raised:
        _handler(source, platform).update(tools_root=tools_root, config_path=config_path)

    message = str(raised.value)
    assert refused in message
    assert "ZimTech LLC" in message
    assert ".zip" in message
    assert host.published == [], "a verified archive was placed although another failed"
    assert host.tar_extractions == [], "the runtime was unpacked although a signature failed"
    assert host.commands == [], "RECmd ran although a signature failed"
    assert _tree(tools_root) == tree_before
    assert config_path.read_bytes() == config_before
    assert not any((tools_root / "_setup_work" / "eztools").iterdir()), "the staging directories were left behind"


_SQLITE = ("e_sqlite3.dll", "libe_sqlite3.so", "libe_sqlite3.dylib")


def _amcache_with_sqlite(host: _Host, tmp_path: Path, *, pinned: dict[str, str] | None = None) -> SetupLockSource:
    """AmcacheParser's zip holds the three unsigned SQLite libraries; the lock pins ``pinned`` (default: all three as served)."""
    served = {name: sha256_of(b"lib") for name in _SQLITE}
    source = eztools_lock(tmp_path, host.upstream, unsigned_files={"AmcacheParser": served if pinned is None else pinned})
    # After the lock, which serves every zip with the default members.
    members = [*EZ_ZIP_MEMBERS["AmcacheParser"], *_SQLITE]
    host.upstream.files[f"{EZ_BASE_URL}AmcacheParser.zip"] = ez_zip("AmcacheParser", b"lib", members=members)
    host.unsigned.add("e_sqlite3.dll")
    return source


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_unsigned_native_libraries_that_match_the_lock_are_placed_with_the_rest(tmp_path: Path, host: _Host, platform: str) -> None:
    """STL-053 / STL-049: the pinned unsigned .dll, .so and .dylib are placed as verified; the .so is never asked for a signature."""
    source = _amcache_with_sqlite(host, tmp_path)

    _handler(source, platform).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    root = tmp_path / "tools" / "eztools" / "net"
    assert all((root / name).read_bytes() == b"lib" for name in _SQLITE)
    assert not any(path.suffix in {".so", ".dylib"} for path in host.verified)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda pins: {**pins, "libe_sqlite3.so": "0" * 64}, r"^E_SETUP_DIGEST_MISMATCH: AmcacheParser.zip: libe_sqlite3.so"),
        (
            lambda pins: {name: digest for name, digest in pins.items() if name != "libe_sqlite3.so"},
            r"^E_SETUP_SIGNATURE_INVALID: AmcacheParser.zip: libe_sqlite3.so",
        ),
        (
            lambda pins: {**pins, "libe_sqlite3.arm64.so": "0" * 64},
            r"^E_SETUP_DIGEST_MISMATCH: AmcacheParser.zip: libe_sqlite3.arm64.so is not an unsigned file",
        ),
    ],
    ids=["digest-differs", "not-pinned", "pinned-but-absent"],
)
def test_unsigned_code_that_does_not_match_the_lock_stops_the_run_and_leaves_nothing(
    tmp_path: Path, host: _Host, change: Callable[[dict[str, str]], dict[str, str]], expected: str
) -> None:
    """STL-053 / STL-048: the same all-or-nothing as a bad signature; the first install leaves no root and no record."""
    source = _amcache_with_sqlite(host, tmp_path, pinned=change({name: sha256_of(b"lib") for name in _SQLITE}))

    with pytest.raises(RuntimeError, match=expected):
        _handler(source, "linux").install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert host.published == []
    assert host.tar_extractions == []
    assert host.commands == []
    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_first_install_that_fails_a_signature_leaves_no_root_and_no_record(tmp_path: Path, host: _Host, platform: str) -> None:
    """STL-048: with no previous root, "as it was" is no root at all, and nothing was unpacked under it."""
    source = eztools_lock(tmp_path, host.upstream)
    host.upstream.files[f"{EZ_BASE_URL}LECmd.zip"] = ez_zip("LECmd", b"unsigned")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID: LECmd.zip: LECmd\.(exe|dll)"):
        _handler(source, platform).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert host.published == []
    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


def test_what_is_placed_is_the_file_that_was_verified_not_a_second_unpacking(tmp_path: Path, host: _Host) -> None:
    """STL-049: the archive is changed on disk after its files were checked; the placed bytes are the checked ones."""
    source = eztools_lock(tmp_path, host.upstream)

    def _replace_the_archive_just_verified(path: Path) -> None:
        staging_root = next(parent for parent in path.parents if parent.name == "staging")
        tool = path.relative_to(staging_root).parts[0]
        (staging_root.parent / f"{tool}.zip").write_bytes(ez_zip(tool, b"changed after the check"))

    host.after_verify = _replace_the_archive_just_verified

    _handler(source, "win32").install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert (tmp_path / "tools" / "eztools" / "net" / "LECmd.exe").read_bytes() == b"v1"
    assert len(host.extractions) == len(EZ_TOOL_NAMES), "an archive was unpacked a second time"


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_results_report_the_digest_computed_for_each_archive_and_what_was_verified(tmp_path: Path, host: _Host, platform: str) -> None:
    """11章「出力」: an archive's sha256 is the digest computed (not a lock value) and it carries the signature summary; the runtime keeps its pin."""
    source = eztools_lock(tmp_path, host.upstream)

    result = _handler(source, platform).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    archives = [record for record in result.artifacts if not record.name.startswith("dotnet-")]
    assert [record.sha256 for record in archives] == [sha256_of(host.upstream.files[record.url]) for record in archives]
    expected_files = {tool: 3 if tool == "RECmd" else 2 for tool in (record.name for record in archives)}
    for record in archives:
        assert record.signature is not None
        assert record.signature.signer == "ZimTech LLC"
        assert record.signature.files == expected_files[record.name]
        assert record.signature.timestamped == record.signature.files
        assert record.as_json()["signature"]["signed_at"] == {"earliest": "2026-05-01T00:00:00Z", "latest": "2026-05-01T00:00:00Z"}
    runtime = [record for record in result.artifacts if record.name.startswith("dotnet-")]
    assert all(record.signature is None and record.sha256 for record in runtime)


# ---------------------------------------------------------------------------
# STL-035: the runtime and RECmd/ are replaced, not overlaid; the tarball is unpacked safely
# ---------------------------------------------------------------------------


def test_a_newer_runtime_already_in_place_cannot_survive_an_older_pin(tmp_path: Path, host: _Host) -> None:
    """STL-035: dotnet picks the newest runtime it finds, so nothing but the pinned version may remain.

    An older RECmd/Plugins DLL goes too, as RECmd loads every DLL in that folder. A file
    of another tool in net/ is left alone.
    """
    source = eztools_lock(tmp_path, host.upstream, version="10.0.13")
    root = tmp_path / "tools" / "eztools"
    for stale in (
        root / "dotnet" / "host" / "fxr" / "10.0.14" / "libhostfxr.so",
        root / "dotnet" / "shared" / "Microsoft.NETCore.App" / "10.0.14" / "System.dll",
        root / "net" / "RECmd" / "Plugins" / "RegistryPlugin.Stale.dll",
        root / "net" / "EvtxECmd.dll",
    ):
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_bytes(b"stale")

    _handler(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert sorted(path.name for path in (root / "dotnet" / "host" / "fxr").iterdir()) == ["10.0.13"]
    assert sorted(path.name for path in (root / "dotnet" / "shared" / "Microsoft.NETCore.App").iterdir()) == ["10.0.13"]
    assert not (root / "net" / "RECmd" / "Plugins" / "RegistryPlugin.Stale.dll").exists()
    assert (root / "net" / "EvtxECmd.dll").read_bytes() == b"stale", "a tool this run does not install is not touched"
    assert (root / "net" / "RECmd" / "Plugins" / "RegistryPlugin.A.dll").is_file()


@pytest.mark.parametrize("failure", ["permission", "descendant-not-found", "silent"])
@pytest.mark.parametrize(
    ("platform", "stubborn"),
    [("win32", "RECmd"), ("linux", "RECmd"), ("linux", "dotnet")],
    ids=["windows-recmd", "linux-recmd", "linux-dotnet"],
)
def test_a_previous_tree_that_cannot_be_removed_stops_the_run_and_restores_the_root(
    tmp_path: Path, host: _Host, monkeypatch: pytest.MonkeyPatch, platform: str, stubborn: str, failure: str
) -> None:
    """STL-035: a stale plugin or runtime file that survives the removal would still be loaded, so the run fails instead.

    Three ways a removal leaves the tree behind: a file in use (PermissionError), rmtree
    reporting a file inside the tree as missing while the tree stays (FileNotFoundError, as
    Python 3.12's does), and a removal that returns without removing. The failure is
    injected for the one tree; the rollback's own removal of the root and the cleanup of
    the work directory are left alone.
    """
    source = eztools_lock(tmp_path, host.upstream, payload=b"v1")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    _handler(source, platform).install(tools_root=tools_root, config_path=config_path)
    stale = (
        tools_root
        / "eztools"
        / ("net/RECmd/Plugins/RegistryPlugin.Stale.dll" if stubborn == "RECmd" else "dotnet/shared/Microsoft.NETCore.App/10.0.99/x.dll")
    )
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(b"locked")
    before, config_before = _tree(tools_root), config_path.read_bytes()
    source = eztools_lock(tmp_path, host.upstream, payload=b"v2")
    host.extractions.clear()
    host.published.clear()
    host.tar_extractions.clear()
    host.commands.clear()
    real_rmtree = shutil.rmtree

    def _rmtree(path: Path, *args: object, **kwargs: object) -> None:
        if Path(path).name == stubborn:
            if failure == "permission":
                msg = "simulated: the file is in use"
                raise PermissionError(msg)
            if failure == "descendant-not-found":
                msg = "simulated: a file inside the tree vanished"
                raise FileNotFoundError(msg)
            return
        real_rmtree(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(f"{_EZ_MODULE}.shutil.rmtree", _rmtree)

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_INSTALL_FAILED: (could not remove|the previous) .*{stubborn}"):
        _handler(source, platform).update(tools_root=tools_root, config_path=config_path)

    assert host.published == [], "an archive was placed over the tree that could not be cleared"
    assert host.tar_extractions == []
    assert host.commands == [], "RECmd ran although a stale file was left among the new ones"
    assert config_path.read_bytes() == config_before
    assert _tree(tools_root) == before
    assert stale.read_bytes() == b"locked"


def test_a_previous_tree_that_is_simply_absent_is_not_an_error(tmp_path: Path, host: _Host) -> None:
    """A first install has no RECmd/ or dotnet/ to remove."""
    source = eztools_lock(tmp_path, host.upstream)

    _handler(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert (tmp_path / "tools" / "eztools" / "dotnet" / "dotnet").is_file()


def _runtime_lock(tmp_path: Path, host: _Host, tarball: bytes, *, version: str = "10.0.14") -> SetupLockSource:
    entries = {}
    for name in _LINUX_TOOLS:
        url = f"{EZ_BASE_URL}{name}.zip"
        host.upstream.serve(url, ez_zip(name))
        entries[name] = (None, url, None)
    url = "https://example.invalid/runtime.tar.gz"
    entries["dotnet-linux-x86_64"] = (version, url, host.upstream.serve(url, tarball))
    return write_lock(tmp_path / "setup-tools.lock.yaml", {"eztools": entries})


def _link(name: str, target: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.SYMTYPE
    info.linkname = target
    return info


def _member(name: str, size: int = 1) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.size = size
    return info


@pytest.mark.parametrize(
    "extra",
    [
        lambda _root: _member("/tmp/absolute-escape"),
        lambda _root: _member("../escape"),
        lambda _root: _member("shared/../../escape"),
        lambda _root: _link("dotnet-link", "../../outside"),
        lambda _root: _link("dotnet-abs", "/etc/passwd"),
    ],
    ids=["absolute", "parent-relative", "nested-parent", "link-out", "absolute-link"],
)
def test_a_runtime_tarball_with_a_member_that_would_escape_is_refused(tmp_path: Path, host: _Host, extra: Callable[[Path], tarfile.TarInfo]) -> None:
    """STL-035: the tarball matches the lock, and is still refused: nothing is written outside the root."""
    root = tmp_path / "tools" / "eztools"
    source = _runtime_lock(tmp_path, host, dotnet_tarball(extra=[extra(root)]))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: the .NET runtime archive could not be unpacked safely"):
        _handler(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert not (tmp_path / "escape").exists()
    assert not (tmp_path / "tools" / "escape").exists()
    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()
    assert host.commands == []


@pytest.mark.parametrize("version", ["10.0.13", "10.1.0"])
def test_a_runtime_that_is_not_the_pinned_version_is_refused(tmp_path: Path, host: _Host, version: str) -> None:
    """The lock says 10.0.14; a tarball that holds another framework version is not installed under that name."""
    source = _runtime_lock(tmp_path, host, dotnet_tarball(version), version="10.0.14")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: the runtime archive holds"):
        _handler(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


def test_a_runtime_tarball_without_dotnet_is_refused(tmp_path: Path, host: _Host) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        info = tarfile.TarInfo("shared/Microsoft.NETCore.App/10.0.14/System.dll")
        info.size = 1
        bundle.addfile(info, io.BytesIO(b"x"))
    source = _runtime_lock(tmp_path, host, buffer.getvalue())

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: dotnet not found"):
        _handler(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert not (tmp_path / "tools.yaml").exists()


# ---------------------------------------------------------------------------
# STL-006 / STL-011 / STL-012 / STL-018: the root is restored when anything after the unpacking fails
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_failed_recmd_sync_restores_the_previous_root_and_tools_yaml(tmp_path: Path, host: _Host, platform: str) -> None:
    """STL-006 / STL-018: installed once, then the sync fails; the root (runtime included) and tools.yaml return as they were."""
    source = eztools_lock(tmp_path, host.upstream, payload=b"v1")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    _handler(source, platform).install(tools_root=tools_root, config_path=config_path)
    before, config_before = _tree(tools_root), config_path.read_bytes()

    source = eztools_lock(tmp_path, host.upstream, payload=b"v2")
    host.sync_fails = True
    with pytest.raises(RuntimeError, match=r"^E_SETUP_RECMD_SYNC_FAILED"):
        _handler(source, platform).update(tools_root=tools_root, config_path=config_path)

    assert _tree(tools_root) == before
    assert config_path.read_bytes() == config_before


_DOTNET_RUNTIMECONFIG = b'{"runtimeOptions": {"framework": {"name": "Microsoft.NETCore.App", "version": "10.0.0"}}}'


@pytest.mark.parametrize("exit_code", [0x80008083, 0x80008096])
def test_windows_without_dotnet_stops_with_the_download_page_and_leaves_nothing(tmp_path: Path, host: _Host, exit_code: int) -> None:
    """STL-061 (ADR-0211): the host's "no runtime" exits are ``E_SETUP_DOTNET_NOT_FOUND`` with the download page; a first install leaves no root and no record."""
    source = eztools_lock(tmp_path, host.upstream, payload=_DOTNET_RUNTIMECONFIG)
    host.sync_exit = exit_code

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOTNET_NOT_FOUND") as raised:
        _handler(source, "win32").install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    message = str(raised.value)
    assert "Microsoft.NETCore.App 10.0.0" in message
    assert "https://dotnet.microsoft.com/download/dotnet/10.0" in message
    assert "setup-tools install --tool eztools" in message
    assert "sync refused" in message
    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


@pytest.mark.parametrize("exit_code", [131, 150])
def test_linux_with_a_runtime_too_old_for_the_tools_stops_pointing_at_the_releases_url_and_pin(tmp_path: Path, host: _Host, exit_code: int) -> None:
    """STL-061 (ADR-0211): the low bytes of the host's "no runtime" exits stop with the releases URL and pin advice, with no download page."""
    source = eztools_lock(tmp_path, host.upstream, payload=_DOTNET_RUNTIMECONFIG)
    host.sync_exit = exit_code

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOTNET_NOT_FOUND") as raised:
        _handler(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    message = str(raised.value)
    assert "Microsoft.NETCore.App 10.0.0" in message
    assert "installed runtime is 10.0.14" in message
    assert "eztools.dotnet_releases_url" in message
    assert "setup-tools pin --tool eztools" in message
    assert "setup-tools update --tool eztools" in message
    assert "sync refused" in message
    assert "dotnet.microsoft.com" not in message
    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


@pytest.mark.parametrize(("platform", "exit_code"), [("win32", 0x80008083), ("linux", 150)])
def test_an_update_stopped_for_lack_of_dotnet_restores_the_previous_root_and_tools_yaml(
    tmp_path: Path, host: _Host, platform: str, exit_code: int
) -> None:
    """STL-061 (ADR-0211): the stop is rolled back like ``E_SETUP_RECMD_SYNC_FAILED``: the installed root and tools.yaml return as they were."""
    source = eztools_lock(tmp_path, host.upstream, payload=_DOTNET_RUNTIMECONFIG)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    _handler(source, platform).install(tools_root=tools_root, config_path=config_path)
    before, config_before = _tree(tools_root), config_path.read_bytes()

    host.sync_exit = exit_code
    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOTNET_NOT_FOUND"):
        _handler(source, platform).update(tools_root=tools_root, config_path=config_path)

    assert _tree(tools_root) == before
    assert config_path.read_bytes() == config_before


@pytest.mark.parametrize(("platform", "exit_code"), [("win32", 1), ("win32", 0x80008094), ("win32", 150), ("linux", 1), ("linux", 148)])
def test_a_sync_failing_for_another_reason_still_stops(tmp_path: Path, host: _Host, platform: str, exit_code: int) -> None:
    """STL-061: any other non-zero exit restores the root; on Windows 150 is not the 32-bit code, on Linux 148 is 0x80008094's low byte."""
    source = eztools_lock(tmp_path, host.upstream, payload=_DOTNET_RUNTIMECONFIG)
    host.sync_exit = exit_code

    with pytest.raises(RuntimeError, match=r"^E_SETUP_RECMD_SYNC_FAILED"):
        _handler(source, platform).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_first_install_whose_sync_fails_leaves_no_root(tmp_path: Path, host: _Host, platform: str) -> None:
    """STL-011: the runtime and archives unpacked into a new root go with the failed run."""
    source = eztools_lock(tmp_path, host.upstream)
    host.sync_fails = True

    with pytest.raises(RuntimeError, match=r"^E_SETUP_RECMD_SYNC_FAILED"):
        _handler(source, platform).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_failed_group_record_restores_the_root_and_leaves_tools_yaml_unchanged(
    tmp_path: Path, host: _Host, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """STL-012: the failure is injected at the rename that publishes the composed file, the one place part of a group could show."""
    source = eztools_lock(tmp_path, host.upstream, payload=b"v1")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    _handler(source, platform).install(tools_root=tools_root, config_path=config_path)
    before, config_before = _tree(tools_root), config_path.read_bytes()
    source = eztools_lock(tmp_path, host.upstream, payload=b"v2")

    def _fail_to_publish(_tmp_path: Path, _path: Path) -> None:
        msg = "E_SETUP_INSTALL_FAILED: simulated tools.yaml rename failure"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.config.replace_with_retry", _fail_to_publish)

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        _handler(source, platform).update(tools_root=tools_root, config_path=config_path)

    assert config_path.read_bytes() == config_before
    assert [path.name for path in tmp_path.glob("tools.yaml.*")] == [], "a draft config file was left beside the real one"
    assert _tree(tools_root) == before


# ---------------------------------------------------------------------------
# The archives' own contents
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["win32", "linux"])
@pytest.mark.parametrize(
    ("members", "code"),
    [
        (["MFTECmd.runtimeconfig.json"], "E_SETUP_SIGNATURE_INVALID"),  # no executable of its own to verify
        (["MFTECmd.dll/", "MFTECmd.exe/", "MFTECmd.runtimeconfig.json"], "E_SETUP_SIGNATURE_INVALID"),  # directories named like the files
        (
            ["../MFTECmd.dll", "../MFTECmd.exe", "MFTECmd.runtimeconfig.json"],
            "E_SETUP_INSTALL_FAILED",
        ),  # paths that would leave the staging directory
    ],
    ids=["absent", "directory-entry", "parent-relative"],
)
def test_an_archive_without_a_plain_file_for_its_tool_is_refused_before_anything_is_published(
    tmp_path: Path, host: _Host, platform: str, members: list[str], code: str
) -> None:
    """Only a verified regular file may be recorded as a tool: an archive without its own executable, or one that cannot be unpacked safely, is refused."""
    source = eztools_lock(tmp_path, host.upstream)
    host.upstream.files[f"{EZ_BASE_URL}MFTECmd.zip"] = ez_zip("MFTECmd", members=members)

    with pytest.raises(RuntimeError, match=rf"^{code}"):
        _handler(source, platform).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert host.published == []
    assert host.tar_extractions == []
    assert host.commands == []
    assert not (tmp_path / "tools" / "eztools").exists()
    assert not (tmp_path / "tools.yaml").exists()


def test_the_zip_member_is_found_where_the_real_archives_put_it(tmp_path: Path, host: _Host) -> None:
    """RECmd sits in its own folder, AmcacheParser and the rest at the root (what the recorded paths follow)."""
    source = eztools_lock(tmp_path, host.upstream)

    _handler(source, "win32").install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    recorded = yaml.safe_load((tmp_path / "tools.yaml").read_text(encoding="utf-8"))["tools"]
    assert recorded["amcache_parser"].endswith("/net/AmcacheParser.exe")
    assert recorded["recmd"].endswith("/net/RECmd/RECmd.exe")


# ---------------------------------------------------------------------------
# STL-019: what list and --dry-run say
# ---------------------------------------------------------------------------


def test_list_names_the_sources_pin_resolves_from_and_the_tools_each_platform_installs(tmp_path: Path) -> None:
    """STL-019: Linux adds the runtime's release metadata and drops PECmd; the fields keep their shape."""
    settings = SetupToolsSettings().eztools
    source = SetupLockSource(tmp_path / "none.yaml")

    assert _handler(source).listed_source() == {
        "download_base_url": settings.download_base_url,
        "dotnet_releases_url": settings.dotnet_releases_url,
        "tools": list(_LINUX_TOOLS),
    }
    assert _handler(source, "win32").listed_source() == {"download_base_url": settings.download_base_url, "tools": list(EZ_TOOL_NAMES)}


@pytest.mark.parametrize(
    ("platform", "machine", "names", "runtime"),
    [
        ("linux", "x86_64", [*_LINUX_TOOLS, "dotnet-linux-x86_64"], "10.0.14"),
        ("linux", "aarch64", [*_LINUX_TOOLS, "dotnet-linux-aarch64"], "10.0.14"),
        ("win32", "AMD64", list(EZ_TOOL_NAMES), None),
    ],
)
def test_dry_run_reports_the_pinned_artifacts_this_platform_installs(
    tmp_path: Path, host: _Host, platform: str, machine: str, names: list[str], runtime: str | None
) -> None:
    source = eztools_lock(tmp_path, host.upstream)
    handler = _handler(source, platform, machine)

    for step in (handler.plan_install(), handler.plan_update()):
        assert step.source == SetupToolsSettings().eztools.download_base_url
        assert step.pinned is not None
        assert [record.name for record in step.pinned] == names
        assert ("PECmd" in step.summary) == (platform == "win32")
        # The lock holds no digest for an archive (it is verified by signature) and one for the runtime.
        assert all(("sha256" in record.as_json()) == record.name.startswith("dotnet-") for record in step.pinned)
        assert all("signature" not in record.as_json() for record in step.pinned), "a signature is only known once an install has verified it"
        assert "ZimTech LLC" in step.summary
        assert (f".NET {runtime} runtime" in step.summary) == (runtime is not None)


def test_dry_run_of_an_unpinned_or_unsupported_host_does_not_fail(tmp_path: Path, host: _Host) -> None:
    """The preview fetches nothing; it says why, so --all keeps every other tool's plan."""
    unpinned = _handler(SetupLockSource(tmp_path / "none.yaml")).plan_install()
    refused = _handler(eztools_lock(tmp_path, host.upstream), machine="riscv64").plan_install()

    assert unpinned.pinned is None
    assert unpinned.summary.startswith("Not pinned: E_SETUP_NOT_PINNED")
    assert refused.pinned is None
    assert refused.summary.startswith("Cannot be installed on this host: E_SETUP_NOT_IMPLEMENTED")
    assert host.upstream.requests == []
