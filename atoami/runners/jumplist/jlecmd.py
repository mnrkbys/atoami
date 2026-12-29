# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""JLECmd runner for jumplist_access capability."""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from typing import TYPE_CHECKING

from atoami.core.operation_control import OperationCanceledError
from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.common import _normalize_to_iso_z, collect_present, iter_csv_rows, newest_file, parse_hex_int, safe_int
from atoami.runners.ez_tools import PARTIAL_EXIT_CODES, console_log_written, console_logs, record_incomplete, tool_errors
from atoami.runners.regional_format import EZ_TOOLS_DATETIME_ARGS
from atoami.runners.source_files import SourceFiles
from atoami.runners.tool_exec import require_input_dir, require_tool, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path


CSVF_PREFIX = "jlecmd_output.csv"

#: Recorded when JLECmd reports an error on stdout: a jump list it could not read, or read
#: only in part, or output it could not write. Those rows are missing from the CSV, and without
#: this the task completed as if they had never existed (docs/design/14 14.2, the JLECmd runner warning codes).
W_TOOL_ERROR = "W_JLECMD_ERROR"

#: Recorded when the second run, with ``--withDir``, finds entries that are in the automatic destinations file but not in
#: its DestList. The count is of the rows added, not of a line the tool prints (ADR-0291).
W_ENTRY_NOT_IN_DESTLIST = "W_JLECMD_ENTRY_NOT_IN_DESTLIST"

#: What JLECmd writes in ``Notes`` of such a row.
_NOT_IN_DESTLIST_NOTE = "Found in Directory, not DestList"

#: Where the second run writes, below the runner's raw directory.
_WITH_DIR = "with_dir"

#: "Error opening <file>. Message: <message>" and "Error processing <file>. Message: ...".
_FILE_VERBS = (
    "opening",
    "processing",
)
#: What JLECmd says of a custom destinations file holding no entries. The file is well
#: formed and simply empty, as Windows leaves it, so no evidence is missing.
_EMPTY_CUSTOM_DESTINATIONS = "Empty custom destinations jump list"

#: How many distinct errors a run with no output at all quotes in its failure.
_QUOTED_ERRORS = 5

#: JLECmd writes the DestList entry number in hexadecimal, upper case and without a prefix (``7C`` is 124); the 174 single-digit
#: values of a real sample read the same in either base, and 1,307 of 1,481 matched JLECmd's JSON integer only as hexadecimal (ADR-0142).
_ENTRY_NUMBER = re.compile(r"(?:0[xX])?([0-9a-fA-F]+)")
_INT64_MAX = (1 << 63) - 1


def _entry_number(value: str | None) -> int | None:
    """The ``EntryNumber`` cell as an integer: hexadecimal, an optional ``0x`` allowed; null when empty, not hexadecimal or past 64 bits."""
    match = _ENTRY_NUMBER.fullmatch((value or "").strip())
    if match is None:
        return None
    number = int(match.group(1), 16)
    return number if number <= _INT64_MAX else None


#: JLECmd writes the pin state as text; anything else, an empty cell included, is not known (ADR-0134).
_PIN_STATUS = {"True": 1, "False": 0}

# JLECmd columns carried into `details` verbatim; anything absent or empty is dropped.
_JUMPLIST_DETAIL_KEYS = (
    "ExtraBlocksPresent",
    "FileAttributes",
    "HeaderFlags",
    "CommonPath",
    "Notes",
    "FileBirthDroid",
    "FileDroid",
    "VolumeBirthDroid",
    "VolumeDroid",
    # Attributes of the jump list file rather than of the entry.
    "DestListVersion",
    "LastUsedEntryNumber",
    "HasSps",
)

#: What the DestList writes when it recorded no MAC address at all.
_UNSET_MAC_ADDRESS = "00:00:00:00:00:00"


class JLECmdRunner(ChildTableRunner):
    """Runner for transforming JLECmd output into jumplist_access records."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.JUMPLIST_DIR,)
    merge_operation = "jlecmd merge"
    #: 5: ``entry_number`` is the hexadecimal ``EntryNumber`` as an integer (ADR-0142).
    #: 6: entries a second run with ``--withDir`` finds outside the DestList are added (ADR-0291).
    runner_version = 6

    @staticmethod
    def _resolve_csv_filenames(raw_dir: Path) -> tuple[Path | None, Path | None]:
        """Resolve paths to Automatic and Custom destination CSVs in raw_dir.

        When ``--csvf`` includes an extension (e.g. ``jlecmd_output.csv``), JLECmd
        replaces that extension with ``_{type}.csv``, producing files such as
        ``jlecmd_output_AutomaticDestinations.csv``.

        When ``--csvf`` omits the extension (e.g. ``jlecmd_output``), the output
        has no extension either (e.g. ``jlecmd_output_AutomaticDestinations``).

        This function tries the ``.csv`` variant first, then falls back to the
        extension-less form.
        """
        prefix_base = CSVF_PREFIX.rsplit(".", 1)[0]

        def _newest_for(destination_kind: str) -> Path | None:
            matches = list(raw_dir.glob(f"{prefix_base}_{destination_kind}.csv")) or list(raw_dir.glob(f"{prefix_base}_{destination_kind}"))
            return newest_file(matches)

        return _newest_for("AutomaticDestinations"), _newest_for("CustomDestinations")

    def run_from_jumplist_dir(self, context: RunContext, *, jlecmd_path: Path, jumplist_dir: Path) -> Path:
        """Run JLECmd on a directory of Jump List files and produce normalized output."""
        require_tool(jlecmd_path, "jlecmd")
        require_input_dir(jumplist_dir, "jumplist_dir")

        raw_dir = self.raw_dir(context, "jlecmd")

        logs_before = console_logs(raw_dir)
        completed = run_tool(
            [str(jlecmd_path), "-d", str(jumplist_dir), "--csv", str(raw_dir), "--csvf", CSVF_PREFIX, *EZ_TOOLS_DATETIME_ARGS],
            tool_name="jlecmd",
            accepted_exit_codes=PARTIAL_EXIT_CODES,
            keep_line_ends=True,
        )
        errors = tool_errors(
            f"{completed.stdout or ''}\n{completed.stderr or ''}",
            input_dir=jumplist_dir,
            file_verbs=_FILE_VERBS,
            ignored_messages={_EMPTY_CUSTOM_DESTINATIONS},
        )
        context.warnings.extend(f"{W_TOOL_ERROR}: capability={context.capability} source={self.source_name} {error}" for error in errors)
        record_incomplete(
            context,
            source=self.source_name,
            returncode=completed.returncode,
            console_log=console_log_written(raw_dir, logs_before),
        )

        auto_path, custom_path = self._resolve_csv_filenames(raw_dir=raw_dir)
        if completed.returncode != 0 and auto_path is None and custom_path is None:
            # Exit code 1 and nothing written: every jump list failed, or the CSV could not be written.
            # (At exit code 0 an input holding no jump list also writes nothing, which is not a failure.)
            # A failed task keeps no warnings, so the failure carries what JLECmd said about them.
            quoted = f" (JLECmd errors: {' | '.join(errors[:_QUOTED_ERRORS])})" if errors else ""
            msg = f"E_TOOL_OUTPUT_MISSING: jlecmd output not found under directory: {raw_dir}{quoted}"
            raise RuntimeError(msg)

        extra_path = self._run_with_directory(context, jlecmd_path=jlecmd_path, jumplist_dir=jumplist_dir, raw_dir=raw_dir, known_errors=errors)

        source_files = SourceFiles(jumplist_dir)
        records = self._iter_jumplist_records(context, ((auto_path, "automatic"), (custom_path, "custom")), extra_path)
        db_path = self._merge_and_export(context=context, incoming=source_files.relocate(records))
        if warning := source_files.warning(capability=context.capability, source=self.source_name):
            context.warnings.append(warning)
        return db_path

    def _run_with_directory(
        self,
        context: RunContext,
        *,
        jlecmd_path: Path,
        jumplist_dir: Path,
        raw_dir: Path,
        known_errors: list[str],
    ) -> Path | None:
        """Run JLECmd again with ``--withDir`` and return its automatic destinations CSV, or None.

        ``--withDir`` also lists the entries the DestList does not name, but it fails a whole file when one of them
        cannot be read, so the rows of the first run are never taken from this one (ADR-0291). A failure of this run
        is a warning: what it would have added is the only thing lost.
        """
        output_dir = raw_dir / _WITH_DIR
        output_dir.mkdir(parents=True, exist_ok=True)
        command = [str(jlecmd_path), "-d", str(jumplist_dir), "--csv", str(output_dir), "--csvf", CSVF_PREFIX, "--withDir", *EZ_TOOLS_DATETIME_ARGS]
        try:
            completed = run_tool(command, tool_name="jlecmd", accepted_exit_codes=PARTIAL_EXIT_CODES, keep_line_ends=True)
        except OperationCanceledError:
            raise
        except RuntimeError as exc:
            context.warnings.append(f"{W_TOOL_ERROR}: capability={context.capability} source={self.source_name} reason=--withDir run failed: {exc}")
            return None
        errors = tool_errors(
            f"{completed.stdout or ''}\n{completed.stderr or ''}",
            input_dir=jumplist_dir,
            file_verbs=_FILE_VERBS,
            ignored_messages={_EMPTY_CUSTOM_DESTINATIONS},
        )
        context.warnings.extend(
            f"{W_TOOL_ERROR}: capability={context.capability} source={self.source_name} {error}" for error in errors if error not in known_errors
        )
        if completed.returncode != 0:
            # A failure need not print a line of the forms read above.
            context.warnings.append(
                f"{W_TOOL_ERROR}: capability={context.capability} source={self.source_name} reason=--withDir run exited with code {completed.returncode}"
            )
        return self._resolve_csv_filenames(raw_dir=output_dir)[0]

    def _iter_jumplist_records(
        self,
        context: RunContext,
        csv_files: Iterable[tuple[Path | None, str]],
        extra_path: Path | None = None,
    ) -> Iterator[dict[str, object]]:
        """Yield a record per CSV row of each ``(csv_path, entry_type)``, reading one row at a time.

        Then the rows of ``extra_path`` that are outside the DestList, numbered after the others of their file, and one
        warning that counts them.
        """
        # Counted per source_file over every CSV row, so the index is the entry's position within its Jump List file.
        entry_indexes: Counter[str] = Counter()
        for csv_path, entry_type in csv_files:
            if csv_path is None:
                continue
            for row in iter_csv_rows(csv_path):
                source_file = row.get("SourceFile", "")
                entry_index = entry_indexes[source_file]
                entry_indexes[source_file] += 1
                yield self._build_jumplist_record(row, context, entry_type=entry_type, entry_index=entry_index)
        if extra_path is None:
            return
        # Read whole before any row is taken: an output cut short must not undo the merge of the first run's rows.
        try:
            extra_rows = [row for row in iter_csv_rows(extra_path) if row.get("Notes") == _NOT_IN_DESTLIST_NOTE]
        except (OSError, ValueError, csv.Error) as exc:
            context.warnings.append(
                f"{W_TOOL_ERROR}: capability={context.capability} source={self.source_name} reason=--withDir output unreadable: {exc}"
            )
            return
        for row in extra_rows:
            source_file = row.get("SourceFile", "")
            entry_index = entry_indexes[source_file]
            entry_indexes[source_file] += 1
            yield self._build_jumplist_record(row, context, entry_type="automatic", entry_index=entry_index)
        if extra_rows:
            context.warnings.append(f"{W_ENTRY_NOT_IN_DESTLIST}: capability={context.capability} source={self.source_name} count={len(extra_rows)}")

    def _build_jumplist_record(
        self,
        source: dict[str, str],
        context: RunContext,
        entry_type: str,
        entry_index: int = 0,
    ) -> dict[str, object]:
        """Build a single normalized jumplist_access record from JLECmd CSV row; an entry with no time has no events."""
        app_id = source.get("AppId", "")
        app_id_description = source.get("AppIdDescription") or None
        source_file = source.get("SourceFile", "")
        entry_name = source.get("EntryName")
        local_path = source.get("LocalPath") or None
        target_id_path = source.get("TargetIDAbsolutePath") or None
        arguments = source.get("Arguments") or ""
        file_size_raw = source.get("FileSize")
        file_size = safe_int(file_size_raw) if file_size_raw else None
        volume_serial = source.get("VolumeSerialNumber") or None
        volume_label = source.get("VolumeLabel") or None
        machine_id = source.get("MachineID") or None
        # JLECmd's field is MachineMACAddress; MACAddress silently matched nothing.
        mac_addr = source.get("MachineMACAddress") or None
        # The DestList's own pair, absent from CustomDestinations. An all-zero MAC is
        # the DestList's way of saying it recorded none (ADR-0019).
        destlist_hostname = source.get("Hostname") or None
        destlist_mac_addr = source.get("MacAddress") or None
        if destlist_mac_addr == _UNSET_MAC_ADDRESS:
            destlist_mac_addr = None

        timestamps: list[tuple[str, str | None, str]] = [
            ("CREATE", _normalize_to_iso_z(source.get("TargetCreated")), "target_created"),
            # The DestList entry's own creation: when this application first opened
            # the target. Measured on 180 Automatic entries, it never equals
            # TargetCreated and never runs later than LastModified
            # (docs/design/10-normalized-schema.md「recordsのtimestampマッピング」).
            ("CREATE", _normalize_to_iso_z(source.get("CreationTime")), "destlist_creation_time"),
            ("CREATE", _normalize_to_iso_z(source.get("TrackerCreatedOn")), "tracker_created_on"),
            ("MODIFY", _normalize_to_iso_z(source.get("TargetModified")), "target_modified"),
            ("ACCESS", _normalize_to_iso_z(source.get("TargetAccessed")), "target_accessed"),
            ("ACCESS", _normalize_to_iso_z(source.get("LastModified")), "destlist_last_modified"),
        ]

        details_dict = collect_present(source, _JUMPLIST_DETAIL_KEYS)

        entry_number = _entry_number(source.get("EntryNumber"))
        mru = safe_int(source.get("MRU"))
        interaction_count = safe_int(source.get("InteractionCount"))
        pin_status = _PIN_STATUS.get(source.get("PinStatus", ""))

        destlist_path = source.get("Path") or None

        return {
            "_host_id": context.host_id,
            "_artifact_id": context.artifact_id,
            "_source": self.source_name,
            "source_file": str(source_file),
            "app_id": str(app_id),
            "app_id_description": app_id_description,
            "entry_type": entry_type,
            "entry_index": entry_index,
            "entry_number": entry_number,
            "mru": mru,
            "interaction_count": interaction_count,
            "pin_status": pin_status,
            "entry_name": entry_name if entry_name and entry_name.strip() else "",
            "destlist_path": destlist_path,
            "local_path": local_path,
            "target_id_path": target_id_path,
            "arguments": str(arguments),
            "relative_path": source.get("RelativePath") or "",
            "working_directory": source.get("WorkingDirectory") or "",
            "drive_type": source.get("DriveType") or None,
            "size": file_size,
            "machine_id": machine_id,
            "mac_addr": mac_addr,
            "destlist_hostname": destlist_hostname,
            "destlist_mac_addr": destlist_mac_addr,
            "volume_serial": volume_serial,
            "volume_label": volume_label,
            # The shell item records the target's MFT reference; joining mft_entries on
            # (entry, sequence) is exact where matching on path is not
            # (docs/design/10-normalized-schema.md).
            "target_mft_entry": parse_hex_int(source.get("TargetMFTEntryNumber")),
            "target_mft_sequence": parse_hex_int(source.get("TargetMFTSequenceNumber")),
            "details": json.dumps(details_dict, ensure_ascii=False, separators=(",", ":")),
            "_timestamps": [(action, ts, time_kind) for action, ts, time_kind in timestamps if ts is not None],
        }

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        return self.run_from_jumplist_dir(context=context, jlecmd_path=tool_path, jumplist_dir=artifact_path)
