# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Recoverable publication for tool installations (docs/design/11-entrypoints.md).

A setup run must never leave the previously installed tool damaged. Both helpers here
therefore keep the old tree until the new one is complete, which is the same ordering
rule the extract stage publishes under -- never delete the old result before the new
one is in place (docs/design/15-disk-image-extraction.md「キャンセル時の公開境界」).

Each helper owns one commit boundary. Everything the block does, plus the
:attr:`Publication.commit` step it registers, happens before that boundary: a failure
anywhere in it returns the tool to the placement it had. Recording the tool path is
part of the commit rather than a step after it, so a run cannot report failure while
leaving a new installation behind.

Two mechanisms, because the tools divide into two kinds:

- :func:`staged_publication` for a tool this project unpacks itself. The staging tree
  is built beside the target so publication is a rename rather than a copy.
- :func:`recoverable_in_place` for a root that is updated where it stands. It cannot be
  built at another path and moved -- EZ Tools' archives are unpacked over the tools a
  Windows operator already has there, and a venv bakes its own absolute path into its
  scripts -- so the live root is copied aside first and restored if the run fails.

A rollback that cannot finish never destroys what it failed to put back: the preserved
copy stays on disk and its location is attached to the exception on its way out.
"""

from __future__ import annotations

import contextlib
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

from atoami.atomic_io import replace_with_retry

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

_STAGING_SUFFIX = "staging"
_BACKUP_SUFFIX = "backup"


@dataclass
class Publication:
    """The tree a setup run is building, and the step that commits its result.

    ``path`` is where the block writes: the staging tree for a staged publication, the
    live root for an in-place one. ``commit`` is the last fallible step of the run --
    recording the installed path -- and runs inside the recovery boundary so that its
    failure rolls the installation back rather than stranding it.
    """

    path: Path
    commit: Callable[[], None] | None = field(default=None)

    def _run_commit(self) -> None:
        if self.commit is not None:
            self.commit()


def _sibling(target: Path, run_id: str, suffix: str) -> Path:
    """Name a working directory after ``target`` so leftovers are identifiable."""
    return target.with_name(f".{target.name}.{run_id}.{suffix}")


def _discard(path: Path) -> None:
    """Remove a working directory without masking an exception already on its way out."""
    with contextlib.suppress(OSError):
        shutil.rmtree(path, ignore_errors=True)


def _restore(backup: Path, target: Path, exc: BaseException) -> None:
    """Put the previous installation back, keeping ``backup`` if that cannot be done.

    A rollback that fails must not also destroy the only remaining copy. Discarding the
    backup unconditionally -- as this did before -- turned a recoverable failure into a
    lost installation. When the restore cannot finish, the backup stays and its path is
    attached to the exception, which is the operator's route back: a controlled CLI exit
    prints no traceback, and ``cli/_common.format_error_text`` renders exception notes
    precisely so a cleanup that could not finish is still reported.
    """
    try:
        if target.exists():
            shutil.rmtree(target)
        replace_with_retry(backup, target)
    except OSError as restore_error:
        exc.add_note(
            f"E_SETUP_INSTALL_FAILED: could not restore the previous installation at {target}: {restore_error}. "
            f"It is preserved at {backup} and has to be moved back by hand.",
        )
    else:
        _discard(backup)


def _remove_first_installation(target: Path, exc: BaseException) -> None:
    """Undo a publication that had no predecessor, reporting a removal that fails.

    The pre-commit placement of a first installation is no placement at all, so rolling
    back means taking the published tree away again. A removal that cannot finish is
    reported for the same reason a failed restore is: the operator is otherwise left
    with a tool the command said it had not installed.
    """
    try:
        shutil.rmtree(target)
    except OSError as removal_error:
        exc.add_note(
            f"E_SETUP_INSTALL_FAILED: could not remove the partially installed {target}: {removal_error}. "
            f"Nothing was installed there before this run, so it has to be removed by hand.",
        )


@contextmanager
def staged_publication(target: Path) -> Iterator[Publication]:
    """Yield a :class:`Publication` whose staging tree replaces ``target`` on success.

    Build and validate inside the block, and register the commit step there. Leaving the
    block normally swaps the staging tree in and then commits; a failure at any point --
    including the swap and the commit -- leaves ``target`` holding what it held before.

    The staging directory is a sibling of ``target`` rather than a temporary directory
    elsewhere, so publication is a rename on one filesystem instead of a copy that can
    fail halfway through.
    """
    run_id = uuid4().hex
    staging = _sibling(target, run_id, _STAGING_SUFFIX)
    backup = _sibling(target, run_id, _BACKUP_SUFFIX)

    _discard(staging)
    staging.mkdir(parents=True)
    publication = Publication(path=staging)
    moved_old_target = False
    published = False
    try:
        yield publication

        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            replace_with_retry(target, backup)
            moved_old_target = True
        replace_with_retry(staging, target)
        published = True
        publication._run_commit()  # noqa: SLF001 -- Publication is this module's own type
    except BaseException as exc:
        _discard(staging)
        # Unwind only what actually moved: until the swap succeeds, `target` still holds
        # the previous installation and there is nothing to restore from.
        if moved_old_target:
            _restore(backup, target, exc)
        else:
            # A first installation has no previous placement, so rolling back to it
            # means leaving nothing behind. Without this the published tree survived a
            # failed commit and the run reported a failure it had not undone.
            if published:
                _remove_first_installation(target, exc)
            _discard(backup)
        raise
    else:
        _discard(backup)


@contextmanager
def recoverable_in_place(root: Path) -> Iterator[Publication]:
    """Guard an upstream installer that writes into ``root`` in place.

    ``root`` is copied aside before the block and restored if the block or its commit
    step raises, so a failed downloader, pip step, validation, or path recording leaves
    the installation as it was instead of partially updated. The copy is what makes this
    recoverable without relocating the tree: the installer still sees its own destination
    at the path it expects, and a restore puts the original bytes back at that same path.

    A first installation has nothing to copy aside; rolling one back means removing the
    partial tree, and a removal that cannot finish is reported the same way a failed
    restore is, so both publication kinds behave alike at that boundary.

    The cost is one extra copy of the installation while the block runs, which is the
    price of being able to undo an in-place upstream install at all.
    """
    run_id = uuid4().hex
    backup = _sibling(root, run_id, _BACKUP_SUFFIX)

    had_root = root.exists()
    if had_root:
        _discard(backup)
        shutil.copytree(root, backup, symlinks=True)
    publication = Publication(path=root)
    try:
        yield publication
        publication._run_commit()  # noqa: SLF001 -- Publication is this module's own type
    except BaseException as exc:
        if had_root:
            _restore(backup, root, exc)
        elif root.exists():
            # A first installation has no previous tree, so rolling back means taking the
            # partial one away again -- and saying so when that cannot be done. Discarding
            # it silently, as this did before, left a failed command with an installation
            # on disk and nothing naming it, which is the one thing chapter 11 promises
            # not to do. No backup was made on this path, so there is none to clean up.
            _remove_first_installation(root, exc)
        raise
    else:
        _discard(backup)


@dataclass
class PublicationGroup:
    """Several staging trees that are published together, and the one step that commits the result.

    ``paths`` are the staging trees in the order the targets were given. ``commit`` records them all at once and runs inside the
    recovery boundary, after every tree is in place.
    """

    paths: list[Path]
    commit: Callable[[], None] | None = field(default=None)


def _swap_in(targets: list[Path], stagings: list[Path], backups: list[Path], moved: set[Path], published: set[Path]) -> None:
    """Replace each target by its staging tree, noting which predecessors were moved aside and which targets are now in place."""
    for target, staging, backup in zip(targets, stagings, backups, strict=True):
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            replace_with_retry(target, backup)
            moved.add(target)
        replace_with_retry(staging, target)
        published.add(target)


def _roll_back(targets: list[Path], backups: list[Path], moved: set[Path], published: set[Path], exc: BaseException) -> None:
    """Put every target back as it was: restore a moved predecessor, or take a first installation away again."""
    for target, backup in reversed(list(zip(targets, backups, strict=True))):
        if target in moved:
            _restore(backup, target, exc)
        else:
            if target in published:
                _remove_first_installation(target, exc)
            _discard(backup)


@contextmanager
def staged_publications(*targets: Path) -> Iterator[PublicationGroup]:
    """Yield a :class:`PublicationGroup` whose staging trees replace ``targets`` together on success.

    For an installation made of several versioned directories that are validated as a whole (Node.js and CyberChef: CyberChef is
    installed and checked with the staged Node.js, and neither is published before both pass). Leaving the block normally swaps
    every staging tree in and then commits; a failure at any point -- a swap or the commit included -- puts every target back
    as it was, the same rule :func:`staged_publication` keeps for one.
    """
    run_id = uuid4().hex
    names = list(targets)
    stagings = [_sibling(target, run_id, _STAGING_SUFFIX) for target in names]
    backups = [_sibling(target, run_id, _BACKUP_SUFFIX) for target in names]
    group = PublicationGroup(paths=list(stagings))
    moved: set[Path] = set()
    published: set[Path] = set()
    try:
        # Inside the recovery boundary: a staging tree that cannot be made (a parent that is a file, a full disk) must not leave the
        # ones made before it behind.
        for staging in stagings:
            _discard(staging)
            staging.mkdir(parents=True)
        yield group
        _swap_in(names, stagings, backups, moved, published)
        if group.commit is not None:
            group.commit()
    except BaseException as exc:
        for staging in stagings:
            _discard(staging)
        _roll_back(names, backups, moved, published, exc)
        raise
    else:
        for backup in backups:
            _discard(backup)
