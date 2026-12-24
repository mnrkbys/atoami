# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Bodyfile runner for the Linux ``file_timeline`` capability.

ext4/XFS have no single metadata file to copy, so the extract stage walks the volume
and writes a bodyfile instead; this runner only parses that intermediate file
(docs/design/15-disk-image-extraction.md 15.4). No external tool is involved -- the
bodyfile is produced by dissect (or optionally TSK ``fls``) inside the extract stage,
and only its format, defined by TSK's mactime, is a contract here.

Bodyfile columns::

    MD5|name|inode|mode|UID|GID|size|atime|mtime|ctime|crtime
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.common import format_utc_iso, safe_int
from atoami.runners.disk.usn_rewind import SOURCE_BODYFILE
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

BODYFILE_FIELD_COUNT = 11

W_MALFORMED_LINE = "W_BODYFILE_MALFORMED_LINE"
W_DECODE_REPLACED = "W_BODYFILE_DECODE_REPLACED"
W_TIMESTAMP_UNPARSED = "W_BODYFILE_TIMESTAMP_UNPARSED"

#: What ``errors="replace"`` leaves behind for a byte sequence that is not UTF-8.
_REPLACEMENT_CHAR = "\N{REPLACEMENT CHARACTER}"

_NAME_INDEX = 1
_INODE_INDEX = 2
_MODE_INDEX = 3
_SIZE_INDEX = 6

# Bodyfile time column -> (time_kind, action), matching the $MFT mapping so both
# runners populate file_timeline identically (docs/design/10.6).
_TIME_FIELDS: tuple[tuple[int, str, str], ...] = (
    (7, "atime", "ACCESS"),
    (8, "mtime", "MODIFY"),
    (9, "ctime", "CHANGE"),
    (10, "crtime", "CREATE"),
)


@dataclass(slots=True)
class _DropCounter:
    """Count input a parse pass had to drop, keeping where the first one was.

    Only the count and the first line number are kept: a bodyfile can hold millions
    of lines, and the raw file is retained as evidence, so a line number is enough to
    find the rest (docs/design/14.2).
    """

    code: str
    count: int = 0
    first_line: int | None = None

    def record(self, line_number: int) -> None:
        """Note one dropped line."""
        self.count += 1
        if self.first_line is None:
            self.first_line = line_number

    def warning(self, context: RunContext, source_name: str) -> str | None:
        """Render the aggregated warning, or None when nothing was dropped."""
        if not self.count:
            return None
        return f"{self.code}: capability={context.capability} source={source_name} count={self.count} first_line={self.first_line}"


def epoch_to_iso_z(value: str) -> str | None:
    """Convert a bodyfile epoch-seconds column to an ISO 8601 UTC timestamp.

    Returns None both for a column that records no time and for one that cannot be
    read as epoch seconds at all -- including a value too far out of range for
    :class:`datetime`, which would otherwise abort the whole capability
    over a single damaged line. :func:`is_unrecorded_epoch` separates the two.
    """
    seconds = safe_int(value)
    if not seconds:
        return None
    try:
        # Not ``fromtimestamp``: Windows refuses a time before 1970 there.
        return format_utc_iso(datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds))
    except (OverflowError, ValueError):
        return None


def is_unrecorded_epoch(value: str) -> bool:
    """Return whether the column is bodyfile's own "not recorded" marker.

    ``0`` means that, and so does an empty column. Anything else that fails to convert
    is a value we could not read, and the difference is what decides whether a dropped
    timestamp is expected or worth reporting.
    """
    seconds = safe_int(value)
    return seconds == 0 or (seconds is None and not value.strip())


class BodyfileTimelineRunner(BaseRunner):
    """Runner for transforming a bodyfile into file_timeline records."""

    supported_artifact_types = (ArtifactType.BODYFILE,)
    merge_operation = "bodyfile merge"
    #: 3: ``source_file`` and ``row_index`` are columns, and ``file_timeline`` is keyed on them with ``time_kind`` in place of
    #: ``timestamp_type`` (ADR-0139).
    runner_version = 3

    def build_file_timeline_records(self, lines: Iterable[str], context: RunContext, *, source_file: str) -> Iterator[dict[str, object]]:
        """Yield one ``file_timeline`` record per populated timestamp column.

        Lines and timestamp columns that cannot be read are counted and reported once
        each when the input is exhausted, instead of being dropped silently. A
        bodyfile is the only record of a Linux volume's metadata, so "this row was
        unreadable" has to stay distinguishable from "this row did not exist"
        (docs/design/14.2). The counts are warnings and the task still completes: a
        few damaged lines do not invalidate the rest of the walk. ``row_index`` is the 0-based position of the line the
        times come from, counted whether or not the line could be read (ADR-0139).
        """
        malformed = _DropCounter(W_MALFORMED_LINE)
        replaced = _DropCounter(W_DECODE_REPLACED)
        unparsed = _DropCounter(W_TIMESTAMP_UNPARSED)

        for line_number, line in enumerate(lines, start=1):
            text = line.rstrip("\n")
            if not text.strip():
                continue
            if _REPLACEMENT_CHAR in text:
                # The file is read with errors="replace", so a path that was not valid
                # UTF-8 still parses -- but the path recorded is no longer the one on
                # the volume, and that is a finding, not a detail.
                replaced.record(line_number)
            fields = text.split("|")
            if len(fields) < BODYFILE_FIELD_COUNT:
                malformed.record(line_number)
                continue

            path = fields[_NAME_INDEX]
            inode = fields[_INODE_INDEX] or None
            size = safe_int(fields[_SIZE_INDEX])
            is_dir = 1 if fields[_MODE_INDEX].startswith("d") else 0

            for index, time_kind, action in _TIME_FIELDS:
                timestamp = epoch_to_iso_z(fields[index])
                if timestamp is None:
                    if not is_unrecorded_epoch(fields[index]):
                        unparsed.record(line_number)
                    continue
                yield {
                    "_host_id": context.host_id,
                    "_artifact_id": context.artifact_id,
                    "_source": self.source_name,
                    "action": action,
                    "timestamp": timestamp,
                    "timestamp_unix_ms": int(safe_int(fields[index]) or 0) * 1000,
                    "time_kind": time_kind,
                    "path": path,
                    # The walk produced the path directly; there is no parent chain to
                    # reconstruct on ext4/XFS (docs/design/10.6).
                    "path_source": SOURCE_BODYFILE,
                    "unresolved_path": None,
                    "size": size,
                    "is_dir": is_dir,
                    "inode": inode,
                    "source_file": source_file,
                    "row_index": line_number - 1,
                }

        for counter in (malformed, replaced, unparsed):
            warning = counter.warning(context, self.source_name)
            if warning is not None:
                context.warnings.append(warning)

    def run_from_bodyfile(self, context: RunContext, *, bodyfile_path: Path) -> Path:
        """Parse a bodyfile and merge the resulting records."""
        if not bodyfile_path.exists() or not bodyfile_path.is_file():
            msg = f"E_INPUT_NOT_FOUND: bodyfile not found or not a file: {bodyfile_path}"
            raise FileNotFoundError(msg)

        with bodyfile_path.open(encoding="utf-8-sig", errors="replace") as handle:
            return self._merge_and_export(context=context, incoming=self.build_file_timeline_records(handle, context, source_file=bodyfile_path.name))

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the bodyfile is already the parsed form.
        del tool_path
        return self.run_from_bodyfile(context, bodyfile_path=artifact_path)
