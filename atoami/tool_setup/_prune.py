# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Removal of the older version directories of a tool (docs/design/11-entrypoints.md「古い版の削除」, ADR-0258)."""

from __future__ import annotations

import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from atoami.config import load_tool_path
from atoami.tool_setup.base import emit_setup_log, emit_setup_warning

if TYPE_CHECKING:
    from collections.abc import Iterator

    from atoami.tool_setup.base import ToolName

#: The name of a version directory: digits separated by dots (`4.5.2`, `26.06`). Staging and backup trees do not match.
_VERSION_NAME = re.compile(r"[0-9]+(\.[0-9]+)+")

#: What a dry-run summary says of a tool that places a directory per version.
REMOVAL_NOTICE = "Older versions are removed afterwards if the recorded path already points into one under the same directory."


def is_real_directory(path: Path) -> bool:
    """Whether ``path`` is a directory itself, not a link or a junction to one."""
    return not path.is_symlink() and not os.path.isjunction(path) and path.is_dir()


def _is_version_directory(path: Path) -> bool:
    return _VERSION_NAME.fullmatch(path.name) is not None and is_real_directory(path)


def _record_points_into(config_path: Path, key: str, tool_dir: Path) -> bool:
    """Whether ``tools.<key>`` is, or lies in, a version directory directly under ``tool_dir`` that exists now.

    Both the path as written and what it resolves to have to be in that directory: a link inside it, or ``..``, can lead elsewhere.
    A record that cannot be read answers no: recording the new path reports what is wrong with the file.
    """
    try:
        recorded = load_tool_path(config_path, key, missing_error="not recorded")
        # `os.path.realpath`, not `Path.resolve`: on Python 3.12 the latter raises `RuntimeError` for a loop of links.
        root = os.path.realpath(tool_dir)
        target = Path(os.path.realpath(recorded))
        return any(
            os.path.realpath(path.parent) == root and _is_version_directory(path) and target.is_relative_to(os.path.realpath(path))
            for path in (recorded, *recorded.parents)
        )
    except (OSError, ValueError, TypeError):
        return False


def _remove_other_versions(tool: ToolName, tool_dir: Path, *, keep: str) -> None:
    """Remove every version directory under ``tool_dir`` but ``keep``; what cannot be removed is a warning."""
    try:
        entries = sorted(tool_dir.iterdir())
    except OSError as exc:
        emit_setup_warning(tool, f"could not look for older versions to remove under {tool_dir}: {exc}")
        return
    for entry in entries:
        try:
            if entry.name == keep or not _is_version_directory(entry):
                continue
            shutil.rmtree(entry)
        except OSError as exc:
            emit_setup_warning(tool, f"could not remove the older version {entry}: {exc}")
        else:
            emit_setup_log(tool, f"removed the older version {entry}")


@contextmanager
def removing_older_versions(tool: ToolName, config_path: Path, target_dir: Path) -> Iterator[None]:
    """Around the publication of ``target_dir`` (``<tools_root>/<key>/<version>``): once it has committed, remove the other versions.

    Enter this before the publication, so that it looks at ``tools.<key>`` as it was and leaves after the commit. A block that
    raises removes nothing. There is no lock: one writer per ``tools_root`` is the operating constraint.
    """
    tool_dir = target_dir.parent
    allowed = _record_points_into(config_path, tool_dir.name, tool_dir)
    yield
    if allowed:
        _remove_other_versions(tool, tool_dir, keep=target_dir.name)
