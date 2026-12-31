# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools pin``: decide which versions the lock names (docs/design/11-entrypoints.md「`setup-tools pin`」).

Pinning resolves the latest release of each selected tool, downloads the artifact of every
environment to a temporary directory, and records its SHA-256. An EZ Tools archive has no
digest in the lock: it is unpacked into a temporary staging directory, its executables'
signatures are verified, and its URL is recorded, with the SHA-256 of any unsigned code in it
(ADR-0046, ADR-0105). Nothing is run, so it
touches neither an installation nor ``config/tools.yaml``; it is host-independent, so a
Linux host can pin the Windows artifacts. The lock is replaced once,
after every selected tool has resolved, so a failure part-way leaves it unchanged.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from pydantic import ValidationError

from atoami.tool_setup import _download, pypi, resolve, signature, uv
from atoami.tool_setup.base import ToolName, emit_setup_log, setup_logging_context
from atoami.tool_setup.lock import ARTIFACT_KEYS, EZTOOLS_ARCHIVE_KEYS, LockedArtifact, SetupLock, write_setup_lock
from atoami.tool_setup.requirements import (
    HEADER,
    RequirementsSource,
    parse_requirements,
    speakeasy_header,
    summarize,
    write_requirements,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.tool_setup.lock import SetupLockSource
    from atoami.tool_setup.requirements import RequirementsFile
    from atoami.tool_setup.settings import SetupToolsSettings

PinStatus = Literal["added", "updated", "unchanged", "removed"]

#: The tools ``pin`` can fix, in the lock's order. ``volatility3`` has no lock entry.
PINNABLE_TOOLS: Final[tuple[ToolName, ...]] = (
    "hayabusa",
    "evtx_dump",
    "pstrings",
    "rg",
    "juntei",
    "yara_x",
    "capa",
    "floss",
    "die",
    "cyberchef",
    "eztools",
    "volatility3",
    "speakeasy",
    "memprocfs",
    "sevenzip",
    "tesseract",
)

#: The tools whose pin is a requirements file, not lock entries.
REQUIREMENTS_TOOLS: Final[tuple[ToolName, ...]] = ("volatility3", "speakeasy")


@dataclass(frozen=True)
class PinResult:
    """What one artifact's pin did to the lock."""

    tool: str
    artifact: str
    status: PinStatus
    #: The previous ``version`` and ``sha256`` (Volatility 3: ``version`` and ``hashes``), or None for an artifact that was not there.
    previous: dict[str, object] | None
    #: The new values, or None for one that is gone.
    current: dict[str, object] | None
    #: What was verified for an EZ Tools archive (it has no digest to report).
    signature: signature.SignatureSummary | None = None

    def as_json(self) -> dict[str, object]:
        result: dict[str, object] = {
            "tool": self.tool,
            "artifact": self.artifact,
            "status": self.status,
            "from": self.previous,
            "to": self.current,
        }
        if self.signature is not None:
            result["signature"] = self.signature.as_json()
        return result


@dataclass(frozen=True)
class PinReport:
    results: list[PinResult]
    changed: bool
    written: bool


def _valid[T](build: Callable[[], T], what: str) -> T:
    """Build a lock entry (or the lock) from what upstream resolved to, as an ``E_SETUP_CONFIG_INVALID`` when it is not valid.

    The same schema the lock is read with, so the validation library's own error never
    reaches the operator (docs/design/05-configuration.md「設定ファイルの読み込みエラー」).
    """
    try:
        return build()
    except ValidationError as exc:
        msg = f"E_SETUP_CONFIG_INVALID: {what} is not a valid setup lock entry: {exc}"
        raise ValueError(msg) from exc


def _resolvers(settings: SetupToolsSettings) -> dict[str, Callable[[], list[resolve.Candidate]]]:
    return {
        "hayabusa": lambda: resolve.resolve_hayabusa(settings.hayabusa.release_url),
        "evtx_dump": lambda: resolve.resolve_evtx_dump(settings.evtx_dump.release_url),
        "pstrings": lambda: resolve.resolve_pstrings(settings.pstrings.release_url),
        "rg": lambda: resolve.resolve_rg(settings.rg.release_url),
        "juntei": lambda: resolve.resolve_juntei(settings.juntei.release_url),
        "yara_x": lambda: resolve.resolve_yara_x(settings.yara_x.release_url),
        "capa": lambda: resolve.resolve_capa(settings.capa.release_url),
        "floss": lambda: resolve.resolve_floss(settings.floss.release_url),
        "die": lambda: resolve.resolve_die(settings.die.release_url),
        "memprocfs": lambda: resolve.resolve_memprocfs(settings.memprocfs.release_url),
        "cyberchef": lambda: resolve.resolve_cyberchef(settings.cyberchef.node_dist_url, settings.cyberchef.node_major),
        "eztools": lambda: resolve.resolve_eztools(settings.eztools.download_base_url, settings.eztools.dotnet_releases_url),
        "sevenzip": lambda: resolve.resolve_sevenzip(settings.sevenzip.release_url),
        "tesseract": lambda: resolve.resolve_tesseract(
            settings.tesseract.release_url,
            settings.tesseract.appimage_release_url,
            settings.tesseract.tessdata_url,
            settings.tesseract.tessdata_ref,
        ),
    }


def _verified_archive(tool: ToolName, candidate: resolve.Candidate, archive: Path, staging: Path) -> signature.SignatureSummary:
    """Unpack an EZ Tools archive into ``staging`` and verify its executables, as ``install`` will (design ch.11「署名の検証」).

    Unsigned code is not checked against a pin here: it is what the pin records (``summary.unsigned_files``).
    """
    emit_setup_log(tool, f"pin: verifying the signatures of {candidate.key}.zip")
    _download.extract_zip_checked(archive, staging)
    return signature.verify_tree(f"{candidate.key}.zip", staging, required=[f"{candidate.key}.exe", f"{candidate.key}.dll"])


def _pin_tool(tool: ToolName, candidates: list[resolve.Candidate]) -> tuple[dict[str, LockedArtifact], dict[str, signature.SignatureSummary]]:
    """Download each candidate and record its digest, checking it against upstream's own when it publishes one.

    An EZ Tools archive is verified by signature instead and recorded by URL alone; its summary is returned beside the entries.
    """
    pinned: dict[str, LockedArtifact] = {}
    signatures: dict[str, signature.SignatureSummary] = {}
    with tempfile.TemporaryDirectory(prefix=f"atoami-pin-{tool}-") as temp_dir_raw:
        for candidate in candidates:
            target = Path(temp_dir_raw) / "artifact"
            emit_setup_log(tool, f"pin: downloading {candidate.url}")
            _download.download_file(candidate.url, target)
            if tool == "eztools" and candidate.key in EZTOOLS_ARCHIVE_KEYS:
                staging = Path(temp_dir_raw) / f"staging-{candidate.key}"
                signatures[candidate.key] = _verified_archive(tool, candidate, target, staging)
                target.unlink()
                shutil.rmtree(staging)
                pinned[candidate.key] = _valid(
                    partial(
                        LockedArtifact,
                        url=candidate.url,
                        unsigned_files=dict(sorted(signatures[candidate.key].unsigned_files.items())) or None,
                    ),
                    f"{tool} {candidate.key} resolved to {candidate.url}",
                )
                continue
            digest = _download.sha256_of_file(target)
            digest_512 = _download.sha512_of_file(target) if candidate.published_sha512 is not None else None
            target.unlink()
            if candidate.published_sha256 is not None and candidate.published_sha256 != digest:
                raise RuntimeError(
                    _download.digest_mismatch_message(
                        tool=tool,
                        url=candidate.url,
                        expected=candidate.published_sha256,
                        actual=digest,
                        expected_from="the digest the release publishes for it",
                    ),
                )
            if candidate.published_sha512 is not None and candidate.published_sha512 != digest_512:
                raise RuntimeError(
                    _download.digest_mismatch_message(
                        tool=tool,
                        url=candidate.url,
                        expected=candidate.published_sha512,
                        actual=str(digest_512),
                        expected_from="the hash Microsoft publishes for it",
                    ),
                )
            pinned[candidate.key] = _valid(
                partial(LockedArtifact, version=candidate.version, url=candidate.url, sha256=digest),
                f"{tool} {candidate.key} resolved to {candidate.url}",
            )
    return pinned, signatures


def _summary(artifact: LockedArtifact) -> dict[str, object]:
    summary: dict[str, object] = {} if artifact.sha256 is None else {"sha256": artifact.sha256}
    if artifact.version is not None:
        summary = {"version": artifact.version, **summary}
    if artifact.unsigned_files is not None:
        summary["unsigned_files"] = artifact.unsigned_files
    return summary


def _requirements_summary(versions: tuple[str, ...], hashes: frozenset[str]) -> dict[str, object]:
    return {"version": ", ".join(versions), "hashes": len(hashes)}


def _speakeasy_text(settings: SetupToolsSettings, source: RequirementsSource, uv_path: str) -> tuple[str, str]:
    """What ``pin`` resolved for speakeasy: the wheels' requirements (what the environment checks install) and the block of packages built from source.

    The wheels are resolved with the packages that may be built taken out of the resolution
    (an override, so nothing is built to resolve them). Each such package is written only if
    a resolved package requires it, and only after what those packages require of it accepts
    the reviewed version and the source distribution the index serves has the reviewed
    SHA-256 (ADR-0200).
    """
    config = settings.speakeasy
    specs = config.requirement_specs()
    emit_setup_log("speakeasy", f"pin: resolving {', '.join(specs)} with uv")
    wheels_text = uv.compile_requirements(uv_path, specs, without=[item.name for item in config.sdist_packages])
    wheels = parse_requirements(wheels_text, source.path, source.label)
    hashes: dict[tuple[str, str], set[str]] = {}
    for item in wheels:
        hashes.setdefault((item.name, item.version), set()).update(item.hashes)
    resolved = [(name, version, frozenset(found)) for (name, version), found in sorted(hashes.items())]
    built = []
    for package in config.sdist_packages:
        emit_setup_log("speakeasy", f"pin: checking what the resolved packages require of {package.name}")
        accepted, required = pypi.accepted_by_every_requirement(package, resolved)
        if not accepted:
            msg = (
                f"E_SETUP_CONFIG_INVALID: a resolved package requires {package.name} in a way that excludes the reviewed {package.version} "
                f"({'; '.join(required)}); review the new release and update speakeasy.sdist_packages in setup-tools.yaml"
            )
            raise ValueError(msg)
        if not required:
            continue
        with tempfile.TemporaryDirectory(prefix="atoami-pin-speakeasy-") as temp_dir:
            emit_setup_log("speakeasy", f"pin: fetching the source distribution of {package.name} {package.version}")
            pypi.download_sdist(package, Path(temp_dir) / "sdist")
        built.append(package)
    sources = "".join(
        f"{package.name}=={package.version} \\\n    --hash=sha256:{package.sha256}\n    # via {config.pip_package} (reviewed source distribution)\n"
        for package in built
    )
    return wheels_text, sources


def _check_environments(tool: ToolName, installable: str, uv_path: str) -> tuple[str, ...]:
    """Dry-run the install of ``installable`` in every environment the pin covers; the environments speakeasy has no wheel for, if any.

    Unicorn may have no wheel for Linux aarch64: the file is still pinned for the other environments and ``install`` refuses that
    one (docs/design/05-configuration.md「`speakeasy-requirements.txt`」). Any other environment that fails fails the pin.
    """
    unsupported: list[str] = []
    with tempfile.TemporaryDirectory(prefix=f"atoami-pin-{tool}-") as temp_dir_raw:
        candidate = Path(temp_dir_raw) / "requirements.txt"
        candidate.write_text(installable, encoding="utf-8", newline="\n")
        for platform in uv.PIN_PLATFORMS:
            for python_version in uv.PYTHON_VERSIONS:
                try:
                    uv.check_environment(uv_path, candidate, platform=platform, python_version=python_version, tool=tool)
                except uv.NoWheelsError:
                    if tool != "speakeasy" or platform != uv.OPTIONAL_PLATFORM:
                        raise
                    if platform not in unsupported:
                        unsupported.append(platform)
    return tuple(unsupported)


def _pin_requirements(tool: ToolName, settings: SetupToolsSettings, source: RequirementsSource, uv_path: str) -> tuple[str, bool, list[PinResult]]:
    """Resolve a requirements-file tool's packages, check every supported environment, and compare with the current file.

    Returns the file text ``pin`` would write, whether it differs from the file there now,
    and one result per package. Nothing is written here.
    """
    if tool == "speakeasy":
        installable, sources = _speakeasy_text(settings, source, uv_path)
    else:
        config = settings.volatility3
        emit_setup_log(tool, f"pin: resolving {', '.join(config.requirement_specs())} with uv")
        installable, sources = HEADER + uv.compile_requirements(uv_path, config.requirement_specs()), ""
    # What uv wrote has to be something install would accept, before any environment is checked with it.
    parse_requirements(installable + sources, source.path, source.label)
    unsupported = _check_environments(tool, installable, uv_path)
    text = installable + sources
    if tool == "speakeasy":
        text = speakeasy_header(settings.speakeasy.sdist_packages, unsupported) + text
    # What uv wrote has to be something install would accept, or the next install refuses what this pin produced.
    new_requirements = parse_requirements(text, source.path, source.label)

    # An existing file that is unreadable is what this pin is replacing, so it counts as no previous file.
    try:
        existing: RequirementsFile | None = source.load()
    except ValueError:
        existing = None
    old_summary = {} if existing is None else summarize(existing.requirements)
    new_summary = summarize(new_requirements)
    results: list[PinResult] = []
    for name in [*new_summary, *(name for name in old_summary if name not in new_summary)]:
        old, new = old_summary.get(name), new_summary.get(name)
        if old is None:
            status: PinStatus = "added"
        elif new is None:
            status = "removed"
        else:
            status = "unchanged" if old == new else "updated"
        results.append(
            PinResult(
                tool=tool,
                artifact=name,
                status=status,
                previous=None if old is None else _requirements_summary(*old),
                current=None if new is None else _requirements_summary(*new),
            ),
        )
    changed = existing is None or existing.path.read_text(encoding="utf-8") != text
    return text, changed, results


def _pin_lock_tool(
    tool: ToolName, resolver: Callable[[], list[resolve.Candidate]], old: dict[str, LockedArtifact]
) -> tuple[dict[str, LockedArtifact], list[PinResult]]:
    """Resolve the latest release of a lock-managed tool, and compare each of its artifacts with the lock's."""
    emit_setup_log(tool, "pin: resolving the latest release")
    pinned, signatures = _pin_tool(tool, resolver())
    results: list[PinResult] = []
    for key in ARTIFACT_KEYS[tool]:
        if key not in pinned:
            continue
        previous = old.get(key)
        if previous is None:
            status: PinStatus = "added"
        elif previous == pinned[key]:
            status = "unchanged"
        else:
            status = "updated"
        results.append(
            PinResult(
                tool=tool,
                artifact=key,
                status=status,
                previous=None if previous is None else _summary(previous),
                current={**_summary(pinned[key]), "url": pinned[key].url},
                signature=signatures.get(key),
            ),
        )
    return pinned, results


def pin_tools(  # noqa: PLR0913 -- one argument per input of the one command: the tools, the settings, the files pinned, and two switches
    tools: list[ToolName],
    settings: SetupToolsSettings,
    lock_source: SetupLockSource,
    requirements_source: RequirementsSource,
    *,
    check: bool,
    verbose_setup_logs: bool = False,
    speakeasy_source: RequirementsSource,
) -> PinReport:
    """Pin ``tools``: replace only their entries in the lock (Volatility 3 and speakeasy: their requirements files), unless ``check``."""
    sources = {
        "volatility3": requirements_source,
        "speakeasy": speakeasy_source,
    }
    # Before anything is fetched, so a missing uv stops `--all` with nothing resolved.
    uv_path = uv.find_uv() if any(tool in REQUIREMENTS_TOOLS for tool in tools) else None
    current = lock_source.load() or SetupLock()
    resolvers = _resolvers(settings)
    new_tools = {tool: dict(artifacts) for tool, artifacts in current.tools.items()}
    results: list[PinResult] = []
    lock_results: list[PinResult] = []
    new_files: dict[ToolName, str] = {}

    with setup_logging_context(verbose_setup_logs=verbose_setup_logs):
        for tool in tools:
            if tool in REQUIREMENTS_TOOLS:
                text, file_changed, tool_results = _pin_requirements(tool, settings, sources[tool], str(uv_path))
                results.extend(tool_results)
                if file_changed:
                    new_files[tool] = text
            else:
                pinned, tool_lock_results = _pin_lock_tool(tool, resolvers[tool], current.tools.get(tool, {}))
                results.extend(tool_lock_results)
                lock_results.extend(tool_lock_results)
                new_tools[tool] = pinned

    # Built before deciding whether to write, so a resolved entry the lock would reject
    # (for example a version that is not a plain directory name) fails --check too.
    new_lock = _valid(lambda: SetupLock(tools=new_tools), "the resolved lock")
    lock_changed = any(result.status != "unchanged" for result in lock_results)
    changed = lock_changed or bool(new_files)
    written = changed and not check
    if written:
        # The lock first, then the requirements files; each is replaced in one step and either is valid alone.
        if lock_changed:
            write_setup_lock(lock_source.path, new_lock)
        for tool, text in new_files.items():
            write_requirements(sources[tool].path, text)
    return PinReport(results=results, changed=changed, written=written)
