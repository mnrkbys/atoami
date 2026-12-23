# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The hash of each staged tree, read once per run for every record that needs it (docs/design/15-disk-image-extraction.md「性能」).

An extraction records a tree's hash in the manifest, refreshes it after the merge, and records the hash of every file in the file
state and the integrity table. Each of those used to walk and read the staged tree on its own, so every byte was read up to three times.
A large file carried forward from the previous publication is not read at all while its recorded verification still stands (ADR-0255).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from atoami.core.file_stamp import stands_for_a_hash
from atoami.core.integrity import TreeEntry, scan_tree, tree_sha256

if TYPE_CHECKING:
    from pathlib import Path


class TreeHashes:
    """Walks and hashes a staged tree the first time it is asked for, and answers from that walk afterwards.

    Staging does not change between the first question and the publication, so the walk stays true for all of them. A file whose
    entry was handed to :meth:`trust` is taken from it, as it is, when its stamp in staging is the recorded one and the verification is
    less than a day old (:func:`stands_for_a_hash`, checked again when the walk reaches the file); every other file is read. A walk
    records, for a large file it read, the stamp its file system fields had around the read, which the integrity table keeps (ADR-0249).
    """

    def __init__(self) -> None:
        self._entries: dict[Path, list[TreeEntry]] = {}
        self._trusted: dict[Path, dict[str, TreeEntry]] = {}
        self._taken: list[TreeEntry] = []
        self._linked: dict[tuple[Path, str], tuple[int, int]] = {}

    def trust(self, base: Path, entries: dict[str, TreeEntry]) -> None:
        """Offer the entries (by path relative to ``base``) of files carried forward into the staged tree at ``base``."""
        self._trusted.setdefault(base, {}).update(entries)

    def mark_linked(self, published_base: Path, relative: str, linked: Path) -> None:
        """Note that the file at ``relative`` under the published tree ``published_base`` was linked into staging as ``linked``.

        What is noted is the file's device and inode: a staged name that is written again afterwards is a new file, which the mark must
        not cover.
        """
        info = linked.stat()
        self._linked[published_base, relative] = (info.st_dev, info.st_ino)

    def forget_link(self, published_base: Path, relative: str) -> None:
        """Drop the note for a staged name that this run wrote again: it holds a new file, even where the file system gave it the old inode number."""
        self._linked.pop((published_base, relative), None)

    def was_linked(self, published_base: Path, relative: str, now: Path) -> bool:
        """Whether the file at ``now`` is the very file that was linked into staging, so that publishing moved its ``ctime`` by removing the name it had."""
        try:
            info = now.stat()
        except OSError:
            return False
        return self._linked.get((published_base, relative)) == (info.st_dev, info.st_ino)

    def entries(self, base: Path) -> list[TreeEntry]:
        """Every entry under ``base`` with each file hashed or taken from a standing verification, in path order."""
        if base not in self._entries:
            offered = self._trusted.get(base, {})

            def lookup(relative: str, path: Path) -> TreeEntry | None:
                entry = offered.get(relative)
                if entry is None or not stands_for_a_hash(entry.verified, path, now=datetime.now(UTC)):
                    return None
                self._taken.append(entry)
                return entry

            self._entries[base] = scan_tree(base, reuse=lookup, stamped=True)
        return self._entries[base]

    def tree_sha256(self, base: Path) -> str:
        """The hash ``case.yaml`` records for the directory artifact at ``base``."""
        return tree_sha256(self.entries(base))

    def reuse_summary(self) -> dict[str, object] | None:
        """How many files, bytes and which oldest whole-file hash the answers above rest on without being read, or ``None`` when none."""
        if not self._taken:
            return None
        # Each file is asked for by every walk of its tree, but a tree is walked once; the files are distinct.
        oldest = min(entry.verified.at for entry in self._taken if entry.verified is not None)
        return {"files": len(self._taken), "bytes": sum(entry.size or 0 for entry in self._taken), "oldest_verified_at": oldest}
