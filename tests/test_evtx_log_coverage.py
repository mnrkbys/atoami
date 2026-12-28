# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``event_log_coverage`` (docs/design/10-normalized-schema.md, ADR-0284): one row per ``.evtx`` file.

The files are synthetic (a header and chunks stating their ranges) and ``evtx_dump`` is replaced by the records each test gives a file.
"""

from __future__ import annotations

import json
import sqlite3
import struct
import subprocess
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from atoami.config import CapabilityMappingConfig
from atoami.core.case import canonicalize_case_request
from atoami.core.scheduler import run_case_schedule
from atoami.runners.base import RunContext
from atoami.runners.evtx import log_coverage
from atoami.vocabulary import ArtifactType
from tests.test_evtx_records import CHUNK, Chunk, build_evtx

T0 = "2026-01-01T00:00:00"


def _at(second: int, fraction: str = "000000") -> str:
    return f"2026-01-01T{second // 3600:02d}:{second // 60 % 60:02d}:{second % 60:02d}.{fraction}Z"


def _event(record_id: int | None, time: str | None = None, *, computer: str | None = "PC-1", channel: str | None = "Security") -> dict[str, Any]:
    system: dict[str, Any] = {"EventID": 4624}
    if record_id is not None:
        system["EventRecordID"] = record_id
    if time is not None:
        system["TimeCreated"] = {"#attributes": {"SystemTime": time}}
    if computer is not None:
        system["Computer"] = computer
    if channel is not None:
        system["Channel"] = channel
    return {"Event": {"System": system}}


def _header_number(event: dict[str, Any], place: int) -> int:
    """The number of the record's header: unsigned, so a record whose EventRecordID is not gets its place."""
    number = event["Event"]["System"].get("EventRecordID")
    return number if isinstance(number, int) and number >= 0 else place


def _log(events: list[dict[str, Any]], *extra: Chunk) -> bytes:
    """A file whose one chunk states exactly the records given (and any ``extra`` position)."""
    if not events:
        return build_evtx([Chunk("no_records"), *extra])
    numbers = [event["Event"]["System"].get("EventRecordID", 1) for event in events]
    return build_evtx([Chunk(numbers=(1, len(events)), identifiers=(min(numbers), max(numbers))), *extra])


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, tuple[bytes, list[dict[str, Any]] | int | str]],
    *,
    exit_codes: dict[str, int] | None = None,
) -> tuple[dict[str, dict[str, Any]], RunContext]:
    """Run over ``files`` (name -> content, and the records the tool prints or the exit it fails with); rows by ``source_file``."""
    evtx_dir = tmp_path / "evtx"
    for name, (content, _) in files.items():
        (evtx_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (evtx_dir / name).write_bytes(content)
    tool = tmp_path / "evtx_dump"
    tool.write_bytes(b"")
    tool.chmod(0o755)

    def fake_run_tool(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[-1] == "--version":
            return subprocess.CompletedProcess(command, 0, "", "")
        name = Path(command[1]).relative_to(evtx_dir).as_posix()
        printed = files[name][1]
        if isinstance(printed, int):
            return subprocess.CompletedProcess(command, printed, "", "cannot read")
        assert command[2:5] == ["-o", "json", "--no-indent"]
        # Each record follows the line that gives its header number, which in a live log is its EventRecordID.
        lines = (
            [printed]
            if isinstance(printed, str)
            else (f"Record {_header_number(event, place)}\n{json.dumps(event)}\n" for place, event in enumerate(printed, start=1))
        )
        Path(command[-1]).write_text("".join(lines), encoding="utf-8")
        code = (exit_codes or {}).get(name, 0)
        return subprocess.CompletedProcess(command, code, "", "some records lost" if code else "")

    monkeypatch.setattr(log_coverage, "run_tool", fake_run_tool)
    context = RunContext(
        host_id="host-1",
        artifact_id="evtx_dir-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_log_coverage",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )
    database = log_coverage.EvtxLogCoverageRunner().run(context=context, tool_path=tool, artifact_path=evtx_dir)
    with closing(sqlite3.connect(database)) as conn:
        conn.row_factory = sqlite3.Row
        return {row["source_file"]: dict(row) for row in conn.execute("SELECT * FROM records")}, context


def _one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any]]) -> dict[str, Any]:
    rows, _ = _run(tmp_path, monkeypatch, {"Security.evtx": (_log(events), events)})
    return rows["Security.evtx"]


def test_each_file_gets_a_row_that_says_whether_it_was_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = [_event(1, _at(1))]
    files: dict[str, tuple[bytes, list[dict[str, Any]] | int]] = {
        "Microsoft-Windows-Sysmon%4Operational.evtx": (_log([]), []),
        "Security.evtx": (_log(events), events),
        "no-header.evtx": (b"not an event log", []),
        "tool-failed.evtx": (_log(events), 1),
        "damaged.evtx": (_log(events, Chunk("damaged")), events),
        "exit-three.evtx": (_log(events), events),
        "zero-only.evtx": (build_evtx([Chunk("empty")]), []),
        "no-position.evtx": (build_evtx([]), []),
        "sub/Archive-Security-2026.evtx": (_log(events), events),
    }

    rows, context = _run(tmp_path, monkeypatch, files, exit_codes={"exit-three.evtx": 3})

    assert {name: row["status"] for name, row in rows.items()} == {
        "Microsoft-Windows-Sysmon%4Operational.evtx": "empty",
        "Security.evtx": "read",
        "no-header.evtx": "unreadable",
        "tool-failed.evtx": "unreadable",
        "damaged.evtx": "partial",
        "exit-three.evtx": "partial",
        "zero-only.evtx": "partial",
        "no-position.evtx": "partial",
        "sub/Archive-Security-2026.evtx": "read",
    }
    empty = rows["Microsoft-Windows-Sysmon%4Operational.evtx"]
    assert (empty["channel"], empty["channel_from"], empty["record_count"]) == ("Microsoft-Windows-Sysmon/Operational", "file_name", 0)
    assert (rows["Security.evtx"]["channel"], rows["Security.evtx"]["channel_from"]) == ("Security", "records")
    assert rows["tool-failed.evtx"]["record_count"] is None
    assert rows["tool-failed.evtx"]["chunk_count"] == 1
    assert rows["no-header.evtx"]["chunk_count"] is None
    assert rows["zero-only.evtx"]["zero_chunk_count"] == 1
    assert {warning.split(" ", 3)[3] for warning in context.warnings} == {
        "status=unreadable exit_code=none file=no-header.evtx",
        "status=unreadable exit_code=1 file=tool-failed.evtx",
        "status=partial exit_code=0 file=damaged.evtx",
        "status=partial exit_code=3 file=exit-three.evtx",
        "status=partial exit_code=0 file=zero-only.evtx",
        "status=partial exit_code=0 file=no-position.evtx",
    }
    assert all(warning.startswith("W_EVTX_RECORDS_UNREADABLE: capability=event_log_coverage source=") for warning in context.warnings)
    raw = tmp_path / "out" / "event_log_coverage" / "raw" / "evtx_dump"
    assert sorted(path.name for path in raw.rglob("*") if path.is_file()) == [
        "exit-three.evtx.jsonl.stderr.txt",
        "tool-failed.evtx.jsonl.stderr.txt",
    ]


def test_a_tool_that_cannot_run_fails_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        msg = "E_TOOL_EXEC_FAILED: evtx_dump exited with code 127: missing library"
        raise RuntimeError(msg)

    (tmp_path / "evtx").mkdir()
    tool = tmp_path / "evtx_dump"
    tool.write_bytes(b"")
    tool.chmod(0o755)
    monkeypatch.setattr(log_coverage, "run_tool", refuse)
    context = RunContext(
        host_id="host-1",
        artifact_id="evtx_dir-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_log_coverage",
        output_dir=tmp_path / "out",
    )

    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        log_coverage.EvtxLogCoverageRunner().run(context=context, tool_path=tool, artifact_path=tmp_path / "evtx")


def test_gaps_duplicates_and_reversals_are_found_in_number_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Written in file order, as a log that wrapped is: the lower numbers come last.
    events = [
        _event(10, _at(100)),
        _event(11, _at(99)),  # one second back: not counted
        _event(12, _at(97, "999000")),  # 1001 ms back
        _event(12, _at(97, "999000")),
        _event(3, _at(1)),
        _event(4, _at(2)),
        _event(7, _at(3)),
    ]

    row = _one(tmp_path, monkeypatch, events)

    assert (row["first_record_id"], row["first_record_time"], row["last_record_id"]) == (3, _at(1), 12)
    assert (row["missing_record_id_count"], row["record_id_gap_count"], row["duplicate_record_id_count"]) == (4, 2, 1)
    assert [(gap["after_record_id"], gap["before_record_id"], gap["missing"]) for gap in json.loads(row["record_id_gaps"])] == [
        (4, 7, 2),
        (7, 10, 2),
    ]
    assert (row["time_reversal_over_1s_count"], row["max_time_reversal_ms"]) == (1, 1001)
    (reversal,) = json.loads(row["time_reversals"])
    assert (reversal["previous_record_id"], reversal["record_id"], reversal["milliseconds"]) == (11, 12, 1001)
    # The record of the last number is not the latest one.
    assert (row["last_record_time"], row["time_max"]) == (_at(97, "999000"), _at(100))


def test_the_listed_gaps_stop_at_a_hundred_and_the_counts_do_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = _one(tmp_path, monkeypatch, [_event(number, _at(number)) for number in range(1, 204, 2)])

    assert row["record_id_gap_count"] == 101
    assert len(json.loads(row["record_id_gaps"])) == 100


def test_records_without_a_time_or_a_number_are_counted_and_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = _one(tmp_path, monkeypatch, [_event(1, _at(10)), _event(2), _event(3, _at(5)), _event(None, _at(20))])

    assert (row["record_count"], row["time_unknown_count"], row["record_id_unknown_count"]) == (4, 1, 1)
    # Number 2 has no time: 1 and 3 are compared.
    assert (row["record_id_gap_count"], row["time_reversal_over_1s_count"], row["max_time_reversal_ms"]) == (0, 1, 5000)


def test_the_same_number_with_two_times_gives_one_answer_in_any_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = [_event(1, _at(10)), _event(1, _at(30)), _event(2, _at(20)), _event(2, _at(40))]

    forward = _one(tmp_path / "forward", monkeypatch, events)
    backward = _one(tmp_path / "backward", monkeypatch, events[::-1])

    assert forward == backward
    assert (forward["max_time_reversal_ms"], forward["first_record_time"], forward["last_record_time"]) == (10000, _at(10), _at(40))


def test_numbers_are_compared_per_channel_and_across_a_renamed_computer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = [
        _event(1, _at(1), computer="SETUP", channel="Application"),
        _event(2, _at(2), computer="PC-1", channel="Application"),
        _event(3, _at(3), computer="SETUP", channel="Application"),
        _event(4, _at(4), computer="PC-1", channel="Application"),
        _event(1, _at(5), channel="System"),
        _event(3, _at(6), channel="System"),
    ]

    row = _one(tmp_path, monkeypatch, events)

    assert (row["channel"], row["channel_count"], row["computer_count"]) == (None, 2, 2)
    assert (row["record_id_comparable"], row["duplicate_record_id_count"], row["missing_record_id_count"]) == (1, 0, 1)
    assert (row["first_record_id"], row["last_record_id"]) == (None, None)


def test_numbers_two_computers_share_are_not_compared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = _one(tmp_path, monkeypatch, [_event(1, _at(1), computer="A"), _event(1, _at(2), computer="B"), _event(9, _at(3), computer="A")])

    assert row["record_id_comparable"] == 0
    assert [row[column] for column in ("first_record_id", "missing_record_id_count", "record_id_gaps", "time_reversals")] == [None] * 4
    assert row["record_id_unknown_count"] == 0
    assert row["longest_interval_ms"] == 1000


def test_a_gap_between_two_computers_is_counted_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = _one(tmp_path, monkeypatch, [_event(1, _at(1), computer="A"), _event(5, _at(2), computer="B")])

    assert (row["missing_record_id_count"], row["record_id_gap_count"], row["cross_computer_gap_count"]) == (0, 0, 1)


def test_intervals_are_nearest_rank_percentiles_in_time_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Intervals in time order: 1, 1, 7, 7 seconds; the numbers run the other way and one record has no time.
    events = [_event(5, _at(0)), _event(4, _at(1)), _event(3, _at(2)), _event(2, _at(9)), _event(1, _at(16)), _event(6)]

    row = _one(tmp_path, monkeypatch, events)

    assert (row["interval_median_ms"], row["interval_p95_ms"], row["interval_p99_ms"]) == (1000, 7000, 7000)
    # Two intervals are the longest: the one that starts first is given.
    assert (row["longest_interval_ms"], row["longest_interval_start"], row["longest_interval_end"]) == (7000, _at(2), _at(9))


def test_the_99th_percentile_is_the_longest_below_a_hundred_intervals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def rows_of(count: int) -> dict[str, Any]:
        # ``count`` intervals of one second and then one of an hour.
        events = [_event(number + 1, _at(number)) for number in range(count)]
        events.append(_event(count + 1, _at(count - 1 + 3600)))
        return _one(tmp_path / str(count), monkeypatch, events)

    assert rows_of(100)["interval_p99_ms"] == 1000  # 100 intervals: the 99th of them
    assert rows_of(99)["interval_p99_ms"] == 3_600_000  # 99 intervals: the last


@pytest.mark.parametrize("events", [[], [_event(1, _at(1))], [_event(1, _at(1)), _event(2)]])
def test_fewer_than_two_times_give_no_interval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any]]) -> None:
    row = _one(tmp_path, monkeypatch, events)

    assert [row[column] for column in ("interval_median_ms", "longest_interval_ms", "longest_interval_start")] == [None] * 3


def test_records_of_one_millisecond_keep_their_time_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = [_event(1, _at(0, "000900")), _event(2, _at(0, "000100")), _event(3, _at(1))]

    forward = _one(tmp_path / "forward", monkeypatch, events)
    backward = _one(tmp_path / "backward", monkeypatch, events[::-1])

    assert forward == backward
    assert (forward["longest_interval_ms"], forward["longest_interval_start"]) == (1000, _at(0, "000900"))


def test_a_file_with_records_of_no_channel_beside_one_has_no_ends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = [_event(100, channel=None), _event(20)]

    rows, _ = _run(tmp_path, monkeypatch, {"Security.evtx": (_log(events), events)})

    row = rows["Security.evtx"]
    assert (row["channel"], row["first_record_id"], row["last_record_id"]) == ("Security", None, None)


def test_a_number_no_column_holds_is_counted_as_unknown_and_the_other_files_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    large = [_event(2**63), _event(2**64 - 1)]
    plain = [_event(1)]

    rows, _ = _run(tmp_path, monkeypatch, {"Large.evtx": (_log(large), large), "Security.evtx": (_log(plain), plain)})

    assert (rows["Large.evtx"]["record_count"], rows["Large.evtx"]["record_id_unknown_count"]) == (2, 2)
    assert rows["Security.evtx"]["first_record_id"] == 1


@pytest.mark.parametrize("exit_code", [0, 1])
def test_a_disk_that_the_output_filled_fails_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int) -> None:
    events = [_event(1)]
    monkeypatch.setattr(log_coverage, "free_space_below_threshold", lambda _path: (True, 0))

    with pytest.raises(RuntimeError, match="E_DISK_FULL"):
        _run(tmp_path, monkeypatch, {"Security.evtx": (_log(events), events)}, exit_codes={"Security.evtx": exit_code})


def test_a_negative_number_is_counted_as_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = [_event(-(2**64 - 1)), _event(-1), _event(5)]

    rows, _ = _run(tmp_path, monkeypatch, {"Security.evtx": (_log([_event(5)]), events)})

    row = rows["Security.evtx"]
    assert (row["record_id_unknown_count"], row["first_record_id"], row["last_record_id"]) == (2, 5, 5)


def test_gaps_that_add_up_to_more_than_a_column_holds_leave_the_count_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = [_event(number, channel=channel) for channel in ("Security", "System") for number in (1, 2**63 - 1)]

    rows, _ = _run(tmp_path, monkeypatch, {"Security.evtx": (_log(events), events)})

    row = rows["Security.evtx"]
    assert (row["missing_record_id_count"], row["record_id_gap_count"]) == (None, 2)


_FILE_HEADER = 4096


def _filetime(time: str) -> int:
    since = datetime.fromisoformat(time) - datetime(1601, 1, 1, tzinfo=UTC)
    return since // timedelta(microseconds=1) * 10


def _with_headers(chunks: list[list[tuple[int, int]]], *, free: dict[int, int] | None = None) -> bytearray:
    """A file whose chunks hold the headers of the records given as ``(number, FILETIME)``, each record of 32 bytes."""
    specs = [Chunk(numbers=(1, len(records)), identifiers=(min(n for n, _ in records), max(n for n, _ in records))) for records in chunks]
    data = bytearray(build_evtx(specs))
    for index, records in enumerate(chunks):
        base = _FILE_HEADER + index * CHUNK
        for place, (number, written) in enumerate(records):
            struct.pack_into("<4sIQQII", data, base + 512 + place * 32, b"**\x00\x00", 32, number, written, 0, 32)
        struct.pack_into("<I", data, base + 48, (free or {}).get(index, 512 + len(records) * 32))
    return data


def _output(records: list[tuple[int | None, str | None]]) -> str:
    """The output of ``evtx_dump`` for records given as ``(header number or no Record line, TimeCreated)``."""
    lines = []
    for place, (number, time) in enumerate(records, start=1):
        if number is not None:
            lines.append(f"Record {number}")
        # The record's own number is not the header's, as in an exported log.
        lines.append(json.dumps(_event(1000 + place, time)))
    return "".join(f"{line}\n" for line in lines)


def _compare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes | bytearray, output: str) -> dict[str, Any]:
    rows, _ = _run(tmp_path, monkeypatch, {"Security.evtx": (bytes(content), output)})
    return rows["Security.evtx"]


def test_a_header_time_a_second_or_more_from_the_body_is_counted_in_both_directions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    content = _with_headers(
        [
            [
                (1, _filetime(_at(10, "999999"))),  # 999.999 ms later: not counted
                (2, _filetime(_at(11))),  # 1000 ms later
                (3, _filetime(_at(1, "998500"))),  # 1001.5 ms earlier
                (4, _filetime(_at(40))),
            ],
        ],
    )
    output = _output([(1, _at(10)), (2, _at(10)), (3, _at(3)), (4, _at(40))])

    row = _compare(tmp_path, monkeypatch, content, output)

    assert (row["header_time_compared_count"], row["header_time_gap_count"], row["max_header_time_gap_ms"]) == (4, 2, 1001)
    assert json.loads(row["header_time_gaps"]) == [
        {"header_record_id": 2, "record_id": 1002, "time": _at(10), "header_time": _at(11), "milliseconds": 1000},
        {"header_record_id": 3, "record_id": 1003, "time": _at(3), "header_time": _at(1, "998500"), "milliseconds": -1001},
    ]
    assert row["record_count"] == 4


def test_no_gap_and_nothing_compared_are_told_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    near = _compare(tmp_path / "near", monkeypatch, _with_headers([[(1, _filetime(_at(1, "500000")))]]), _output([(1, _at(1))]))
    none = _compare(tmp_path / "none", monkeypatch, _with_headers([[(1, 0)]]), _output([(1, _at(1))]))

    columns = ("header_time_compared_count", "header_time_gap_count", "max_header_time_gap_ms", "header_time_gaps")
    assert [near[column] for column in columns] == [1, 0, None, "[]"]
    assert [none[column] for column in columns] == [0, None, None, None]


def test_records_that_cannot_be_paired_are_not_compared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    late = _filetime(_at(100))
    content = _with_headers([[(1, late), (2, late), (2, late), (3, late), (4, late), (5, 0), (2**63, late), (8, late), (9, late)]])
    output = _output(
        [
            (1, _at(1)),
            (None, _at(1)),  # no Record line: the number 1 above is not this record's
            (2, _at(1)),  # two headers have this number
            (3, None),  # no TimeCreated
            (4, _at(1)),
            (4, _at(1)),  # two records have this number
            (5, _at(1)),  # the header time is 0
            (2**63, _at(1)),
            (8, _at(1)),
        ],
    )
    # A Record line with a blank line after it gives its number to no record.
    output += f"Record 9\n\n{json.dumps(_event(2000, _at(1)))}\n"

    row = _compare(tmp_path, monkeypatch, content, output)

    assert [gap["header_record_id"] for gap in json.loads(row["header_time_gaps"])] == [1, 8]
    assert (row["header_time_compared_count"], row["record_count"]) == (2, 10)


def test_a_number_that_two_chunks_claim_is_not_compared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    late = _filetime(_at(100))
    # The second chunk claims 2 to 3 but its header of the number 2 is not there to be seen twice.
    content = _with_headers([[(1, late), (2, late)], [(3, late)]])
    struct.pack_into("<QQ", content, _FILE_HEADER + CHUNK + 24, 2, 3)

    row = _compare(tmp_path, monkeypatch, content, _output([(1, _at(1)), (2, _at(1)), (3, _at(1))]))

    assert [gap["header_record_id"] for gap in json.loads(row["header_time_gaps"])] == [1, 3]


@pytest.mark.parametrize("damage", ["signature", "size", "size_copy", "free_low", "free_high", "cut"])
def test_damage_leaves_only_what_it_touches_uncompared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    late = _filetime(_at(100))
    first, second = [(1, late), (2, late), (3, late)], [(4, late), (5, late)]
    free = {"free_low": 511, "free_high": CHUNK + 1}.get(damage)
    content = _with_headers([first, second], free=None if free is None else {0: free})
    record = _FILE_HEADER + 512 + 32  # the second record of the first chunk
    if damage == "signature":
        content[record] = 0
    elif damage == "size":
        struct.pack_into("<I", content, record + 4, 27)
    elif damage == "size_copy":
        struct.pack_into("<I", content, record + 28, 31)
    elif damage == "cut":
        del content[_FILE_HEADER + CHUNK + 512 + 40 :]
    output = _output([(number, _at(1)) for number in range(1, 6)])

    row = _compare(tmp_path, monkeypatch, content, output)

    expected = {"free_low": [4, 5], "free_high": [4, 5], "cut": [1, 2, 3, 4]}.get(damage, [1, 4, 5])
    assert [gap["header_record_id"] for gap in json.loads(row["header_time_gaps"])] == expected


def test_the_listed_header_gaps_stop_at_a_hundred_and_the_count_does_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    content = _with_headers([[(number, _filetime(_at(1000))) for number in range(1, 103)]])

    row = _compare(tmp_path, monkeypatch, content, _output([(number, _at(1)) for number in range(1, 103)]))

    assert (row["header_time_gap_count"], len(json.loads(row["header_time_gaps"]))) == (102, 100)
    assert log_coverage.EvtxLogCoverageRunner.runner_version == 2


@pytest.mark.parametrize(("printed", "status", "unreadable"), [([1, 2, 3], "read", 0), ([1, 3], "partial", 1)])
def test_an_exported_log_is_counted_by_its_header_numbers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    printed: list[int],
    status: str,
    unreadable: int,
) -> None:
    content = _with_headers([[(number, _filetime(_at(number))) for number in (1, 2, 3)]])
    # The export numbered the headers from 1; EventRecordID is the number the record had before.
    output = "".join(f"Record {number}\n{json.dumps(_event(631_000 + number, _at(number)))}\n" for number in printed)

    rows, context = _run(tmp_path, monkeypatch, {"Security.evtx": (bytes(content), output)})

    row = rows["Security.evtx"]
    assert (row["status"], row["unreadable_record_count"]) == (status, unreadable)
    assert bool(context.warnings) == (status == "partial")
    assert row["first_record_id"] == 631_001


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_task_completed_before_the_header_comparison_runs_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    content = bytes(_with_headers([[(1, _filetime(_at(100)))]]))
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_bytes(content)
    tool = tmp_path / "evtx_dump"
    tool.write_bytes(b"")
    tool.chmod(0o755)
    calls: list[str] = []

    def fake_run_tool(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[-1] != "--version":
            calls.append(command[1])
            Path(command[-1]).write_text(f"Record 1\n{json.dumps(_event(1, _at(1)))}\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(log_coverage, "run_tool", fake_run_tool)
    case_id = "IR-LOGCOV-UPGRADE"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}]}],
        },
        creation_operation_id="op-create",
    )
    runner = {"class": "atoami.runners.evtx.log_coverage.EvtxLogCoverageRunner", "os": ["windows"], "enabled": True}
    mapping = CapabilityMappingConfig.model_validate(
        {"capabilities": {"event_log_coverage": {"artifact_types": ["evtx_dir"], "runners": [runner]}}},
    )

    def run() -> None:
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            capability_mapping=mapping,
            tool_paths={"evtx_dump": tool},
            export_normalized_json=False,
        )

    new_columns = ("header_time_compared_count", "header_time_gap_count", "max_header_time_gap_ms", "header_time_gaps")
    with monkeypatch.context() as old:
        old.setattr(log_coverage.EvtxLogCoverageRunner, "runner_version", 1)
        run()
    (database,) = case_dir.rglob("*event_log_coverage*/**/*.sqlite")
    with closing(sqlite3.connect(database)) as conn, conn:
        # The store a version 1 Runner left has none of the four columns.
        for column in new_columns:
            conn.execute(f"ALTER TABLE records DROP COLUMN {column}")

    run()

    assert len(calls) == 2
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute(f"SELECT {', '.join(new_columns[:3])} FROM records").fetchone() == (1, 1, 99_000)
        assert json.loads(conn.execute("SELECT header_time_gaps FROM records").fetchone()[0])[0]["milliseconds"] == 99_000
