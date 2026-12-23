# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""evtx_dump EVTX runner."""

from __future__ import annotations

from contextlib import suppress
from itertools import chain
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from atoami.runners.common import iter_json_objects_from_file
from atoami.runners.evtx.common import (
    EvtxRunner,
    collect_evtx_files,
    extract_evtx_core_fields,
    format_raw_event_level,
    resolve_event_data_percent_codes,
    utc_timestamp_and_unix_ms,
)
from atoami.runners.evtx.dimensions import extract_dimensions
from atoami.runners.tool_exec import require_input_dir, require_tool, require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.base import RunContext


#: evtx_dump 0.16 and later exit with 3 when records or chunks of the file could not be read, after writing every record it did read
#: (1 is a failure, 2 a bad argument). The output is kept and the loss is reported for the file (ADR-0256).
EXIT_RECORDS_UNREADABLE = 3

#: The warning for a file evtx_dump read only in part (docs/design/14-quality-and-ops.md 14.2).
W_EVTX_RECORDS_UNREADABLE = "W_EVTX_RECORDS_UNREADABLE"


def run_evtx_dump_on_file(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> bool:
    """Execute evtx_dump for one EVTX file and write JSONL output; whether it read the file only in part (exit 3).

    The records it read are in ``output_path`` either way. What it said about the rest is kept beside the output as ``<output>.stderr.txt``.
    """
    require_tool(evtx_dump_path, "evtx_dump")
    if not evtx_file.exists() or not evtx_file.is_file():
        msg = f"E_INPUT_NOT_FOUND: evtx file not found: {evtx_file}"
        raise FileNotFoundError(msg)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    completed = run_tool(
        [str(evtx_dump_path), str(evtx_file), "-o", "jsonl", "-f", str(output_path)],
        tool_name="evtx_dump",
        accepted_exit_codes=(0, EXIT_RECORDS_UNREADABLE),
    )
    require_tool_output(output_path, "evtx_dump")
    partial = completed.returncode == EXIT_RECORDS_UNREADABLE
    if partial:
        output_path.with_name(f"{output_path.name}.stderr.txt").write_text(completed.stderr, encoding="utf-8")
    return partial


class EvtxDumpRunner(EvtxRunner):
    """Runner for transforming evtx_dump JSONL output into normalized records."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.EVTX_DIR,)
    pending_artifact_types = MappingProxyType({ArtifactType.DISK_IMAGE: "disk_image support is not implemented yet"})
    #: 4: evtx_dump 0.15 changes what ``details`` holds (the fraction of a time has 7 digits, a GUID is written in lower case
    #: with braces, a NULL ``Binary`` or ``Data`` element is gone, and ``Data`` elements of one name become an array).
    #: Rerunning makes the rows of an existing case agree with the ones the new version writes.
    #: 5: evtx_dump 0.17 reads more of a damaged log than 0.15 did (a truncated file gave 615 records and now gives 653), and exits with 3
    #: when it could not read all of a file: the records it read are kept and the file gets a W_EVTX_RECORDS_UNREADABLE warning (ADR-0256).
    runner_version = 6

    def read_evtx_dump_events(self, raw_path: Path) -> Iterator[dict[str, Any]]:
        """Stream the events of one EVTX file's output, one at a time."""
        return iter_json_objects_from_file(raw_path)

    def build_file_records(self, raw_path: Path, source_file: str, context: RunContext) -> Iterator[dict[str, Any]]:
        """The records of one EVTX file's output, each naming the file it was read from (``source_file``, relative to the artifact)."""
        for record in self.build_event_timeline_records(self.read_evtx_dump_events(raw_path), context):
            record["source_file"] = source_file
            yield record

    def _timeline_record(self, event: dict[str, Any], context: RunContext) -> dict[str, Any]:
        core = extract_evtx_core_fields(event)
        timestamp, timestamp_unix_ms = utc_timestamp_and_unix_ms(core["timestamp"])

        event_root = event["Event"] if isinstance(event.get("Event"), dict) else event
        event_data = event_root.get("EventData")
        user_data = event_root.get("UserData")

        details_parts: dict[str, Any] = {}
        raw_level_value = None
        if isinstance(event.get("Event"), dict):
            system = event["Event"].get("System")
            if isinstance(system, dict):
                raw_level_value = system.get("Level")
        elif "Level" in event:
            raw_level_value = event.get("Level")

        if raw_level_value is not None:
            with suppress(ValueError, TypeError):
                details_parts["raw_event_level"] = format_raw_event_level(int(str(raw_level_value)))

        if isinstance(event_data, dict) and event_data:
            details_parts["EventData"] = resolve_event_data_percent_codes(event_data)

        # UserData carries the payload for events that define no EventData
        # (log clear, RDP session events). Its wrapper element is kept as-is.
        if isinstance(user_data, dict) and user_data:
            details_parts["UserData"] = user_data

        dimensions = extract_dimensions(
            channel=core["channel"],
            event_id=core["event_id"],
            details=details_parts,
        )

        return {
            "_source": self.source_name,
            "_artifact_id": context.artifact_id,
            "_host_id": context.host_id,
            "action": None,
            "timestamp": timestamp,
            "timestamp_unix_ms": timestamp_unix_ms,
            # No detection rule is evaluated here, so there is no level, title or rule ID (ADR-0137).
            "level": None,
            "channel": core["channel"],
            "event_id": core["event_id"],
            "record_id": core["record_id"],
            "rule_title": None,
            "rule_id": None,
            "computer": core["computer"],
            "process_id": core["process_id"],
            **dimensions,
            "details": details_parts or None,
        }

    def run_from_evtx_dir(self, context: RunContext, *, evtx_dump_path: Path, evtx_dir: Path) -> Path:
        require_input_dir(evtx_dir, "evtx_dir")

        raw_dir = self.raw_dir(context, "evtx_dump")

        evtx_files = collect_evtx_files(evtx_dir)
        raw_files: list[tuple[Path, str]] = []
        partial_files: list[str] = []
        for evtx_file in evtx_files:
            relative = evtx_file.relative_to(evtx_dir)
            output_path = raw_dir / relative.with_suffix(".jsonl")
            if run_evtx_dump_on_file(evtx_dump_path=evtx_dump_path, evtx_file=evtx_file, output_path=output_path):
                partial_files.append(relative.as_posix())
            raw_files.append((output_path, relative.as_posix()))

        incoming = chain.from_iterable(self.build_file_records(raw_path, source_file, context) for raw_path, source_file in raw_files)
        db_path = self._merge_and_export(context=context, incoming=incoming)
        context.warnings.extend(
            f"{W_EVTX_RECORDS_UNREADABLE}: capability={context.capability} source={self.source_name} exit_code={EXIT_RECORDS_UNREADABLE} file={file}"
            for file in partial_files
        )
        return db_path

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        return self.run_from_evtx_dir(context=context, evtx_dump_path=tool_path, evtx_dir=artifact_path)
