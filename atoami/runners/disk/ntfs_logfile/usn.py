# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""USN records that ``$LogFile`` carries in its redo data, as ``usn_journal`` rows (docs/design/10-normalized-schema.md 10.6).

A USN record is written to ``$J`` and, with it, to the log as the redo data of an ``UpdateNonresidentValue`` (``0x08``).
The log keeps some that the collected ``$J`` has already lost, so the rows here are the records of the log that the
``$J`` does not have. The rows are built by ``usn_journal.usn_row``, the same row builder and vocabulary the ``$J``
reader uses (ADR-0064); the only difference is the provenance each row carries in ``details``: the ``lsn`` here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.runners.disk.ntfs_logfile.records import (
    AttributeTable,
    LogFacts,
    decode_update,
    usn_records_and_ranges_in,
)
from atoami.runners.disk.usn_journal import usn_row

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from atoami.runners.disk.ntfs_logfile.lfs import LogFile
    from atoami.runners.disk.usn_record import UsnRangeRecord, UsnRecord
    from atoami.runners.disk.usn_rewind import DirectoryMap

_OP_UPDATE_NONRESIDENT_VALUE = 0x08
_JOURNAL_STREAM = "$J"


def logged_usn_records(log: LogFile, facts: LogFacts) -> dict[int, tuple[int, UsnRecord | UsnRangeRecord]]:
    """The USN records written to ``$J`` according to the log, by USN, each with the LSN that wrote it (the largest when repeated).

    Only a write the Open Attribute Table names ``$J`` counts: other targets (an ``$I30`` index, say)
    can hold bytes shaped like a USN record that are not journal entries.
    """
    table = AttributeTable(facts.initial_attributes)
    found: dict[int, tuple[int, UsnRecord | UsnRangeRecord]] = {}
    for record in log.records():
        update = decode_update(record)
        if update is None:
            continue
        table.apply(update)
        if update.redo_operation != _OP_UPDATE_NONRESIDENT_VALUE:
            continue
        target = table.lookup(update.target_attribute)
        if target is None or target.name != _JOURNAL_STREAM:
            continue
        for usn in usn_records_and_ranges_in(update.redo):
            if usn.usn not in found or found[usn.usn][0] < record.lsn:
                found[usn.usn] = (record.lsn, usn)
    return found


def usn_rows(
    logged: dict[int, tuple[int, UsnRecord | UsnRangeRecord]],
    in_journal: Iterable[int],
    *,
    directory_map: DirectoryMap | None,
    common: dict[str, object],
) -> Iterator[dict[str, object]]:
    """``usn_journal`` rows for the logged records whose USN the collected ``$J`` does not hold, oldest USN first.

    ``in_journal`` holds the USNs of every record of the ``$J``, V4 included, so a logged V4 copy of a record the
    ``$J`` still has is left out like any other (ADR-0065).

    The row itself comes from :func:`~atoami.runners.disk.usn_journal.usn_row`, the builder the ``$J``
    reader uses, so both runners write the ``usn_journal`` columns with one vocabulary (ADR-0064); only ``details``
    differs, and here it holds the ``lsn`` that locates the record in ``$LogFile``.
    """
    present = set(in_journal)
    for usn in sorted(logged.keys() - present):
        lsn, record = logged[usn]
        yield usn_row(record, common=common, directory_map=directory_map, details={"lsn": lsn})
