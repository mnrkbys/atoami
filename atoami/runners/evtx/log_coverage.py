# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What each event log file covers: ``event_log_coverage``, one row per ``.evtx`` (ADR-0284, docs/design/10-normalized-schema.md).

The row holds what was read of the file and mechanical comparisons of its record numbers and times. It never says that a log was
overwritten, cleared, tampered with or continuous.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Container
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from atoami.core.failure import free_space_below_threshold
from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner
from atoami.runners.evtx.common import collect_evtx_files, utc_timestamp_and_unix_ms
from atoami.runners.evtx.evtx_dump import EXIT_RECORDS_UNREADABLE, W_EVTX_RECORDS_UNREADABLE
from atoami.runners.files.evtx import RecordCounter, header_times, record_of, scan, shared_number_ranges
from atoami.runners.tool_exec import require_input_dir, require_tool, require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.base import RunContext
    from atoami.runners.files.evtx import ChunkScan

STATUS_EMPTY = "empty"
STATUS_READ = "read"
STATUS_PARTIAL = "partial"
STATUS_UNREADABLE = "unreadable"

#: The most entries each JSON column holds; the counts beside them are of everything.
MAX_DETAILS = 100
#: A record number step back in time is counted only when it is longer than this.
REVERSAL_THRESHOLD_MS = 1000
_PERCENTILES = {"interval_median_ms": 50, "interval_p95_ms": 95, "interval_p99_ms": 99}
_FLAGS_OFFSET = 120
_FLAG_DIRTY = 0x1
_FLAG_FULL = 0x2
_BATCH = 5_000
#: The largest number a column holds. ``EventRecordID`` is unsigned, so a negative or a larger number is not one to compare.
_MAX_INTEGER = 2**63 - 1
#: The line ``evtx_dump -o json`` prints before each record, with the number in the record's header.
_RECORD_LINE = re.compile(r"Record (\d+)\s*")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
#: A FILETIME counts 100 ns from 1601; this many microseconds of it pass before 1970.
_FILETIME_EPOCH_US = 11_644_473_600 * 1_000_000
#: The last microsecond of year 9999, the latest time that can be written out.
_MAX_TIME_US = 253_402_300_799_999_999
#: A header time and ``TimeCreated`` this far apart, or farther, differ.
HEADER_GAP_THRESHOLD_US = 1_000_000


class _EveryExitCode(Container[int]):
    """Every exit of the tool is an answer about the file here; it is read from the completed process."""

    def __contains__(self, code: object) -> bool:
        return True


def channel_of_file_name(name: str) -> str:
    """The channel a log's file name stands for: without ``.evtx``, ``%4`` being how Windows writes ``/``."""
    stem = name[: -len(".evtx")] if name.lower().endswith(".evtx") else name
    return stem.replace("%4", "/")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _header_flags(path: Path) -> int:
    with path.open("rb") as handle:
        handle.seek(_FLAGS_OFFSET)
        return int.from_bytes(handle.read(4), "little")


def _printed_records(output_path: Path) -> Iterator[tuple[int | None, dict[str, Any]]]:
    """``(header record number, record)`` of each record in the output of ``evtx_dump -o json --no-indent``.

    A record is one line that starts with ``{``, so no value in it can be taken for a ``Record`` line. A number belongs to the next
    record only.
    """
    number: int | None = None
    with output_path.open(encoding="utf-8-sig") as handle:
        for line in handle:
            if match := _RECORD_LINE.fullmatch(line):
                number = int(match[1])
                continue
            # The number is used up by the line that follows it, whatever that line is.
            current, number = number, None
            if not line.strip():
                continue
            value = json.loads(line)
            if isinstance(value, dict):
                yield current, value


def _record_rows(
    output_path: Path,
    source_file: str,
    counter: RecordCounter,
) -> Iterator[tuple[str, int | None, str | None, int | None, str, int | None, int | None]]:
    """``(channel, record_id, time, unix_ms, computer, header_id, time_us)`` of each printed record; an absent channel or computer is ``""``."""
    for index, (printed_id, event) in enumerate(_printed_records(output_path)):
        if index % _BATCH == 0:
            raise_if_canceled("EvtxLogCoverageRunner was reading records")
        record = record_of(event, source_file)
        # A chunk header states the numbers its record headers have. EventRecordID differs from them in an exported log.
        counter.add(printed_id)
        time: str | None = None
        unix_ms: int | None = None
        time_us: int | None = None
        if record["timestamp"] is not None:
            try:
                time, unix_ms = utc_timestamp_and_unix_ms(record["timestamp"])
                time_us = (datetime.fromisoformat(time) - _EPOCH) // timedelta(microseconds=1)
            except ValueError:
                time = unix_ms = None
        number = record["record_id"]
        if number is not None and not 0 <= number <= _MAX_INTEGER:
            number = None
        header_id = None if printed_id is None or printed_id > _MAX_INTEGER else printed_id
        yield record["channel"] or "", number, time, unix_ms, record["computer"] or "", header_id, time_us


def _header_rows(evtx_file: Path, parsed: ChunkScan) -> Iterator[tuple[int, int | None]]:
    """``(header_id, time_us)`` of each record header; a time before 1970 or after year 9999 is ``None``."""
    for number, written in header_times(evtx_file, parsed, lambda: raise_if_canceled("EvtxLogCoverageRunner was reading record headers")):
        if number > _MAX_INTEGER:
            continue
        time_us = written // 10 - _FILETIME_EPOCH_US
        yield number, time_us if 0 <= time_us <= _MAX_TIME_US else None


def _header_comparison(conn: sqlite3.Connection, shared: list[tuple[int, int]]) -> dict[str, Any]:
    """The record header times against ``TimeCreated``, paired by the header's record number (10章「ヘッダーの時刻との比較」)."""
    # Without it each shared range is a scan of every header.
    conn.execute("CREATE INDEX headers_by_number ON headers (header_id)")
    conn.executemany(
        "DELETE FROM headers WHERE header_id BETWEEN ? AND ?",
        [(first, min(last, _MAX_INTEGER)) for first, last in shared if first <= _MAX_INTEGER],
    )
    # A number that two headers or two printed records have could pair the wrong two, so it pairs none.
    conn.execute(
        "CREATE TABLE compared AS SELECT header_id, record_id, time, header_us, header_us - time_us AS gap"
        " FROM (SELECT header_id, record_id, time, time_us FROM records WHERE header_id IS NOT NULL GROUP BY header_id HAVING COUNT(*) = 1)"
        " JOIN (SELECT header_id, MIN(time_us) AS header_us FROM headers GROUP BY header_id HAVING COUNT(*) = 1) USING (header_id)"
        " WHERE time_us >= 0 AND header_us IS NOT NULL",
    )
    compared = _scalar(conn, "SELECT COUNT(*) FROM compared")
    if not compared:
        return {"header_time_compared_count": 0}
    conn.execute("DELETE FROM compared WHERE ABS(gap) < ?", (HEADER_GAP_THRESHOLD_US,))
    count, largest = conn.execute("SELECT COUNT(*), MAX(ABS(gap)) FROM compared").fetchone()
    listed = conn.execute("SELECT header_id, record_id, time, header_us, gap FROM compared ORDER BY header_id LIMIT ?", (MAX_DETAILS,))
    return {
        "header_time_compared_count": compared,
        "header_time_gap_count": count,
        "max_header_time_gap_ms": None if largest is None else largest // 1000,
        "header_time_gaps": _json(
            [
                {
                    "header_record_id": header_id,
                    "record_id": record_id,
                    "time": time,
                    "header_time": utc_timestamp_and_unix_ms((_EPOCH + timedelta(microseconds=header_us)).isoformat())[0],
                    "milliseconds": gap // 1000 if gap >= 0 else -(-gap // 1000),
                }
                for header_id, record_id, time, header_us, gap in listed
            ],
        ),
    }


def _scalar(conn: sqlite3.Connection, sql: str) -> Any:  # noqa: ANN401 -- one value of a query
    return conn.execute(sql).fetchone()[0]


def _describe(conn: sqlite3.Connection, file_name: str) -> dict[str, Any]:
    """The columns that describe the records of one file, from the table ``records`` of them."""
    record_count, unknown_times, unknown_ids = conn.execute("SELECT COUNT(*), SUM(time IS NULL), SUM(record_id IS NULL) FROM records").fetchone()
    channels = [row[0] for row in conn.execute("SELECT DISTINCT channel FROM records WHERE channel != '' ORDER BY channel LIMIT 2")]
    channel_count = _scalar(conn, "SELECT COUNT(DISTINCT channel) FROM records WHERE channel != ''")
    computers = conn.execute(
        "SELECT computer, COUNT(*), MIN(record_id), MAX(record_id) FROM records GROUP BY computer ORDER BY MIN(record_id), computer LIMIT ?",
        (MAX_DETAILS,),
    )
    time_min, time_max, ms_min, ms_max = conn.execute("SELECT MIN(time), MAX(time), MIN(unix_ms), MAX(unix_ms) FROM records").fetchone()
    return {
        "channel": channels[0] if channel_count == 1 else (None if channel_count else channel_of_file_name(file_name)),
        "channel_from": "records" if channel_count else "file_name",
        "channel_count": channel_count,
        "record_count": record_count,
        "computer_count": _scalar(conn, "SELECT COUNT(DISTINCT computer) FROM records WHERE computer != ''"),
        "computers": _json(
            [{"computer": name or None, "count": count, "first_record_id": first, "last_record_id": last} for name, count, first, last in computers]
        ),
        "time_min": time_min,
        "time_min_unix_ms": ms_min,
        "time_max": time_max,
        "time_max_unix_ms": ms_max,
        "time_unknown_count": unknown_times or 0,
        "record_id_unknown_count": unknown_ids or 0,
    }


def _intervals(conn: sqlite3.Connection) -> dict[str, Any]:
    """The statistics of the intervals between records in time order, whatever their numbers (nearest-rank percentiles)."""
    conn.execute(
        "CREATE TABLE intervals AS SELECT unix_ms - LAG(unix_ms) OVER ordered AS length, LAG(time) OVER ordered AS start, time AS stop"
        " FROM records WHERE time IS NOT NULL WINDOW ordered AS (ORDER BY time)",
    )
    conn.execute("DELETE FROM intervals WHERE start IS NULL")
    conn.execute("CREATE INDEX intervals_by_length ON intervals (length, start)")
    count = _scalar(conn, "SELECT COUNT(*) FROM intervals")
    if not count:
        return {}
    result: dict[str, Any] = {
        column: conn.execute("SELECT length FROM intervals ORDER BY length LIMIT 1 OFFSET ?", ((percent * count + 99) // 100 - 1,)).fetchone()[0]
        for column, percent in _PERCENTILES.items()
    }
    longest, start, stop = conn.execute("SELECT length, start, stop FROM intervals ORDER BY length DESC, start LIMIT 1").fetchone()
    return {**result, "longest_interval_ms": longest, "longest_interval_start": start, "longest_interval_end": stop}


def _numbers(conn: sqlite3.Connection) -> dict[str, Any]:
    """The comparisons in record-number order, per channel; nothing when two computers share a number (the numbers are not one series)."""
    shared = conn.execute(
        "SELECT 1 FROM records WHERE record_id IS NOT NULL GROUP BY channel, record_id HAVING MIN(computer) != MAX(computer) LIMIT 1",
    ).fetchone()
    if shared is not None:
        return {"record_id_comparable": 0}

    duplicates = missing = gap_count = cross_count = reversal_count = 0
    largest_reversal: int | None = None
    gaps: list[dict[str, Any]] = []
    reversals: list[dict[str, Any]] = []
    first: tuple[int, str | None] | None = None
    last: tuple[int, str | None] | None = None
    previous: tuple[str, int, str | None, str] | None = None  # channel, number, latest time, computer
    timed: tuple[str, int, str, int, str] | None = None  # channel, number, latest time, its unix_ms, computer
    grouped = conn.execute(
        "SELECT channel, record_id, COUNT(*), MIN(time), MAX(time), MIN(unix_ms), MAX(unix_ms), MIN(computer) FROM records"
        " WHERE record_id IS NOT NULL GROUP BY channel, record_id ORDER BY channel, record_id",
    )
    for index, (channel, number, count, earliest, latest, earliest_ms, latest_ms, computer) in enumerate(grouped):
        if index % _BATCH == 0:
            raise_if_canceled("EvtxLogCoverageRunner was comparing record numbers")
        duplicates += count - 1
        first = first or (number, earliest)
        last = (number, latest)
        if previous is not None and previous[0] == channel and number > previous[1] + 1:
            absent = number - previous[1] - 1
            if previous[3] == computer:
                missing += absent
                gap_count += 1
            else:
                cross_count += 1
            if len(gaps) < MAX_DETAILS:
                gaps.append(
                    {
                        "channel": channel or None,
                        "after_record_id": previous[1],
                        "after_time": previous[2],
                        "after_computer": previous[3] or None,
                        "before_record_id": number,
                        "before_time": earliest,
                        "before_computer": computer or None,
                        "missing": absent,
                    },
                )
        previous = (channel, number, latest, computer)
        if earliest is None:
            continue
        if timed is not None and timed[0] == channel and timed[3] - earliest_ms > REVERSAL_THRESHOLD_MS:
            back = timed[3] - earliest_ms
            reversal_count += 1
            largest_reversal = back if largest_reversal is None else max(largest_reversal, back)
            if len(reversals) < MAX_DETAILS:
                reversals.append(
                    {
                        "channel": channel or None,
                        "record_id": number,
                        "time": earliest,
                        "computer": computer or None,
                        "previous_record_id": timed[1],
                        "previous_time": timed[2],
                        "previous_computer": timed[4] or None,
                        "milliseconds": back,
                    },
                )
        timed = (channel, number, latest, latest_ms, computer)

    # The two ends of a file with more than one series would belong to different ones; records without a channel are a series too.
    ends = _scalar(conn, "SELECT COUNT(DISTINCT channel) FROM records WHERE record_id IS NOT NULL") <= 1
    return {
        "record_id_comparable": 1,
        "first_record_id": first[0] if ends and first else None,
        "first_record_time": first[1] if ends and first else None,
        "last_record_id": last[0] if ends and last else None,
        "last_record_time": last[1] if ends and last else None,
        "duplicate_record_id_count": duplicates,
        # The ranges of several channels can add up to more than a column holds.
        "missing_record_id_count": missing if missing <= _MAX_INTEGER else None,
        "record_id_gap_count": gap_count,
        "cross_computer_gap_count": cross_count,
        "record_id_gaps": _json(gaps),
        "time_reversal_over_1s_count": reversal_count,
        "max_time_reversal_ms": largest_reversal,
        "time_reversals": _json(reversals),
    }


def _compare(database: Path, output_path: Path, source_file: str, evtx_file: Path, parsed: ChunkScan) -> tuple[dict[str, Any], int | None]:
    """The record columns of one file and the records its chunks state but the tool did not print (``None``: they cannot be counted)."""
    counter = RecordCounter(parsed)
    database.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(database)) as conn:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute(
                "CREATE TABLE records (channel TEXT, record_id INTEGER, time TEXT, unix_ms INTEGER, computer TEXT, header_id INTEGER, time_us INTEGER)"
            )
            conn.executemany("INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?)", _record_rows(output_path, source_file, counter))
            conn.execute("CREATE TABLE headers (header_id INTEGER, time_us INTEGER)")
            conn.executemany("INSERT INTO headers VALUES (?, ?)", _header_rows(evtx_file, parsed))
            conn.execute("CREATE INDEX records_by_number ON records (channel, record_id)")
            conn.execute("CREATE INDEX records_by_time ON records (time, unix_ms)")
            columns = _describe(conn, evtx_file.name)
            columns |= _numbers(conn)
            columns |= _intervals(conn)
            columns |= _header_comparison(conn, shared_number_ranges(parsed))
    finally:
        database.unlink(missing_ok=True)
    entry = counter.entry()
    return columns, entry["missing"] if entry["reliable"] else None


def _stop_on_full_disk(directory: Path) -> None:
    """Fail the task while the tool's output still fills the disk.

    The Worker looks at the free space after the Runner has returned, and removing each file's output gives the space back.
    """
    below, free_bytes = free_space_below_threshold(directory)
    if below:
        msg = f"E_DISK_FULL: {free_bytes} bytes free on the filesystem holding {directory}, so the output of evtx_dump may have been cut short"
        raise RuntimeError(msg)


def _status(parsed: ChunkScan, exit_code: int, record_count: int, unreadable: int | None) -> str:
    cut = any(chunk.state == "damaged" or chunk.partial for chunk in parsed.chunks)
    if exit_code == EXIT_RECORDS_UNREADABLE or cut or unreadable is None or unreadable:
        return STATUS_PARTIAL
    if record_count:
        return STATUS_READ
    # Only a file whose every position is a chunk that holds no record is known to hold none.
    signed_and_empty = all(chunk.state == "signed" and chunk.without_records for chunk in parsed.chunks)
    return STATUS_EMPTY if parsed.positions and signed_and_empty else STATUS_PARTIAL


class EvtxLogCoverageRunner(BaseRunner):
    """Runner of ``event_log_coverage``: reads each ``.evtx`` with ``evtx_dump`` and reports what the file covers."""

    #: 2 added the comparison of the record header times with ``TimeCreated``.
    runner_version = 2
    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.EVTX_DIR,)
    merge_operation = "event_log_coverage merge"

    def read_file(self, *, evtx_dump_path: Path, evtx_file: Path, source_file: str, raw_dir: Path) -> tuple[dict[str, Any], int | None]:
        """The row of one file, and the exit code of the tool (``None``: the file has no header, so the tool was not started)."""
        parsed = scan(evtx_file, lambda: raise_if_canceled("EvtxLogCoverageRunner was scanning a file"))
        row: dict[str, Any] = {
            "source_file": source_file,
            "channel": channel_of_file_name(evtx_file.name),
            "channel_from": "file_name",
            "status": STATUS_UNREADABLE,
            "file_size": evtx_file.stat().st_size,
        }
        if not parsed.parseable:
            return row, None
        flags = _header_flags(evtx_file)
        row |= {
            "header_dirty": int(bool(flags & _FLAG_DIRTY)),
            "header_full": int(bool(flags & _FLAG_FULL)),
            "chunk_count": sum(chunk.state == "signed" for chunk in parsed.chunks),
            "damaged_chunk_count": sum(chunk.state == "damaged" for chunk in parsed.chunks),
            "zero_chunk_count": sum(chunk.state == "empty" for chunk in parsed.chunks),
        }

        output_path = raw_dir / f"{source_file}.jsonl"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        completed = run_tool(
            [str(evtx_dump_path), str(evtx_file), "-o", "json", "--no-indent", "-f", str(output_path)],
            tool_name="evtx_dump",
            accepted_exit_codes=_EveryExitCode(),
        )
        _stop_on_full_disk(output_path.parent)
        if completed.returncode:
            output_path.with_name(f"{output_path.name}.stderr.txt").write_text(completed.stderr, encoding="utf-8")
        if completed.returncode not in {0, EXIT_RECORDS_UNREADABLE}:
            output_path.unlink(missing_ok=True)
            return row, completed.returncode
        require_tool_output(output_path, "evtx_dump")

        columns, unreadable = _compare(output_path.with_name(f"{output_path.name}.sqlite"), output_path, source_file, evtx_file, parsed)
        # The records themselves are what event_timeline keeps; this copy of them is not.
        output_path.unlink()
        row |= columns
        row["unreadable_record_count"] = unreadable
        row["status"] = _status(parsed, completed.returncode, columns["record_count"], unreadable)
        return row, completed.returncode

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        require_input_dir(artifact_path, "evtx_dir")
        require_tool(tool_path, "evtx_dump")
        # A tool that cannot run at all must fail the task, not make every file unreadable.
        run_tool([str(tool_path), "--version"], tool_name="evtx_dump")
        raw_dir = self.raw_dir(context, "evtx_dump")
        warnings: list[str] = []
        rows = self._rows(context=context, tool_path=tool_path, artifact_path=artifact_path, raw_dir=raw_dir, warnings=warnings)
        db_path = self._merge_and_export(context=context, incoming=rows)
        context.warnings.extend(warnings)
        return db_path

    def _rows(self, *, context: RunContext, tool_path: Path, artifact_path: Path, raw_dir: Path, warnings: list[str]) -> Iterator[dict[str, Any]]:
        """The row of each file as it is read, so that the merge holds one batch of them; ``warnings`` collects theirs."""
        for evtx_file in collect_evtx_files(artifact_path):
            raise_if_canceled("EvtxLogCoverageRunner was starting a file")
            source_file = evtx_file.relative_to(artifact_path).as_posix()
            row, exit_code = self.read_file(evtx_dump_path=tool_path, evtx_file=evtx_file, source_file=source_file, raw_dir=raw_dir)
            if row["status"] in {STATUS_PARTIAL, STATUS_UNREADABLE}:
                warnings.append(
                    f"{W_EVTX_RECORDS_UNREADABLE}: capability={context.capability} source={self.source_name} status={row['status']} "
                    f"exit_code={'none' if exit_code is None else exit_code} file={source_file}",
                )
            yield {"_host_id": context.host_id, "_artifact_id": context.artifact_id, "_source": self.source_name, "action": None, **row}
