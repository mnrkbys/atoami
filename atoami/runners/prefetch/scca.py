# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Prefetch runner that reads ``.pf`` files in-process, with no external tool.

It fills the same ``prefetch_execution`` columns as PECmdRunner from the files
themselves (docs/design/10-normalized-schema.md「SccaPrefetchRunner」), so the
capability is available where PECmd is not; ``config.yaml`` picks one of the two by the
platform AtoAmi runs on (docs/design/05-configuration.md「実行環境による選択」).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.common import write_raw_jsonl
from atoami.runners.prefetch._scca_reader import ParsedPrefetch, PrefetchReadError, parse_prefetch
from atoami.runners.prefetch.pecmd import _PATH_MATCH_AMBIGUOUS_THRESHOLD, _find_prefetch_matches
from atoami.runners.tool_exec import require_input_dir
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

RAW_TOOL_NAME = "scca"
RAW_FILENAME = "prefetch.jsonl"

#: Some ``.pf`` produced no row, or only part of one; the task still completes
#: (docs/design/14-quality-and-ops.md 14.2, 「warning code定義」のSccaPrefetchRunner).
W_PARSE_FAILED = "W_PREFETCH_PARSE_FAILED"

#: Not one ``.pf`` produced a row. Completing with none would read as "nothing was ever
#: executed", and a re-run reads the same bytes (14.2「既定retryableの例外」).
E_PREFETCH_INVALID = "E_PARSE_PREFETCH_INVALID"

#: Format version -> PECmd's name for it, so ``details.Version`` reads the same from both
#: prefetch runners.
_VERSION_NAMES = {
    17: "Windows XP or Windows Server 2003",
    23: "Windows Vista or Windows 7",
    26: "Windows 8.0, Windows 8.1, or Windows Server 2012(R2)",
    30: "Windows 10 or Windows 11",
    31: "Windows 11",
}

_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


class _RunTimeOutOfRangeError(ValueError):
    """A last-run FILETIME that no datetime can hold: the run times are not readable."""


def _filetime_to_iso(value: int) -> str | None:
    """Convert a FILETIME to ISO 8601 UTC with microseconds; None for 0, "never written".

    The seventh fractional digit is dropped, as for every other timestamp in the store
    (docs/design/10-normalized-schema.md「共通規約」). Raises OverflowError for a value
    past the end of the calendar.
    """
    if value == 0:
        return None
    return (_FILETIME_EPOCH + timedelta(microseconds=value // 10)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _execution_timestamps(parsed: ParsedPrefetch) -> list[tuple[str, str]]:
    """Every recorded run time as ``(timestamp, time_kind)``, in the order the file keeps them.

    The first is ``last_run`` and the rest ``previous_run_0`` onward by position, as PECmd names them; a zero
    time is skipped without renumbering the ones after it, and a time equal to another is its own event
    (docs/design/10-normalized-schema.md「prefetch_execution」, ADR-0133).
    """
    timestamps: list[tuple[str, str]] = []
    for position, value in enumerate(parsed.last_run_times):
        try:
            timestamp = _filetime_to_iso(value)
        except OverflowError as exc:
            msg = f"run time {value} is out of range"
            raise _RunTimeOutOfRangeError(msg) from exc
        if timestamp is not None:
            timestamps.append((timestamp, "last_run" if position == 0 else f"previous_run_{position - 1}"))
    return timestamps


def _volumes(parsed: ParsedPrefetch) -> list[dict[str, object]]:
    """Every volume in file order. A creation time no datetime can hold is stored as null and
    recorded on ``parsed`` like a read failure, since the column no longer holds what the file does.
    """
    volumes: list[dict[str, object]] = []
    for volume in parsed.volumes:
        try:
            created = _filetime_to_iso(volume.creation_time)
        except OverflowError:
            created = None
            parsed.incomplete.add("volumes")
            parsed.errors.append(f"volume {volume.device_path}: creation time {volume.creation_time} is out of range")
        volumes.append({"serial": format(volume.serial_number, "X"), "name": volume.device_path, "created": created})
    return volumes


def _raw_line(*, source_file: str, parsed: ParsedPrefetch | None, error: str | None) -> dict[str, Any]:
    """One raw JSONL line: every value the reader produced, before normalization converted it."""
    if parsed is None:
        return {"source_file": source_file, "status": "unreadable", "error": error}
    return {
        "source_file": source_file,
        "status": "partial" if parsed.incomplete else "complete",
        "errors": parsed.errors,
        "incomplete_fields": sorted(parsed.incomplete),
        "compressed": parsed.compressed,
        "version": parsed.version,
        "file_size": parsed.file_size,
        "executable_name": parsed.executable_name,
        "path_hash": parsed.path_hash,
        "run_count": parsed.run_count,
        "last_run_times": parsed.last_run_times,
        "filenames": parsed.filenames,
        "volumes": [
            {
                "device_path": volume.device_path,
                "serial_number": volume.serial_number,
                "creation_time": volume.creation_time,
                "directories": volume.directories,
            }
            for volume in parsed.volumes
        ],
    }


class SccaPrefetchRunner(ChildTableRunner):
    """Reads ``prefetch_dir`` directly into prefetch_execution records."""

    supported_artifact_types = (ArtifactType.PREFETCH_DIR,)
    merge_operation = "scca merge"
    runner_version = 5

    def _record(self, *, parsed: ParsedPrefetch, source_file: str, context: RunContext) -> dict[str, object]:
        execution_timestamps = _execution_timestamps(parsed)
        volumes = _volumes(parsed)
        detected_path, path_validated, candidates = _find_prefetch_matches(
            executable_name=parsed.executable_name,
            files_loaded=parsed.filenames,
            pf_hash=parsed.path_hash,
            format_version=parsed.version,
        )

        details: dict[str, object] = {"Version": _VERSION_NAMES[parsed.version]}
        if path_validated is not None:
            details["full_path_validated"] = path_validated
        if len(candidates) >= _PATH_MATCH_AMBIGUOUS_THRESHOLD:
            details["path_match_candidates"] = sorted(candidates)
        if parsed.incomplete:
            details["incomplete_fields"] = sorted(parsed.incomplete)

        return {
            "_source": self.source_name,
            "_artifact_id": context.artifact_id,
            "_host_id": context.host_id,
            "executable_name": parsed.executable_name,
            "pf_hash": format(parsed.path_hash, "X"),
            "size": parsed.file_size,
            "run_count": parsed.run_count,
            "volumes": volumes,
            "source_file": source_file,
            "files_loaded": parsed.filenames,
            "directories": [name for volume in parsed.volumes for name in volume.directories],
            "detected_full_path": detected_path,
            "execution_timestamps": execution_timestamps,
            "details": json.dumps(details, ensure_ascii=False, separators=(",", ":")),
        }

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the files are parsed in-process (see module docstring).
        del tool_path
        require_input_dir(artifact_path, "prefetch_dir")
        # Recursive and case-insensitive, like PECmd's -d, so both runners read the same files.
        pf_paths = sorted(path for path in artifact_path.rglob("*") if path.suffix.lower() == ".pf" and path.is_file())

        records: list[dict[str, object]] = []
        raw_lines: list[dict[str, Any]] = []
        unreadable: list[tuple[str, str]] = []
        partial: list[tuple[str, str]] = []
        for pf_path in pf_paths:
            raise_if_canceled(f"reading {pf_path.name}")
            source_file = str(pf_path.absolute())
            name = pf_path.relative_to(artifact_path).as_posix()
            try:
                parsed = parse_prefetch(pf_path.read_bytes())
                record = self._record(parsed=parsed, source_file=name, context=context)
            except (OSError, PrefetchReadError, _RunTimeOutOfRangeError) as exc:
                reason = f"{type(exc).__name__}: {exc}"
                unreadable.append((name, reason))
                raw_lines.append(_raw_line(source_file=source_file, parsed=None, error=reason))
                continue
            records.append(record)
            raw_lines.append(_raw_line(source_file=source_file, parsed=parsed, error=None))
            if parsed.incomplete:
                partial.append((name, "; ".join(parsed.errors)))

        write_raw_jsonl(self.raw_dir(context, RAW_TOOL_NAME) / RAW_FILENAME, raw_lines)

        if pf_paths and not records:
            first_name, first_reason = unreadable[0]
            msg = f"{E_PREFETCH_INVALID}: none of the {len(pf_paths)} Prefetch files in {artifact_path} could be read; first: {first_name}: {first_reason}"
            raise RuntimeError(msg)
        if unreadable or partial:
            first_name, first_reason = (unreadable or partial)[0]
            context.warnings.append(
                f"{W_PARSE_FAILED}: {len(unreadable)} of {len(pf_paths)} Prefetch files produced no record and "
                f"{len(partial)} were read only in part; first: {first_name}: {first_reason}",
            )
        return self._merge_and_export(context=context, incoming=records)
