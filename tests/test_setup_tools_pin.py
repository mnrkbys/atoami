# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools pin`` and the choice of artifact per environment (14章 STL-020, STL-030..STL-034).

Nothing is downloaded: release metadata and the files themselves are
replaced, so each test says what upstream publishes and what the files really are.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami import atomic_io
from atoami.cli import main
from atoami.cli._common import format_error_text
from atoami.tool_setup import base, signature
from atoami.tool_setup import lock as lock_module
from atoami.tool_setup.lock import SetupLock, SetupLockSource, load_setup_lock
from atoami.tool_setup.pin import PINNABLE_TOOLS, pin_tools
from atoami.tool_setup.requirements import RequirementsSource
from atoami.tool_setup.resolve import (
    resolve_evtx_dump,
    resolve_hayabusa,
    resolve_pstrings,
    resolve_rg,
    select_evtx_dump_windows_asset,
    select_hayabusa_windows_asset,
)
from atoami.tool_setup.settings import SetupToolsSettings
from tests.setup_lock_support import (
    DOWNLOAD_FILE,
    EZ_BASE_URL,
    EZ_TOOL_NAMES,
    EZ_ZIP_MEMBERS,
    FakePypi,
    FakeUv,
    dotnet_releases_document,
    ez_zip,
    sha256_of,
)
from tests.subprocess_support import patch_subprocess

if TYPE_CHECKING:
    from collections.abc import Callable

_RESOLVE = "atoami.tool_setup.resolve"

#: Asset names of the real releases, Hayabusa 4.1.0 and evtx 0.12.3.
_HAYABUSA_ASSETS = [
    "hayabusa-4.1.0-all-platforms.zip",
    "hayabusa-4.1.0-lin-aarch64-gnu.zip",
    "hayabusa-4.1.0-lin-aarch64-musl.zip",
    "hayabusa-4.1.0-lin-x64-gnu.zip",
    "hayabusa-4.1.0-lin-x64-musl.zip",
    "hayabusa-4.1.0-mac-aarch64.zip",
    "hayabusa-4.1.0-mac-x64.zip",
    "hayabusa-4.1.0-win-aarch64-live-response.zip",
    "hayabusa-4.1.0-win-aarch64.zip",
    "hayabusa-4.1.0-win-x64-live-response.zip",
    "hayabusa-4.1.0-win-x64.zip",
    "hayabusa-4.1.0-win-x86-live-response.zip",
    "hayabusa-4.1.0-win-x86.zip",
]
_EVTX_ASSETS = [
    "evtx_dump-v0.12.3-aarch64-apple-darwin",
    "evtx_dump-v0.12.3-aarch64-unknown-linux-gnu",
    "evtx_dump-v0.12.3-x86_64-apple-darwin",
    "evtx_dump-v0.12.3-x86_64-unknown-linux-gnu",
    "evtx_dump-v0.12.3-x86_64-unknown-linux-musl",
    "evtx_dump-v0.12.3.exe",
]

_PSTRINGS_ASSETS = [
    "SHA256SUMS-x86_64-unknown-linux-gnu.txt",
    "pstrings-v0.1.46-aarch64-apple-darwin.tar.gz",
    "pstrings-v0.1.46-aarch64-pc-windows-msvc.zip",
    "pstrings-v0.1.46-aarch64-unknown-linux-gnu.tar.gz",
    "pstrings-v0.1.46-x86_64-apple-darwin.tar.gz",
    "pstrings-v0.1.46-x86_64-pc-windows-msvc.zip",
    "pstrings-v0.1.46-x86_64-unknown-linux-gnu.tar.gz",
]

_RG_ASSETS = [
    "ripgrep-15.2.0-aarch64-apple-darwin.tar.gz",
    "ripgrep-15.2.0-aarch64-pc-windows-msvc.zip",
    "ripgrep-15.2.0-aarch64-unknown-linux-gnu.tar.gz",
    "ripgrep-15.2.0-aarch64-unknown-linux-musl.tar.gz",
    "ripgrep-15.2.0-x86_64-pc-windows-gnu.zip",
    "ripgrep-15.2.0-x86_64-pc-windows-msvc.zip",
    "ripgrep-15.2.0-x86_64-unknown-linux-musl.tar.gz",
    "ripgrep-15.2.0-x86_64-unknown-linux-musl.tar.gz.sha256",
    "ripgrep_15.2.0-1_amd64.deb",
]

_JUNTEI_ASSETS = [f"juntei-1.5.1-{target}.zip" for target in ("win-x64", "win-aarch64", "lin-x64-musl", "lin-aarch64-musl")]

_YARA_X_ASSETS = [
    "yara-x-capi-v1.23.0-x86_64-pc-windows-msvc.zip",
    "yara-x-v1.23.0-aarch64-apple-darwin.tar.gz",
    "yara-x-v1.23.0-aarch64-unknown-linux-gnu.tar.gz",
    "yara-x-v1.23.0-x86_64-apple-darwin.tar.gz",
    "yara-x-v1.23.0-x86_64-pc-windows-msvc.zip",
    "yara-x-v1.23.0-x86_64-unknown-linux-gnu.tar.gz",
]

_CAPA_ASSETS = [
    "capa-v10.0.0-linux-arm64.zip",
    "capa-v10.0.0-linux-py313.zip",
    "capa-v10.0.0-linux.zip",
    "capa-v10.0.0-macos-arm64.zip",
    "capa-v10.0.0-macos.zip",
    "capa-v10.0.0-windows.zip",
]

_FLOSS_ASSETS = ["floss-v3.2.0-linux.zip", "floss-v3.2.0-macos.zip", "floss-v3.2.0-windows.zip"]

_DIE_ASSETS = [
    "DetectItEasy-fedora-qt5-aarch64.rpm",
    "die_4.0.0_noble_amd64.deb",
    "die_win32_4.0.0.zip",
    "die_win64_4.0.0.zip",
    "die_win64_qt6_4.0.0.zip",
    "die_winarm64_qt6_4.0.0.zip",
]

_MEMPROCFS_ASSETS = [
    "MemProcFS_files_and_binaries-win_x64-latest.zip",
    "MemProcFS_files_and_binaries_v5.19.5-linux_aarch64-20261123.tar.gz",
    "MemProcFS_files_and_binaries_v5.19.5-linux_x64-20261123.tar.gz",
    "MemProcFS_files_and_binaries_v5.19.5-macOS-20261123.zip",
    "MemProcFS_files_and_binaries_v5.19.5-win_x64-20261123.zip",
]

_BASE = "https://example.invalid/"


_SEVENZIP_ASSETS = ["7z2606-x64.msi", "7z2606-linux-x64.tar.xz", "7z2606-x64.exe"]


def _release(tag: str, names: list[str], *, digests: dict[str, str] | None = None) -> dict[str, object]:
    assets = []
    for name in names:
        asset: dict[str, object] = {"name": name, "browser_download_url": f"{_BASE}{name}"}
        if digests is not None and name in digests:
            asset["digest"] = f"sha256:{digests[name]}"
        assets.append(asset)
    return {"tag_name": tag, "assets": assets}


class _Upstream:
    """The release feeds and the bytes behind every URL."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.releases: dict[str, dict[str, object]] = {}
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []
        self.dotnet: dict[str, object] = {}
        #: Executables the fake signature check refuses, by file name, and every one it was asked about.
        self.unsigned: set[str] = set()
        self.verified: list[Path] = []
        self.uv = FakeUv(monkeypatch)
        self.pypi = FakePypi(monkeypatch)
        monkeypatch.setattr(signature, "verify_file", self._verify)
        monkeypatch.setattr(f"{_RESOLVE}.fetch_latest_github_release", self._release)
        monkeypatch.setattr(f"{_RESOLVE}.fetch_json_document", lambda _url: self.dotnet)
        monkeypatch.setattr(f"{_RESOLVE}.fetch_json_value", self._node_index)
        monkeypatch.setattr(f"{_RESOLVE}.fetch_text", self._node_sums)
        monkeypatch.setattr(DOWNLOAD_FILE, self._download)

    def _release(self, release_url: str, *, tool_key: str) -> dict[str, object]:
        del release_url
        return self.releases[tool_key]

    def _node_index(self, url: str) -> object:
        """nodejs.org's ``index.json``: newest first, a version 27 pre-release, then the 26 line (the newest LTS is 26.13.1) and an older LTS line."""
        assert url == "https://nodejs.org/dist/index.json"
        files = ["linux-arm64", "linux-x64", "win-x64-zip", "osx-arm64-tar"]
        return [
            {"version": "v27.0.0-alpha.1", "lts": False, "files": files},
            {"version": "v26.13.1", "lts": "Lithium", "files": files},
            {"version": "v26.12.1", "lts": False, "files": files},
            {"version": "v24.22.3", "lts": "Krypton", "files": files},
        ]

    def _node_sums(self, url: str) -> str:
        """``SHASUMS256.txt`` of Node.js 26.13.1, with the digest of the content each archive URL serves."""
        assert url == "https://nodejs.org/dist/v26.13.1/SHASUMS256.txt"
        names = ("node-v26.13.1-linux-arm64.tar.xz", "node-v26.13.1-linux-x64.tar.xz", "node-v26.13.1-win-x64.zip", "node-v26.13.1.tar.gz")
        return "".join(f"{sha256_of(f'content of https://nodejs.org/dist/v26.13.1/{name}'.encode())}  {name}\n" for name in names)

    def _download(self, url: str, target: Path) -> None:
        self.requests.append(url)
        tool = url.removeprefix(EZ_BASE_URL).removesuffix(".zip")
        default = ez_zip(tool) if url.startswith(EZ_BASE_URL) and tool in EZ_TOOL_NAMES else f"content of {url}".encode()
        target.write_bytes(self.files.get(url, default))

    def _verify(self, path: Path) -> signature.FileSignature:
        self.verified.append(path)
        if path.name in self.unsigned:
            raise signature.SignatureFailure("unsigned")  # noqa: EM101 -- a failure kind, not a message
        return signature.FileSignature(signer=signature.SIGNER_COMMON_NAME, signed_at=datetime(2026, 5, 1, tzinfo=UTC))

    def serve_defaults(self) -> None:
        """Every default asset, with the digest GitHub would publish for the content served."""
        for tool_key, tag, names in (
            ("hayabusa", "v4.1.0", _HAYABUSA_ASSETS),
            ("evtx_dump", "v0.12.3", _EVTX_ASSETS),
            ("pstrings", "v0.1.46", _PSTRINGS_ASSETS),
            ("rg", "15.2.0", _RG_ASSETS),
            ("juntei", "v1.5.1", _JUNTEI_ASSETS),
            ("yara_x", "v1.23.0", _YARA_X_ASSETS),
            ("capa", "v10.0.0", _CAPA_ASSETS),
            ("floss", "v3.2.0", _FLOSS_ASSETS),
            ("die", "4.0.0", _DIE_ASSETS),
            ("memprocfs", "v5.19", _MEMPROCFS_ASSETS),
            ("sevenzip", "26.06", _SEVENZIP_ASSETS),
            # One release stands for both of Tesseract's feeds: each selector takes its own file by name.
            ("tesseract", "5.5.6", ["tesseract-ocr-w64-setup-5.5.6.20261219.exe", "tesseract-5.5.6_lept-1.87-x86_64.AppImage"]),
        ):
            digests = {name: sha256_of(f"content of {_BASE}{name}".encode()) for name in names}
            self.releases[tool_key] = _release(tag, names, digests=digests)
        self.serve_dotnet("10.0.14")

    def serve_dotnet(self, version: str) -> None:
        """Microsoft's release metadata for ``version``, with the SHA-512 of the content each URL serves."""
        self.dotnet = dotnet_releases_document(
            version,
            {
                rid: (url, f"content of {url}".encode())
                for rid, url in (
                    ("linux-x64", f"https://example.invalid/dotnet-runtime-{version}-linux-x64.tar.gz"),
                    ("linux-arm64", f"https://example.invalid/dotnet-runtime-{version}-linux-arm64.tar.gz"),
                )
            },
        )


def _pin(tmp_path: Path, *tools: str, check: bool = False) -> tuple[Any, Path]:
    lock_path = tmp_path / "setup-tools.lock.yaml"
    requirements_source = RequirementsSource(tmp_path / "volatility3-requirements.txt")
    speakeasy_source = RequirementsSource(tmp_path / "speakeasy-requirements.txt", "speakeasy")
    report = pin_tools(
        list(tools),
        SetupToolsSettings(),
        SetupLockSource(lock_path),
        requirements_source,
        check=check,
        speakeasy_source=speakeasy_source,
    )  # type: ignore[arg-type]
    return report, lock_path


# ---------------------------------------------------------------------------
# STL-020: the artifact chosen for each environment
# ---------------------------------------------------------------------------


def test_pin_chooses_each_environments_own_asset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-020: gnu over musl on Linux (ADR-0029); the live-response, all-platforms and other-OS zips are never taken."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()

    _report, lock_path = _pin(tmp_path, "hayabusa", "evtx_dump", "pstrings", "rg", "yara_x", "capa", "floss", "die")

    lock = load_setup_lock(lock_path)
    assert lock is not None
    urls = {tool: {key: artifact.url.removeprefix(_BASE) for key, artifact in artifacts.items()} for tool, artifacts in lock.tools.items()}
    assert urls["hayabusa"] == {
        "windows-x64": "hayabusa-4.1.0-win-x64.zip",
        "linux-x86_64": "hayabusa-4.1.0-lin-x64-gnu.zip",
        "linux-aarch64": "hayabusa-4.1.0-lin-aarch64-gnu.zip",
    }
    assert urls["evtx_dump"] == {
        "windows-x64": "evtx_dump-v0.12.3.exe",
        "linux-x86_64": "evtx_dump-v0.12.3-x86_64-unknown-linux-gnu",
        "linux-aarch64": "evtx_dump-v0.12.3-aarch64-unknown-linux-gnu",
    }
    assert urls["pstrings"] == {
        "windows-x64": "pstrings-v0.1.46-x86_64-pc-windows-msvc.zip",
        "linux-x86_64": "pstrings-v0.1.46-x86_64-unknown-linux-gnu.tar.gz",
        "linux-aarch64": "pstrings-v0.1.46-aarch64-unknown-linux-gnu.tar.gz",
    }
    assert {artifact.version for artifact in lock.tools["pstrings"].values()} == {"0.1.46"}
    # Linux takes the static musl builds (no x86_64 gnu build is published); the .sha256 and .deb files are never taken.
    assert urls["rg"] == {
        "windows-x64": "ripgrep-15.2.0-x86_64-pc-windows-msvc.zip",
        "linux-x86_64": "ripgrep-15.2.0-x86_64-unknown-linux-musl.tar.gz",
        "linux-aarch64": "ripgrep-15.2.0-aarch64-unknown-linux-musl.tar.gz",
    }
    assert {artifact.version for artifact in lock.tools["rg"].values()} == {"15.2.0"}
    # AFT-015: the gnu builds on Linux, and never the `yara-x-capi-` C library archive.
    assert urls["yara_x"] == {
        "windows-x64": "yara-x-v1.23.0-x86_64-pc-windows-msvc.zip",
        "linux-x86_64": "yara-x-v1.23.0-x86_64-unknown-linux-gnu.tar.gz",
        "linux-aarch64": "yara-x-v1.23.0-aarch64-unknown-linux-gnu.tar.gz",
    }
    assert {artifact.version for artifact in lock.tools["yara_x"].values()} == {"1.23.0"}
    # FTL-013: capa's self-contained zips (never the `linux-py313` one), and no aarch64 FLOSS because upstream publishes none.
    assert urls["capa"] == {
        "windows-x64": "capa-v10.0.0-windows.zip",
        "linux-x86_64": "capa-v10.0.0-linux.zip",
        "linux-aarch64": "capa-v10.0.0-linux-arm64.zip",
    }
    assert urls["floss"] == {"windows-x64": "floss-v3.2.0-windows.zip", "linux-x86_64": "floss-v3.2.0-linux.zip"}
    # FTL-014: Detect It Easy is pinned for Windows only, the Qt5 x64 zip (not the Qt6, 32-bit or ARM ones, nor a Linux package).
    assert urls["die"] == {"windows-x64": "die_win64_4.0.0.zip"}
    assert {artifact.version for artifact in lock.tools["die"].values()} == {"4.0.0"}
    assert {artifact.version for artifact in lock.tools["capa"].values()} == {"10.0.0"}
    assert {artifact.version for artifact in lock.tools["floss"].values()} == {"3.2.0"}
    assert {artifact.version for artifact in lock.tools["hayabusa"].values()} == {"4.1.0"}
    assert {artifact.version for artifact in lock.tools["evtx_dump"].values()} == {"0.12.3"}


def test_hayabusa_windows_prefers_the_standard_zip_over_live_response() -> None:
    release = _release("v3.9.0", ["hayabusa-3.9.0-win-x64-live-response.zip", "hayabusa-3.9.0-win-x64.zip"])

    assert select_hayabusa_windows_asset(release)["name"] == "hayabusa-3.9.0-win-x64.zip"


def test_hayabusa_windows_takes_live_response_only_when_there_is_no_standard_zip() -> None:
    release = _release("v3.9.0", ["hayabusa-3.9.0-win-x64-live-response.zip"])

    assert select_hayabusa_windows_asset(release)["name"] == "hayabusa-3.9.0-win-x64-live-response.zip"


def test_a_hayabusa_release_with_only_a_source_zip_cannot_be_pinned() -> None:
    release = _release("v2.0.0", ["hayabusa-2.0.0-source.zip"])

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED"):
        select_hayabusa_windows_asset(release)


def test_evtx_dump_windows_prefers_the_single_executable_name() -> None:
    release = _release("v0.11.2", ["evtx_dump-v0.11.2.zip", "evtx_dump-v0.11.2.exe"])

    assert select_evtx_dump_windows_asset(release)["name"] == "evtx_dump-v0.11.2.exe"


def test_an_evtx_dump_release_without_a_windows_executable_cannot_be_pinned() -> None:
    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED"):
        select_evtx_dump_windows_asset(_release("v0.11.2", ["evtx_dump-v0.11.2.zip"]))


@pytest.mark.parametrize("resolver", [resolve_hayabusa, resolve_evtx_dump, resolve_pstrings, resolve_rg])
def test_a_release_missing_one_environments_build_cannot_be_pinned(monkeypatch: pytest.MonkeyPatch, resolver: Callable[[str], object]) -> None:
    """A lock with a hole in it would fail later, on the host that needs the missing entry."""
    upstream = _Upstream(monkeypatch)
    upstream.releases["hayabusa"] = _release("v1.0.0", ["hayabusa-1.0.0-win-x64.zip"])
    upstream.releases["evtx_dump"] = _release("v1.0.0", ["evtx_dump-v1.0.0.exe"])
    upstream.releases["pstrings"] = _release("v1.0.0", ["pstrings-v1.0.0-x86_64-pc-windows-msvc.zip"])
    upstream.releases["rg"] = _release("1.0.0", ["ripgrep-1.0.0-x86_64-pc-windows-msvc.zip"])
    upstream.releases["yara_x"] = _release("v1.0.0", ["yara-x-v1.0.0-x86_64-pc-windows-msvc.zip"])

    with pytest.raises(RuntimeError, match=r"(?i)^E_SETUP_DOWNLOAD_FAILED: no .*Linux"):
        resolver("https://github.com/x/y/releases")


# ---------------------------------------------------------------------------
# EZ Tools and the .NET runtime
# ---------------------------------------------------------------------------


def test_pin_resolves_the_five_zips_and_both_runtimes_with_microsofts_hash_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-034 / STL-050 for EZ Tools: the zips carry no version, hash or lock digest (their signatures are verified); the runtimes carry a version and a digest and are cross-checked."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()

    report, lock_path = _pin(tmp_path, "eztools")

    lock = load_setup_lock(lock_path)
    assert lock is not None
    eztools = lock.tools["eztools"]
    assert list(eztools) == ["RECmd", "LECmd", "JLECmd", "MFTECmd", "AmcacheParser", "dotnet-linux-x86_64", "dotnet-linux-aarch64"]
    assert eztools["RECmd"].url == "https://download.ericzimmermanstools.com/net/RECmd.zip"
    assert all(eztools[name].version is None and eztools[name].sha256 is None for name in list(eztools)[:5])
    assert all(eztools[name].sha256 for name in ("dotnet-linux-x86_64", "dotnet-linux-aarch64"))
    assert eztools["dotnet-linux-x86_64"].version == "10.0.14"
    assert eztools["dotnet-linux-x86_64"].url == "https://example.invalid/dotnet-runtime-10.0.14-linux-x64.tar.gz"
    assert eztools["dotnet-linux-aarch64"].url.endswith("linux-arm64.tar.gz")
    assert report.written


def test_pin_records_the_sha256_of_unsigned_code_only_for_the_archives_that_hold_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-053: AmcacheParser's unsigned .dll and its .so and .dylib are pinned by path; the archives without unsigned code get no map."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    members = [*EZ_ZIP_MEMBERS["AmcacheParser"], "e_sqlite3.dll", "libe_sqlite3.so", "libe_sqlite3.dylib"]
    upstream.files[f"{EZ_BASE_URL}AmcacheParser.zip"] = ez_zip("AmcacheParser", b"lib", members=members)
    upstream.unsigned = {"e_sqlite3.dll"}

    report, lock_path = _pin(tmp_path, "eztools")

    lock = load_setup_lock(lock_path)
    assert lock is not None
    digest = sha256_of(b"lib")
    assert lock.tools["eztools"]["AmcacheParser"].unsigned_files == {"e_sqlite3.dll": digest, "libe_sqlite3.dylib": digest, "libe_sqlite3.so": digest}
    assert all(lock.tools["eztools"][name].unsigned_files is None for name in EZ_TOOL_NAMES if name != "AmcacheParser")
    reported = next(result for result in report.results if result.artifact == "AmcacheParser")
    assert reported.current is not None
    assert reported.current["unsigned_files"] == lock.tools["eztools"]["AmcacheParser"].unsigned_files

    # The same upstream again changes nothing; a replaced library is an update of that zip alone.
    again, _ = _pin(tmp_path, "eztools", check=True)
    assert not again.changed
    upstream.files[f"{EZ_BASE_URL}AmcacheParser.zip"] = ez_zip("AmcacheParser", b"other", members=members)
    moved, _ = _pin(tmp_path, "eztools", check=True)
    assert [(result.artifact, result.status) for result in moved.results if result.status != "unchanged"] == [("AmcacheParser", "updated")]


def test_pin_does_not_pin_a_tools_own_executable_that_has_no_signature(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-053: the tool's own .dll is never excused by a pin, so the pin stops and the lock is not touched."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    upstream.unsigned = {"LECmd.dll"}
    before = _lock_and_drafts(tmp_path)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID: LECmd.zip: LECmd.dll"):
        _pin(tmp_path, "eztools")

    assert _lock_and_drafts(tmp_path) == before


def test_pin_picks_the_runtime_tarball_by_name_when_the_apphost_pack_shares_its_rid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-054: .NET 10 lists dotnet-apphost-pack-… beside dotnet-runtime-… for each rid, so the rid alone does not choose."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    files = upstream.dotnet["releases"][0]["runtime"]["files"]  # type: ignore[index]
    apphost = [
        {
            **entry,
            "name": str(entry["name"]).replace("dotnet-runtime-", "dotnet-apphost-pack-"),
            "url": str(entry["url"]).replace("runtime", "apphost"),
        }
        for entry in files
    ]
    files[:0] = apphost

    _, lock_path = _pin(tmp_path, "eztools")

    lock = load_setup_lock(lock_path)
    assert lock is not None
    assert lock.tools["eztools"]["dotnet-linux-x86_64"].url == "https://example.invalid/dotnet-runtime-10.0.14-linux-x64.tar.gz"
    assert lock.tools["eztools"]["dotnet-linux-aarch64"].url == "https://example.invalid/dotnet-runtime-10.0.14-linux-arm64.tar.gz"


@pytest.mark.parametrize("copies", [0, 2], ids=["none", "several"])
def test_pin_stops_when_there_is_not_exactly_one_runtime_tarball_of_the_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copies: int) -> None:
    """STL-054: no tarball of that name, or more than one, is E_SETUP_DOWNLOAD_FAILED with the lock unchanged."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    files = upstream.dotnet["releases"][0]["runtime"]["files"]  # type: ignore[index]
    named = next(entry for entry in files if entry["name"] == "dotnet-runtime-linux-x64.tar.gz")
    files[:] = [entry for entry in files if entry is not named]
    files.extend(dict(named) for _ in range(copies))
    before = _lock_and_drafts(tmp_path)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: .*dotnet-runtime-linux-x64.tar.gz"):
        _pin(tmp_path, "eztools")

    assert _lock_and_drafts(tmp_path) == before


def test_a_runtime_that_is_not_what_microsoft_published_stops_the_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-034: the SHA-512 in the release metadata is compared with the file's; the lock is not touched."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    _pin(tmp_path, "eztools")
    before = _lock_and_drafts(tmp_path)
    tampered = "https://example.invalid/dotnet-runtime-10.0.14-linux-arm64.tar.gz"
    upstream.files[tampered] = b"not what Microsoft published"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH") as raised:
        _pin(tmp_path, "eztools")

    assert tampered in str(raised.value)
    assert "SHA-512" in str(raised.value)
    assert "the hash Microsoft publishes" in str(raised.value)
    assert _lock_and_drafts(tmp_path) == before


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"latest-runtime": "10.0.14", "releases": []},
        {"latest-runtime": "10.0.14", "releases": [{"runtime": {"version": "10.0.14", "files": []}}]},
        {
            "latest-runtime": "10.0.14",
            "releases": [
                {"runtime": {"version": "10.0.14", "files": [{"name": "dotnet-runtime-linux-x64.tar.gz", "rid": "linux-x64", "url": "https://x/a"}]}}
            ],
        },
    ],
    ids=["empty", "no-releases", "no-files", "no-hash-and-no-arm64"],
)
def test_release_metadata_without_the_latest_runtime_or_a_hash_cannot_be_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, object]
) -> None:
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    upstream.dotnet = document
    before = _lock_and_drafts(tmp_path)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED"):
        _pin(tmp_path, "eztools")

    assert _lock_and_drafts(tmp_path) == before


def test_a_new_runtime_moves_only_the_runtime_entries_of_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The zips stay unchanged; the runtime goes from 10.0.14 to 10.0.15 and the report says so."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    _pin(tmp_path, "eztools")
    upstream.serve_dotnet("10.0.15")

    report, _ = _pin(tmp_path, "eztools")

    statuses = {result.artifact: result.status for result in report.results}
    assert {name: status for name, status in statuses.items() if not name.startswith("dotnet-")} == dict.fromkeys(
        ("RECmd", "LECmd", "JLECmd", "MFTECmd", "AmcacheParser"), "unchanged"
    )
    assert {statuses["dotnet-linux-x86_64"], statuses["dotnet-linux-aarch64"]} == {"updated"}
    moved = next(result for result in report.results if result.artifact == "dotnet-linux-x86_64")
    assert moved.previous is not None
    assert (moved.previous["version"], moved.current["version"]) == ("10.0.14", "10.0.15")


# ---------------------------------------------------------------------------
# STL-030: pin touches nothing but the lock
# ---------------------------------------------------------------------------


def _snapshot(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def test_pin_touches_no_installation_and_no_tools_yaml_and_unpacks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """STL-030, through the CLI: the tools root and config/tools.yaml are byte-for-byte what they were."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    tools_root = tmp_path / "tools"
    (tools_root / "hayabusa" / "3.9.0").mkdir(parents=True)
    (tools_root / "hayabusa" / "3.9.0" / "hayabusa.exe").write_bytes(b"installed")
    tools_yaml = tmp_path / "tools.yaml"
    tools_yaml.write_text("tools:\n  hayabusa: tools/hayabusa/3.9.0/hayabusa.exe\n", encoding="utf-8")
    before = (_snapshot(tools_root), tools_yaml.read_bytes())

    def _no_unpacking(*_args: object, **_kwargs: object) -> None:
        pytest.fail("pin unpacked an archive")

    monkeypatch.setattr("atoami.tool_setup._download.extract_zip", _no_unpacking)
    patch_subprocess(monkeypatch, base, "run", _no_unpacking)

    rc = main(
        [
            "setup-tools",
            "pin",
            "--all",
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(tmp_path / "setup-tools.lock.yaml"),
            "--volatility3-requirements",
            str(tmp_path / "volatility3-requirements.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ],
    )

    assert rc == 0
    assert json.loads(capsys.readouterr().out)["written"] is True
    assert (_snapshot(tools_root), tools_yaml.read_bytes()) == before
    assert [path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")] == []


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_pin_pins_every_environment_whatever_host_it_runs_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    """STL-030: a Linux host pins the Windows artifacts, and an unsupported host pins too."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    monkeypatch.setattr("sys.platform", platform)

    _report, lock_path = _pin(tmp_path, "hayabusa", "evtx_dump")

    lock = load_setup_lock(lock_path)
    assert lock is not None
    assert set(lock.tools["hayabusa"]) == {"windows-x64", "linux-x86_64", "linux-aarch64"}


def test_each_artifact_is_downloaded_once_and_not_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()

    _report, _lock = _pin(tmp_path, "hayabusa")

    assert len(upstream.requests) == 3
    assert len(set(upstream.requests)) == 3
    assert sorted(path.name for path in tmp_path.iterdir()) == ["setup-tools.lock.yaml"]


# ---------------------------------------------------------------------------
# STL-031: only the named tools' entries change
# ---------------------------------------------------------------------------


def test_pin_replaces_only_the_named_tools_and_keeps_the_rest_verbatim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-031."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    _pin(tmp_path, "hayabusa", "evtx_dump")
    lock_path = tmp_path / "setup-tools.lock.yaml"
    first = load_setup_lock(lock_path)
    assert first is not None

    # Upstream moves on: Hayabusa 4.2.0 appears, evtx_dump stays put.
    names = [name.replace("4.1.0", "4.2.0") for name in _HAYABUSA_ASSETS]
    upstream.releases["hayabusa"] = _release("v4.2.0", names)
    report, _ = _pin(tmp_path, "hayabusa")

    second = load_setup_lock(lock_path)
    assert second is not None
    assert {artifact.version for artifact in second.tools["hayabusa"].values()} == {"4.2.0"}
    assert second.tools["evtx_dump"] == first.tools["evtx_dump"]
    assert {result.tool for result in report.results} == {"hayabusa"}
    assert {result.status for result in report.results} == {"updated"}


def test_pin_creates_the_lock_when_there_is_none_and_writes_it_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-031: one visible replacement for the whole run, however many tools were pinned."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    replacements: list[Path] = []
    original = atomic_io.replace_with_retry  # noqa: SLF001

    def _counting(tmp: Path, path: Path) -> None:
        replacements.append(path)
        original(tmp, path)

    monkeypatch.setattr(lock_module, "replace_with_retry", _counting)
    lock_path = tmp_path / "setup-tools.lock.yaml"
    assert not lock_path.exists()

    report, _ = _pin(tmp_path, "hayabusa", "evtx_dump")

    assert replacements == [lock_path]
    assert report.changed
    assert report.written
    assert {result.status for result in report.results} == {"added"}


def test_pinning_again_with_nothing_new_leaves_the_file_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    _pin(tmp_path, "hayabusa", "evtx_dump")
    lock_path = tmp_path / "setup-tools.lock.yaml"
    before = lock_path.read_bytes()
    replacements: list[Path] = []
    monkeypatch.setattr(lock_module, "replace_with_retry", lambda _tmp, path: replacements.append(path))

    report, _ = _pin(tmp_path, "hayabusa", "evtx_dump")

    assert (report.changed, report.written) == (False, False)
    assert {result.status for result in report.results} == {"unchanged"}
    assert replacements == []
    assert lock_path.read_bytes() == before


# ---------------------------------------------------------------------------
# STL-032: a failure leaves the lock as it was
# ---------------------------------------------------------------------------


def _lock_and_drafts(tmp_path: Path) -> tuple[bytes | None, list[str]]:
    lock_path = tmp_path / "setup-tools.lock.yaml"
    return (lock_path.read_bytes() if lock_path.exists() else None), sorted(path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp"))


@pytest.mark.parametrize("had_a_lock", [True, False])
def test_a_failure_in_a_later_tool_leaves_the_lock_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, had_a_lock: bool) -> None:
    """STL-032: the first tool resolved fine, the second cannot; nothing is written, not even the first's entries."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    if had_a_lock:
        _pin(tmp_path, "hayabusa")
    before = _lock_and_drafts(tmp_path)
    upstream.releases["hayabusa"] = _release("v4.2.0", [name.replace("4.1.0", "4.2.0") for name in _HAYABUSA_ASSETS])
    upstream.releases["evtx_dump"] = _release("v0.13.0", ["evtx_dump-v0.13.0.exe"])  # no Linux builds

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED"):
        _pin(tmp_path, "hayabusa", "evtx_dump")

    assert _lock_and_drafts(tmp_path) == before


def test_a_failure_to_publish_the_lock_leaves_it_unchanged_and_removes_the_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-032: the failure injected at the rename, the only point at which part of a lock could be seen."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    _pin(tmp_path, "hayabusa")
    before = _lock_and_drafts(tmp_path)

    def _fail_to_publish(_tmp: Path, _path: Path) -> None:
        msg = "simulated rename failure"
        raise OSError(msg)

    monkeypatch.setattr(lock_module, "replace_with_retry", _fail_to_publish)

    with pytest.raises(OSError, match="simulated rename failure"):
        _pin(tmp_path, "hayabusa", "evtx_dump")

    assert _lock_and_drafts(tmp_path) == before


def test_a_draft_that_cannot_be_removed_is_named_and_the_original_failure_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()

    def _fail_to_publish(_tmp: Path, _path: Path) -> None:
        msg = "simulated rename failure"
        raise OSError(msg)

    real_unlink = Path.unlink

    def _fail_to_unlink(self: Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002
        if not self.name.endswith(".tmp"):
            real_unlink(self, missing_ok=missing_ok)
            return
        msg = "simulated unlink failure"
        raise OSError(msg)

    monkeypatch.setattr(lock_module, "replace_with_retry", _fail_to_publish)
    monkeypatch.setattr(Path, "unlink", _fail_to_unlink)

    with pytest.raises(OSError, match="simulated rename failure") as raised:
        _pin(tmp_path, "evtx_dump")

    notes = "\n".join(getattr(raised.value, "__notes__", ()))
    drafts = [path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")]
    assert len(drafts) == 1
    assert drafts[0] in notes
    assert "simulated unlink failure" in notes
    assert format_error_text(raised.value).endswith(notes)


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize("had_a_lock", [True, False])
@pytest.mark.parametrize("unsafe", ["version", "file-name"])
def test_a_resolved_value_the_lock_would_reject_is_the_contract_error_and_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    unsafe: str,
    had_a_lock: bool,
    check: bool,
) -> None:
    """The lock's schema applies to what pin resolves, and a failure is E_SETUP_CONFIG_INVALID, not the validation library's text."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    lock_path = tmp_path / "setup-tools.lock.yaml"
    if had_a_lock:
        _pin(tmp_path, "evtx_dump")
    before = _lock_and_drafts(tmp_path)
    if unsafe == "version":
        upstream.releases["evtx_dump"] = _release("v../../escape", _EVTX_ASSETS)
    else:
        release = _release("v0.12.3", _EVTX_ASSETS)
        windows = next(asset for asset in release["assets"] if asset["name"].endswith(".exe"))  # type: ignore[index, union-attr]
        windows["browser_download_url"] = "https://example.invalid/dir/.."  # type: ignore[index]
        upstream.releases["evtx_dump"] = release

    rc = main(
        [
            "setup-tools",
            "pin",
            "--tool",
            "evtx_dump",
            *(["--check"] if check else []),
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(lock_path),
            "--volatility3-requirements",
            str(tmp_path / "volatility3-requirements.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ],
    )

    assert rc == 1
    err = capsys.readouterr().err
    assert "E_SETUP_CONFIG_INVALID" in err
    assert "ValidationError" not in err
    assert _lock_and_drafts(tmp_path) == before


def test_pin_all_stops_at_the_first_failing_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    upstream.releases["hayabusa"] = _release("v1.0.0", ["hayabusa-1.0.0-win-x64.zip"])  # no Linux builds

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED"):
        _pin(tmp_path, *PINNABLE_TOOLS)

    # evtx_dump comes after Hayabusa and was never asked for.
    assert not any("evtx_dump" in url for url in upstream.requests)
    assert _lock_and_drafts(tmp_path) == (None, [])


# ---------------------------------------------------------------------------
# STL-033: --check
# ---------------------------------------------------------------------------


def test_check_shows_the_difference_without_writing_or_creating_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """STL-033: exit code 0 with a difference; changed true, written false; no file appears."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    lock_path = tmp_path / "setup-tools.lock.yaml"

    rc = main(
        [
            "setup-tools",
            "pin",
            "--tool",
            "evtx_dump",
            "--check",
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(lock_path),
            "--volatility3-requirements",
            str(tmp_path / "volatility3-requirements.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ]
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["mode"], payload["action"], payload["changed"], payload["written"]) == ("check", "setup-tools-pin", True, False)
    assert [(result["artifact"], result["status"], result["from"]) for result in payload["results"]] == [
        ("windows-x64", "added", None),
        ("linux-x86_64", "added", None),
        ("linux-aarch64", "added", None),
    ]
    assert payload["results"][0]["to"]["version"] == "0.12.3"
    assert not lock_path.exists()


def test_check_reports_the_move_from_the_old_version_to_the_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    _pin(tmp_path, "evtx_dump")
    lock_path = tmp_path / "setup-tools.lock.yaml"
    before = lock_path.read_bytes()
    old = load_setup_lock(lock_path)
    assert old is not None
    upstream.releases["evtx_dump"] = _release("v0.13.0", [name.replace("0.12.3", "0.13.0") for name in _EVTX_ASSETS])

    rc = main(
        [
            "setup-tools",
            "pin",
            "--tool",
            "evtx_dump",
            "--check",
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(lock_path),
            "--volatility3-requirements",
            str(tmp_path / "volatility3-requirements.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ]
    )

    assert rc == 0
    results = json.loads(capsys.readouterr().out)["results"]
    assert {result["status"] for result in results} == {"updated"}
    windows = next(result for result in results if result["artifact"] == "windows-x64")
    assert windows["from"] == {"version": "0.12.3", "sha256": old.tools["evtx_dump"]["windows-x64"].sha256}
    assert windows["to"]["version"] == "0.13.0"
    assert lock_path.read_bytes() == before


# ---------------------------------------------------------------------------
# STL-034: cross-check against what upstream publishes
# ---------------------------------------------------------------------------


def test_a_digest_that_disagrees_with_the_one_github_publishes_stops_the_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-034: the file downloaded is not the file the release lists; the lock is not touched."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    _pin(tmp_path, "evtx_dump")
    before = _lock_and_drafts(tmp_path)
    tampered = f"{_BASE}evtx_dump-v0.12.3-x86_64-unknown-linux-gnu"
    upstream.files[tampered] = b"not what the release published"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH") as raised:
        _pin(tmp_path, "evtx_dump")

    assert tampered in str(raised.value)
    assert sha256_of(b"not what the release published") in str(raised.value)
    assert _lock_and_drafts(tmp_path) == before


def test_a_release_whose_assets_carry_no_digest_is_pinned_without_a_cross_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A release from before GitHub published digests."""
    upstream = _Upstream(monkeypatch)
    upstream.releases["evtx_dump"] = _release(
        "v0.11.0", ["evtx_dump-v0.11.0-aarch64-unknown-linux-gnu", "evtx_dump-v0.11.0-x86_64-unknown-linux-gnu", "evtx_dump-v0.11.0.exe"]
    )

    report, _ = _pin(tmp_path, "evtx_dump")

    assert report.written


# ---------------------------------------------------------------------------
# Argument validation for pin
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([], "either --tool or --all is required"),
        (["--tool", "hayabusa", "--all"], "mutually exclusive"),
        (["--tool", "hayabuza"], "unknown tool(s): hayabuza"),
    ],
)
def test_pin_validates_its_selection_with_the_contract_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], message: str
) -> None:
    """The selection rules are install's: exactly one of --tool and --all, and only a tool setup-tools knows."""
    rc = main(
        [
            "setup-tools",
            "pin",
            *arguments,
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(tmp_path / "x.yaml"),
            "--volatility3-requirements",
            str(tmp_path / "volatility3-requirements.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ]
    )

    assert rc == 1
    err = capsys.readouterr().err
    assert "E_INPUT_INVALID" in err
    assert message in err


def test_pin_all_pins_the_pinnable_tools_in_the_lock_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()

    rc = main(
        [
            "setup-tools",
            "pin",
            "--all",
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(tmp_path / "setup-tools.lock.yaml"),
            "--volatility3-requirements",
            str(tmp_path / "volatility3-requirements.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ]
    )

    assert rc == 0
    tools = [result["tool"] for result in json.loads(capsys.readouterr().out)["results"]]
    assert list(dict.fromkeys(tools)) == list(PINNABLE_TOOLS)
    written = yaml.safe_load((tmp_path / "setup-tools.lock.yaml").read_text(encoding="utf-8"))
    assert SetupLock.model_validate(written)


# ---------------------------------------------------------------------------
# STL-050: pin verifies the signatures of the EZ Tools archives and records their URL alone
# ---------------------------------------------------------------------------


def test_pin_reports_what_was_verified_for_each_archive_and_writes_no_digest_for_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-050: the archives' results carry the signature summary and a ``to`` without ``sha256``; the lock text has none under them."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()

    report, lock_path = _pin(tmp_path, "eztools")

    archives = [result for result in report.results if not result.artifact.startswith("dotnet-")]
    assert [result.artifact for result in archives] == list(EZ_TOOL_NAMES)
    for result in archives:
        assert result.status == "added"
        assert result.current == {"url": f"{EZ_BASE_URL}{result.artifact}.zip"}
        assert result.signature is not None
        assert result.as_json()["signature"]["signer"] == "ZimTech LLC"
        assert result.as_json()["signature"]["signed_at"] == {"earliest": "2026-05-01T00:00:00Z", "latest": "2026-05-01T00:00:00Z"}
    runtimes = [result for result in report.results if result.artifact.startswith("dotnet-")]
    assert all(result.signature is None and result.current is not None and "sha256" in result.current for result in runtimes)
    document = yaml.safe_load(lock_path.read_text(encoding="utf-8"))["tools"]["eztools"]
    assert all(set(document[name]) == {"url"} for name in EZ_TOOL_NAMES)
    assert upstream.verified, "the executables of the archives were verified"
    assert {path.suffix.lower() for path in upstream.verified} == {".exe", ".dll"}


@pytest.mark.parametrize("check", [False, True])
def test_a_signature_that_fails_stops_the_pin_even_for_check_and_leaves_the_lock_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check: bool
) -> None:
    """STL-050: not a difference but a failure (so ``--check`` exits 1 too); the lock is not written or created."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    _pin(tmp_path, "eztools")
    before = _lock_and_drafts(tmp_path)
    upstream.unsigned.add("LECmd.dll")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID: LECmd.zip: LECmd.dll") as raised:
        _pin(tmp_path, "eztools", check=check)

    assert "ZimTech LLC" in str(raised.value)
    assert _lock_and_drafts(tmp_path) == before


def test_a_failed_signature_creates_no_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-050: with no lock yet, a failure leaves no lock and no draft."""
    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    upstream.unsigned.add("RECmd.exe")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID"):
        _pin(tmp_path, "eztools")

    assert _lock_and_drafts(tmp_path) == (None, [])
