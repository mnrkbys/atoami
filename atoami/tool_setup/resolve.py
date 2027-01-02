# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Resolving the latest release of a tool and choosing its artifact for each environment.

``setup-tools pin`` does this. ``install`` and ``update`` install what the lock names and never look for a newer release
(docs/design/11-entrypoints.md「`setup-tools pin`」), except for YARA Forge's rule data, which is not pinned (ADR-0225).
Every function here is pure selection over fetched release metadata, so each environment's
choice can be tested on any host.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from atoami.runners.files.yara_rule_sets import FORGE_PACKAGES, RELEASE_TAG
from atoami.tool_setup._download import (
    fetch_json_document,
    fetch_json_value,
    fetch_latest_github_release,
    fetch_text,
    release_assets,
    release_version,
)
from atoami.tool_setup.lock import ENVIRONMENT_KEYS, EZTOOLS_ARCHIVE_KEYS, SEVENZIP_KEYS, TESSDATA_KEYS

_SHA256: Final = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Candidate:
    """An artifact ``pin`` found for one lock key."""

    key: str
    url: str
    version: str | None
    #: The SHA-256 upstream itself publishes for the file, when it does (GitHub's asset digest).
    published_sha256: str | None = None
    #: The SHA-512 Microsoft publishes for its runtime tarballs, which carry no SHA-256.
    published_sha512: str | None = None


#: Lock key -> the name Hayabusa's Linux zips use for the architecture.
_HAYABUSA_LINUX_ARCH: Final = {"linux-x86_64": "x64", "linux-aarch64": "aarch64"}
#: Lock key -> the architecture evtx_dump's Linux builds are named for.
_EVTX_LINUX_ARCH: Final = {"linux-x86_64": "x86_64", "linux-aarch64": "aarch64"}


#: Lock key -> the target triple pstrings' archives are named for, and their extension.
_PSTRINGS_TARGETS: Final = {
    "windows-x64": ("x86_64-pc-windows-msvc", ".zip"),
    "linux-x86_64": ("x86_64-unknown-linux-gnu", ".tar.gz"),
    "linux-aarch64": ("aarch64-unknown-linux-gnu", ".tar.gz"),
}


def _candidate(key: str, asset: dict[str, object], version: str) -> Candidate:
    digest = asset.get("digest")
    published = digest.removeprefix("sha256:") if isinstance(digest, str) and digest.startswith("sha256:") else None
    return Candidate(key=key, url=str(asset["browser_download_url"]), version=version, published_sha256=published)


def select_hayabusa_windows_asset(release: dict[str, object]) -> dict[str, object]:
    """The Windows x64 zip; the live-response build only when there is no standard one."""
    preferred_standard: dict[str, object] | None = None
    preferred_live_response: dict[str, object] | None = None
    for asset in release_assets(release):
        name = str(asset["name"]).lower()
        if not _is_windows_x64_zip_name(name):
            continue
        if "live-response" in name:
            if preferred_live_response is None:
                preferred_live_response = asset
            continue
        preferred_standard = asset
        break

    selected = preferred_standard or preferred_live_response
    if selected is None:
        msg = "E_SETUP_DOWNLOAD_FAILED: no Windows x64 zip asset found for Hayabusa release"
        raise RuntimeError(msg)
    return selected


def _is_windows_x64_zip_name(name: str) -> bool:
    if not name.endswith(".zip") or "source" in name or "src" in name:
        return False
    return ("win" in name or "windows" in name) and ("x64" in name or "amd64" in name)


def select_hayabusa_linux_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    suffix = f"-lin-{_HAYABUSA_LINUX_ARCH[key]}-gnu.zip"
    for asset in release_assets(release):
        if str(asset["name"]).lower().endswith(suffix):
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no Linux {key.removeprefix('linux-')} gnu zip asset found for Hayabusa release"
    raise RuntimeError(msg)


def select_evtx_dump_windows_asset(release: dict[str, object]) -> dict[str, object]:
    preferred: dict[str, object] | None = None
    fallback: dict[str, object] | None = None
    for asset in release_assets(release):
        name = str(asset["name"]).lower()
        if name.startswith("evtx_dump-v") and name.endswith(".exe"):
            preferred = asset
            break
        if "evtx_dump" in name and name.endswith(".exe") and fallback is None:
            fallback = asset

    selected = preferred or fallback
    if selected is None:
        msg = "E_SETUP_DOWNLOAD_FAILED: no evtx_dump Windows executable asset found"
        raise RuntimeError(msg)
    return selected


def select_evtx_dump_linux_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    suffix = f"-{_EVTX_LINUX_ARCH[key]}-unknown-linux-gnu"
    for asset in release_assets(release):
        name = str(asset["name"]).lower()
        if name.startswith("evtx_dump") and name.endswith(suffix):
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no evtx_dump Linux {key.removeprefix('linux-')} gnu executable asset found"
    raise RuntimeError(msg)


def resolve_hayabusa(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="hayabusa")
    version = release_version(release)
    return [
        _candidate(
            key,
            select_hayabusa_windows_asset(release) if key == "windows-x64" else select_hayabusa_linux_asset(release, key=key),
            version,
        )
        for key in ENVIRONMENT_KEYS
    ]


def resolve_evtx_dump(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="evtx_dump")
    version = release_version(release)
    return [
        _candidate(
            key,
            select_evtx_dump_windows_asset(release) if key == "windows-x64" else select_evtx_dump_linux_asset(release, key=key),
            version,
        )
        for key in ENVIRONMENT_KEYS
    ]


def select_pstrings_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    target, extension = _PSTRINGS_TARGETS[key]
    wanted = f"-{target}{extension}"
    for asset in release_assets(release):
        name = str(asset["name"])
        if name.startswith("pstrings-v") and name.endswith(wanted):
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no pstrings {target} archive found for the release"
    raise RuntimeError(msg)


#: Lock key -> the target triple ripgrep's archives are named for, and their extension. Linux takes the static musl builds
#: (no x86_64 gnu build is published, ADR-0042, ADR-0087).
_RG_TARGETS: Final = {
    "windows-x64": ("x86_64-pc-windows-msvc", ".zip"),
    "linux-x86_64": ("x86_64-unknown-linux-musl", ".tar.gz"),
    "linux-aarch64": ("aarch64-unknown-linux-musl", ".tar.gz"),
}


def select_rg_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    target, extension = _RG_TARGETS[key]
    wanted = f"-{target}{extension}"
    for asset in release_assets(release):
        name = str(asset["name"])
        if name.startswith("ripgrep-") and name.endswith(wanted):
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no ripgrep {target} archive found for the release"
    raise RuntimeError(msg)


def resolve_rg(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="rg")
    version = release_version(release)
    return [_candidate(key, select_rg_asset(release, key=key), version) for key in ENVIRONMENT_KEYS]


#: Lock key -> the end of Juntei's archive name. Linux takes the static (musl) builds, so no glibc version is required.
_JUNTEI_TARGETS: Final = {"windows-x64": "-win-x64.zip", "linux-x86_64": "-lin-x64-musl.zip", "linux-aarch64": "-lin-aarch64-musl.zip"}


def select_juntei_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    suffix = _JUNTEI_TARGETS[key]
    for asset in release_assets(release):
        name = str(asset["name"]).lower()
        if name.startswith("juntei-") and name.endswith(suffix):
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no Juntei {key} archive found for the release"
    raise RuntimeError(msg)


def resolve_juntei(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="juntei")
    version = release_version(release)
    return [_candidate(key, select_juntei_asset(release, key=key), version) for key in ENVIRONMENT_KEYS]


#: Lock key -> the target triple YARA-X's archives are named for, and their extension. Linux takes the gnu builds (the only
#: Linux builds upstream publishes); the archive holds ``yr`` (``yr.exe``) at its root.
_YARA_X_TARGETS: Final = {
    "windows-x64": ("x86_64-pc-windows-msvc", ".zip"),
    "linux-x86_64": ("x86_64-unknown-linux-gnu", ".tar.gz"),
    "linux-aarch64": ("aarch64-unknown-linux-gnu", ".tar.gz"),
}


def select_yara_x_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    target, extension = _YARA_X_TARGETS[key]
    wanted = f"-{target}{extension}"
    for asset in release_assets(release):
        name = str(asset["name"])
        # `yara-x-capi-v…` is the C library, not the command line tool.
        if name.startswith("yara-x-v") and name.endswith(wanted):
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no YARA-X {target} archive found for the release"
    raise RuntimeError(msg)


def resolve_yara_x(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="yara_x")
    version = release_version(release)
    return [_candidate(key, select_yara_x_asset(release, key=key), version) for key in ENVIRONMENT_KEYS]


#: Lock key -> what 7-Zip names its release file after the version digits (``7z2606-linux-x64.tar.xz``, ``7z2606-x64.msi``).
_SEVENZIP_SUFFIXES: Final = {"windows-x64": "-x64.msi", "linux-x86_64": "-linux-x64.tar.xz"}


def select_sevenzip_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    wanted = re.compile(rf"7z\d+{re.escape(_SEVENZIP_SUFFIXES[key])}")
    for asset in release_assets(release):
        if wanted.fullmatch(str(asset["name"])):
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no 7-Zip {_SEVENZIP_SUFFIXES[key].lstrip('-')} file found for the release"
    raise RuntimeError(msg)


def resolve_sevenzip(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="sevenzip")
    version = release_version(release)
    return [_candidate(key, select_sevenzip_asset(release, key=key), version) for key in SEVENZIP_KEYS]


_TESSERACT_INSTALLER: Final = re.compile(r"tesseract-ocr-w64-setup-[0-9.]+\.exe")
#: A release holds one AppImage for each Leptonica it was built with.
_TESSERACT_APPIMAGE: Final = re.compile(r"tesseract-[0-9.]+_lept-([0-9]+(?:\.[0-9]+)*)-x86_64\.AppImage")


def select_tesseract_installer(release: dict[str, object]) -> dict[str, object]:
    for asset in release_assets(release):
        if _TESSERACT_INSTALLER.fullmatch(str(asset["name"])):
            return asset
    msg = "E_SETUP_DOWNLOAD_FAILED: no Windows x64 installer found for the Tesseract release"
    raise RuntimeError(msg)


def select_tesseract_appimage(release: dict[str, object]) -> dict[str, object]:
    """The x86_64 AppImage built with the newest Leptonica."""
    found = [
        (tuple(int(part) for part in match[1].split(".")), asset)
        for asset in release_assets(release)
        if (match := _TESSERACT_APPIMAGE.fullmatch(str(asset["name"])))
    ]
    if not found:
        msg = "E_SETUP_DOWNLOAD_FAILED: no x86_64 AppImage found for the Tesseract release"
        raise RuntimeError(msg)
    return max(found, key=lambda item: item[0])[1]


def resolve_tesseract(release_url: str, appimage_release_url: str, tessdata_url: str, tessdata_ref: str) -> list[Candidate]:
    """Upstream's installer, the AppImage, and the two languages of ``tessdata_ref``, which publish no digest (ADR-0310)."""
    windows = fetch_latest_github_release(release_url, tool_key="tesseract")
    linux = fetch_latest_github_release(appimage_release_url, tool_key="tesseract")
    data = [
        Candidate(key=key, url=f"{tessdata_url.rstrip('/')}/{tessdata_ref}/{key.removeprefix('tessdata-')}.traineddata", version=tessdata_ref)
        for key in TESSDATA_KEYS
    ]
    return [
        _candidate("windows-x64", select_tesseract_installer(windows), release_version(windows)),
        _candidate("linux-x86_64", select_tesseract_appimage(linux), release_version(linux)),
        *data,
    ]


def select_yara_forge_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    """``yara-forge-rules-<package>.zip`` of the release (11章「YARA Forgeの導入」)."""
    wanted = f"yara-forge-rules-{key}.zip"
    for asset in release_assets(release):
        if str(asset["name"]) == wanted:
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no YARA Forge {wanted} found for the release"
    raise RuntimeError(msg)


def resolve_yara_forge(release_url: str) -> list[Candidate]:
    """The three rule packages of the latest release, each with the release's tag as its version and the SHA-256 GitHub publishes.

    There is no pin to check them against, so a release without a digest for a package is refused, as is a tag that is not
    a date (11章「YARA Forgeの導入」, ADR-0225).
    """
    release = fetch_latest_github_release(release_url, tool_key="yara_forge")
    # The tag as it is, not `release_version`: that one falls back to the release's name and drops a leading `v`.
    tag = release.get("tag_name")
    if not isinstance(tag, str) or RELEASE_TAG.fullmatch(tag) is None:
        msg = f"E_SETUP_DOWNLOAD_FAILED: the latest YARA Forge release is tagged {tag!r}, not an eight-digit date"
        raise RuntimeError(msg)
    candidates = [_candidate(key, select_yara_forge_asset(release, key=key), tag) for key in FORGE_PACKAGES]
    for candidate in candidates:
        if candidate.published_sha256 is None or _SHA256.fullmatch(candidate.published_sha256) is None:
            msg = f"E_SETUP_DOWNLOAD_FAILED: {candidate.url} has no usable sha256 digest in the release, so it cannot be verified"
            raise RuntimeError(msg)
    return candidates


#: Lock key -> the name of the archive, with the version, that capa and FLOSS publish for it. Each zip holds the one executable at its root.
#: capa also publishes a ``linux-py313`` zip, which is not the self-contained build.
_CAPA_ARCHIVES: Final = {
    "windows-x64": "windows",
    "linux-x86_64": "linux",
    "linux-aarch64": "linux-arm64",
}
_FLOSS_ARCHIVES: Final = {"windows-x64": "windows", "linux-x86_64": "linux"}


def _select_zip_asset(release: dict[str, object], *, tool: str, label: str, key: str) -> dict[str, object]:
    wanted = f"-{label}.zip"
    for asset in release_assets(release):
        name = str(asset["name"])
        if name.startswith(f"{tool}-v") and name.endswith(wanted):
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no {tool} archive ({key}) found for the release"
    raise RuntimeError(msg)


def select_capa_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    return _select_zip_asset(release, tool="capa", label=_CAPA_ARCHIVES[key], key=key)


def select_floss_asset(release: dict[str, object], *, key: str) -> dict[str, object]:
    return _select_zip_asset(release, tool="floss", label=_FLOSS_ARCHIVES[key], key=key)


def resolve_capa(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="capa")
    version = release_version(release)
    return [_candidate(key, select_capa_asset(release, key=key), version) for key in _CAPA_ARCHIVES]


def resolve_floss(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="floss")
    version = release_version(release)
    return [_candidate(key, select_floss_asset(release, key=key), version) for key in _FLOSS_ARCHIVES]


def select_die_asset(release: dict[str, object]) -> dict[str, object]:
    """``die_win64_<version>.zip``, the Qt5 build; not ``die_win64_qt6_…`` nor the 32-bit and ARM zips."""
    version = release_version(release)
    wanted = f"die_win64_{version}.zip"
    for asset in release_assets(release):
        if str(asset["name"]) == wanted:
            return asset
    msg = f"E_SETUP_DOWNLOAD_FAILED: no Detect It Easy {wanted} found for the release"
    raise RuntimeError(msg)


def resolve_die(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="die")
    return [_candidate("windows-x64", select_die_asset(release), release_version(release))]


#: Lock key -> the Node.js distribution's own name for the platform: the entry of ``index.json``'s ``files`` list that must be there,
#: and the archive's file name suffix (the archive is ``node-v<version>-<suffix>``).
_NODE_PLATFORMS: Final = {
    "windows-x64": ("win-x64-zip", "win-x64.zip"),
    "linux-x86_64": ("linux-x64", "linux-x64.tar.xz"),
    "linux-aarch64": ("linux-arm64", "linux-arm64.tar.xz"),
}


def resolve_cyberchef(dist_url: str, major: int) -> list[Candidate]:
    """The newest LTS Node.js of ``major`` from nodejs.org's index, with each archive's SHA-256 from that release's ``SHASUMS256.txt``.

    Only the Node.js archives are resolved; CyberChef and its packages are fixed by ``config/cyberchef/package-lock.json``.
    """
    base = dist_url if dist_url.endswith("/") else f"{dist_url}/"
    index = fetch_json_value(f"{base}index.json")
    entries = [
        entry
        for entry in (index if isinstance(index, list) else [])
        if isinstance(entry, dict) and entry.get("lts") and str(entry.get("version", "")).startswith(f"v{major}.")
    ]
    if not entries:
        msg = f"E_SETUP_DOWNLOAD_FAILED: {base}index.json lists no LTS Node.js release of version {major}"
        raise RuntimeError(msg)
    release = entries[0]  # the index is newest first
    tag = str(release["version"])
    offered = {str(name) for name in release.get("files", [])}
    sums_url = f"{base}{tag}/SHASUMS256.txt"
    published: dict[str, str] = {}
    for line in fetch_text(sums_url).splitlines():
        digest, _, name = line.strip().partition("  ")
        if name:
            published[name.strip()] = digest.lower()
    candidates = []
    for key, (listed, suffix) in _NODE_PLATFORMS.items():
        name = f"node-{tag}-{suffix}"
        if listed not in offered or name not in published:
            msg = f"E_SETUP_DOWNLOAD_FAILED: Node.js {tag} has no {name} ({sums_url} or the index does not list it)"
            raise RuntimeError(msg)
        candidates.append(Candidate(key=key, url=f"{base}{tag}/{name}", version=tag.removeprefix("v"), published_sha256=published[name]))
    return candidates


def resolve_pstrings(release_url: str) -> list[Candidate]:
    release = fetch_latest_github_release(release_url, tool_key="pstrings")
    version = release_version(release)
    return [_candidate(key, select_pstrings_asset(release, key=key), version) for key in ENVIRONMENT_KEYS]


#: The archives of MemProcFS's release, by lock key. The version is in the file name (the release's tag names only
#: ``v5.19``); the copy without a version (``...-latest.zip``) does not match.
MEMPROCFS_ARCHIVES: Final = {
    "windows-x64": re.compile(r"MemProcFS_files_and_binaries_v(?P<version>\d+\.\d+\.\d+)-win_x64-\d{8}\.zip"),
    "linux-x86_64": re.compile(r"MemProcFS_files_and_binaries_v(?P<version>\d+\.\d+\.\d+)-linux_x64-\d{8}\.tar\.gz"),
}


def select_memprocfs_assets(release: dict[str, object]) -> tuple[dict[str, dict[str, object]], str]:
    """The archive of each lock key and the one MemProcFS version all of them carry."""
    found: dict[str, dict[str, dict[str, object]]] = {}
    for asset in release_assets(release):
        for key, pattern in MEMPROCFS_ARCHIVES.items():
            if (match := pattern.fullmatch(str(asset["name"]))) is not None:
                found.setdefault(match.group("version"), {})[key] = asset
    complete = [version for version, assets in found.items() if len(assets) == len(MEMPROCFS_ARCHIVES)]
    if not complete:
        msg = f"E_SETUP_DOWNLOAD_FAILED: the release has no MemProcFS version with both archives ({', '.join(MEMPROCFS_ARCHIVES)})"
        raise RuntimeError(msg)
    version = max(complete, key=lambda value: tuple(int(part) for part in value.split(".")))
    return found[version], version


def resolve_memprocfs(release_url: str) -> list[Candidate]:
    assets, version = select_memprocfs_assets(fetch_latest_github_release(release_url, tool_key="memprocfs"))
    return [_candidate(key, assets[key], version) for key in MEMPROCFS_ARCHIVES]


#: Lock key -> the name of the Linux runtime tarball in Microsoft's release metadata. The name is what selects it: from
#: 10.0 the same rid also lists a ``dotnet-apphost-pack-…`` tarball (ADR-0105).
_DOTNET_RUNTIME_TARBALLS: Final = {
    "dotnet-linux-x86_64": "dotnet-runtime-linux-x64.tar.gz",
    "dotnet-linux-aarch64": "dotnet-runtime-linux-arm64.tar.gz",
}


def resolve_dotnet_runtimes(releases_url: str) -> list[Candidate]:
    """The latest runtime's Linux tarballs, each with the SHA-512 Microsoft publishes for it."""
    document = fetch_json_document(releases_url)
    latest = document.get("latest-runtime")
    releases = document.get("releases")
    release = (
        next(
            (
                entry
                for entry in releases
                if isinstance(entry, dict) and isinstance(entry.get("runtime"), dict) and entry["runtime"].get("version") == latest
            ),
            None,
        )
        if isinstance(releases, list)
        else None
    )
    if not isinstance(latest, str) or release is None:
        msg = f"E_SETUP_DOWNLOAD_FAILED: {releases_url} does not describe the latest runtime release"
        raise RuntimeError(msg)

    files = [entry for entry in release["runtime"].get("files", []) if isinstance(entry, dict)]
    candidates = []
    for key, name in _DOTNET_RUNTIME_TARBALLS.items():
        named = [entry for entry in files if entry.get("name") == name]
        if len(named) != 1 or not isinstance(named[0].get("url"), str) or not isinstance(named[0].get("hash"), str):
            msg = (
                f"E_SETUP_DOWNLOAD_FAILED: {releases_url} must list exactly one {name} with a URL and a published hash for {latest}, "
                f"found {len(named)}"
            )
            raise RuntimeError(msg)
        candidates.append(Candidate(key=key, url=named[0]["url"], version=latest, published_sha512=named[0]["hash"].lower()))
    return candidates


def resolve_eztools(download_base_url: str, dotnet_releases_url: str) -> list[Candidate]:
    """The six ``<Tool>.zip`` (the same files on every host, no version) and the Linux runtime tarballs."""
    archives = [Candidate(key=name, url=f"{download_base_url.rstrip('/')}/{name}.zip", version=None) for name in EZTOOLS_ARCHIVE_KEYS]
    return [*archives, *resolve_dotnet_runtimes(dotnet_releases_url)]
