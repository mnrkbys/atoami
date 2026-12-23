# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The files a directory input reads, chosen by name (docs/mcp/06-evidence-access.md「ディレクトリの入力」, ADR-0185).

``evtx_dump.records`` and ``prefetch.*`` read a directory of an artifact, or all of it, as ``yara_x.scan`` does (ADR-0170): the
regular files below it, in the order of their paths, with symbolic links and junctions neither read nor entered. Which of them a
tool reads is decided by the name, not by a signature: a file whose first page was not in memory has no signature, and reading by
signature would drop it from the result instead of reporting it unreadable.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.runners.files import yara_rule_sets

if TYPE_CHECKING:
    from pathlib import Path

#: What ``dumpfiles`` may append to a file's own name: ``DataSectionObject``, ``ImageSectionObject`` and ``SharedCacheMap`` (Volatility 2.28.2).
DUMP_SUFFIXES = (".dat", ".img", ".vacb")

EVTX_EXTENSION = ".evtx"
PREFETCH_EXTENSION = ".pf"


def is_selected(name: str, extension: str) -> bool:
    """Whether the last component of a path ends with ``extension``, case-insensitively, optionally followed by one of :data:`DUMP_SUFFIXES`."""
    lowered = name.lower()
    return lowered.endswith(extension) or any(lowered.endswith(extension + suffix) for suffix in DUMP_SUFFIXES)


def select_files(start: Path, extension: str) -> tuple[list[Path], int]:
    """The files below ``start`` that a tool of ``extension`` reads, in the order of their paths, and how many files were not selected.

    A directory that cannot be listed raises its ``OSError`` rather than leave files out, which a result could not show.
    """
    files = yara_rule_sets.scan_targets(start)
    selected = [file for file in files if is_selected(file.name, extension)]
    return selected, len(files) - len(selected)
