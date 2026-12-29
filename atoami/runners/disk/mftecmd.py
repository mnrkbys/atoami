# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MFTECmd-backed runners for the NTFS metadata capabilities.

One class per tool invocation shape (docs/design/05-configuration.md):

* :class:`MFTECmdRunner`       -- ``-f $MFT``  -> ``mft_entries`` / ``file_timeline``

The runner reads an ``ntfs_metadata_dir`` artifact and picks its member file out of it. The rewind map that resolves
``path`` is seeded from the tool's ``$MFT`` dump and completed by the collected ``$J``, which the runner reads itself;
no tool is run against ``$J`` (ADR-0064).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import TYPE_CHECKING, Any, ClassVar

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.common import (
    _normalize_to_iso_z,
    _to_unix_ms,
    collect_present,
    iter_json_objects_from_file,
    newest_file,
    safe_int,
)
from atoami.runners.disk.ntfs_files import find_ntfs_file, optional_file_missing_warning, require_ntfs_dir
from atoami.runners.disk.usn_rewind import DirectoryMap, read_journal_directories, resolved_path_fields
from atoami.runners.regional_format import EZ_TOOLS_DATETIME_ARGS
from atoami.runners.source_files import PATH_FLAGS, SourceFiles, path_alternatives
from atoami.runners.tool_exec import require_tool, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

# MFTECmd names its outputs "<timestamp>_MFTECmd_<input>_Output.<ext>" and writes one
# file per input it parsed. --jsonf/--csvf must NOT be used to pin those names: with
# `-f $J -m $MFT` the tool emits both a $J and a $MFT file, and forcing a single name
# makes the two streams interleave into one torn file (verified against MFTECmd
# 2026.5.0). The outputs are located by their suffix instead; raw/ is cleared before
# every run (docs/design/11), so the match is unambiguous.
MFT_JSON_GLOB = "*_MFTECmd_$MFT_Output.json"

#: ``ParseErrors``: what MFTECmd could not parse in a record whose row it still wrote (ADR-0291).
_MFT_DETAIL_KEYS = ("LoggedUtilStream", "ParseErrors")

#: Recorded when MFTECmd says it could not parse parts of ``$MFT``. A record it lost this way can have no row at all, and
#: the count is only on standard output (docs/design/14, the MFTECmd runner warning code).
W_RECORD_PROBLEM = "W_MFTECMD_RECORD_PROBLEM"

# $SI timestamp -> (time_kind, action). The four MACB values are attributes of
# one MFT entry in mft_entries and separate events in file_timeline (docs/design/10.6).
_SI_TIMELINE_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("Created0x10", "crtime", "CREATE"),
    ("LastModified0x10", "mtime", "MODIFY"),
    ("LastRecordChange0x10", "ctime", "CHANGE"),
    ("LastAccess0x10", "atime", "ACCESS"),
)

# $FN timestamp -> (time_kind, action, the $SI field it is compared against).
# These are the timestomping cross-check: $FN is not writable through the Win32 API,
# so it survives when $SI has been backdated (docs/design/10.6).
_FN_TIMELINE_FIELDS: tuple[tuple[str, str, str, str], ...] = (
    ("Created0x30", "fn_crtime", "CREATE", "Created0x10"),
    ("LastModified0x30", "fn_mtime", "MODIFY", "LastModified0x10"),
    ("LastRecordChange0x30", "fn_ctime", "CHANGE", "LastRecordChange0x10"),
    ("LastAccess0x30", "fn_atime", "ACCESS", "LastAccess0x10"),
)


def _naming_the_file(rows: Iterator[dict[str, Any]], mft_path: Path) -> Iterator[dict[str, Any]]:
    """``rows`` with ``SourceFile`` set to ``mft_path`` on a row that has none."""
    for row in rows:
        if not row.get("SourceFile"):
            row["SourceFile"] = str(mft_path)
        yield row


def _record_problems(output: str, mft_path: Path) -> list[str]:
    """MFTECmd's two counts of what it could not parse, one ``reason=… count=…`` each.

    Only a line that starts with the path MFTECmd was given is read, so no name from the evidence can write one
    (ADR-0242). The count is written with digit grouping.
    """
    line = re.compile(
        rf"^(?:{path_alternatives([str(mft_path)])}): (?P<count>\d[\d,]*) "
        r"(?:(?P<damaged>FILE record\(s\) have damaged attributes)|problem\(s\) with (?P<what>[^\r\n]*?) were found and skipped)",
        PATH_FLAGS,
    )
    counts: Counter[str] = Counter()
    for match in line.finditer(output):
        reason = "damaged_attributes" if match["damaged"] else f"skipped {match['what']}"
        counts[reason] += int(match["count"].replace(",", ""))
    return [f"reason={reason} count={count}" for reason, count in sorted(counts.items())]


def _as_bool_int(value: object) -> int:
    return 1 if value else 0


def _timeline_record(base: Mapping[str, object], timestamp: str, time_kind: str, action: str) -> dict[str, object]:
    """Complete a ``file_timeline`` record from the per-entry fields in ``base``."""
    return {
        **base,
        "action": action,
        "timestamp": timestamp,
        "timestamp_unix_ms": _to_unix_ms(timestamp),
        "time_kind": time_kind,
    }


class _NtfsMetadataRunner(BaseRunner):
    """Shared plumbing for the runners reading an ``ntfs_metadata_dir``."""

    supported_artifact_types = (ArtifactType.NTFS_METADATA_DIR,)

    #: Member file this runner parses, as a key of ``NTFS_FILE_ALIASES``.
    primary_role: ClassVar[str]
    #: Directory under ``raw/`` the dispatch table declares for this runner (the scheduler clears it before a run
    #: and records it in ``_meta.json``).
    raw_tool_name: ClassVar[str]

    @staticmethod
    def _resolve_output(raw_dir: Path, pattern: str) -> Path:
        """Return the MFTECmd output matching ``pattern`` inside ``raw_dir``."""
        resolved = newest_file(raw_dir.glob(pattern))
        if resolved is None:
            msg = f"E_TOOL_OUTPUT_MISSING: mftecmd wrote no file matching {pattern} in {raw_dir}"
            raise RuntimeError(msg)
        return resolved

    def _resolve_primary(self, context: RunContext, artifact_path: Path) -> Path | None:
        """Return this runner's input file, or None after recording the warning.

        Only ``$MFT`` is mandatory in the artifact; a missing optional member means the
        collection did not include it, which completes with zero records rather than
        failing (docs/design/03 3.1.1). The raw directory is still left behind, empty: the
        completion marker lists it, and a marker naming a path that was never made would
        make every differential run run the task again (docs/design/07「完了マーカーの検証」).
        """
        require_ntfs_dir(artifact_path)
        primary = find_ntfs_file(artifact_path, self.primary_role)
        if primary is None:
            self.raw_dir(context, self.raw_tool_name)
            context.warnings.append(optional_file_missing_warning(self.primary_role, artifact_path))
        return primary


class MFTECmdRunner(_NtfsMetadataRunner):
    """Parses ``$MFT`` into ``mft_entries`` (entity view) or ``file_timeline`` (event view)."""

    primary_role = "$MFT"
    raw_tool_name = "mftecmd"
    merge_operation = "mftecmd merge"

    #: 2: the rewind map learns its directories from the collected ``$J`` (ADR-0064). The bit
    #: test also learns a directory whose ``FileAttributes`` MFTECmd rendered as a bare number
    #: (a bit outside its vocabulary, e.g. ``Directory|Pinned``), which the JSON-based learner
    #: discarded, so an orphan child under such a directory resolves where it did not before.
    #: 4: MFTECmd is always run with ``--at``, ``source_file`` and ``row_index`` are columns, and ``file_timeline`` is keyed on
    #: them with ``time_kind`` in place of ``timestamp_type`` (ADR-0139).
    #: 5: ``mft_entries`` gains ``resident_data_decoded`` from MFTECmd 2026.11's ``ResidentDataDecoded`` (ADR-0194). The
    #: runner version covers both capabilities, so ``file_timeline`` is rerun too although its rows do not change.
    #: 6: ``mft_entries.extension`` without its dot (ADR-0239); ``file_timeline`` is rerun again for nothing.
    tool_version_args = ("--version",)
    #: 7: ``details.ParseErrors``, and the counts MFTECmd only prints become warnings (ADR-0291).
    runner_version = 7

    def run_mftecmd(self, *, context: RunContext, tool_path: Path, mft_path: Path) -> Path:
        """Execute MFTECmd against ``$MFT`` and return the JSON output path."""
        require_tool(tool_path, "mftecmd")
        raw_dir = self.raw_dir(context, "mftecmd")

        options = context.runner_config.mftecmd if context.runner_config is not None else None
        # --at is always given: without it MFTECmd writes only the 0x30 times that differ from the 0x10 ones, and a null fn_*
        # would mean both "no 0x30 time" and "same as 0x10" (docs/design/10.6, ADR-0139).
        command = [str(tool_path), "-f", str(mft_path), "--json", str(raw_dir), *EZ_TOOLS_DATETIME_ARGS, "--at"]
        if options is not None:
            if options.recover_slack:
                command.append("--rs")
            if options.dos_names:
                command.append("--sn")

        completed = run_tool(command, tool_name="mftecmd", keep_line_ends=True)
        context.warnings.extend(
            f"{W_RECORD_PROBLEM}: capability={context.capability} source={self.source_name} {problem}"
            for problem in _record_problems(completed.stdout or "", mft_path)
        )
        return self._resolve_output(raw_dir, MFT_JSON_GLOB)

    def build_mft_entry_records(
        self,
        rows: Iterator[dict[str, Any]],
        context: RunContext,
        directory_map: DirectoryMap | None = None,
    ) -> Iterator[dict[str, object]]:
        """Yield one ``mft_entries`` record per MFTECmd row."""
        for source in rows:
            parent_entry = safe_int(source.get("ParentEntryNumber"))
            parent_sequence = safe_int(source.get("ParentSequenceNumber"))
            path, path_source, unresolved_path = resolved_path_fields(
                parent_path=source.get("ParentPath"),
                name=source.get("FileName"),
                parent_entry=parent_entry,
                parent_sequence=parent_sequence,
                directory_map=directory_map,
            )
            yield {
                "_host_id": context.host_id,
                "_artifact_id": context.artifact_id,
                "_source": self.source_name,
                "action": None,
                "mft_entry": safe_int(source.get("EntryNumber")),
                "sequence": safe_int(source.get("SequenceNumber")),
                "parent_mft_entry": parent_entry,
                "parent_sequence": parent_sequence,
                "file_name": str(source.get("FileName") or ""),
                "path": path,
                "path_source": path_source,
                "unresolved_path": unresolved_path,
                "extension": str(source.get("Extension") or "").removeprefix(".") or None,  # without its dot (ADR-0239)
                "size": safe_int(source.get("FileSize")),
                "is_dir": _as_bool_int(source.get("IsDirectory")),
                "is_deleted": _as_bool_int(not source.get("InUse")),
                "is_ads": _as_bool_int(source.get("IsAds")),
                "has_ads": _as_bool_int(source.get("HasAds")),
                "created": _normalize_to_iso_z(source.get("Created0x10")),
                "modified": _normalize_to_iso_z(source.get("LastModified0x10")),
                "accessed": _normalize_to_iso_z(source.get("LastAccess0x10")),
                "mft_modified": _normalize_to_iso_z(source.get("LastRecordChange0x10")),
                "fn_created": _normalize_to_iso_z(source.get("Created0x30")),
                "fn_modified": _normalize_to_iso_z(source.get("LastModified0x30")),
                "fn_accessed": _normalize_to_iso_z(source.get("LastAccess0x30")),
                "fn_mft_modified": _normalize_to_iso_z(source.get("LastRecordChange0x30")),
                "timestomped": _as_bool_int(source.get("Timestomped")),
                "usec_zeros": _as_bool_int(source.get("uSecZeros")),
                "copied": _as_bool_int(source.get("Copied")),
                "security_id": safe_int(source.get("SecurityId")),
                "usn": safe_int(source.get("UpdateSequenceNumber")),
                "logfile_sequence_number": safe_int(source.get("LogfileSequenceNumber")),
                "reference_count": safe_int(source.get("ReferenceCount")),
                "name_type": safe_int(source.get("NameType")),
                "fn_attribute_id": safe_int(source.get("FnAttributeId")),
                "other_attribute_id": safe_int(source.get("OtherAttributeId")),
                "si_flags": safe_int(source.get("SiFlags")),
                "reparse_target": str(source.get("ReparseTarget") or "") or None,
                "object_id": str(source.get("ObjectIdFileDroid") or "") or None,
                "zone_id_contents": str(source.get("ZoneIdContents") or "") or None,
                "resident_data_decoded": str(source.get("ResidentDataDecoded") or "") or None,
                "source_file": str(source.get("SourceFile") or ""),
                "details": json.dumps(collect_present(source, _MFT_DETAIL_KEYS), ensure_ascii=False, separators=(",", ":")),
            }

    def build_file_timeline_records(
        self,
        rows: Iterator[dict[str, Any]],
        context: RunContext,
        directory_map: DirectoryMap | None = None,
    ) -> Iterator[dict[str, object]]:
        """Yield one ``file_timeline`` record per populated timestamp.

        Both $SI and $FN are expanded. A $FN event is emitted only where it differs
        from its $SI counterpart: an identical pair is one event observed twice, not
        two events, and skipping it keeps the row count independent of ``--at``
        (docs/design/10.6). ``row_index`` is the position of the MFTECmd output row the times come from, counted
        whether or not the row has any (ADR-0139).
        """
        for row_index, source in enumerate(rows):
            entry = safe_int(source.get("EntryNumber"))
            sequence = safe_int(source.get("SequenceNumber"))
            path, path_source, unresolved_path = resolved_path_fields(
                parent_path=source.get("ParentPath"),
                name=source.get("FileName"),
                parent_entry=safe_int(source.get("ParentEntryNumber")),
                parent_sequence=safe_int(source.get("ParentSequenceNumber")),
                directory_map=directory_map,
            )
            base = {
                "_host_id": context.host_id,
                "_artifact_id": context.artifact_id,
                "_source": self.source_name,
                "path": path,
                "path_source": path_source,
                "unresolved_path": unresolved_path,
                "size": safe_int(source.get("FileSize")),
                "is_dir": _as_bool_int(source.get("IsDirectory")),
                # inode keeps a deleted entry distinct from the live entry that reused
                # its path; without it those two collapse under the UNIQUE key.
                "inode": f"{entry}-{sequence}",
                "source_file": str(source.get("SourceFile") or ""),
                "row_index": row_index,
            }

            si_values = {field_name: _normalize_to_iso_z(source.get(field_name)) for field_name, _, _ in _SI_TIMELINE_FIELDS}
            for field_name, time_kind, action in _SI_TIMELINE_FIELDS:
                timestamp = si_values[field_name]
                if timestamp is not None:
                    yield _timeline_record(base, timestamp, time_kind, action)

            for field_name, time_kind, action, si_field in _FN_TIMELINE_FIELDS:
                timestamp = _normalize_to_iso_z(source.get(field_name))
                if timestamp is not None and timestamp != si_values[si_field]:
                    yield _timeline_record(base, timestamp, time_kind, action)

    def build_directory_map(self, *, artifact_path: Path, mft_json: Path) -> DirectoryMap | None:
        """Return the rewind map, or None when the artifact has no ``$J``.

        The journal directories are read from the collected ``$J`` in-process (ADR-0064): no
        tool is run against it, so there is no secondary output to clean up afterwards.
        """
        usn_path = find_ntfs_file(artifact_path, "$J")
        if usn_path is None:
            return None

        directory_map = DirectoryMap()
        directory_map.seed_from_mft(iter_json_objects_from_file(mft_json))
        directory_map.learn_from_journal(read_journal_directories(usn_path))
        return directory_map

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        mft_path = self._resolve_primary(context, artifact_path)
        if mft_path is None:
            return self._merge_and_export(context=context, incoming=[])

        output_path = self.run_mftecmd(context=context, tool_path=tool_path, mft_path=mft_path)
        directory_map = self.build_directory_map(artifact_path=artifact_path, mft_json=output_path)
        rows = iter_json_objects_from_file(output_path)
        builder = self.build_file_timeline_records if context.capability == "file_timeline" else self.build_mft_entry_records
        # Every row of the output comes from the one $MFT the tool was run on, so a row that does not name it is that file.
        source_files = SourceFiles(artifact_path)
        incoming = source_files.relocate(builder(_naming_the_file(rows, mft_path), context, directory_map))
        db_path = self._merge_and_export(context=context, incoming=incoming)
        if warning := source_files.warning(capability=context.capability, source=self.source_name):
            context.warnings.append(warning)
        return db_path
