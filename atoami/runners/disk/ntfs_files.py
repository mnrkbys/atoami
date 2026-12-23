# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Locating the member files of an ``ntfs_metadata_dir`` artifact.

Collection tools spell the alternate data streams differently (``$UsnJrnl:$J``
cannot be a file name on Windows, so every tool invents its own encoding), and the
same directory feeds five capabilities. Resolving the names once here keeps that
knowledge out of the individual runners (docs/design/03-data-model.md 3.1.1).
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

#: Role -> accepted file names, most canonical first. Matching is case-insensitive.
NTFS_FILE_ALIASES = MappingProxyType(
    {
        "$MFT": ("$MFT",),
        "$J": ("$J", "$UsnJrnl$J", "$UsnJrnl%3A$J", "$UsnJrnl_$J", "$Extend.$UsnJrnl_$J"),
        "$LogFile": ("$LogFile",),
        "$SDS": ("$SDS", "$Secure$SDS", "$Secure%3A$SDS", "$Secure_$SDS"),
        "$Boot": ("$Boot",),
    },
)

W_OPTIONAL_FILE_MISSING = "W_INPUT_OPTIONAL_FILE_MISSING"


def find_ntfs_file(artifact_dir: Path, role: str) -> Path | None:
    """Return the file playing ``role`` inside an ``ntfs_metadata_dir``, or None.

    Only the immediate directory is searched: the artifact is a flat set of NTFS
    metadata files, and recursing would risk picking up an unrelated ``$MFT`` from
    a nested collection.
    """
    aliases = NTFS_FILE_ALIASES[role]
    entries = {entry.name.lower(): entry for entry in artifact_dir.iterdir() if entry.is_file()} if artifact_dir.is_dir() else {}
    for alias in aliases:
        entry = entries.get(alias.lower())
        if entry is not None:
            return entry
    return None


def require_ntfs_dir(artifact_dir: Path) -> None:
    """Raise the documented error when the artifact directory is absent."""
    if not artifact_dir.exists() or not artifact_dir.is_dir():
        msg = f"E_INPUT_NOT_FOUND: ntfs_metadata_dir not found or not directory: {artifact_dir}"
        raise FileNotFoundError(msg)


def optional_file_missing_warning(role: str, artifact_dir: Path) -> str:
    """Build the warning recorded when an optional member file was not collected.

    Only ``$MFT`` is mandatory; the rest are commonly absent because the collection
    kit did not gather them. That is a normal outcome, not a failure, so the task
    completes with zero records and this warning (docs/design/14 14.2).
    """
    return f"{W_OPTIONAL_FILE_MISSING}: {role} not found in {artifact_dir}"
