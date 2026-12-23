# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Path reconstruction for MFT entries whose parent directory no longer exists.

MFTECmd resolves ``ParentPath`` against the ``$MFT`` as collected, so a file whose
parent directory was deleted (and whose MFT entry was reused) gets a placeholder
instead of a path. Walking ``$UsnJrnl:$J`` backwards recovers those directories: a
directory's own journal record carries its name and parent, and it appears *after*
the records of the files it contained, so the newest-first walk knows the directory
name by the time it reaches its children.

The technique is CyberCX's NTFS UsnJrnl Rewind
(https://cybercx.com.au/blog/ntfs-usnjrnl-rewind/, implementation MIT-licensed at
https://github.com/CyberCX-DFIR/usnjrnl_rewind). Only the algorithm is used here;
that tool consumes MFTECmd CSV while this project works from its JSON output
(docs/design/10-normalized-schema.md 10.6).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

from atoami.runners.common import safe_int
from atoami.runners.disk.mft_reader import mft_record_size, read_directories
from atoami.runners.disk.usn_record import iter_journal_records

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from atoami.runners.disk.mft_reader import LiveDirectory

# MFTECmd writes ".\PathUnknown\Directory with ID 0x0002A89C-00000031" when it cannot
# walk up to the volume root.
PATH_UNKNOWN_MARKER = "PathUnknown"

ROOT_PATH = "\\"
ROOT_REFERENCE = (5, 5)

#: ``path_source`` values (docs/design/10-normalized-schema.md 10.6).
SOURCE_MFT = "mft"
SOURCE_USN_REWIND = "usn_rewind"
SOURCE_UNRESOLVED = "unresolved"
SOURCE_BODYFILE = "bodyfile"

#: ``(mft entry, sequence)`` of a directory.
DirectoryRef = tuple[int | None, int | None]


class JournalDirectory(NamedTuple):
    """A journal record of a directory, which is all the reverse walk keeps of a journal."""

    usn: int
    entry: int | None
    sequence: int | None
    parent_entry: int | None
    parent_sequence: int | None
    name: str


def is_placeholder(parent_path: object) -> bool:
    """Return whether MFTECmd emitted its unresolved-parent placeholder."""
    return PATH_UNKNOWN_MARKER in str(parent_path or "")


def join_path(parent: str, name: str) -> str:
    """Join a resolved parent directory with a child name."""
    if not name:
        return parent
    return f"{parent.rstrip(ROOT_PATH)}{ROOT_PATH}{name}"


def normalize_parent(parent_path: object) -> str:
    """Turn MFTECmd's ``.``-rooted ``ParentPath`` into a volume-rooted path."""
    parent = str(parent_path or "").strip()
    return parent.removeprefix(".") or ROOT_PATH


class DirectoryMap:
    """``(mft entry, sequence)`` -> full path, for every directory we can name.

    Built in two phases -- seed from the live ``$MFT`` tree, then learn deleted
    directories from the journal -- and only queried once complete. Resolving while
    walking would miss any record encountered before its parent is learned (measured:
    8 of 39,628 on the reference sample).
    """

    def __init__(self) -> None:
        self._paths: dict[DirectoryRef, str] = {ROOT_REFERENCE: ROOT_PATH}
        #: Directories of a ``$MFT`` read by ``seed_from_tree`` whose parent was not known yet; the journal may supply it.
        self._pending: dict[DirectoryRef, tuple[DirectoryRef, str]] = {}
        #: Directories whose path needed the journal (learned from it, or reached only through one learned from it).
        self._rewound: set[DirectoryRef] = set()

    def __len__(self) -> int:
        return len(self._paths)

    def seed_from_mft(self, rows: Iterable[dict[str, Any]]) -> None:
        """Register every directory the collected ``$MFT`` still holds."""
        for row in rows:
            # An ADS on a directory shares the base record's (entry, sequence), so
            # keeping it would overwrite the real directory with "Windows:CM_..."
            # (measured: 13 wrong paths on the reference sample).
            if row.get("IsDirectory") and not row.get("IsAds") and not is_placeholder(row.get("ParentPath")):
                reference = (safe_int(row.get("EntryNumber")), safe_int(row.get("SequenceNumber")))
                if reference == ROOT_REFERENCE:
                    # The root's own row is named "." and would overwrite "\\" with "\\.".
                    continue
                self._paths[reference] = join_path(normalize_parent(row.get("ParentPath")), str(row.get("FileName") or ""))

    def seed_from_tree(self, directories: Iterable[LiveDirectory]) -> int:
        """Register the directories of a ``$MFT`` read by this project, and return how many got a path.

        MFTECmd hands over each directory with its path already walked, so ``seed_from_mft``
        takes paths. Here only the name and the parent reference are known, and the path is
        built by walking up through the parents. A parent counts only if its sequence number is the
        one the child recorded: a reused entry is another directory. A released directory is
        registered under the sequence number it had before the release. Directories whose chain
        does not reach the root (a parent that is gone) get no path, as in ``seed_from_mft``.
        """
        # A released record already carries the next sequence number (the release bumps it), while the
        # records that named the directory as their parent carry the one it had.
        nodes: dict[DirectoryRef, tuple[DirectoryRef, str]] = {
            (directory.entry, directory.sequence if directory.in_use else max(directory.sequence - 1, 0)): (
                (directory.parent_entry, directory.parent_sequence),
                directory.name,
            )
            for directory in directories
        }
        added, self._pending = self._resolve_nodes(nodes)
        return added

    def _resolve_nodes(
        self, nodes: dict[DirectoryRef, tuple[DirectoryRef, str]], *, rewound: bool = False
    ) -> tuple[int, dict[DirectoryRef, tuple[DirectoryRef, str]]]:
        """Give a path to every node whose parent chain reaches a known directory; return the count and the nodes left."""
        failed: set[DirectoryRef] = set()
        added = 0
        for start in nodes:
            if start in self._paths or start in failed:
                continue
            chain: list[DirectoryRef] = []
            current: DirectoryRef | None = start
            while current is not None and current not in self._paths and current not in failed and current in nodes and current not in chain:
                chain.append(current)
                current = nodes[current][0]
            path = self._paths.get(current) if current is not None else None
            if path is None:
                failed.update(chain)
                continue
            for reference in reversed(chain):
                path = join_path(path, nodes[reference][1])
                self._paths[reference] = path
                if rewound:
                    self._rewound.add(reference)
                added += 1
        return added, {reference: node for reference, node in nodes.items() if reference not in self._paths}

    def learn_from_journal(self, directory_records: list[JournalDirectory]) -> int:
        """Add directories the live ``$MFT`` no longer holds; return how many were added.

        ``directory_records`` are the journal's ``Directory`` records as
        ``(usn, entry, sequence, parent entry, parent sequence, name)``.
        """
        directory_records.sort(key=lambda record: record[0])
        learned = self._learn_pass(directory_records)
        # Directories the $MFT holds whose parent only the journal can name (the parent was deleted and its
        # entry reused) join the map now, and may in turn be the parent of journal records: repeat until nothing moves.
        while self._pending:
            connected, self._pending = self._resolve_nodes(self._pending, rewound=True)
            if not connected:
                break
            learned += self._learn_pass(directory_records)
        return learned

    def _learn_pass(self, sorted_records: list[JournalDirectory]) -> int:
        """One newest-first sweep: each directory whose parent is known is added."""
        learned = 0
        for _usn, entry, sequence, parent_entry, parent_sequence, name in reversed(sorted_records):
            reference = (entry, sequence)
            parent = self._paths.get((parent_entry, parent_sequence))
            if parent is not None and reference not in self._paths:
                self._paths[reference] = join_path(parent, name)
                self._rewound.add(reference)
                learned += 1
        return learned

    def resolve_with_source(self, parent_entry: int | None, parent_sequence: int | None, name: str) -> tuple[str, str] | None:
        """Like ``resolve``, also saying where the parent's path came from: ``mft`` or ``usn_rewind``."""
        path = self.resolve(parent_entry, parent_sequence, name)
        if path is None:
            return None
        return path, SOURCE_USN_REWIND if (parent_entry, parent_sequence) in self._rewound else SOURCE_MFT

    def resolve(self, parent_entry: int | None, parent_sequence: int | None, name: str) -> str | None:
        """Return the full path of ``name`` under the given parent, or None."""
        parent = self._paths.get((parent_entry, parent_sequence))
        return None if parent is None else join_path(parent, name)


def collect_journal_directories(rows: Iterable[dict[str, Any]]) -> list[JournalDirectory]:
    """Extract the journal records the rewind needs, discarding the rest.

    Only ``Directory`` records feed the map, and they are 2% of a journal (measured:
    7,431 of 371,277), so the reverse pass holds a small fraction of the input.
    """
    return [
        JournalDirectory(
            safe_int(row.get("UpdateSequenceNumber")) or 0,
            safe_int(row.get("EntryNumber")),
            safe_int(row.get("SequenceNumber")),
            safe_int(row.get("ParentEntryNumber")),
            safe_int(row.get("ParentSequenceNumber")),
            str(row.get("Name") or ""),
        )
        for row in rows
        if "Directory" in str(row.get("FileAttributes") or "")
    ]


def read_journal_directories(journal_path: Path) -> list[JournalDirectory]:
    """The journal's directory records, read from a collected ``$J`` directly.

    A superset of what ``collect_journal_directories`` keeps from an MFTECmd dump: the bit
    test also learns records whose ``FileAttributes`` MFTECmd rendered as a bare number (ADR-0064).
    """
    return [
        JournalDirectory(record.usn, record.entry, record.sequence, record.parent_entry, record.parent_sequence, record.name)
        for record in iter_journal_records(journal_path)
        if record.is_directory
    ]


def build_directory_map(mft_path: Path, journal_path: Path | None) -> DirectoryMap | None:
    """Build the path map from a collected ``$MFT`` and, when there is one, its ``$J``, without MFTECmd.

    None when ``mft_path`` is not a ``$MFT`` (its first record must describe itself).
    """
    record_size = mft_record_size(mft_path)
    if record_size is None:
        return None
    directory_map = DirectoryMap()
    directory_map.seed_from_tree(read_directories(mft_path, record_size).directories)
    if journal_path is not None:
        directory_map.learn_from_journal(read_journal_directories(journal_path))
    return directory_map


def resolved_path_fields(
    *,
    parent_path: object,
    name: object,
    parent_entry: int | None,
    parent_sequence: int | None,
    directory_map: DirectoryMap | None,
) -> tuple[str | None, str, str | None]:
    """Return ``(path, path_source, unresolved_path)`` for one record.

    MFTECmd's own resolution wins when it produced one: it was verified to agree with
    the rewind on every row where both had an answer (331,649 rows, 0 disagreements),
    and it needs no journal.
    """
    filename = str(name or "").strip()
    if not str(parent_path or "").strip():
        # No -m, so MFTECmd resolved nothing at all.
        return None, SOURCE_UNRESOLVED, None

    if not is_placeholder(parent_path):
        return join_path(normalize_parent(parent_path), filename), SOURCE_MFT, None

    unresolved_path = join_path(normalize_parent(parent_path), filename)
    if directory_map is not None:
        rewound = directory_map.resolve(parent_entry, parent_sequence, filename)
        if rewound is not None:
            return rewound, SOURCE_USN_REWIND, unresolved_path
    return None, SOURCE_UNRESOLVED, unresolved_path
