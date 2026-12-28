# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``evtx_dump.records`` (docs/mcp/06-evidence-access.md「Windowsイベントログ」「結果の網羅性」, ADR-0185).

The columns and the argv of ``evtx_dump``, the record one line of its output gives, and what a file's chunks say about how many records
``evtx_dump`` should have printed: a scan of the 64 KiB positions it reads, and the comparison of the rows it printed with the record
numbers each chunk header states. Nothing here starts a process or opens a job: :mod:`atoami.runners.files.file_job` does.
"""

from __future__ import annotations

import json
import re
import struct
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from atoami.runners.memory.adhoc import validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

TOOL = "evtx_dump.records"
TOOLS_KEY = "evtx_dump"
#: evtx_dump 0.16 and later exit with this code when records or chunks could not be read, after writing what it read (ADR-0256).
EXIT_RECORDS_UNREADABLE = 3
DISPLAY_NAME = "evtx_dump"

COLUMNS: tuple[tuple[str, str], ...] = (
    ("source_file", "text"),
    ("record_id", "integer"),
    ("timestamp", "datetime"),
    ("channel", "text"),
    ("event_id", "integer"),
    ("provider", "text"),
    ("computer", "text"),
    ("event_level", "integer"),
    ("system_process_id", "integer"),
    ("system_thread_id", "integer"),
    ("user_id", "text"),
    ("event_data", "text"),
    ("user_data", "text"),
)

#: The signatures of the file header and of a chunk, the sizes of the layout, and the value an unwritten record number or identifier has.
_FILE_MAGIC = b"ElfFile\x00"
_CHUNK_MAGIC = b"ElfChnk\x00"
_FILE_HEADER_BYTES = 4096
_CHUNK_BYTES = 65536
_CHUNK_HEADER_BYTES = 128
#: The four fields at the front of a chunk header that count its records: record numbers at 8 and 16, identifiers at 24 and 32.
_RANGE_FIELDS_END = 40
#: The offset of the last record's data (u32) and the bytes a chunk must have for it to be read.
_LAST_RECORD_OFFSET = 44
_LAST_RECORD_OFFSET_END = 48
_UNSET = 2**64 - 1
#: Where the records of a chunk start and where its header says its free space does, and the signature and smallest size of a record
#: (signature, size, number, time, and the copy of the size at its end).
_RECORDS_START = 512
_FREE_SPACE_OFFSET = 48
_RECORD_MAGIC = b"\x2a\x2a\x00\x00"
_MIN_RECORD_BYTES = 28

#: The most records a 64 KiB chunk can hold: its first 512 bytes are the header and the table of strings, and a record is at least 24 bytes (a signature, its
#: size, its number, its time). A chunk whose header states more records than this is not telling the truth, whatever its checksum says.
MAX_RECORDS_PER_CHUNK = (_CHUNK_BYTES - 512) // 24

#: The largest integer a column keeps: the unsigned 64-bit values of the log (record numbers, process IDs); anything beyond is not read.
_INTEGER_LIMIT = 2**64

#: How many positions and standard-error lines a result lists; the counts stay whole.
MAX_LISTED = 100

#: The statuses of one file (06章「結果の網羅性」).
READABLE = "readable"
UNPARSEABLE = "unparseable"
TOOL_FAILED = "tool_failed"

_VERSION = re.compile(r"\d+(?:\.\d+)+")


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run: the tool takes no argument."""
    validate_each_argument({TOOL: {}}, tool, args)


def build_command(*, evtx_dump_path: Path, target: Path) -> list[str]:
    """The argv of ``evtx_dump``: one file; on standard output a ``Record N`` line and one line of JSON per record."""
    return [str(evtx_dump_path), "-o", "json", "--no-indent", str(target)]


def tool_version(output: str) -> str | None:
    """The first version number in ``evtx_dump --version``'s output (``EVTX Parser 0.15.1``), or ``None`` when it has none."""
    found = _VERSION.search(output)
    return found.group(0) if found else None


#: The line ``evtx_dump -o json`` prints before each record, with the number in the record's header.
_RECORD_LINE = re.compile(r"Record (\d+)\s*")


def numbered_lines(lines: Iterable[str]) -> Iterator[tuple[int | None, str]]:
    """``(header record number, line)`` of each other non-blank line in the output of ``evtx_dump -o json --no-indent``.

    A record is one line that starts with ``{``, so no value in it can be taken for a ``Record`` line. A number belongs to the next
    line only; a line without one has ``None``.
    """
    number: int | None = None
    for line in lines:
        if match := _RECORD_LINE.fullmatch(line):
            number = int(match[1])
            continue
        current, number = number, None
        if line.strip():
            yield current, line


def _attribute(system: dict[str, Any], name: str, key: str) -> Any:  # noqa: ANN401 -- a value of the printed JSON
    """``System.<name>["#attributes"].<key>``; ``evtx_dump`` keeps these elements' values in their attributes."""
    element = system.get(name)
    if not isinstance(element, dict):
        return None
    attributes = element.get("#attributes")
    return attributes.get(key) if isinstance(attributes, dict) else element.get(key)


def _integer(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, dict):
        # An ``EventID`` with ``Qualifiers`` is an object whose number is ``#text``.
        value = value.get("#text")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if -_INTEGER_LIMIT < value < _INTEGER_LIMIT else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= len(str(_INTEGER_LIMIT)):
        number = int(value)
        return number if number < _INTEGER_LIMIT else None
    return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else (None if value is None or isinstance(value, dict | list) else str(value))


def _time(value: object) -> str | None:
    """An ISO 8601 time with a zone, as ``evtx_dump`` prints ``SystemTime``; anything else is a missing value rather than the job's failure."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return value if parsed.tzinfo is not None else None


def _json_text(value: object) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def record_of(event: object, source_file: str) -> dict[str, Any]:
    """The values of one printed record's columns; a value the record lacks is missing, and the row stays (06章「Windowsイベントログ」)."""
    event = event if isinstance(event, dict) else {}
    root: dict[str, Any] = event["Event"] if isinstance(event.get("Event"), dict) else event
    system: dict[str, Any] = root["System"] if isinstance(root.get("System"), dict) else {}
    return {
        "source_file": source_file,
        "record_id": _integer(system.get("EventRecordID")),
        "timestamp": _time(_attribute(system, "TimeCreated", "SystemTime")),
        "channel": _text(system.get("Channel")),
        "event_id": _integer(system.get("EventID")),
        "provider": _text(_attribute(system, "Provider", "Name")),
        "computer": _text(system.get("Computer")),
        "event_level": _integer(system.get("Level")),
        "system_process_id": _integer(_attribute(system, "Execution", "ProcessID")),
        "system_thread_id": _integer(_attribute(system, "Execution", "ThreadID")),
        "user_id": _text(_attribute(system, "Security", "UserID")),
        "event_data": _json_text(root.get("EventData")),
        "user_data": _json_text(root.get("UserData")),
    }


@dataclass(slots=True)
class _Chunk:
    """One 64 KiB position of the file: how it starts and, for a signed one that has records, the ranges its header states."""

    position: int
    state: str
    partial: bool = False
    #: A signed chunk whose header is cut before the fields that count its records.
    header_cut: bool = False
    #: A signed chunk that holds no record at all (a healthy empty log has these).
    without_records: bool = False
    #: Set only for a signed chunk that has records; then ``numbers`` and ``identifiers`` are the first and last of each.
    ranged: bool = False
    numbers: tuple[int, int] = (0, 0)
    identifiers: tuple[int, int] = (0, 0)


@dataclass(slots=True)
class ChunkScan:
    """What the file header and the chunk positions say, before ``evtx_dump`` runs."""

    #: ``False`` when the file does not start with the file header: nothing of it is read.
    parseable: bool
    positions: int = 0
    chunks: list[_Chunk] = field(default_factory=list)


def _u64(data: bytes, offset: int) -> int:
    return struct.unpack_from("<Q", data, offset)[0]


def _signed_chunk(position: int, head: bytes, *, partial: bool) -> _Chunk:
    chunk = _Chunk(position, "signed", partial=partial)
    if len(head) < _RANGE_FIELDS_END:
        chunk.header_cut = True
        return chunk
    numbers = (_u64(head, 8), _u64(head, 16))
    identifiers = (_u64(head, 24), _u64(head, 32))
    if identifiers == (_UNSET, _UNSET):
        # A chunk with no record is told by its identifiers and the empty position of its last record, before its numbers are looked at;
        # a header cut before that position cannot tell, so the chunk is not counted either way.
        if len(head) < _LAST_RECORD_OFFSET_END:
            chunk.header_cut = True
            return chunk
        if struct.unpack_from("<I", head, _LAST_RECORD_OFFSET)[0] == 0:
            chunk.without_records = True
            return chunk
    chunk.ranged, chunk.numbers, chunk.identifiers = True, numbers, identifiers
    return chunk


def scan(path: Path, check: Callable[[], None]) -> ChunkScan:
    """Scan the file the way ``evtx_dump`` walks it: the header, then each 64 KiB position after it (the last may be shorter).

    A position with the chunk signature is ``signed`` and only its header is read; one without it is read whole to tell an all-zero
    position (``empty``) from one that holds something (``damaged``). The header's own chunk count is not used: it is not updated
    until the log is closed. ``check`` is the job's look at its deadline and at a stop request (it raises); it is called before each position
    is read, as a file the size of a disk would otherwise be scanned past either.
    """
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size < _FILE_HEADER_BYTES or handle.read(len(_FILE_MAGIC)) != _FILE_MAGIC:
            return ChunkScan(parseable=False)
        positions = -(-(size - _FILE_HEADER_BYTES) // _CHUNK_BYTES)
        result = ChunkScan(parseable=True, positions=positions)
        for position in range(positions):
            check()
            start = _FILE_HEADER_BYTES + position * _CHUNK_BYTES
            length = min(_CHUNK_BYTES, size - start)
            partial = length < _CHUNK_BYTES
            handle.seek(start)
            head = handle.read(min(_CHUNK_HEADER_BYTES, length))
            if head[: len(_CHUNK_MAGIC)] == _CHUNK_MAGIC:
                result.chunks.append(_signed_chunk(position, head, partial=partial))
                continue
            whole = head + handle.read(length - len(head))
            result.chunks.append(_Chunk(position, "damaged" if any(whole) else "empty", partial=partial))
    return result


def header_times(path: Path, parsed: ChunkScan, check: Callable[[], None]) -> Iterator[tuple[int, int]]:
    """``(record number, FILETIME written)`` of each record header in the signed chunks (10章「ヘッダーの時刻との比較」).

    A chunk is read up to the free space its header states, or to the end of a cut file. The first record that is not whole ends
    its chunk, and a chunk whose free space offset is outside the chunk is not read.
    """
    with path.open("rb") as handle:
        for chunk in parsed.chunks:
            if chunk.state != "signed":
                continue
            check()
            handle.seek(_FILE_HEADER_BYTES + chunk.position * _CHUNK_BYTES)
            data = handle.read(_CHUNK_BYTES)
            if len(data) < _FREE_SPACE_OFFSET + 4:
                continue
            free = struct.unpack_from("<I", data, _FREE_SPACE_OFFSET)[0]
            if not _RECORDS_START <= free <= _CHUNK_BYTES:
                continue
            end = min(free, len(data))
            position = _RECORDS_START
            while position + _MIN_RECORD_BYTES <= end:
                magic, size, number, written = struct.unpack_from("<4sIQQ", data, position)
                if magic != _RECORD_MAGIC or size < _MIN_RECORD_BYTES or position + size > end:
                    break
                if struct.unpack_from("<I", data, position + size - 4)[0] != size:
                    break
                yield number, written
                position += size


def shared_number_ranges(parsed: ChunkScan) -> list[tuple[int, int]]:
    """The record numbers that the headers of two chunks or more claim."""
    shared: list[tuple[int, int]] = []
    highest = -1
    for first, last in sorted(chunk.identifiers for chunk in parsed.chunks if chunk.ranged):
        if first <= highest:
            shared.append((first, min(last, highest)))
        highest = max(highest, last)
    return shared


class RecordCounter:
    """The records ``evtx_dump`` printed for one file, held against what its chunks state (06章「結果の網羅性」).

    Each printed record is assigned to the chunk whose identifier range holds the number in its record header (the ``Record N`` line),
    not its ``EventRecordID``: the two differ in an exported log. The number of records a chunk should have comes from its
    record-number range, which is continuous where the identifiers are not. Memory grows with the chunks.
    """

    def __init__(self, parsed: ChunkScan) -> None:
        self._scan = parsed
        self.returned = 0
        self.unattributed = 0
        self._by_identifier = sorted((chunk for chunk in parsed.chunks if chunk.ranged), key=lambda chunk: chunk.identifiers)
        self._starts = [chunk.identifiers[0] for chunk in self._by_identifier]
        self._ends = [chunk.identifiers[1] for chunk in self._by_identifier]
        self._counts = [0] * len(self._by_identifier)

    def add(self, header_number: int | None) -> None:
        """Count one printed record, assigned to a chunk by the number in its header."""
        self.returned += 1
        if header_number is None:
            self.unattributed += 1
            return
        index = bisect_right(self._starts, header_number) - 1
        if index < 0 or header_number > self._ends[index]:
            self.unattributed += 1
            return
        self._counts[index] += 1

    def _reason_not_to_count(self) -> str | None:
        ranged = self._by_identifier
        if any(_invalid(chunk) for chunk in ranged):
            return "range_invalid"
        by_number = sorted(ranged, key=lambda chunk: chunk.numbers)
        overlaps_by_number = any(later.numbers[0] <= earlier.numbers[1] for earlier, later in pairwise(by_number))
        overlaps_by_identifier = any(later.identifiers[0] <= earlier.identifiers[1] for earlier, later in pairwise(ranged))
        if overlaps_by_number or overlaps_by_identifier:
            return "ranges_overlap"
        if any(chunk.header_cut for chunk in self._scan.chunks):
            return "tail_header_truncated"
        if self.unattributed:
            return "record_id_unattributed"
        if any(count > _expected_in(chunk) for count, chunk in zip(self._counts, ranged, strict=True)):
            return "returned_exceeds_expected"
        return None

    def entry(self) -> dict[str, Any]:
        """The ``records`` of the file's coverage: the counts, or the reason none can be given."""
        reason = self._reason_not_to_count()
        if reason is not None:
            return {"reliable": False, "reason": reason, "unattributed": self.unattributed}
        by_number = sorted(self._by_identifier, key=lambda chunk: chunk.numbers)
        gaps = sum(max(0, later.numbers[0] - earlier.numbers[1] - 1) for earlier, later in pairwise(by_number))
        lost_positions = [chunk for chunk in self._scan.chunks if chunk.state in {"empty", "damaged"}]
        if gaps > len(lost_positions) * MAX_RECORDS_PER_CHUNK:
            # The records the numbers skip must fit the positions that hold nothing readable; a skip no such position could hold is not a loss we can count.
            return {"reliable": False, "reason": "gap_unexplained", "unattributed": self.unattributed}
        shortfall = sum(max(0, _expected_in(chunk) - count) for count, chunk in zip(self._counts, self._by_identifier, strict=True))
        expected = sum(_expected_in(chunk) for chunk in self._by_identifier) + gaps
        return {
            "reliable": True,
            "expected": expected,
            "returned": self.returned,
            "missing": shortfall + gaps,
            "unattributed": 0,
            "missing_is_lower_bound": bool(lost_positions),
        }


def _invalid(chunk: _Chunk) -> bool:
    numbers, identifiers = chunk.numbers, chunk.identifiers
    if _UNSET in (*numbers, *identifiers) or numbers[0] > numbers[1] or identifiers[0] > identifiers[1]:
        return True
    # A range no 64 KiB chunk could hold is invalid, whatever the checksum of the header says.
    return numbers[1] - numbers[0] + 1 > MAX_RECORDS_PER_CHUNK


def _expected_in(chunk: _Chunk) -> int:
    return chunk.numbers[1] - chunk.numbers[0] + 1


def chunks_entry(parsed: ChunkScan) -> dict[str, Any]:
    """The ``chunks`` of the file's coverage: the positions, how many are signed, and the numbers of those that are not."""
    return {
        "positions": parsed.positions,
        "signed": sum(1 for chunk in parsed.chunks if chunk.state == "signed"),
        "without_records": sum(1 for chunk in parsed.chunks if chunk.without_records),
        "empty": [chunk.position for chunk in parsed.chunks if chunk.state == "empty"][:MAX_LISTED],
        "damaged": [chunk.position for chunk in parsed.chunks if chunk.state == "damaged"][:MAX_LISTED],
        "partial": [chunk.position for chunk in parsed.chunks if chunk.partial][:MAX_LISTED],
    }


def has_problem(status: str, chunks: dict[str, Any] | None, records: dict[str, Any] | None, *, partial: bool = False) -> bool:
    """A file is a problem when it was not read, or the tool says it read it only in part (exit 3), or its chunks or counts show something lost or unknown (06章「結果の網羅性」)."""
    if status != READABLE or partial:
        return True
    if chunks is not None and (chunks["damaged"] or chunks["partial"]):
        return True
    return records is not None and (not records["reliable"] or bool(records["missing"]))


def summary_counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    """The ``coverage.summary`` counts of this tool, from each file's entry."""
    return {
        "unparseable": sum(1 for entry in entries if entry["status"] == UNPARSEABLE),
        "tool_failed": sum(1 for entry in entries if entry["status"] == TOOL_FAILED),
    }
