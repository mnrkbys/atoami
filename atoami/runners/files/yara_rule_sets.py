# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``yara_x.scan``'s ``rule_set`` (docs/mcp/06-evidence-access.md「YARA-X」の「規則の集まり」, ADR-0170).

A rule set is a name the server maps to rule files: the three YARA Forge packages ``setup-tools`` installed, and the
operator's own entries of ``mcp.adhoc.yara.rule_sets``. Nothing here reads configuration or starts a process: acceptance
and the worker build on these parts.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

#: The shape of a rule set's name (06章「規則の集まり」); a path cannot have it.
NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

#: The prefix of the names that belong to YARA Forge, which a configuration cannot use.
FORGE_PREFIX = "forge-"

#: The YARA Forge packages, in the order the names are listed.
FORGE_PACKAGES: tuple[str, ...] = ("core", "extended", "full")

#: What a YARA Forge release is tagged, and so what its directory under ``yara_forge/`` is named: the date.
RELEASE_TAG = re.compile(r"[0-9]{8}")

#: The extensions a directory's rule files have.
RULE_SUFFIXES: frozenset[str] = frozenset({".yar", ".yara"})


@dataclass(frozen=True, slots=True)
class RuleSetSource:
    """Where a rule set's rules are kept: a rule file or a directory, and for YARA Forge the release it is."""

    name: str
    path: Path
    version: str | None = None


def forge_name(package: str) -> str:
    """The rule set name of a YARA Forge package."""
    return f"{FORGE_PREFIX}{package}"


def forge_rule_file(directory: Path, package: str) -> Path:
    """The rule file of a YARA Forge package inside the directory ``tools.yara_forge`` names."""
    return directory / f"yara-rules-{package}.yar"


def configuration_problem(name: object, path: object) -> str | None:
    """Why ``mcp.adhoc.yara.rule_sets`` cannot hold this entry, or ``None`` when it can."""
    if not isinstance(name, str) or NAME_PATTERN.fullmatch(name) is None:
        return f"rule set name {name!r} must match {NAME_PATTERN.pattern}"
    if name.startswith(FORGE_PREFIX):
        return f"rule set name {name!r} must not start with {FORGE_PREFIX!r}: the names are YARA Forge's"
    if not isinstance(path, str) or not path.strip():
        return f"rule set {name!r} must name a rule file or a directory of them as a non-empty string"
    return None


def available(forge_directory: Path | None, configured: Mapping[str, Path]) -> dict[str, RuleSetSource]:
    """The rule sets a server has, by name: the YARA Forge packages when ``tools.yara_forge`` is set, then the operator's.

    A rule set whose files are gone is still named here; :func:`rule_files` is what finds that out.
    """
    sources: dict[str, RuleSetSource] = {}
    if forge_directory is not None:
        for package in FORGE_PACKAGES:
            name = forge_name(package)
            sources[name] = RuleSetSource(name, forge_rule_file(forge_directory, package), version=forge_directory.name)
    for name, path in configured.items():
        sources[name] = RuleSetSource(name, path)
    return sources


def rule_files(path: Path) -> list[Path]:
    """The rule files at ``path`` in the order they are compiled: the file itself, or a directory's ``.yar`` and ``.yara`` files.

    A directory's files are found below it at any depth and ordered by path. A path that is neither (gone, or a directory
    without a rule file) has none, which is the rule set being unavailable.
    """
    if path.is_file():
        return [path]
    if not path.is_dir():
        return []
    return sorted(file for file in path.rglob("*") if file.suffix in RULE_SUFFIXES and file.is_file())


def _raise(error: OSError) -> None:
    raise error


def scan_targets(directory: Path) -> list[Path]:
    """The files a directory scan reads: the regular files below ``directory``, in the order of their paths (06章「ディレクトリの走査」).

    A symbolic link is never one of them, whether it points inside the artifact or outside it, and a linked directory is not
    entered; a file the link points at is a target by its own place. A Windows junction is a directory link that is not a
    symbolic link, so it is left out of the walk by name. A directory that cannot be listed raises its ``OSError``
    rather than leave the files in it out, which a result could not show.
    """
    found: list[Path] = []
    for current, directories, names in os.walk(directory, onerror=_raise):
        # A symbolic link is not entered by the walk anyway; a junction would be, so both are taken out by name.
        directories[:] = [name for name in directories if not (Path(current) / name).is_symlink() and not os.path.isjunction(Path(current) / name)]
        found.extend(path for name in names if stat.S_ISREG((path := Path(current) / name).lstat().st_mode))
    return sorted(found)
