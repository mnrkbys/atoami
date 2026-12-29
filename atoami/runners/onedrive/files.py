# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What the OneDrive runners share: picking the files of an ``onedrive_dir`` and aggregating warnings."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.common import source_warning

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from atoami.runners.base import RunContext

#: Files of the artifact exist and not one of them could be read; a re-run reads the same bytes.
E_INVALID = "E_PARSE_ONEDRIVE_INVALID"

_ACCOUNT_ROOTS = ("settings", "logs")


@dataclass(slots=True)
class Notes:
    """Warnings of one task, one line per (code, reason) with a count and the first path."""

    found: dict[tuple[str, str], list[str]] = field(default_factory=dict)

    def add(self, code: str, reason: str, source_file: str) -> None:
        self.found.setdefault((code, reason), []).append(source_file)

    def flush(self, context: RunContext, source: str) -> None:
        for (code, reason), files in self.found.items():
            context.warnings.append(
                source_warning(code, capability=context.capability, source=source, reason=reason, count=len(files), first=files[0]),
            )


def is_artifact_file(path: Path, artifact_path: Path) -> bool:
    """A regular file of the artifact itself: a link that leads out of it is never read."""
    return path.is_file() and path.resolve().is_relative_to(artifact_path.resolve())


def artifact_files(artifact_path: Path, wanted: Callable[[str], bool]) -> list[Path]:
    """The files whose lower-case name ``wanted`` accepts, in path order."""
    found = []
    for path in sorted(artifact_path.rglob("*")):
        raise_if_canceled("listing the OneDrive files")
        if wanted(path.name.lower()) and is_artifact_file(path, artifact_path):
            found.append(path)
    return found


def relative(path: Path, artifact_path: Path) -> str:
    return path.relative_to(artifact_path).as_posix()


def account_of(path: Path) -> str:
    """The folders below ``settings`` or ``logs`` (``Personal``, ``ListSync/Business1``), else the parent's name."""
    parts = path.parent.parts
    for index in range(len(parts) - 1, -1, -1):
        if parts[index].lower() in _ACCOUNT_ROOTS:
            return "/".join(parts[index + 1 :])
    return path.parent.name
