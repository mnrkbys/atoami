# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Runners that read ``$LogFile`` in-process (ADR-0052)."""

from __future__ import annotations

from contextlib import ExitStack
from typing import TYPE_CHECKING

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.disk.boot_sector import read_boot_sector
from atoami.runners.disk.mft_reader import MftSequenceReader, mft_record_size
from atoami.runners.disk.ntfs_files import find_ntfs_file, optional_file_missing_warning, require_ntfs_dir
from atoami.runners.disk.ntfs_logfile.events import EventBuilder
from atoami.runners.disk.ntfs_logfile.lfs import LogFile
from atoami.runners.disk.ntfs_logfile.records import collect_log_facts, iter_logged_records, iter_record_rows
from atoami.runners.disk.ntfs_logfile.usn import logged_usn_records, usn_rows
from atoami.runners.disk.usn_record import iter_journal_records_and_ranges
from atoami.runners.disk.usn_rewind import build_directory_map
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.disk.boot_sector import VolumeGeometry
    from atoami.runners.disk.usn_rewind import DirectoryMap

W_LOGFILE_PAGES_UNREADABLE = "W_LOGFILE_PAGES_UNREADABLE"


class LogFileRecordsRunner(BaseRunner):
    """Runner for the ``logfile_records`` capability: one row per ``$LogFile`` log record."""

    supported_artifact_types = (ArtifactType.NTFS_METADATA_DIR,)
    merge_operation = "logfile_records merge"
    #: 2: a record continuing on a ring page that is still the previous lap's is read from its fast/tail page copy.
    runner_version = 2

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: $LogFile is read directly (docs/design/10-normalized-schema.md 10.6).
        del tool_path
        require_ntfs_dir(artifact_path)
        logfile_path = find_ntfs_file(artifact_path, "$LogFile")
        if logfile_path is None:
            context.warnings.append(optional_file_missing_warning("$LogFile", artifact_path))
            return self._merge_and_export(context=context, incoming=[])

        # $Boot gives the cluster geometry and $MFT the sequence number of entries the log never
        # allocates or releases. Neither is required; what cannot be resolved is recorded as such.
        geometry = read_boot_sector(artifact_path)
        if geometry is None:
            context.warnings.append(optional_file_missing_warning("$Boot", artifact_path))
        mft_path = find_ntfs_file(artifact_path, "$MFT")
        if mft_path is None:
            context.warnings.append(optional_file_missing_warning("$MFT", artifact_path))

        common: dict[str, object] = {
            "_host_id": context.host_id,
            "_artifact_id": context.artifact_id,
            "_source": self.source_name,
            "action": None,
        }
        with ExitStack() as stack:
            log = stack.enter_context(LogFile(logfile_path))
            mft = None if mft_path is None or geometry is None else stack.enter_context(MftSequenceReader(mft_path, geometry.mft_entry_size))
            rows = iter_record_rows(log, geometry=geometry, mft=mft, common=common)
            result = self._merge_and_export(context=context, incoming=rows)
            warning = _unreadable_warning(log)
            if warning is not None:
                context.warnings.append(warning)
        return result


def _unreadable_warning(log: LogFile) -> str | None:
    problems = []
    if log.unreadable_pages:
        problems.append(f"{len(log.unreadable_pages)} page(s) of $LogFile could not be read")
    if log.dropped_records:
        problems.append(
            f"{log.dropped_records} record(s) were skipped because the pages they continue on, for example since overwritten, could not be read"
        )
    return f"{W_LOGFILE_PAGES_UNREADABLE}: {'; '.join(problems)}" if problems else None


class LogFileEventsRunner(BaseRunner):
    """Runner for the ``logfile_transactions`` capability: file-operation events assembled from the log (ADR-0052).

    The log, the ``$Boot`` geometry, the ``$MFT`` (sequence numbers, FILE record images, the live directory tree)
    and the ``$J`` (the USN times, and deleted directories for the path map) are all read here; no other
    capability's output is used.
    """

    supported_artifact_types = (ArtifactType.NTFS_METADATA_DIR,)
    merge_operation = "logfile_events merge"
    #: 2: ``SECURITY_CHANGE`` events and the security ID columns (ADR-0061).
    #: 3: truncation, stream, hard link and attribute events (ADR-0062).
    #: 4: writes to an extension record belong to the base file (ADR-0063).
    #: 5: a file is named by the name its next removal takes away.
    #: 6: a record continuing on a stale ring page is read from its fast/tail page copy.
    runner_version = 6

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path
        require_ntfs_dir(artifact_path)
        logfile_path = find_ntfs_file(artifact_path, "$LogFile")
        if logfile_path is None:
            context.warnings.append(optional_file_missing_warning("$LogFile", artifact_path))
            return self._merge_and_export(context=context, incoming=[])

        geometry = read_boot_sector(artifact_path)
        if geometry is None:
            context.warnings.append(optional_file_missing_warning("$Boot", artifact_path))
        mft_path = find_ntfs_file(artifact_path, "$MFT")
        if mft_path is None:
            context.warnings.append(optional_file_missing_warning("$MFT", artifact_path))
        journal_path = find_ntfs_file(artifact_path, "$J")
        directory_map = None if mft_path is None else build_directory_map(mft_path, journal_path)

        common: dict[str, object] = {
            "_host_id": context.host_id,
            "_artifact_id": context.artifact_id,
            "_source": self.source_name,
        }
        with ExitStack() as stack:
            log = stack.enter_context(LogFile(logfile_path))
            record_size = geometry.mft_entry_size if geometry is not None else (mft_record_size(mft_path) if mft_path is not None else None)
            mft = None if mft_path is None or record_size is None else stack.enter_context(MftSequenceReader(mft_path, record_size))
            result = self._merge_and_export(context=context, incoming=self._events(log, geometry, mft, directory_map, common))
            warning = _unreadable_warning(log)
            if warning is not None:
                context.warnings.append(warning)
        return result

    @staticmethod
    def _events(
        log: LogFile, geometry: VolumeGeometry | None, mft: MftSequenceReader | None, directory_map: DirectoryMap | None, common: dict[str, object]
    ) -> Iterator[dict[str, object]]:
        facts = collect_log_facts(log, geometry, mft)
        builder = EventBuilder(facts=facts, mft=mft, directory_map=directory_map, common=common)
        for logged in iter_logged_records(log, geometry=geometry, mft=mft, common={}, facts=facts):
            yield from builder.add(logged)
        yield from builder.finish()


class LogFileUsnRunner(BaseRunner):
    """Runner for the ``usn_journal`` capability: the USN records that ``$LogFile`` holds and the collected ``$J`` does not (ADR-0052)."""

    supported_artifact_types = (ArtifactType.NTFS_METADATA_DIR,)
    merge_operation = "logfile_usn merge"
    #: 2: ``security_id`` from the logged record (ADR-0061).
    #: 3: the reason and attribute names of ADR-0064.
    #: 4: V4 range records as rows (ADR-0065).
    #: 5: a record continuing on a stale ring page is read from its fast/tail page copy.
    #: 6: ``extension`` without its dot (ADR-0239).
    runner_version = 6

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path
        require_ntfs_dir(artifact_path)
        logfile_path = find_ntfs_file(artifact_path, "$LogFile")
        if logfile_path is None:
            context.warnings.append(optional_file_missing_warning("$LogFile", artifact_path))
            return self._merge_and_export(context=context, incoming=[])

        mft_path = find_ntfs_file(artifact_path, "$MFT")
        if mft_path is None:
            context.warnings.append(optional_file_missing_warning("$MFT", artifact_path))
        journal_path = find_ntfs_file(artifact_path, "$J")
        directory_map = None if mft_path is None else build_directory_map(mft_path, journal_path)

        common: dict[str, object] = {
            "_host_id": context.host_id,
            "_artifact_id": context.artifact_id,
            "_source": self.source_name,
        }
        with LogFile(logfile_path) as log:
            logged = logged_usn_records(log, collect_log_facts(log, read_boot_sector(artifact_path)))
            in_journal = () if journal_path is None else (record.usn for record in iter_journal_records_and_ranges(journal_path))
            rows = usn_rows(logged, in_journal, directory_map=directory_map, common=common)
            result = self._merge_and_export(context=context, incoming=rows)
            warning = _unreadable_warning(log)
            if warning is not None:
                context.warnings.append(warning)
        return result
