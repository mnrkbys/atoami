# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""LECmd runner for lnk_access capability."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.common import _normalize_to_iso_z, collect_present, iter_json_objects_from_file, newest_file, parse_hex_int
from atoami.runners.ez_tools import PARTIAL_EXIT_CODES, console_log_written, console_logs, record_incomplete, tool_errors
from atoami.runners.regional_format import EZ_TOOLS_DATETIME_ARGS
from atoami.runners.source_files import SourceFiles
from atoami.runners.tool_exec import require_input_dir, require_tool, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path


#: Recorded when LECmd reports an error on stdout: a shortcut it could not open or read,
#: or output it could not write. Those rows are missing from the JSON, and without this the
#: task completed as if the files had never existed (docs/design/14 14.2, the LECmd runner warning codes).
W_TOOL_ERROR = "W_LECMD_ERROR"

#: "Error opening <file>. Message: <message>", one per shortcut LECmd could not read.
_FILE_VERBS = ("opening",)
#: How many distinct errors a run with no output at all quotes in its failure.
_QUOTED_ERRORS = 5

# LECmd columns carried into `details` verbatim; anything absent or empty is dropped.
_LNK_DETAIL_KEYS = (
    "FileAttributes",
    "HeaderFlags",
    "MACVendor",
    "ExtraBlocksPresent",
)


class LECmdRunner(ChildTableRunner):
    """Runner for transforming LECmd output into lnk_access records."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.LNK_DIR,)
    merge_operation = "lecmd merge"
    #: 5: ``environment_variables``, ``icon_location``, ``show_window`` and ``anomalies`` as LECmd writes them (ADR-0291).
    runner_version = 5

    @staticmethod
    def _resolve_generated_json(raw_dir: Path, existing_json_paths: set[Path]) -> Path:
        """Resolve the most likely LECmd JSON output file in raw_dir."""
        json_paths = [path for path in raw_dir.glob("*.json") if path.is_file()]
        # A file this run produced wins over one left behind by an earlier run.
        new_paths = [path for path in json_paths if path not in existing_json_paths]
        resolved = newest_file(new_paths or json_paths)
        if resolved is None:
            msg = f"E_TOOL_OUTPUT_MISSING: lecmd output not found under directory: {raw_dir}"
            raise RuntimeError(msg)
        return resolved

    def run_from_lnk_dir(self, context: RunContext, *, lecmd_path: Path, lnk_dir: Path) -> Path:
        """Run LECmd on a directory of LNK files and produce normalized output."""
        require_tool(lecmd_path, "lecmd")
        require_input_dir(lnk_dir, "lnk_dir")

        raw_dir = self.raw_dir(context, "lecmd")

        existing_json_paths = {path for path in raw_dir.glob("*.json") if path.is_file()}

        logs_before = console_logs(raw_dir)
        completed = run_tool(
            [str(lecmd_path), "-d", str(lnk_dir), "--json", str(raw_dir), *EZ_TOOLS_DATETIME_ARGS],
            tool_name="lecmd",
            accepted_exit_codes=PARTIAL_EXIT_CODES,
            keep_line_ends=True,
        )
        errors = tool_errors(f"{completed.stdout or ''}\n{completed.stderr or ''}", input_dir=lnk_dir, file_verbs=_FILE_VERBS)
        context.warnings.extend(f"{W_TOOL_ERROR}: capability={context.capability} source={self.source_name} {error}" for error in errors)
        record_incomplete(
            context,
            source=self.source_name,
            returncode=completed.returncode,
            console_log=console_log_written(raw_dir, logs_before),
        )

        try:
            raw_output_path = self._resolve_generated_json(raw_dir=raw_dir, existing_json_paths=existing_json_paths)
        except RuntimeError as exc:
            # Every shortcut failed. A failed task keeps no warnings, so the failure
            # carries what LECmd said about them.
            if not errors:
                raise
            msg = f"{exc} (LECmd errors: {' | '.join(errors[:_QUOTED_ERRORS])})"
            raise RuntimeError(msg) from exc

        rows = self.read_lecmd_records(raw_output_path)
        source_files = SourceFiles(lnk_dir)
        incoming = source_files.relocate(self.build_lnk_access_records(rows=rows, context=context))
        db_path = self._merge_and_export(context=context, incoming=incoming)
        if warning := source_files.warning(capability=context.capability, source=self.source_name):
            context.warnings.append(warning)
        return db_path

    def read_lecmd_records(self, output_path: Path) -> Iterator[dict[str, Any]]:
        """Stream LECmd's JSON output file one object at a time."""
        return iter_json_objects_from_file(output_path)

    def build_lnk_access_records(
        self,
        rows: Iterable[dict[str, Any]],
        context: RunContext,
    ) -> Iterator[dict[str, object]]:
        """Build normalized lnk_access records from raw LECmd output, one at a time."""
        for source in rows:
            record = self._build_lnk_record(source, context)
            if record is not None:
                yield record

    def _build_lnk_record(
        self,
        source: dict[str, Any],
        context: RunContext,
    ) -> dict[str, object] | None:
        """Build a single normalized lnk_access record from LECmd output row."""
        local_path = source.get("LocalPath")
        target_id_path = source.get("TargetIDAbsolutePath")
        arguments = source.get("Arguments")
        file_size = source.get("FileSize")
        relative_path = source.get("RelativePath")
        working_directory = source.get("WorkingDirectory")
        volume_serial = source.get("VolumeSerialNumber")
        volume_label = source.get("VolumeLabel")
        machine_id = source.get("MachineID")
        # LECmd's field is MachineMACAddress; MACAddress silently matched nothing.
        mac_addr = source.get("MachineMACAddress")
        source_file = source.get("SourceFile", "")

        # Build details JSON with fields not mapped to canonical columns
        details_dict = collect_present(source, _LNK_DETAIL_KEYS)

        # Collect timestamp events for records table
        timestamps: list[tuple[str, str | None, str]] = [
            # LECmd's field is TargetCreated; TargetCreate silently matched nothing.
            ("CREATE", _normalize_to_iso_z(source.get("TargetCreated")), "target_created"),
            ("MODIFY", _normalize_to_iso_z(source.get("TargetModified")), "target_modified"),
            ("ACCESS", _normalize_to_iso_z(source.get("TargetAccessed")), "target_accessed"),
            ("CREATE", _normalize_to_iso_z(source.get("TrackerCreatedOn")), "tracker_created_on"),
        ]

        return {
            "_host_id": context.host_id,
            "_artifact_id": context.artifact_id,
            "_source": self.source_name,
            "local_path": local_path,
            "target_id_path": target_id_path,
            "arguments": arguments or "",
            "size": int(file_size) if file_size is not None else 0,
            "relative_path": relative_path,
            "working_directory": working_directory,
            "volume_serial": str(volume_serial) if volume_serial else "",
            "volume_label": volume_label,
            "machine_id": machine_id,
            "mac_addr": mac_addr,
            # The shell item records the target's MFT reference; joining mft_entries on
            # (entry, sequence) is exact where matching on path is not
            # (docs/design/10-normalized-schema.md).
            "target_mft_entry": parse_hex_int(source.get("TargetMFTEntryNumber")),
            "target_mft_sequence": parse_hex_int(source.get("TargetMFTSequenceNumber")),
            "drive_type": source.get("DriveType") or None,
            # A shortcut with neither LinkInfo nor shell items names its target only here or in ``relative_path``, and what
            # LECmd found wrong with the file is only in ``Anomalies`` (ADR-0291).
            "environment_variables": source.get("EnvironmentVariables") or None,
            "icon_location": source.get("IconLocation") or None,
            "show_window": source.get("ShowWindow") or None,
            "anomalies": source.get("Anomalies") or None,
            "source_file": str(source_file),
            "details": json.dumps(details_dict, ensure_ascii=False, separators=(",", ":")),
            "timestamps": [(action, ts, time_kind) for action, ts, time_kind in timestamps if ts is not None],
        }

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        return self.run_from_lnk_dir(context=context, lecmd_path=tool_path, lnk_dir=artifact_path)
