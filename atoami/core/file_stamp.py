# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What the operating system says about a file, to decide whether an earlier verification of it can still stand (ADR-0249).

A file's size, modification time, change time (``ctime``), inode and device are read before and after a whole-file hash. If they
are the same afterwards, they are recorded with the hash; a later verification that finds them all unchanged, within
:data:`REUSE_MAX_AGE`, takes the recorded hash instead of reading the file again. ``ctime`` is what makes this worth anything:
it moves when the content changes even when the modification time is put back, and an ordinary user cannot set it.

Only storage where those fields can be believed is eligible (:func:`storage_of`); anything this module cannot identify is not, and
that includes Windows, where CPython reports the creation time as ``ctime``.

This module is a leaf: it knows no artifact, table or case.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, NamedTuple

#: A file smaller than this is hashed every time: reading it costs less than the weakening is worth (about 2 to 4 s at 250 to 500 MB/s).
REUSE_MIN_BYTES: Final = 1 << 30
#: How long after a whole-file hash it may stand in for another one. It is not extended by being used.
REUSE_MAX_AGE: Final = timedelta(hours=24)

#: Local file systems whose ``ctime`` and inode numbers can be believed. Network, FUSE and unidentified file systems are left out.
_LOCAL_FILE_SYSTEMS: Final = frozenset({"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "zfs", "tmpfs", "ntfs3"})
_DRIVE_SOURCE: Final = re.compile(r"^[A-Za-z]:(\\|\\134)?")
_MOUNTINFO_FIXED_FIELDS: Final = 5  # up to and including the mount point
_MOUNTINFO_TAIL_FIELDS: Final = 2  # the file system type and the source


@dataclass(frozen=True, slots=True)
class FileStamp:
    """The fields that tell one state of a file from another, and the storage they were read on."""

    size: int
    mtime_ns: int
    ctime_ns: int
    ino: int
    dev: int
    fs: str


@dataclass(frozen=True, slots=True)
class Verified:
    """A whole-file hash that was checked against the recorded one, when, and the :class:`FileStamp` the file had around it."""

    at: str
    stamp: FileStamp

    def age(self, now: datetime) -> timedelta | None:
        """How long ago this was, or ``None`` when ``at`` is not a time in UTC (a value anyone could have put in a table)."""
        try:
            then = datetime.fromisoformat(self.at)
        except ValueError:
            return None
        return now - then if then.tzinfo is not None and then.utcoffset() == timedelta(0) else None


def utc_text(moment: datetime) -> str:
    """``moment`` as the text a table keeps (UTC, microseconds, ``Z``)."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _unescape_mountinfo(text: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), text)


class Mount(NamedTuple):
    """One row of ``/proc/self/mountinfo``: what ``proc_pid_mountinfo(5)`` calls the mount ID, its parent, where it is, and what it is."""

    id: int
    parent: int
    point: str
    fs_type: str
    source: str
    options: str


def _mounts() -> list[Mount]:
    """Every mount of this host (Linux), or ``[]`` where the table cannot be read."""
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return _parse_mountinfo(lines)


def _parse_mountinfo(lines: list[str]) -> list[Mount]:
    mounts = []
    for line in lines:
        before, separator, after = line.partition(" - ")
        fields = before.split()
        rest = after.split()
        if not separator or len(fields) < _MOUNTINFO_FIXED_FIELDS or len(rest) < _MOUNTINFO_TAIL_FIELDS:
            continue
        try:
            identity, parent = int(fields[0]), int(fields[1])
        except ValueError:
            continue
        options = rest[2] if len(rest) > _MOUNTINFO_TAIL_FIELDS else ""
        mounts.append(Mount(identity, parent, _unescape_mountinfo(fields[4]), rest[0], _unescape_mountinfo(rest[1]), options))
    return mounts


def _visible_mount(real: str, mounts: list[Mount]) -> Mount | None:
    """The mount a path is reached through, found the way the kernel finds it: from the root, one component at a time (``None`` when that is ambiguous).

    ``mountinfo`` gives each mount's parent, and a mount laid over another at the same point has that one as its parent, so the top of such
    a stack is the one nothing is laid over. The order of the rows says nothing: it is not the order the mounts were made in. A mount
    below a directory that another mount now covers is not reached. Where two mounts could be the one reached (the same parent and
    point), or there is no root to start from, the answer is ``None`` and nothing is reused. A root is a ``/`` mount whose parent is not listed, or that is its own parent (``proc_pid_mountinfo(5)`` allows both).
    """
    known = {mount.id for mount in mounts}
    roots = [mount for mount in mounts if mount.point == "/" and (mount.parent not in known or mount.parent == mount.id)]
    if len(roots) != 1:
        return None
    current = roots[0]
    prefix = ""
    for component in [part for part in real.split("/") if part]:
        prefix = f"{prefix}/{component}"
        while True:
            covering = [mount for mount in mounts if mount.parent == current.id and mount.point == prefix]
            if len(covering) > 1:
                return None
            if not covering:
                break
            current = covering[0]
    return current


def storage_of(path: Path, mounts: list[Mount] | None = None) -> str | None:
    """A name for the storage ``path`` is on when its ``ctime`` and inode can be believed, else ``None`` (the file is always hashed).

    Linux: the mount the path is reached through decides (:func:`_visible_mount`; ``st_dev`` is not used, since a btrfs subvolume's
    differs from the one ``mountinfo`` lists). A local file system of the list above, and WSL's ``drvfs`` (a ``9p`` mount of a drive
    letter), qualify; NFS, SMB, FUSE and every file system not named are left out. Elsewhere (Windows included) nothing qualifies.
    """
    if sys.platform != "linux":
        return None
    visible = _visible_mount(os.path.realpath(path), _mounts() if mounts is None else mounts)
    if visible is None:
        return None
    if visible.fs_type in _LOCAL_FILE_SYSTEMS:
        return visible.fs_type
    if visible.fs_type == "9p" and ("aname=drvfs" in visible.options or _DRIVE_SOURCE.match(visible.source)):
        return "drvfs"
    return None


def stamp_of(path: Path, mounts: list[Mount] | None = None) -> FileStamp | None:
    """The stamp of a regular file of at least :data:`REUSE_MIN_BYTES` that is not a link and is on eligible storage, else ``None`` (not a file that can be reused)."""
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size < REUSE_MIN_BYTES:
        return None  # before the storage is asked about: that reads the mount table, which a small file is not worth
    fs = storage_of(path, mounts)
    if fs is None:
        return None
    return FileStamp(info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev, fs)


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def _reached_through_link(path: Path) -> bool:
    """Whether ``path`` as written, or any directory on the way to it, is a link or a junction."""
    top = path if path.is_absolute() else Path.cwd() / path
    return any(_is_link(part) for part in (top, *top.parents))


def stands_for_a_hash(verified: Verified | None, path: Path, *, now: datetime, mounts: list[Mount] | None = None) -> bool:
    """Whether the whole-file hash recorded with ``verified`` may be taken for ``path`` as it is now.

    All of these: the file is at least :data:`REUSE_MIN_BYTES`; neither it nor any directory on the way is a link (a link's target can
    change with nothing at the name changing); it is on eligible storage; its stamp is exactly the recorded one; and the verification is
    less than :data:`REUSE_MAX_AGE` old and not in the future. Nothing is read from the file.
    """
    if verified is None or verified.stamp.size < REUSE_MIN_BYTES:
        return False
    age = verified.age(now)
    if age is None or age < timedelta(0) or age >= REUSE_MAX_AGE:
        return False
    if _reached_through_link(path):
        return False
    return stamp_of(path, mounts) == verified.stamp


def reuse_blocked_by_link(path: Path, *, mounts: list[Mount] | None = None) -> bool:
    """Whether a link on the way is the only thing that keeps a verification of this file from being reused (ADR-0259).

    True when the file ``path`` leads to is one that could be reused from (:func:`stamp_of`) and ``path`` as written has a link or a
    junction in it. A small file is answered from its size alone, so a tree of small files reads no mount table.
    """
    try:
        if path.stat().st_size < REUSE_MIN_BYTES:
            return False
    except OSError:
        return False
    return _reached_through_link(path) and stamp_of(Path(os.path.realpath(path)), mounts) is not None


def carried_stamp(verified: Verified, path: Path, *, mounts: list[Mount] | None = None) -> Verified | None:
    """``verified`` for the same file at ``path`` after an operation of our own moved or linked it, or ``None`` when it does not hold.

    Linking a file, and removing the name it had, change its ``ctime`` without touching the content. This takes the new stamp only
    when the size, modification time, inode, device and storage are the recorded ones, and keeps the time of the whole-file hash, so the
    age limit still counts from the last time every byte was read. The ``ctime`` is the one field not compared: a change made to the
    content in the time between the check that came before the operation and this one leaves the same trace and is taken too
    (ADR-0255). Neither the file nor any directory on the way may be a link.
    """
    if _reached_through_link(path):
        return None
    now = stamp_of(path, mounts)
    if now is None:
        return None
    old = verified.stamp
    if (now.size, now.mtime_ns, now.ino, now.dev, now.fs) != (old.size, old.mtime_ns, old.ino, old.dev, old.fs):
        return None
    return Verified(verified.at, now)
