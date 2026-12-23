# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``usn_journal`` without an external tool: the flag vocabularies, the row both runners share, and ``UsnJournalRunner``.

The design gives both runners of the capability the same row rules (docs/design/10-normalized-schema.md 10.6):
``UsnJournalRunner`` reads the collected ``$J`` and ``LogFileUsnRunner`` supplements it with the records that
only ``$LogFile`` holds. They build their rows here so they cannot spell a flag, derive an ``action``, or resolve
a path differently (ADR-0064).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from atoami.runners.base import BaseRunner
from atoami.runners.common import name_bits
from atoami.runners.disk.ntfs_files import find_ntfs_file, optional_file_missing_warning, require_ntfs_dir
from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso, filetime_to_unix_ms
from atoami.runners.disk.usn_record import UsnRangeRecord, iter_journal_records_and_ranges
from atoami.runners.disk.usn_rewind import SOURCE_UNRESOLVED, build_directory_map
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.base import RunContext
    from atoami.runners.disk.usn_record import UsnRecord
    from atoami.runners.disk.usn_rewind import DirectoryMap

W_USN_PARENT_PATH_UNRESOLVED = "W_USN_PARENT_PATH_UNRESOLVED"

#: ``USN_REASON_*`` with the prefix dropped (docs/design/10.6「USNレコードのフラグの語彙」).
REASON_NAMES = {
    0x1: "DataOverwrite",
    0x2: "DataExtend",
    0x4: "DataTruncation",
    0x10: "NamedDataOverwrite",
    0x20: "NamedDataExtend",
    0x40: "NamedDataTruncation",
    0x100: "FileCreate",
    0x200: "FileDelete",
    0x400: "EaChange",
    0x800: "SecurityChange",
    0x1000: "RenameOldName",
    0x2000: "RenameNewName",
    0x4000: "IndexableChange",
    0x8000: "BasicInfoChange",
    0x10000: "HardLinkChange",
    0x20000: "CompressionChange",
    0x40000: "EncryptionChange",
    0x80000: "ObjectIdChange",
    0x100000: "ReparsePointChange",
    0x200000: "StreamChange",
    0x400000: "TransactedChange",
    0x800000: "IntegrityChange",
    0x1000000: "DesiredStorageClassChange",
    0x80000000: "Close",
}
#: ``FILE_ATTRIBUTE_*`` with the prefix dropped. 0x40000 is both ``EA`` and ``RECALL_ON_OPEN``; the design uses ``RecallOnOpen``.
ATTRIBUTE_NAMES = {
    0x1: "ReadOnly",
    0x2: "Hidden",
    0x4: "System",
    0x10: "Directory",
    0x20: "Archive",
    0x40: "Device",
    0x80: "Normal",
    0x100: "Temporary",
    0x200: "SparseFile",
    0x400: "ReparsePoint",
    0x800: "Compressed",
    0x1000: "Offline",
    0x2000: "NotContentIndexed",
    0x4000: "Encrypted",
    0x8000: "IntegrityStream",
    0x10000: "Virtual",
    0x20000: "NoScrubData",
    0x40000: "RecallOnOpen",
    0x80000: "Pinned",
    0x100000: "Unpinned",
    0x400000: "RecallOnDataAccess",
    0x20000000: "StrictlySequential",
}
#: ``USN_SOURCE_*`` with the prefix dropped.
SOURCE_INFO_NAMES = {
    0x1: "DataManagement",
    0x2: "AuxiliaryData",
    0x4: "ReplicationManagement",
    0x8: "ClientReplicationManagement",
}

# USN reason name -> action, highest precedence first. One record accumulates several
# reasons; DELETE wins because "created then deleted" collapses into one record and the
# terminal state is what the investigation cares about (docs/design/10.6「actionの導出」).
_USN_ACTION_PRECEDENCE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("DELETE", ("FileDelete",)),
    ("RENAME", ("RenameOldName", "RenameNewName")),
    ("CREATE", ("FileCreate",)),
    ("MODIFY", ("DataOverwrite", "DataExtend", "DataTruncation", "NamedDataOverwrite", "NamedDataExtend", "NamedDataTruncation")),
    (
        "CHANGE",
        (
            "BasicInfoChange",
            "SecurityChange",
            "EaChange",
            "ReparsePointChange",
            "StreamChange",
            "ObjectIdChange",
            "IndexableChange",
            "CompressionChange",
            "EncryptionChange",
            "HardLinkChange",
        ),
    ),
)


def reason_text(value: int) -> str | None:
    return name_bits(value, REASON_NAMES, 8)


def attribute_text(value: int) -> str | None:
    return name_bits(value, ATTRIBUTE_NAMES, 8)


def source_info_text(value: int) -> str | None:
    return name_bits(value, SOURCE_INFO_NAMES, 8)


def usn_action(update_reasons: str | None) -> str | None:
    """Map the reason names of ``update_reasons`` onto the shared ``action`` vocabulary.

    Bits the table has no name for are written as hex by :func:`reason_text` and simply never
    match a member, which is what the design prescribes for them (10.6「actionの導出」).
    """
    if not update_reasons:
        return None
    flags = {flag.strip() for flag in update_reasons.split("|") if flag.strip()}
    for action, members in _USN_ACTION_PRECEDENCE:
        if flags.intersection(members):
            return action
    return None


def extension_of(name: str) -> str | None:
    """The extension without its dot: ``Path.GetExtension``'s less the dot (``.bashrc`` gives ``bashrc``, ``a.`` none; ADR-0239)."""
    index = name.rfind(".")
    return name[index + 1 :] if 0 <= index < len(name) - 1 else None


def usn_row(
    record: UsnRecord | UsnRangeRecord,
    *,
    common: dict[str, object],
    directory_map: DirectoryMap | None,
    details: dict[str, object],
) -> dict[str, object]:
    """Build one ``usn_journal`` row from a USN record; the rules both runners share (10.6).

    ``common`` carries the ``_host_id`` / ``_artifact_id`` / ``_source`` columns and ``details``
    the per-runner provenance (``offset`` or ``lsn``); ``source_info`` is added to the row's
    details when the record carries any. ``unresolved_path`` is always null: no tool writes a
    placeholder path for these rows.
    """
    if record.source_info:
        details = details | {"source_info": source_info_text(record.source_info)}
    if isinstance(record, UsnRangeRecord):
        return _range_row(record, common=common, details=details)
    reasons = reason_text(record.reason)
    timestamp = filetime_to_iso(record.timestamp)
    resolved = None if directory_map is None else directory_map.resolve_with_source(record.parent_entry, record.parent_sequence, record.name)
    path, path_source = (None, SOURCE_UNRESOLVED) if resolved is None else resolved
    return {
        **common,
        "action": usn_action(reasons),
        "timestamp": timestamp,
        "timestamp_unix_ms": None if timestamp is None else filetime_to_unix_ms(record.timestamp),
        "usn": record.usn,
        "name": record.name,
        "extension": extension_of(record.name),
        "path": path,
        "path_source": path_source,
        "unresolved_path": None,
        "mft_entry": record.entry,
        "sequence": record.sequence,
        "parent_mft_entry": record.parent_entry,
        "parent_sequence": record.parent_sequence,
        "update_reasons": reasons,
        "file_attributes": attribute_text(record.file_attributes),
        "is_dir": int(record.is_directory),
        "security_id": record.security_id,
        "details": json.dumps(details, separators=(",", ":")),
    }


def _range_row(record: UsnRangeRecord, *, common: dict[str, object], details: dict[str, object]) -> dict[str, object]:
    """A V4 row: the columns V4 has no field for stay null (10.6「V4のレコード」).

    Without a name there is no path, and ``action`` is left to the V2 record after the V4 run,
    which has the same reasons, so the change is counted once.
    """
    details = details | {
        "extents": [{"offset": offset, "length": length} for offset, length in record.extents],
        "remaining_extents": record.remaining_extents,
    }
    return {
        **common,
        "action": None,
        "timestamp": None,
        "timestamp_unix_ms": None,
        "usn": record.usn,
        "name": None,
        "extension": None,
        "path": None,
        "path_source": None,
        "unresolved_path": None,
        "mft_entry": record.entry,
        "sequence": record.sequence,
        "parent_mft_entry": record.parent_entry,
        "parent_sequence": record.parent_sequence,
        "update_reasons": reason_text(record.reason),
        "file_attributes": None,
        "is_dir": None,
        "security_id": None,
        "details": json.dumps(details, separators=(",", ":")),
    }


class UsnJournalRunner(BaseRunner):
    """Reads the collected ``$J`` in-process into ``usn_journal`` records (ADR-0064)."""

    supported_artifact_types = (ArtifactType.NTFS_METADATA_DIR,)
    merge_operation = "usn_journal merge"
    #: 2: V4 range records as rows (ADR-0065).
    #: 3: ``extension`` without its dot (ADR-0239).
    runner_version = 3

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path  # no external tool parses $J any more

        require_ntfs_dir(artifact_path)
        journal_path = find_ntfs_file(artifact_path, "$J")
        if journal_path is None:
            # The runner declares no raw/ directory, so there is nothing to leave behind for
            # the completion marker; the artifact simply completes with no rows.
            context.warnings.append(optional_file_missing_warning("$J", artifact_path))
            return self._merge_and_export(context=context, incoming=[])

        mft_path = find_ntfs_file(artifact_path, "$MFT")
        if mft_path is None:
            context.warnings.append(f"{W_USN_PARENT_PATH_UNRESOLVED}: $MFT absent, usn_journal.path will be null")
        directory_map = None if mft_path is None else build_directory_map(mft_path, journal_path)

        common: dict[str, object] = {
            "_host_id": context.host_id,
            "_artifact_id": context.artifact_id,
            "_source": self.source_name,
        }
        rows: Iterator[dict[str, object]] = (
            usn_row(record, common=common, directory_map=directory_map, details={"offset": record.offset})
            for record in iter_journal_records_and_ranges(journal_path)
        )
        return self._merge_and_export(context=context, incoming=rows)
