# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The records BITS writes and their recovery from raw bytes (docs/design/10-normalized-schema.md 10.15, ADR-0297).

The layout and the markers follow the description by Sootmark/bits (see THIRD_PARTY_NOTICES.md). Every read is bounded by
the data: a damaged length gives no record, not an allocation.
"""

from __future__ import annotations

import re
import struct
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.core.operation_control import raise_if_canceled

if TYPE_CHECKING:
    import mmap
    from collections.abc import Iterator

    Buffer = bytes | mmap.mmap

_g = bytes.fromhex
QUEUE_FILE = _g("13F72BC84099124A9F1A3AAEBD894EEA")
JOB_LIST = _g("47445F00A9BDBA449851C47BB6C07ACE")
FILES = _g("36DA56776F515A43ACAC44A248FFF34D")
#: Between the jobs of a queue file, one per BITS version up to Windows 8.1.
LEGACY_JOBS = tuple(
    _g(value)
    for value in (
        "93362035A00C104A84F3B17E7B499CD7",
        "101370C83653B34183E581557F361B87",
        "8C93EA64030F6840B46FF97FE51D4DCD",
        "B346ED3D3B10F944BC2FE8378BD31986",
        "74E70C81D2BBCC489E47862E8D58F3C6",
    )
)
#: Around the job in a ``Blob`` of the ``Jobs`` table of ``qmgr.db``, one per BITS version.
DATABASE_JOBS = tuple(
    _g(value)
    for value in (
        "A15609E143AFC94292E66F9856EBA7F6",
        "9F95D44C6470F24B84D7476A7E62699F",
        "F11926A93203BF4C9427898818958831",
        "C133BCDDFB5AAF4DB8A12268B39D01AD",
        "D057568F2C013E4EAD2CF4A5D7656FAF",
        "5067419457031D46A4CC5DD9990706E4",
    )
)
#: Around the file in a ``Blob`` of the ``Files`` table.
DATABASE_FILE = _g("E4CF9E5146D99743B73E268513051AB2")
MARKER_SIZE = 16

_JOB_MARKER = re.compile(b"|".join(re.escape(marker) for marker in (*LEGACY_JOBS, *DATABASE_JOBS)))
_MAX_UNITS = 65_536
_MAX_ERRORS = 4096
_ERROR_SIZE = 25
_MAX_FILES = 4096
_QUEUE_FILE_TAIL = 36
#: Bytes of a file record after the volume: 4, the serial number, 21 and the remote file's time.
_FILE_TAIL = 4 + 4 + 21 + 8
_FILE_SIZES = 8 + 8 + 1
_CONTROL_HEAD = 32
_SEARCH = 1 << 20
_OWNER_SEARCH = 16 * 1024
_SID_START = "S-1-".encode("utf-16-le")
_FILES_ROW_HEADER = b"\x01\x7f\x15\x00"
_UNKNOWN_SIZE = (1 << 64) - 1
#: FILETIME of 1995-01-01 and 2100-01-01: a recovered job's times lie between.
_PLAUSIBLE = (124_334_016_000_000_000, 157_469_184_000_000_000)


class RecordError(Exception):
    """The bytes are not the record that was expected."""


@dataclass(slots=True)
class FileRecord:
    """One file of a job; a field that was not read is None."""

    offset: int | None
    values: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class JobRecord:
    """One job. A queue file holds its files inside (``files``); ``qmgr.db`` lists their ids (``file_ids``)."""

    offset: int | None
    values: dict[str, Any] = field(default_factory=dict)
    file_ids: list[str] = field(default_factory=list)
    files: list[FileRecord] = field(default_factory=list)


def _unpack(data: Buffer, layout: str, offset: int) -> tuple[Any, ...]:
    if offset < 0 or offset + struct.calcsize(layout) > len(data):
        raise RecordError
    return struct.unpack_from(layout, data, offset)


def _decode(units: bytes) -> str:
    """The text of UTF-16 units that end in a NUL and hold no other."""
    if len(units) < 2 or units[-2:] != b"\x00\x00":  # noqa: PLR2004
        raise RecordError
    text = units[:-2].decode("utf-16-le", errors="replace")
    if "\x00" in text:
        raise RecordError
    return text


def _string(data: Buffer, offset: int) -> tuple[str, int]:
    """A counted UTF-16 string, the count including its NUL, and the offset after it."""
    (units,) = _unpack(data, "<I", offset)
    end = offset + 4 + units * 2
    if not 1 <= units <= _MAX_UNITS or end > len(data):
        raise RecordError
    return _decode(data[offset + 4 : end]), end


def _string_ending_at(data: Buffer, low: int, end: int) -> tuple[int, str] | None:
    """The shortest counted string that ends at ``end`` and starts at or after ``low``."""
    for units in range(1, min((end - low - 4) // 2, _MAX_UNITS) + 1):
        start = end - 4 - units * 2
        if struct.unpack_from("<I", data, start)[0] != units:
            continue
        try:
            return start, _decode(data[start + 4 : end])
        except RecordError:
            continue
    return None


def _guid(data: Buffer, offset: int) -> str:
    if offset < 0 or offset + 16 > len(data):
        raise RecordError
    return str(uuid.UUID(bytes_le=bytes(data[offset : offset + 16])))


def _control(data: Buffer, offset: int) -> tuple[dict[str, Any], int]:
    """Type, priority, state, id, names, owner and notify flags."""
    job_type, priority, state = _unpack(data, "<III", offset)
    values: dict[str, Any] = {"job_type": job_type, "priority": priority, "state": state, "job_id": _guid(data, offset + 16)}
    offset += _CONTROL_HEAD
    for name in ("job_name", "description", "notify_program", "notify_arguments", "owner_sid"):
        values[name], offset = _string(data, offset)
    (values["notify_flags"],) = _unpack(data, "<I", offset)
    return values, offset + 4


def _retry_and_times(data: Buffer, offset: int, *, with_transient: bool) -> tuple[dict[str, Any], int]:
    transient = None
    if with_transient:
        (transient,) = _unpack(data, "<I", offset)
        offset += 4
    delay, timeout, created, modified, completed = _unpack(data, "<IIQQQ", offset)
    offset += struct.calcsize("<IIQQQ") + 22
    (expires,) = _unpack(data, "<Q", offset)
    values = {
        "transient_error_count": transient,
        "retry_delay": delay,
        "no_progress_timeout": timeout,
        "created": created,
        "modified": modified,
        "transfer_completed": completed,
        "expiration": expires,
    }
    return values, offset + 8


def _consistent(values: dict[str, Any]) -> bool:
    """Whether all the times of one reading of the layout can be times."""
    return _times_plausible(values) and all(not values[name] or _plausible(values[name]) for name in ("transfer_completed", "expiration"))


def _metadata(data: Buffer, offset: int) -> tuple[dict[str, Any], int]:
    """Errors, retry settings and times (FILETIME, 0 for unset).

    A job with errors may have no transient error count. The reading whose times are all plausible is taken; when both
    or neither are, neither the counts nor the times are given (``metadata_ambiguous``).
    """
    (errors,) = _unpack(data, "<I", offset)
    if errors > _MAX_ERRORS:
        raise RecordError
    offset += 4 + errors * _ERROR_SIZE
    if not errors:
        values, end = _retry_and_times(data, offset, with_transient=True)
        return {"error_count": errors, **values}, end
    readings = []
    for with_transient in (True, False):
        try:
            readings.append(_retry_and_times(data, offset, with_transient=with_transient))
        except RecordError:
            continue
    consistent = [reading for reading in readings if _consistent(reading[0])]
    if len(consistent) == 1:
        values, end = consistent[0]
        return {"error_count": errors, **values}, end
    if not readings:
        raise RecordError
    return {"error_count": errors, "metadata_ambiguous": True, "consistent_readings": len(consistent)}, min(end for _, end in readings)


def _file_after_paths(data: Buffer, offset: int) -> tuple[dict[str, Any], int]:
    transferred, total = _unpack(data, "<QQ", offset)
    values: dict[str, Any] = {"bytes_transferred": transferred, "bytes_total": total}
    values["drive"], offset = _string(data, offset + _FILE_SIZES)
    values["volume"], offset = _string(data, offset)
    if offset + _FILE_TAIL <= len(data):
        (values["volume_serial"],) = struct.unpack_from("<I", data, offset + 4)
        (values["remote_modified"],) = struct.unpack_from("<Q", data, offset + _FILE_TAIL - 8)
        offset += _FILE_TAIL
    return values, offset


def read_file(data: Buffer, offset: int) -> tuple[dict[str, Any], int]:
    """The file record at ``offset`` and where the fields read here end."""
    paths: dict[str, Any] = {}
    start = offset
    for name in ("local_path", "url", "temp_path"):
        paths[name], start = _string(data, start)
    values, end = _file_after_paths(data, start)
    return {**paths, **values}, end


def read_job(data: Buffer, offset: int, *, ids: bool) -> tuple[JobRecord, int]:
    """The job whose type field is at ``offset``; ``ids`` for ``qmgr.db``, whose jobs list their files by GUID."""
    values, position = _control(data, offset)
    job = JobRecord(offset=offset, values=values)
    marker = data.find(FILES, position, position + _SEARCH)
    if marker < 0:
        raise RecordError
    (count,) = _unpack(data, "<I", marker + MARKER_SIZE)
    if count > _MAX_FILES:
        raise RecordError
    job.values["file_count"] = count
    position = marker + MARKER_SIZE + 4
    for _ in range(count):
        if ids:
            job.file_ids.append(_guid(data, position))
            position += 16
            continue
        file_values, end = read_file(data, position)
        job.files.append(FileRecord(offset=position, values=file_values))
        position = end + _QUEUE_FILE_TAIL
    closing = data.find(FILES, position, position + _SEARCH)
    if closing < 0:
        raise RecordError
    metadata, end = _metadata(data, closing + MARKER_SIZE)
    job.values.update(metadata)
    return job, end


def _plausible(filetime: int) -> bool:
    low, high = _PLAUSIBLE
    return low <= filetime < high


def _times_plausible(values: dict[str, Any]) -> bool:
    if values.get("metadata_ambiguous"):
        # Two readings that both fit are a job; none that fits is no evidence of one.
        return bool(values["consistent_readings"])
    return _plausible(values["created"]) and _plausible(values["modified"]) and values["created"] <= values["modified"]


def _values_plausible(values: dict[str, Any]) -> bool:
    return values["job_type"] <= 2 and values["priority"] <= 3 and values["state"] <= 8  # noqa: PLR2004 -- what BITS defines


def read_blob_job(blob: bytes) -> JobRecord:
    """The job of a ``Blob`` of the ``Jobs`` table."""
    if blob[:MARKER_SIZE] not in DATABASE_JOBS:
        raise RecordError
    job, _ = read_job(blob, MARKER_SIZE, ids=True)
    job.offset = None
    return job


def read_blob_file(blob: bytes) -> FileRecord:
    """The file of a ``Blob`` of the ``Files`` table."""
    if blob[:MARKER_SIZE] != DATABASE_FILE:
        raise RecordError
    values, _ = read_file(blob, MARKER_SIZE)
    return FileRecord(offset=None, values=values)


def _job_within(data: Buffer, start: int, end: int, *, ids: bool) -> tuple[JobRecord, int]:
    """The job at ``start`` read from the bytes before ``end`` only, so that nothing of a following record is taken."""
    job, after = read_job(data[start:end], 0, ids=ids)
    job.offset = start
    for item in job.files:
        item.offset = None if item.offset is None else item.offset + start
    return job, after + start


@dataclass(slots=True)
class Queue:
    """What the lists of a queue file give: the jobs, the offsets of those that do not read, and where reading stopped."""

    jobs: list[JobRecord] = field(default_factory=list)
    broken: list[int] = field(default_factory=list)
    end: int = 0
    complete: bool = False


def _read_list(data: Buffer, at: int, queue: Queue) -> int:
    """One job list of a queue file, from its opening marker to the end of its closing one."""
    if data[at : at + MARKER_SIZE] != JOB_LIST:
        raise RecordError
    (count,) = _unpack(data, "<I", at + MARKER_SIZE)
    at += MARKER_SIZE + 4
    separator = data[at : at + MARKER_SIZE]
    if count and separator not in LEGACY_JOBS:
        raise RecordError
    for _ in range(count):
        raise_if_canceled("reading a BITS queue")
        while data[at : at + MARKER_SIZE] == separator:
            at += MARKER_SIZE
        end = data.find(separator, at)
        if end < 0:
            raise RecordError
        try:
            job, _ = _job_within(data, at, end, ids=False)
            queue.jobs.append(job)
        except RecordError:
            queue.broken.append(at)
        queue.end = at = end
    while count and data[at : at + MARKER_SIZE] == separator:
        at += MARKER_SIZE
    if data[at : at + MARKER_SIZE] != JOB_LIST:
        raise RecordError
    return at + MARKER_SIZE


def read_queue(data: Buffer) -> Queue:
    """The listed jobs of a queue file. When the lists cannot be followed to their end, the jobs read so far are kept.

    Raises ``RecordError`` when the file is not a queue file.
    """
    # The queue file marker follows the file's GUID, on Windows Server 2012 R2 after 8 more bytes of zero.
    start = next((start for start in (MARKER_SIZE, MARKER_SIZE + 8) if data[start : start + MARKER_SIZE] == QUEUE_FILE), None)
    if start is None:
        raise RecordError
    at = start + MARKER_SIZE
    queue = Queue(end=at)
    try:
        while data[at : at + MARKER_SIZE] != QUEUE_FILE:
            queue.end = at = _read_list(data, at, queue)
    except RecordError:
        return queue
    at += MARKER_SIZE
    if data[at : at + MARKER_SIZE] == data[:MARKER_SIZE]:
        at += MARKER_SIZE
    queue.end, queue.complete = at, True
    return queue


class _Claimed:
    """The byte ranges already read as records."""

    def __init__(self, end: int) -> None:
        self.ranges = [(0, end)] if end else []

    def add(self, start: int, end: int) -> None:
        self.ranges.append((start, end))

    def holds(self, offset: int) -> bool:
        return any(start <= offset < end for start, end in self.ranges)

    def end_before(self, offset: int) -> int:
        return max((end for _, end in self.ranges if end <= offset), default=0)


def _occurrences(data: Buffer, marker: bytes) -> Iterator[int]:
    at = data.find(marker)
    while at >= 0:
        raise_if_canceled("searching a BITS file")
        yield at
        at = data.find(marker, at + 1)


def recover(data: Buffer, *, listed_end: int = 0) -> tuple[list[JobRecord], list[tuple[str | None, FileRecord]]]:
    """The jobs, and the files of ``qmgr.db`` with their confirmed id, found in the bytes outside ``[0, listed_end)``."""
    claimed = _Claimed(listed_end)
    jobs = _whole_jobs(data, claimed)
    jobs.extend(_partial_jobs(data, claimed))
    files: list[tuple[str | None, FileRecord]] = []
    for at in _occurrences(data, DATABASE_FILE):
        if claimed.holds(at):
            continue
        try:
            values, _ = read_file(data, at + MARKER_SIZE)
        except RecordError:
            continue
        files.append((_row_id(data, at), FileRecord(offset=at + MARKER_SIZE, values=values)))
    return jobs, files


def _row_id(data: Buffer, marker_at: int) -> str | None:
    """The ``Id`` of the ``Files`` row around the blob, when the record's header still confirms it."""
    id_at = marker_at - 6 - 16
    if id_at < len(_FILES_ROW_HEADER) or data[id_at - len(_FILES_ROW_HEADER) : id_at] != _FILES_ROW_HEADER:
        return None
    return _guid(data, id_at)


def _whole_jobs(data: Buffer, claimed: _Claimed) -> list[JobRecord]:
    jobs = []
    matches = _JOB_MARKER.finditer(data)
    following = next(matches, None)
    while following is not None:
        raise_if_canceled("searching a BITS file")
        match, following = following, next(matches, None)
        start = match.end()
        if claimed.holds(start):
            continue
        # A job ends before the next job marker.
        limit = min(len(data) if following is None else following.start(), start + _SEARCH)
        try:
            job, end = _job_within(data, start, limit, ids=match.group() in DATABASE_JOBS)
        except RecordError:
            continue
        if _values_plausible(job.values) and _times_plausible(job.values):
            claimed.add(start, end)
            jobs.append(job)
    return jobs


def _partial_jobs(data: Buffer, claimed: _Claimed) -> list[JobRecord]:
    """Jobs whose start was overwritten, found by the closing files marker and the plausible times after it."""
    anchors = [at for at in _occurrences(data, FILES) if not claimed.holds(at)]
    used: set[int] = set()
    jobs = []
    for index, files_end in enumerate(anchors):
        if files_end in used:
            continue
        try:
            metadata, end = _metadata(data, files_end + MARKER_SIZE)
        except RecordError:
            continue
        if not _times_plausible(metadata):
            continue
        used.add(files_end)
        opening = next((at for at in reversed(anchors[:index]) if at not in used), None)
        job = None if opening is None else _whole_files(data, opening, files_end)
        if job is not None:
            used.add(opening)  # type: ignore[arg-type]
            start = _control_backwards(data, opening, claimed.end_before(opening), job)  # type: ignore[arg-type]
        else:
            job = JobRecord(offset=None)
            start = _files_backwards(data, files_end, claimed.end_before(files_end), job)
        if not (job.values.get("owner_sid") or job.files or job.file_ids):
            continue
        job.offset = start
        job.values.update(metadata)
        claimed.add(start, end)
        jobs.append(job)
    return jobs


def _whole_files(data: Buffer, start: int, end: int) -> JobRecord | None:
    """The files between two markers, when they read as ids or as records that end exactly at the second."""
    if end - start < MARKER_SIZE + 4:
        return None
    (count,) = struct.unpack_from("<I", data, start + MARKER_SIZE)
    position = start + MARKER_SIZE + 4
    if not 0 < count <= _MAX_FILES:
        return None
    job = JobRecord(offset=None, values={"file_count": count})
    if end - position == count * 16:
        job.file_ids = [_guid(data, position + index * 16) for index in range(count)]
        return job
    for _ in range(count):
        try:
            values, after = read_file(data, position)
        except RecordError:
            return None
        job.files.append(FileRecord(offset=position, values=values))
        position = after + _QUEUE_FILE_TAIL
    return job if position == end else None


def _control_backwards(data: Buffer, files_start: int, low: int, job: JobRecord) -> int:
    """Fill the fields before the files of ``job``, read backwards as far as they are intact; return where they start."""
    found = data.rfind(_SID_START, max(low, files_start - _OWNER_SEARCH), files_start)
    if found < 4 or found - 4 < low:  # noqa: PLR2004
        return files_start
    try:
        owner, after = _string(data, found - 4)
        (flags,) = _unpack(data, "<I", after)
    except RecordError:
        return files_start
    job.values.update(owner_sid=owner, notify_flags=flags)
    start = found - 4
    for name in ("notify_arguments", "notify_program", "description", "job_name"):
        previous = _string_ending_at(data, low, start)
        if previous is None:
            return start
        start, job.values[name] = previous
    head = start - _CONTROL_HEAD
    if head >= low:
        job_type, priority, state = struct.unpack_from("<III", data, head)
        if _values_plausible({"job_type": job_type, "priority": priority, "state": state}):
            job.values.update(job_type=job_type, priority=priority, state=state, job_id=_guid(data, head + 16))
            return head
    return start


def _files_backwards(data: Buffer, end: int, low: int, job: JobRecord) -> int:
    """Queue file records backwards from ``end``, each until one is cut off; return where the earliest starts."""
    cursor = end
    while len(job.files) < _MAX_FILES:
        volume_end = cursor - _FILE_TAIL - _QUEUE_FILE_TAIL
        volume = _string_ending_at(data, low, volume_end) if volume_end > low else None
        drive = volume and _string_ending_at(data, low, volume[0])
        if not drive or drive[0] - _FILE_SIZES < low:
            break
        sizes = drive[0] - _FILE_SIZES
        values, _ = _file_after_paths(data, sizes)
        start, complete = sizes, True
        for name in ("temp_path", "url", "local_path"):
            previous = _string_ending_at(data, low, start)
            if previous is None:
                complete = False
                break
            start, values[name] = previous
        job.files.insert(0, FileRecord(offset=start, values=values))
        cursor = start
        if not complete:
            values["damaged"] = True
            break
    return cursor
