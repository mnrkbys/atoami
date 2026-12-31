# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>

"""The one check that keeps writes and deletions of a case from going through a link (ADR-0305).

A symbolic link or a junction at an output path sends what is written or removed there to the link's target.
Every element *below* the case directory is checked; the case directory and what is above it may be links
(docs/design/07-job-scheduler.md「出力先の検査」).
"""

from __future__ import annotations

import os
from pathlib import Path


def _is_link(path: Path) -> bool:
    """A symbolic link or, on Windows, a junction (``is_symlink`` does not report junctions)."""
    return path.is_symlink() or path.is_junction()


def _first_link_under(directory: Path) -> Path | None:
    """The first link among the entries under ``directory``; no link is followed. A directory that cannot be listed raises."""
    pending = [os.fspath(directory)]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in sorted(entries, key=lambda item: item.name):
                if entry.is_symlink() or entry.is_junction():
                    return Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
    return None


def find_link(case_dir: Path, target: Path, *, tree: bool = False) -> Path | None:
    """The first link between ``case_dir`` (excluded) and ``target`` (included), and under ``target`` with ``tree``.

    ``target`` is spelled as a path below ``case_dir``; an element that does not exist is no link.
    """
    current = case_dir
    for name in target.relative_to(case_dir).parts:
        current /= name
        if _is_link(current):
            return current
    return _first_link_under(current) if tree and current.is_dir() else None


def require_no_links(case_dir: Path, target: Path, *, tree: bool = False) -> None:
    """Raise ``E_CASE_SCHEMA_INVALID`` when :func:`find_link` finds a link or cannot look."""
    try:
        link = find_link(case_dir, target, tree=tree)
    except OSError as exc:
        msg = f"E_CASE_SCHEMA_INVALID: the output path cannot be checked for links: {target.relative_to(case_dir).as_posix()} ({exc.strerror})"
        raise ValueError(msg) from exc
    if link is not None:
        msg = f"E_CASE_SCHEMA_INVALID: a symbolic link or junction is not allowed in an output path: {link.relative_to(case_dir).as_posix()}"
        raise ValueError(msg)


def require_no_linked_database(case_dir: Path, database: Path) -> None:
    """:func:`require_no_links` for an SQLite file and the files SQLite opens beside it."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        require_no_links(case_dir, database.with_name(database.name + suffix))
