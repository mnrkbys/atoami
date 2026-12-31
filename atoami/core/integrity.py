# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Per-file integrity tables for directory artifacts (ADR-0041).

``case.yaml`` records one sha256 per artifact. For a directory that value folds every file's hash together, so
checking one file of it means hashing them all. The table written here keeps the per-file values beside the case
(``<case_dir>/integrity/<host_id>/<artifact_id>.json``) so a read can check the file it reads and nothing else.

The table is never trusted on its own. A reader first recomputes the artifact's recorded hash *from the table's
entries* (the bytes are not read), so a table that was edited, or that describes some other state of the directory,
no longer adds up to what ``case.yaml`` recorded. Whatever is wrong with a table -- missing, unreadable, not adding
up -- the caller falls back to hashing the whole artifact: the table can make a check cheaper, never weaker, and
never a reason for a check to fail.

This module is a leaf: the hash definition lives here and ``core.case`` builds on it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from operator import itemgetter
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal

from atoami.atomic_io import atomic_write_json
from atoami.core.failure import is_disk_full, is_out_of_memory
from atoami.core.file_stamp import FileStamp, Verified, reuse_blocked_by_link, stamp_of, stands_for_a_hash, utc_text
from atoami.core.output_links import find_link
from atoami.runners import file_lock

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

logger = logging.getLogger(__name__)

TABLE_SCHEMA_VERSION = "1.0"
INTEGRITY_DIR = "integrity"
#: The lock of the integrity directory, beside the host directories (ADR-0253).
LOCK_NAME = ".tables.lock"
_CHUNK = 1024 * 1024
#: The page a zero-page count is made of (ADR-0189); ``_CHUNK`` is a whole number of them.
ZERO_PAGE_SIZE = 4096
_ZERO_PAGE = bytes(ZERO_PAGE_SIZE)
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")

EntryKind = Literal["file", "dir", "other"]
#: What the entries of a table fold into: a directory's tree hash, the hash of the files a disk image reader opens, or (one entry) the
#: hash of a single file.
TableFold = Literal["tree", "image", "file"]


@dataclass(frozen=True, slots=True)
class TreeEntry:
    """One entry under a directory artifact: its path relative to the artifact (``/`` separated) and, for a file, its hash."""

    path: str
    kind: EntryKind
    sha256: str | None = None
    size: int | None = None
    #: Set only for a file of at least ``REUSE_MIN_BYTES`` whose whole-file hash was checked against the recorded one (ADR-0249). Not part of any fold.
    verified: Verified | None = None


#: How a file is opened for hashing where the caller has its own rule for it (a collection folder, which no link may lead out of).
type Opener = Callable[[Path], BinaryIO]


def _chunks(path: Path, check: Callable[[], None] | None, opener: Opener | None = None) -> Iterator[bytes]:
    """The file's bytes in ``_CHUNK`` pieces; ``check`` (a caller's deadline, which raises) is called before each is read."""
    with path.open("rb") if opener is None else opener(path) as handle:
        while True:
            if check:
                check()
            chunk = handle.read(_CHUNK)
            if not chunk:
                return
            yield chunk


def sha256_of_file(path: Path, check: Callable[[], None] | None = None, opener: Opener | None = None) -> str:
    """The file's sha256. ``check`` (a caller's deadline, which raises) is called before each chunk is read; by default nothing is."""
    digest = hashlib.sha256()
    for chunk in _chunks(path, check, opener):
        digest.update(chunk)
    return digest.hexdigest()


def sha256_and_zero_pages(path: Path, check: Callable[[], None] | None = None, opener: Opener | None = None) -> tuple[str, int]:
    """The file's sha256 and the number of its 4096-byte pages whose bytes are all zero, from one read.

    A last page shorter than 4096 bytes counts when it is all zero; an empty file has none. Only the file's end can leave a
    chunk short of a whole number of pages, because a read of a regular file returns full chunks until then.
    """
    digest = hashlib.sha256()
    zero_pages = 0
    for chunk in _chunks(path, check, opener):
        digest.update(chunk)
        if chunk.count(0) == len(chunk):
            zero_pages += -(-len(chunk) // ZERO_PAGE_SIZE)
            continue
        for start in range(0, len(chunk), ZERO_PAGE_SIZE):
            page = chunk[start : start + ZERO_PAGE_SIZE]
            zero_pages += page == _ZERO_PAGE[: len(page)]
    return digest.hexdigest(), zero_pages


class UnreadableInputError(ValueError):
    """A path the hash could not read, with the path and the reason the OS gave kept apart from the message.

    The message is what the CLI prints (``E_INPUT_UNREADABLE``). A caller that answers in another form, such as the MCP
    evidence tools, reads ``path`` and ``reason`` instead of taking the message apart.
    """

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"E_INPUT_UNREADABLE: cannot read {path}: {reason}")
        self.path = path
        self.reason = reason


def unreadable(path: Path, exc: OSError) -> UnreadableInputError:
    """The ``E_INPUT_UNREADABLE`` rejection of a path the hash could not read: the path and the reason the OS gave.

    The failure to read says nothing of what the evidence holds, so it is not a hash mismatch
    (docs/design/03「保存済みアーティファクトの完全性再検証」, ADR-0109).
    """
    return UnreadableInputError(path, str(exc.strerror or exc))


def read_checked[T](path: Path, read: Callable[[], T]) -> T:
    """Run ``read`` (a read or a listing of ``path``) and turn an ``OSError`` into ``E_INPUT_UNREADABLE``, a full disk or a host out of memory excepted.

    Neither is a property of the evidence (ADR-0089, ADR-0186), so both pass on as they are.
    """
    try:
        return read()
    except OSError as exc:
        if is_disk_full(exc) or is_out_of_memory(exc):
            raise
        raise unreadable(path, exc) from exc


def path_exists(path: Path) -> bool:
    """Whether ``path`` exists, where a path that cannot be examined at all is ``E_INPUT_UNREADABLE``, not absent.

    ``Path.exists`` is not the same on every Python: some versions answer ``False`` for an I/O error or a parent
    that cannot be searched, which would read as "not found", and others raise it raw. Only a name that is not
    there (or not a directory on the way) is absent.
    """

    def examine() -> bool:
        try:
            path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return False
        return True

    return read_checked(path, examine)


def _kind(child: Path) -> EntryKind:
    return "file" if child.is_file() else "dir" if child.is_dir() else "other"


def _ticked[T](items: Iterable[T], check: Callable[[], None] | None) -> Iterator[T]:
    """``items``, calling ``check`` before each (a no-op by default)."""
    for item in items:
        if check:
            check()
        yield item


def _strict_children(root: Path, check: Callable[[], None] | None = None) -> list[tuple[str, os.DirEntry[str]]]:
    """Every entry under ``root`` as ``(path relative to root with "/", directory entry)``, from a walk that stops at the first
    directory it cannot open or finish reading.

    ``os.scandir`` hands its entries out lazily, so a read that fails part-way (an I/O error) surfaces while the
    entries are iterated, not when the directory is opened. Each directory is therefore read to the end inside the
    boundary that turns the failure into ``E_INPUT_UNREADABLE``, which also names the directory it was reading.
    Directories reached through a link are listed as entries and not entered, as ``Path.rglob`` does.

    Paths are strings and each entry keeps what the listing told of it: a ``Path`` per entry made most of the time of a walk of
    tens of thousands of files (the relative name is joined here, as ``Path.relative_to(root).as_posix()`` spells it).
    """
    children: list[tuple[str, os.DirEntry[str]]] = []
    pending = [(os.fspath(root), "")]
    while pending:
        directory, prefix = pending.pop()

        def read_directory(directory: str = directory, prefix: str = prefix) -> None:
            with os.scandir(directory) as entries:
                for entry in _ticked(entries, check):
                    children.append((prefix + entry.name, entry))
                    if entry.is_dir(follow_symlinks=False):
                        pending.append((entry.path, f"{prefix}{entry.name}/"))

        read_checked(Path(directory), read_directory)
    return children


def _entry_kind(entry: os.DirEntry[str]) -> EntryKind:
    """What :func:`_kind` says of the entry's path (links are followed), from what the listing already knows where it can.

    When the entry cannot be asked, the path is asked as before, so the answer and the failure are the ones ``Path`` gives.
    """
    try:
        return "file" if entry.is_file() else "dir" if entry.is_dir() else "other"
    except OSError:
        return read_checked(Path(entry.path), partial(_kind, Path(entry.path)))


def list_tree(root: Path, *, strict: bool = False, check: Callable[[], None] | None = None) -> list[tuple[str, EntryKind]]:
    """Every entry under ``root`` as ``(relative path, kind)``, in the order the hash is defined over; no bytes are read.

    ``Path.rglob`` skips a directory it cannot list and treats an entry it cannot stat as neither file nor directory,
    so a walk that leaves them out is quietly a different set of entries. ``strict`` is the walk the hash is made from:
    ``root`` and every directory under it has to list to the end, and every entry has to stat, or the walk is rejected
    with ``E_INPUT_UNREADABLE``. The default keeps the lenient walk the MCP evidence reads compare tables with (chapter 12).
    """

    def key(item: Path) -> str:
        return item.relative_to(root).as_posix()

    if not strict:
        return [(child.relative_to(root).as_posix(), _kind(child)) for child in sorted(_ticked(root.rglob("*"), check), key=key)]
    children = _strict_children(root, check)
    children.sort(key=itemgetter(0))  # the names are unique, so this is the order of ``relative_to(root).as_posix()``
    entries: list[tuple[str, EntryKind]] = []
    for relative, entry in _ticked(children, check):
        read_checked(Path(entry.path), partial(entry.stat, follow_symlinks=False))
        entries.append((relative, _entry_kind(entry)))
    return entries


def _is_link(path: Path) -> bool:
    """A symbolic link or, on Windows, a junction (``is_symlink`` does not report junctions)."""
    return path.is_symlink() or path.is_junction()


def contains_link(root: Path, check: Callable[[], None] | None = None) -> bool:
    """Whether the artifact is reached or built through a link: ``root``, any directory on the way to it, or any
    entry under it. No bytes are read.

    The way is read from the path as written, component by component: every prefix of it, ``..`` included, is
    asked whether it is a link. Nothing is resolved or collapsed first, because ``realpath`` compared with ``abspath``
    cannot see a link that a ``..`` leads straight back out of (``case/bridge/../input``), and a prefix such as
    ``case/bridge`` is a link however the rest is spelled. A relative path is only anchored at the working directory.
    A link above the case directory (a linked cases directory) therefore sends every artifact to whole verification:
    slower, never weaker.
    """
    top = root if root.is_absolute() else Path.cwd() / root
    return any(_is_link(path) for path in (top, *top.parents)) or _link_below(os.fspath(top), check)


def _link_below(top: str, check: Callable[[], None] | None) -> bool:
    """Whether an entry under ``top`` is a link; directories are not entered through a link, and one that cannot be listed is passed over (as ``rglob`` does)."""
    pending = [top]
    while pending:
        with contextlib.suppress(OSError), os.scandir(pending.pop()) as entries:
            for entry in _ticked(entries, check):
                if entry.is_symlink() or entry.is_junction():
                    return True
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
    return False


def _hash_and_zero_pages(path: Path, check: Callable[[], None] | None, *, count: bool, opener: Opener | None) -> tuple[str, int]:
    """The file's sha256 and, when ``count`` is set, its zero pages (otherwise 0), from one read."""
    how = () if opener is None else (opener,)
    return sha256_and_zero_pages(path, check, *how) if count else (sha256_of_file(path, check, *how), 0)


def _large_file_stamp(path: Path) -> FileStamp | None:
    """The stamp of ``path`` when it is a file that can be reused from at all (large, regular, not a link, on eligible storage)."""
    return stamp_of(path)


def _verified_after(path: Path, before: FileStamp | None) -> Verified | None:
    """``before`` as a verification, if the file's stamp is the same now that its whole hash has been read (it did not change under the read)."""
    if before is None or stamp_of(path) != before:
        return None
    return Verified(utc_text(datetime.now(UTC)), before)


def link_reuse_warning(files: Iterable[Path]) -> str | None:
    """``W_VERIFY_REUSE_BLOCKED_BY_LINK`` for the first of ``files`` that a link alone keeps from being reused, else ``None`` (ADR-0259).

    A notice only: a listing or a file that cannot be asked gives no warning, and never fails the operation that asked.
    """
    try:
        for file in files:
            if reuse_blocked_by_link(file):
                return (
                    f"W_VERIFY_REUSE_BLOCKED_BY_LINK: {file} is reached through a link (real path: {os.path.realpath(file)}), "
                    "so its verification is never reused and it is read whole every time; "
                    "register the same set of input files where no link leads to any of them"
                )
    except (OSError, ValueError):
        return None
    return None


def artifact_files(path: Path) -> Iterator[Path]:
    """The files of a registered input that is not a disk image: ``path`` itself, or every file the hash of the directory covers.

    Listed as they are asked for, so a listing that fails is met by the caller that consumes it.
    """
    if not path.is_dir():
        yield path
        return
    yield from (path / relative for relative, kind in list_tree(path) if kind == "file")


def scan_tree(  # noqa: PLR0913 -- the walk's switches; every one is optional and a caller sets the one it needs
    root: Path,
    *,
    strict: bool = True,
    check: Callable[[], None] | None = None,
    zero_pages: dict[str, int] | None = None,
    reuse: Callable[[str, Path], TreeEntry | None] | None = None,
    stamped: bool = False,
    opener: Opener | None = None,
) -> list[TreeEntry]:
    """Every entry under ``root`` with each file hashed: the walk the whole-artifact hash is computed from.

    A path that cannot be read is rejected with ``E_INPUT_UNREADABLE`` rather than left out of the hash
    (``strict``, see :func:`list_tree`); ``strict=False`` is for the callers that keep the lenient walk. ``check`` is called
    for each entry and before each chunk of a file read (see :func:`list_tree`). A ``zero_pages`` dict is filled, from the same read
    that hashes each file, with the file's count of all-zero 4096-byte pages under its relative path.

    ``reuse`` is asked, before a file is read, for the entry of an earlier verification that still stands for it (ADR-0249); the entry is
    taken as it is and the file is not read. With ``stamped``, a file that is read and is large enough has the stamp of its file system
    fields recorded as ``verified`` when they are the same before and after the read.
    """
    entries: list[TreeEntry] = []
    for relative, kind in list_tree(root, strict=strict, check=check):
        if kind == "file":
            path = root / relative
            taken = reuse(relative, path) if reuse is not None else None
            if taken is not None:
                entries.append(taken)
                continue
            before = _large_file_stamp(path) if stamped else None
            read = partial(_hash_and_zero_pages, path, check, count=zero_pages is not None, opener=opener)
            if strict:
                digest, pages = read_checked(path, read)
                size = read_checked(path, path.stat).st_size
            else:
                (digest, pages), size = read(), path.stat().st_size
            if zero_pages is not None:
                zero_pages[relative] = pages
            entries.append(TreeEntry(relative, kind, digest, size, _verified_after(path, before)))
        else:
            entries.append(TreeEntry(relative, kind))
    return entries


def tree_sha256(entries: list[TreeEntry]) -> str:
    """The hash ``case.yaml`` records for a directory artifact, from its entries (which must be in path order)."""
    digest = hashlib.sha256()
    digest.update(b"DIR\0")
    for entry in entries:
        digest.update(entry.path.encode("utf-8"))
        if entry.kind == "file":
            digest.update(b"\0FILE\0")
            digest.update((entry.sha256 or "").encode("ascii"))
        elif entry.kind == "dir":
            digest.update(b"\0DIR\0")
    return digest.hexdigest()


def image_sha256(entries: list[TreeEntry]) -> str:
    """The hash ``case.yaml`` records for a ``disk_image`` of several files, from its entries (which must be in path order; ADR-0248).

    The image's files are named as :func:`atoami.core.image_files.entry_key` names them. A single file's hash is that
    file's own sha256 and is not made here.
    """
    digest = hashlib.sha256()
    digest.update(b"IMG\0")
    for entry in entries:
        digest.update(entry.path.encode("utf-8"))
        digest.update(b"\0FILE\0")
        digest.update((entry.sha256 or "").encode("ascii"))
    return digest.hexdigest()


def _folded(entries: list[TreeEntry], fold: TableFold) -> str | None:
    """What ``entries`` fold into under ``fold``: the hash ``case.yaml`` records. A single file is its own hash, and only one entry is a single file."""
    if fold == "file":
        return entries[0].sha256 if len(entries) == 1 and entries[0].kind == "file" else None
    return image_sha256(entries) if fold == "image" else tree_sha256(entries)


# --- the table ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntegrityTable:
    artifact_sha256: str
    entries: list[TreeEntry]
    fold: TableFold = "tree"

    @property
    def files(self) -> dict[str, str]:
        return {entry.path: entry.sha256 or "" for entry in self.entries if entry.kind == "file"}

    def reuse(self) -> Callable[[str, Path], TreeEntry | None]:
        """What :func:`scan_tree` and :func:`hash_entry` ask: this table's entry for a file, when its recorded verification still stands for it (ADR-0249).

        The table must be one the caller found to add up to the recorded hash (:func:`load_trusted_table`). The age is taken at each decision,
        not once for the verification: an earlier file can take long enough to read that a later one has grown too old by the time it is used.
        """
        by_path = {entry.path: entry for entry in self.entries if entry.kind == "file"}

        def lookup(relative: str, path: Path) -> TreeEntry | None:
            entry = by_path.get(relative)
            return entry if entry is not None and stands_for_a_hash(entry.verified, path, now=datetime.now(UTC)) else None

        return lookup

    def adds_up(self) -> bool:
        """Whether the entries fold to the table's own artifact hash (no bytes are read)."""
        paths = [entry.path for entry in self.entries]
        try:
            return paths == sorted(paths) and _folded(self.entries, self.fold) == self.artifact_sha256
        except UnicodeError:
            # A path that cannot be encoded (a lone surrogate in the JSON) is not a path the fold was ever made from.
            return False


def hash_entry(
    key: str,
    path: Path,
    *,
    check: Callable[[], None] | None = None,
    reuse: Callable[[str, Path], TreeEntry | None] | None = None,
    stamped: bool = False,
) -> TreeEntry:
    """The entry of one file named ``key``: taken from an earlier verification that still stands (``reuse``), else hashed (``E_INPUT_UNREADABLE`` if it cannot be read).

    With ``stamped``, a file that is read and is large enough carries its stamp as ``verified`` when that stamp is the same before and after the read.
    """
    taken = reuse(key, path) if reuse is not None else None
    if taken is not None:
        return taken
    before = _large_file_stamp(path) if stamped else None
    digest = read_checked(path, partial(sha256_of_file, path, check))
    size = read_checked(path, path.stat).st_size
    return TreeEntry(key, "file", digest, size, _verified_after(path, before))


def integrity_table_path(case_dir: Path, host_id: str, artifact_id: str) -> Path:
    return case_dir / INTEGRITY_DIR / host_id / f"{artifact_id}.json"


def _inside_case(case_dir: Path, path: Path) -> bool:
    """Whether ``path`` is below the case with no link on the way, so ``integrity/`` cannot send a table elsewhere (ADR-0305)."""
    try:
        return find_link(case_dir, path) is None
    except (ValueError, OSError):
        return False


def _verified_json(verified: Verified) -> dict[str, Any]:
    stamp = verified.stamp
    return {
        "at": verified.at,
        "size": stamp.size,
        "mtime_ns": stamp.mtime_ns,
        "ctime_ns": stamp.ctime_ns,
        "ino": stamp.ino,
        "dev": stamp.dev,
        "fs": stamp.fs,
    }


def _verified_from_json(value: Any) -> Verified | None:  # noqa: ANN401 -- a value read from a file anyone can edit
    """The recorded verification of an entry, or ``None`` when it is absent or not of the expected shape (no reuse, never a failure)."""
    if not isinstance(value, dict) or not isinstance(value.get("at"), str) or not isinstance(value.get("fs"), str):
        return None
    numbers = [value.get(name) for name in ("size", "mtime_ns", "ctime_ns", "ino", "dev")]
    ints = [number for number in numbers if isinstance(number, int) and not isinstance(number, bool)]
    if len(ints) != len(numbers):
        return None
    size, mtime_ns, ctime_ns, ino, dev = ints
    return Verified(value["at"], FileStamp(size, mtime_ns, ctime_ns, ino, dev, value["fs"]))


def _payload(artifact_sha256: str, entries: list[TreeEntry], fold: TableFold) -> dict[str, Any]:
    return {
        "schema_version": TABLE_SCHEMA_VERSION,
        "artifact_sha256": artifact_sha256,
        **({"fold": fold} if fold != "tree" else {}),
        "entries": [
            {
                "path": entry.path,
                "kind": entry.kind,
                **({"sha256": entry.sha256, "size": entry.size} if entry.kind == "file" else {}),
                **({"verified": _verified_json(entry.verified)} if entry.verified is not None else {}),
            }
            for entry in entries
        ],
    }


def _lock_path(case_dir: Path) -> Path:
    """The one lock every mutation of the case's integrity tables is serialized by (ADR-0253): a file of the integrity directory that is never unlinked."""
    return case_dir / INTEGRITY_DIR / LOCK_NAME


@contextlib.contextmanager
def _tables_locked(case_dir: Path, *, wait: bool = True, create: bool = True) -> Iterator[bool]:
    """Hold the case's integrity lock for the block; ``False`` (nothing held, so nothing is to be written) when it could not be taken.

    Taken by whoever writes, changes or removes a table, and held only for that: a load, a change and a replace, never a read of the
    evidence. Without it a refresh that had loaded a table could replace one that was deleted, replaced or invalidated since. ``wait=False``
    is for the refresh, which is optional: a lock held by another is a refresh skipped, not a wait past the caller's deadline, and a lock file that is no longer the one at the path (the case was deleted and made again while the refresh was between opening and locking it) is not held. The lock file
    is confined to the case like the tables are (one outside it, or a link, is not used) and is never removed, so that every process that
    opens it holds the same file; it is made once (``create``) by a writer, and a refresh that finds no integrity directory writes nothing.
    """
    lock = _lock_path(case_dir)
    if not _inside_case(case_dir, lock):
        yield False
        return
    stack = contextlib.ExitStack()
    try:
        if create:
            lock.parent.mkdir(parents=True, exist_ok=True)
        if wait:
            stack.enter_context(file_lock.exclusive(lock))
            held = True
        else:
            held = stack.enter_context(file_lock.try_hold_exclusive_current(lock))
    except FileNotFoundError:
        yield False
        return
    with stack:
        yield held


@contextlib.contextmanager
def hold_integrity_lock(case_dir: Path) -> Iterator[None]:
    """Hold the case's integrity lock for the block, for an operation that takes the case's directory away (``delete-case``, ADR-0253).

    A refresh that has passed its checks writes through the case's path without holding the case lock; the lock makes the withdrawal wait for
    that write, and a refresh that tries the lock afterwards finds the file is no longer the path's. Nothing is held when the case has no
    integrity directory. Not taken on Windows, where a directory holding an open file cannot be renamed; a refresh never runs there, since a
    verification cannot be reused on Windows (ADR-0249) and so is not recorded either.
    """
    if sys.platform == "win32":
        yield
        return
    with _tables_locked(case_dir, create=False):
        yield


def _log_write_failure(host_id: str, artifact_id: str, exc: OSError) -> None:
    if is_disk_full(exc):
        # A full disk is the outcome 11.1節「容量不足の表示」already tells the investigator about; the
        # traceback would only bury that answer (docs/design/11-entrypoints.md).
        logger.warning("could not write the integrity table of %s/%s: %s", host_id, artifact_id, exc)
    else:
        logger.warning("could not write the integrity table of %s/%s", host_id, artifact_id, exc_info=exc)


def write_integrity_table(  # noqa: PLR0913 -- the case coordinates and the table, as every caller has them
    case_dir: Path, host_id: str, artifact_id: str, artifact_sha256: str, entries: list[TreeEntry], *, fold: TableFold = "tree"
) -> None:
    """Write the table for an artifact whose whole hash was just measured equal to the recorded one; best effort.

    Failing to write is not a failure of the check that got here: the artifact verified, and a missing table only
    means the next read hashes the whole artifact.
    """
    payload = _payload(artifact_sha256, entries, fold)
    path = integrity_table_path(case_dir, host_id, artifact_id)
    if not _inside_case(case_dir, path):
        logger.warning("not writing the integrity table of %s/%s: it resolves outside the case", host_id, artifact_id)
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _tables_locked(case_dir) as held:
            if not held:
                logger.warning("not writing the integrity table of %s/%s: its lock cannot be used", host_id, artifact_id)
                return
            atomic_write_json(path, payload)
    except OSError as exc:
        _log_write_failure(host_id, artifact_id, exc)


def record_integrity_table(  # noqa: PLR0913 -- the case coordinates and the table, as every caller has them
    case_dir: Path, host_id: str, artifact_id: str, recorded_sha256: str, entries: list[TreeEntry], *, fold: TableFold = "tree"
) -> bool:
    """The one rule that makes a table: write it when the walk's whole hash equals the recorded one (ADR-0041).

    Returns whether the walk matched. A table is never written from a walk that does not match: a directory that
    changed after it was recorded must not get a table that describes it as it now is.
    """
    matched = _folded(entries, fold) == recorded_sha256
    if matched:
        write_integrity_table(case_dir, host_id, artifact_id, recorded_sha256, entries, fold=fold)
    return matched


def _well_formed(entry: TreeEntry) -> bool:
    """Whether an entry has the shape the fold assumes: a path string, a known kind, and a file's hash as a SHA-256 hex digest."""
    if not isinstance(entry.path, str) or entry.kind not in {"file", "dir", "other"}:
        return False
    if entry.kind != "file":
        return entry.sha256 is None
    return isinstance(entry.sha256, str) and _SHA256_HEX.fullmatch(entry.sha256) is not None and isinstance(entry.size, int)


def load_integrity_table(case_dir: Path, host_id: str, artifact_id: str) -> IntegrityTable | None:
    """The artifact's table, or ``None`` when there is none or it cannot be read as one.

    A table is a file anyone can edit, so every value the fold will use is checked here; a table that does not
    have the expected shape is no table, and the caller verifies the whole artifact.
    """
    path = integrity_table_path(case_dir, host_id, artifact_id)
    if not _inside_case(case_dir, path):
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["schema_version"] != TABLE_SCHEMA_VERSION:
            return None
        entries = [
            TreeEntry(item["path"], item["kind"], item.get("sha256"), item.get("size"), _verified_from_json(item.get("verified")))
            for item in data["entries"]
        ]
        artifact_sha256 = data["artifact_sha256"]
        if not isinstance(artifact_sha256, str) or not all(_well_formed(entry) for entry in entries):
            return None
        fold = data.get("fold", "tree")
        if fold not in {"tree", "image", "file"}:
            return None
        return IntegrityTable(artifact_sha256=artifact_sha256, entries=entries, fold=fold)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def load_trusted_table(case_dir: Path, host_id: str, artifact_id: str, recorded_sha256: str, folds: frozenset[TableFold]) -> IntegrityTable | None:
    """The artifact's table when it is one of ``folds`` and its entries add up to ``recorded_sha256`` (no byte is read), else ``None``."""
    table = load_integrity_table(case_dir, host_id, artifact_id)
    if table is None or table.fold not in folds or table.artifact_sha256 != recorded_sha256 or not table.adds_up():
        return None
    return table


def drop_verifications(case_dir: Path, host_id: str, artifact_id: str) -> None:
    """Keep the artifact's table but forget what it recorded as verified, so nothing in it stands for a hash any more (ADR-0249).

    Called when a verification fails: the entries stay, since they are what names the file that changed in the next one. A missing
    or unreadable table is left as it is. The load and the replace are one step under the case's integrity lock.
    """
    path = integrity_table_path(case_dir, host_id, artifact_id)
    if not _inside_case(case_dir, path):
        return
    try:
        with _tables_locked(case_dir, create=False) as held:
            table = load_integrity_table(case_dir, host_id, artifact_id) if held else None
            if table is None or all(entry.verified is None for entry in table.entries):
                return
            entries = [TreeEntry(entry.path, entry.kind, entry.sha256, entry.size) for entry in table.entries]
            atomic_write_json(path, _payload(table.artifact_sha256, entries, table.fold), make_parents=False)
    except OSError as exc:
        _log_write_failure(host_id, artifact_id, exc)


def refresh_verification(  # noqa: PLR0913 -- the case coordinates, the file and what was measured about it
    case_dir: Path,
    host_id: str,
    artifact_id: str,
    *,
    recorded_sha256: str,
    key: str,
    path: Path,
    before: FileStamp | None,
    actual: str,
    still_registered: Callable[[], bool],
) -> bool:
    """Record that ``path``, named ``key`` in the artifact's table, was just read whole and matched: its ``verified`` is made from now (ADR-0253).

    For a read that recomputed a large file's whole hash, found it equal to the table's entry for the file, and saw the file's stamp
    unchanged around the read (``before`` is the stamp taken before the read; ``None`` when the file cannot be reused from at all). The
    integrity lock is only tried: held by another, the refresh is skipped. Under it the table is loaded again and must still be a trusted
    one of the recorded hash with the file's entry equal to the measured hash, and ``still_registered`` (the caller reads ``case.yaml``
    again) must still say the artifact is registered with that hash; otherwise nothing is written. So an artifact that was deleted,
    re-registered or invalidated during the read is not given a table back. Nothing but that entry's ``verified`` changes. A mismatch, a
    partial read and a failed read never reach this function. Returns whether a refresh was made (the write is best effort).
    """
    verified = _verified_after(path, before)
    if verified is None:
        return False
    table_path = integrity_table_path(case_dir, host_id, artifact_id)
    if not _inside_case(case_dir, table_path):
        return False
    try:
        with _tables_locked(case_dir, wait=False, create=False) as held:
            table = load_trusted_table(case_dir, host_id, artifact_id, recorded_sha256, frozenset({"tree", "file"})) if held else None
            if table is None or not still_registered():
                return False
            if not any(entry.kind == "file" and entry.path == key and entry.sha256 == actual for entry in table.entries):
                return False
            entries = [
                TreeEntry(e.path, e.kind, e.sha256, e.size, verified if e.path == key and e.kind == "file" else e.verified) for e in table.entries
            ]
            atomic_write_json(table_path, _payload(recorded_sha256, entries, table.fold), make_parents=False)
    except OSError as exc:
        _log_write_failure(host_id, artifact_id, exc)
        return False
    return True


def delete_integrity_table(case_dir: Path, host_id: str, artifact_id: str) -> None:
    """Remove the artifact's table (its artifact is going away or being replaced); a missing table is fine.

    Done under the case's integrity lock, so a refresh that loaded the table cannot put it back. The lock file is never removed (a file that
    is unlinked while another process has it open or is about to open it stops being the one lock, and Windows cannot delete a locked file).
    """
    path = integrity_table_path(case_dir, host_id, artifact_id)
    if not _inside_case(case_dir, path):
        return
    try:
        with _tables_locked(case_dir, create=False) as held:
            if held:
                path.unlink(missing_ok=True)
                with contextlib.suppress(OSError):
                    path.parent.rmdir()
    except OSError:
        logger.warning("could not remove the integrity table of %s/%s", host_id, artifact_id, exc_info=True)


def delete_host_integrity_tables(case_dir: Path, host_id: str) -> None:
    """Remove every table of a host, under the case's integrity lock so that a refresh in flight finishes first and finds them gone."""
    host_dir = case_dir / INTEGRITY_DIR / host_id
    if host_dir.is_dir() and _inside_case(case_dir, host_dir):
        with _tables_locked(case_dir, create=False) as held:
            if held:
                for table in host_dir.glob("*.json"):
                    if _inside_case(case_dir, table):
                        table.unlink(missing_ok=True)
                with contextlib.suppress(OSError):
                    host_dir.rmdir()
