# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""YARA Forge rule-package setup handler (docs/design/11-entrypoints.md「YARA Forgeの導入」, ADR-0170, ADR-0225).

The packages are rule data that is not pinned: ``install``, ``update`` and ``update-rules`` all place the latest release
(:func:`place_latest_release`) and keep it and the one that was in use before.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from atoami.config import load_tool_path, save_tool_path
from atoami.runners.files.yara_rule_sets import FORGE_PACKAGES, RELEASE_TAG, forge_rule_file
from atoami.tool_setup._download import download_file, extract_zip_checked, sha256_of_file
from atoami.tool_setup._prune import is_real_directory
from atoami.tool_setup._publish import staged_publication
from atoami.tool_setup.base import (
    ExecutionResult,
    PlannedStep,
    SetupAction,
    ToolName,
    ToolSetupHandler,
    emit_setup_log,
    emit_setup_warning,
    run_setup_step,
)
from atoami.tool_setup.lock import ArtifactRecord
from atoami.tool_setup.resolve import resolve_yara_forge

if TYPE_CHECKING:
    from atoami.tool_setup.resolve import Candidate

_TOOL: ToolName = "yara_forge"


@dataclass(frozen=True)
class ForgePlacement:
    """What one run left recorded: the directory, the releases before and after, and what it fetched (nothing for the same release)."""

    directory: Path
    version_before: str | None
    version_after: str
    artifacts: list[ArtifactRecord]

    @property
    def details(self) -> str:
        before = [] if self.version_before is None else [f"version_before={self.version_before}"]
        return ";".join([*before, f"version_after={self.version_after}"])


def recorded_directory(config_path: Path) -> Path | None:
    """The directory ``tools.yara_forge`` names, or ``None`` when nothing is recorded (a file that cannot be read still raises)."""
    if not config_path.is_file():
        return None
    missing = "E_CONFIG_TOOL_YARA_FORGE_REQUIRED"
    try:
        return load_tool_path(config_path, _TOOL, missing_error=missing)
    except (TypeError, ValueError) as exc:
        if str(exc) != missing:
            raise
        return None


def is_release(directory: Path) -> bool:
    """Whether ``directory`` is a release as ``setup-tools`` places one: a real directory named by a tag.

    A link or a junction is not one, whatever its name or where it leads. Only its parents may be reached through links.
    """
    return RELEASE_TAG.fullmatch(directory.name) is not None and is_real_directory(directory)


def _is_release_under(directory: Path, root: Path) -> bool:
    """Whether ``directory`` is a release directly under ``root``; one under another root is not looked at."""
    # `os.path.realpath`, not `Path.resolve`: on Python 3.12 the latter raises `RuntimeError` for a loop of links, and a stale
    # record may lead through one.
    return Path(os.path.realpath(directory.parent)) == Path(os.path.realpath(root)) and is_release(directory)


def place_latest_release(*, release_url: str, root: Path, config_path: Path, action: str) -> ForgePlacement:
    """Place the latest release under ``root`` (a ``yara_forge/``), record it, and drop the releases older than the one before.

    Nothing is fetched when the record already names that release's directory under ``root`` and it holds the three rule files.
    """
    previous = recorded_directory(config_path)
    version_before = None if previous is None else previous.name
    emit_setup_log(_TOOL, f"{action}: looking up the latest release")
    candidates = resolve_yara_forge(release_url)
    tag = str(candidates[0].version)
    target = root / tag
    if (
        previous is not None
        and previous.name == tag
        and _is_release_under(previous, root)
        and all(forge_rule_file(previous, package).is_file() for package in FORGE_PACKAGES)
    ):
        emit_setup_log(_TOOL, f"{action}: {tag} is already installed")
        return ForgePlacement(directory=previous, version_before=version_before, version_after=tag, artifacts=[])

    artifacts = _publish(candidates, target, config_path, action=action)
    _prune(root, new=target, previous=previous)
    return ForgePlacement(directory=target, version_before=version_before, version_after=tag, artifacts=artifacts)


def _publish(candidates: list[Candidate], target: Path, config_path: Path, *, action: str) -> list[ArtifactRecord]:
    """Fetch, verify, unpack and compile the three packages, then put them at ``target`` and record it, as one commit."""
    with staged_publication(target) as publication, tempfile.TemporaryDirectory(prefix="atoami-yara_forge-") as temp_dir_raw:
        work_dir = Path(temp_dir_raw)
        # All three are fetched and verified before the first is unpacked, as every tool's artifacts are (11章「`setup-tools`仕様」).
        archives: dict[str, Path] = {}
        artifacts: list[ArtifactRecord] = []
        for candidate in candidates:
            archives[candidate.key] = work_dir / f"{candidate.key}.zip"
            emit_setup_log(_TOOL, f"{action}: downloading {candidate.url}")
            download_file(candidate.url, archives[candidate.key])
            actual = sha256_of_file(archives[candidate.key])
            if actual != candidate.published_sha256:
                # Not `digest_mismatch_message`: its advice is to pin again, and this package has no pin.
                msg = f"E_SETUP_DIGEST_MISMATCH: {_TOOL}: {candidate.url} has SHA-256 {actual}, but the release's digest says {candidate.published_sha256}"
                raise RuntimeError(msg)
            artifacts.append(ArtifactRecord(name=candidate.key, url=candidate.url, sha256=actual, version=candidate.version))
        for key, archive in archives.items():
            emit_setup_log(_TOOL, f"{action}: extracting {archive.name}")
            unpacked = work_dir / f"unpacked-{key}"
            extract_zip_checked(archive, unpacked)
            extracted = unpacked / "packages" / key / forge_rule_file(Path(), key).name
            if not extracted.is_file():
                msg = f"E_SETUP_INSTALL_FAILED: yara_forge rule file not found in the {key} package; expected={extracted.relative_to(unpacked).as_posix()}"
                raise RuntimeError(msg)
            shutil.move(extracted, forge_rule_file(publication.path, key))
        _check_compiles(config_path, publication.path, work_dir)
        publication.commit = partial(save_tool_path, config_path, _TOOL, target)
        emit_setup_log(_TOOL, f"{action}: publishing to {target}")
    return artifacts


def _check_compiles(config_path: Path, rules_dir: Path, work_dir: Path) -> None:
    """When ``tools.yara_x`` is set, compile each rule file with that ``yr`` before anything is published.

    A rule the installed ``yr`` cannot read would otherwise surface at the first scan. Without ``tools.yara_x`` there is
    nothing to ask, so nothing is checked (``--all`` installs ``yara_x`` first).
    """
    try:
        yr_path = load_tool_path(config_path, "yara_x", missing_error="E_CONFIG_TOOL_YARA_X_REQUIRED").absolute()
    except (OSError, ValueError, TypeError):
        emit_setup_log(_TOOL, "tools.yara_x is not set: the rule files are not compiled")
        return
    for key in FORGE_PACKAGES:
        emit_setup_log(_TOOL, f"compiling {key} with {yr_path.name}")
        try:
            run_setup_step(
                [str(yr_path), "compile", "--output", str(work_dir / f"{key}.yarc"), str(forge_rule_file(rules_dir, key))],
                tool=_TOOL,
                stage=f"compile {key}",
                failure_message=f"E_SETUP_INSTALL_FAILED: yr could not compile the {key} package",
            )
        except OSError as exc:
            msg = f"E_SETUP_INSTALL_FAILED: yr could not be started to compile the {key} package: {exc}"
            raise RuntimeError(msg) from exc


def _prune(root: Path, *, new: Path, previous: Path | None) -> None:
    """Remove the releases under ``root`` other than ``new`` and ``previous``, only when the record moved between two of them.

    Runs after the new release is committed, so nothing here fails the run: what cannot be looked at or removed is a
    warning, and the next replacement tries again. There is no lock: one writer per ``yara_forge/`` is the operating
    constraint (11章「YARA Forgeの導入」).
    """
    if previous is None:
        return
    try:
        if not _is_release_under(previous, root) or previous.name == new.name:
            return
        entries = sorted(root.iterdir())
    except OSError as exc:
        emit_setup_warning(_TOOL, f"could not look for older releases to remove under {root}: {exc}")
        return
    keep = {new.name, previous.name}
    for entry in entries:
        try:
            if entry.name in keep or not is_release(entry):
                continue
            shutil.rmtree(entry)
        except OSError as exc:
            emit_setup_warning(_TOOL, f"could not remove the older release {entry}: {exc}")
        else:
            emit_setup_log(_TOOL, f"removed the older release {entry}")


class YaraForgeSetupHandler(ToolSetupHandler):
    """Install YARA Forge's three rule files from its latest release; ``yara_x.scan``'s ``rule_set`` reads them, ``run`` does not.

    The packages are data, the same on every host, so nothing here depends on the platform.
    """

    @property
    def tool(self) -> ToolName:
        return _TOOL

    def _plan(self, action: SetupAction) -> PlannedStep:
        return PlannedStep(
            tool=self.tool,
            action=action,
            summary="Fetch YARA Forge's latest release, verify its three packages against the release's digests and place the rule files.",
            source=self._settings.yara_forge.release_url,
        )

    def plan_install(self) -> PlannedStep:
        return self._plan("install")

    def plan_update(self) -> PlannedStep:
        return self._plan("update")

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:
        emit_setup_log(self.tool, f"{action}: starting")
        placed = place_latest_release(
            release_url=self._settings.yara_forge.release_url,
            root=tools_root / self.tool,
            config_path=config_path,
            action=action,
        )
        emit_setup_log(self.tool, f"{action}: complete")
        return ExecutionResult(
            tool=self.tool,
            action=action,
            status="success",
            installed_path=placed.directory.as_posix(),
            details=placed.details,
            artifacts=placed.artifacts,
        )
