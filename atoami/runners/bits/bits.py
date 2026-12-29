# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The BITS runner over a ``bits_dir`` (docs/design/10-normalized-schema.md 10.15, ADR-0297).

Live rows come from ``qmgr.db`` (with its logs replayed on a copy) and from the lists of ``qmgr0.dat`` and ``qmgr1.dat``;
recovered ones from the raw bytes of those files and the logs. No external tool is started.
"""

from __future__ import annotations

import contextlib
import mmap
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.bits import format as bits
from atoami.runners.ese import READ_ERRORS, Database, Notes, guid_text, note_dirty, open_databases, read_rows, shared_dir
from atoami.runners.onedrive.files import artifact_files, relative
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

E_INVALID = "E_PARSE_BITS_INVALID"
W_FILE = "W_BITS_FILE_UNREADABLE"
W_RECORD = "W_BITS_RECORD_UNREADABLE"

DATABASE = "qmgr.db"
_QUEUE = re.compile(r"qmgr\d+\.dat")
_LOG = re.compile(r"edb.*\.log|.*\.jrs")
LIVE, RECOVERED = "live", "recovered"

_JOB_TYPES = ("download", "upload", "upload_reply")
_PRIORITIES = ("foreground", "high", "normal", "low")
_STATES = ("queued", "connecting", "transferring", "suspended", "error", "transient_error", "transferred", "acknowledged", "cancelled")
_NAMES = {"job_type": _JOB_TYPES, "priority": _PRIORITIES, "state": _STATES}
_TIMES = ("created", "modified", "transfer_completed", "expiration")
_INT64_LIMIT = 1 << 63
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)

#: Columns of the row taken from a job record and from a file record.
JOB_FIELDS = (
    "job_id",
    "job_name",
    "description",
    "job_type",
    "priority",
    "state",
    "owner_sid",
    "notify_program",
    "notify_arguments",
    "notify_flags",
    "error_count",
    "transient_error_count",
    "retry_delay",
    "no_progress_timeout",
    "file_count",
)
FILE_FIELDS = ("file_id", "url", "local_path", "temp_path", "bytes_transferred", "bytes_total", "drive", "volume", "volume_serial")


@dataclass(slots=True)
class Version:
    """Records of one content: the source that stands for them and every source they were seen in."""

    values: dict[str, Any]
    origin: str
    source_file: str
    offset: int | None
    sources: set[str] = field(default_factory=set)
    copies: int = 1
    #: Queue files only: the files inside the job. ``qmgr.db``: the ids it lists.
    files: list[Version] | None = None
    file_ids: tuple[str, ...] = ()


class Versions:
    """The records of one kind, merged by content. The first added stands for its copies: live, then database, then logs."""

    def __init__(self) -> None:
        self._found: dict[tuple[Any, ...], Version] = {}

    def add(self, version: Version) -> None:
        key = (
            tuple(sorted(version.values.items())),
            version.file_ids,
            None if version.files is None else tuple(tuple(sorted(item.values.items())) for item in version.files),
        )
        kept = self._found.get(key)
        if kept is None:
            for item in (version, *(version.files or ())):
                item.sources.add(item.source_file)
            self._found[key] = version
            return
        kept.sources.add(version.source_file)
        kept.copies += 1
        # The files of a queue job are merged with it (the key holds their content in order).
        for mine, other in zip(kept.files or (), version.files or (), strict=True):
            mine.sources.add(other.source_file)
            mine.copies += 1

    def __iter__(self) -> Iterator[Version]:
        return iter(self._found.values())


def _time(value: int) -> tuple[str, int] | None:
    """ISO 8601 with milliseconds of a FILETIME; None for 0 or a value out of range."""
    if not value:
        return None
    try:
        moment = _FILETIME_EPOCH + timedelta(microseconds=value // 10)
    except OverflowError:
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z", value


def _record_version(values: dict[str, Any], origin: str, source_file: str, offset: int | None) -> Version:
    return Version(values=values, origin=origin, source_file=source_file, offset=offset)


class _Collected:
    """The job and file records of one artifact."""

    def __init__(self) -> None:
        #: ``qmgr.db`` and its logs: jobs list file ids. Queue files: jobs hold their files.
        self.jobs = Versions()
        self.files = Versions()
        self.unidentified = Versions()

    def job(self, record: bits.JobRecord, origin: str, source_file: str) -> None:
        version = _record_version(dict(record.values), origin, source_file, record.offset)
        if record.file_ids:
            version.file_ids = tuple(record.file_ids)
        else:
            # A queue record, wherever it was found, holds its files.
            version.files = [_record_version(dict(item.values), origin, source_file, item.offset) for item in record.files]
        self.jobs.add(version)

    def __bool__(self) -> bool:
        return any(True for versions in (self.jobs, self.files, self.unidentified) for _ in versions)

    def file(self, file_id: str | None, record: bits.FileRecord, origin: str, source_file: str) -> None:
        version = _record_version({"file_id": file_id, **record.values}, origin, source_file, record.offset)
        (self.files if file_id else self.unidentified).add(version)


def _pairs(collected: _Collected) -> Iterator[tuple[Version | None, Version | None, str | None]]:
    """(job, file, listed file id) of each row (10.15「ジョブとファイルの結び付け」)."""
    by_id: dict[str, list[Version]] = {}
    for version in collected.files:
        by_id.setdefault(version.values["file_id"], []).append(version)
    used: set[int] = set()
    for job in collected.jobs:
        if job.files is not None:
            yield from ((job, item, None) for item in job.files or [None])  # type: ignore[list-item]
            continue
        if not job.file_ids:
            yield job, None, None
        for file_id in job.file_ids:
            candidates = by_id.get(file_id, [])
            if job.origin == LIVE:
                chosen = [item for item in candidates if item.origin == LIVE]
            else:
                chosen = [item for item in candidates if item.sources & job.sources] or candidates
            item = chosen[0] if len(chosen) == 1 else None
            if item is not None:
                used.add(id(item))
            yield job, item, file_id
    yield from ((None, item, None) for item in collected.files if id(item) not in used)
    yield from ((None, item, None) for item in collected.unidentified)


def _number(name: str, value: int | None, details: dict[str, Any]) -> int | None:
    """An unsigned value as a column holds it; one that does not fit goes to ``details``."""
    if value is None or value < _INT64_LIMIT:
        return value
    if name == "bytes_total" and value == (1 << 64) - 1:
        details["bytes_total_unknown"] = True
    else:
        details[name] = str(value)
    return None


def _fill(row: dict[str, Any], details: dict[str, Any], version: Version | None, *, of_file: bool) -> None:
    """The columns one record gives, with its source."""
    prefix = "file_" if of_file else ""
    row[f"{prefix}record_origin"] = version.origin if version else None
    row[f"{prefix}source_file"] = version.source_file if version else None
    row[f"{prefix}source_offset"] = version.offset if version else None
    if version is None:
        return
    for name in FILE_FIELDS if of_file else JOB_FIELDS:
        value = version.values.get(name)
        if name in _NAMES and value is not None:
            value = _NAMES[name][value] if value < len(_NAMES[name]) else str(value)
        row[name] = _number(name, value, details) if isinstance(value, int) else value
    if version.copies > 1:
        details[f"{prefix or 'job_'}copies"] = version.copies
    if len(version.sources) > 1:
        details[f"{prefix or 'job_'}sources"] = sorted(version.sources)
    if version.values.get("metadata_ambiguous"):
        details["metadata_ambiguous"] = True
    if version.values.get("damaged"):
        details["file_damaged"] = True


def _row(job: Version | None, item: Version | None, listed: str | None) -> dict[str, Any]:
    details: dict[str, Any] = {}
    row: dict[str, Any] = dict.fromkeys((*JOB_FIELDS, *FILE_FIELDS))
    _fill(row, details, job, of_file=False)
    _fill(row, details, item, of_file=True)
    if row["file_id"] is None:
        row["file_id"] = listed
    times = [(name, job.values.get(name, 0) if job else 0) for name in _TIMES]
    times.append(("remote_modified", item.values.get("remote_modified", 0) if item else 0))
    events: list[tuple[None, str, str]] = []
    for name, value in times:
        moment = _time(value)
        if moment:
            events.append((None, moment[0], name))
        elif value:
            details[name] = str(value)
    row["details"] = details
    row["events"] = events
    return row


def _listed(data: mmap.mmap, source_file: str, collected: _Collected, notes: Notes) -> tuple[int, bool]:
    """Add the listed jobs of a queue file; where its lists end, and whether it reads as a queue file."""
    try:
        queue = bits.read_queue(data)
    except bits.RecordError:
        queue = bits.Queue()
    if not queue.complete:
        notes.add(W_FILE, "the lists of the queue file do not read to their end", source_file)
    for job in queue.jobs:
        collected.job(job, LIVE, source_file)
    for _ in queue.broken:
        notes.add(W_RECORD, "a listed job of a queue file does not read", source_file)
    return queue.end, queue.complete or bool(queue.jobs)


class BitsJobsRunner(ChildTableRunner):
    """Reads the BITS queue of a ``bits_dir`` into bits_jobs."""

    supported_artifact_types = (ArtifactType.BITS_DIR,)
    merge_operation = "bits jobs merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path  # read in-process
        require_input_path(artifact_path, "bits_dir")
        notes = Notes()
        files = artifact_files(artifact_path, lambda name: name == DATABASE or bool(_QUEUE.fullmatch(name) or _LOG.fullmatch(name)))
        # The order decides which copy of a record stands for the others: the database before the logs.
        files.sort(key=lambda path: (bool(_LOG.fullmatch(path.name.lower())), relative(path, artifact_path)))
        collected = _Collected()
        readable = 0
        with contextlib.ExitStack() as stack:
            for path in files:
                if path.name.lower() == DATABASE:
                    readable += self._live_rows(context.output_dir, artifact_path, path, stack, (collected, notes))
        for path in files:
            raise_if_canceled(f"reading {path.name}")
            readable += self._raw(path, relative(path, artifact_path), collected, notes)
        if files and not readable and not collected:
            msg = f"{E_INVALID}: none of the {len(files)} BITS files in {artifact_path} could be read; first: {relative(files[0], artifact_path)}"
            raise RuntimeError(msg)
        context.warnings.extend(notes.warnings(capability=context.capability, source=self.source_name))
        common = {"_source": self.source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id}
        return self._merge_and_export(context=context, incoming=({**common, **_row(*pair)} for pair in _pairs(collected)))

    def _live_rows(self, output_dir: Path, artifact_path: Path, path: Path, stack: contextlib.ExitStack, found: tuple[_Collected, Notes]) -> bool:
        """The rows of the ``Jobs`` and ``Files`` tables; False when the database has none to read."""
        collected, notes = found
        source_file = relative(path, artifact_path)
        try:
            (database,) = open_databases(
                [path],
                artifact_path,
                stack,
                notes,
                invalid_code=E_INVALID,
                unreadable_code=W_FILE,
                shared_dir=shared_dir(artifact_path, output_dir),
            )
        except RuntimeError:
            notes.add(W_FILE, "the file could not be opened as an ESE database", source_file)
            return False
        note_dirty([database], notes)
        if not {"JOBS", "FILES"} <= set(database.tables):
            notes.add(W_FILE, "the database has no Jobs and Files tables", source_file)
            return False
        for file_id, blob in self._blobs(database, "FILES", source_file, notes):
            try:
                record = bits.read_blob_file(blob)
            except bits.RecordError:
                notes.add(W_RECORD, "a row of the Files table has a Blob that does not read", source_file)
                continue
            collected.file(file_id, record, LIVE, source_file)
        for _, blob in self._blobs(database, "JOBS", source_file, notes):
            try:
                job = bits.read_blob_job(blob)
            except bits.RecordError:
                notes.add(W_RECORD, "a row of the Jobs table has a Blob that does not read", source_file)
                continue
            collected.job(job, LIVE, source_file)
        return True

    @staticmethod
    def _blobs(database: Database, table: str, source_file: str, notes: Notes) -> Iterator[tuple[str | None, bytes]]:
        """(Id, Blob) of the rows with a Blob that is not empty."""
        failed = [False]
        for values, _ in read_rows(database.tables[table], failed=failed):
            blob = values.get("Blob")
            if not blob:
                continue
            try:
                identifier = guid_text(values["Id"]) if "Id" in values else None
            except READ_ERRORS:
                identifier = None
            yield identifier, bytes(blob)
        if any(failed):
            notes.add(W_FILE, f"the {table} table could not be read to its end", source_file)

    @staticmethod
    def _raw(path: Path, source_file: str, collected: _Collected, notes: Notes) -> bool:
        """The listed jobs of a queue file and what the bytes of any file still hold."""
        name = path.name.lower()
        try:
            with path.open("rb") as handle:
                if not path.stat().st_size:
                    # An empty log holds nothing to read; an empty queue file has lost its structure.
                    if _QUEUE.fullmatch(name):
                        notes.add(W_FILE, "the queue file is empty", source_file)
                    return False
                with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    is_queue = bool(_QUEUE.fullmatch(name))
                    listed_end = 0
                    if is_queue:
                        listed_end, is_queue = _listed(data, source_file, collected, notes)
                    jobs, files = bits.recover(data, listed_end=listed_end)
                    for job in jobs:
                        collected.job(job, RECOVERED, source_file)
                    if not _QUEUE.fullmatch(name):
                        for file_id, record in files:
                            collected.file(file_id, record, RECOVERED, source_file)
        except OSError:
            notes.add(W_FILE, "a file could not be read", source_file)
            return False
        # A database counts as read when its tables do; a queue file when its lists do.
        return bool(_LOG.fullmatch(name)) or is_queue
