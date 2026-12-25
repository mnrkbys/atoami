# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Hayabusa and evtx_dump read their output as a stream (14章 MEM-001, MEM-002, MEM-003, MEM-005).

The tools are replaced by a function that writes a large synthetic output, so the Runner's own work is what is
measured: reading the output, converting it and merging it into ``normalized.sqlite``.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import sqlite3
import tracemalloc
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import RunContext
from atoami.runners.evtx.evtx_dump import EvtxDumpRunner
from atoami.runners.evtx.hayabusa import HayabusaRunner
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture(autouse=True)
def _small_merge_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """The merge holds one batch of rows, and the peak rises with the rows up to it, so both sizes below have to be past a batch.
    A batch of a tenth of the real size lets a tenth of the rows show the same thing."""
    monkeypatch.setattr("atoami.runners.base._INSERT_BATCH_SIZE", 500)


def _hayabusa_line(index: int, evtx_dir: Path) -> str:
    return json.dumps(
        {
            "Timestamp": f"2026-03-31T23:13:{index % 60:02d}.893666Z",
            "RuleTitle": f"Rule {index}",
            "Level": "info",
            "Computer": "h1",
            "Channel": "Security",
            "EventID": 4688,
            "RecordID": index,
            "EvtxFile": str(evtx_dir / "Security.evtx"),
            "AllFieldInfo": {"k": "v" * 100},
            "Details": {"Cmd": "x" * 300, "Parts": ["p"] * 10},
            "ExtraFieldInfo": {"k": "v" * 100},
            "MitreTactics": ["Execution"],
            "OtherTags": ["a", "b"],
        },
    )


def _evtx_dump_line(index: int) -> str:
    return json.dumps(
        {
            "Event": {
                "System": {
                    "TimeCreated": {"#attributes": {"SystemTime": f"2026-03-31T23:13:{index % 60:02d}.893666Z"}},
                    "Level": 4,
                    "Channel": "Security",
                    "EventID": 4688,
                    "EventRecordID": index,
                    "Computer": "host-1",
                },
                "EventData": {"CommandLine": "x" * 300, "Other": ["p"] * 10},
            },
        },
    )


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def _run_hayabusa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: int) -> tuple[RunContext, Path]:
    def fake_hayabusa(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8") as handle:
            for index in range(lines):
                handle.write(_hayabusa_line(index, evtx_dir) + "\n")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", fake_hayabusa)
    (tmp_path / "evtx").mkdir(parents=True, exist_ok=True)
    context = _context(tmp_path)
    normalized = HayabusaRunner().run_from_evtx_dir(context=context, hayabusa_path=tmp_path / "hayabusa.exe", evtx_dir=tmp_path / "evtx")
    return context, normalized


def _run_evtx_dump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: int, lines_per_file: int) -> tuple[RunContext, Path]:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True, exist_ok=True)
    for number in range(files):
        (evtx_dir / f"Log{number}.evtx").write_text("dummy", encoding="utf-8")

    def fake_evtx_dump(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = evtx_dump_path
        number = int(evtx_file.stem.removeprefix("Log"))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8") as handle:
            for index in range(lines_per_file):
                handle.write(_evtx_dump_line(number * lines_per_file + index) + "\n")

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", fake_evtx_dump)
    context = _context(tmp_path)
    normalized = EvtxDumpRunner().run_from_evtx_dir(context=context, evtx_dump_path=tmp_path / "evtx_dump.exe", evtx_dir=evtx_dir)
    return context, normalized


def _peak(run: object) -> int:
    tracemalloc.start()
    try:
        run()  # type: ignore[operator]
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


#: How many times one size is measured. A peak can include a one-time growth of the interpreter's table of interned strings: a single block of several
#: megabytes that ``sys.intern`` allocates (a trace taken at the peak of a failing run named ``pathlib``'s path parsing as the caller), at whichever
#: call the table crosses its limit. Which run that is depends on every test that ran before in the process. The growth happens once, so the lowest of
#: several runs is what the code under test needs.
_MEASUREMENTS = 3


def _lowest_peak(tmp_path: Path, name: str, run: Callable[[Path], Path], expected_rows: int) -> int:
    """The lowest traced peak of :data:`_MEASUREMENTS` runs of ``run`` in fresh directories; ``run`` returns the database.

    Every run must store ``expected_rows`` rows: a run that dropped rows has a low peak for the wrong reason and is not measured.
    """
    peaks: list[int] = []
    for attempt in range(_MEASUREMENTS):
        work = tmp_path / f"{name}-{attempt}"
        work.mkdir()
        outcome: list[Path] = []
        peak = _peak(lambda work=work, outcome=outcome: outcome.append(run(work)))
        assert _row_count(outcome[0]) == expected_rows, f"run {attempt} of {name} did not store the rows it was given"
        peaks.append(peak)
    return min(peaks)


def _row_count(db_path: Path) -> int:
    with sqlite3.connect(db_path) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])


# ---------------------------------------------------------------------------
# MEM-002: the peak does not grow with the output
# ---------------------------------------------------------------------------


def test_hayabusa_peak_memory_does_not_grow_with_the_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A run of the large size first, untraced, so that what the first run of a size would build once is built before anything is measured.
    (tmp_path / "warm").mkdir()
    _run_hayabusa(tmp_path / "warm", monkeypatch, 3_000)
    peaks = {
        name: _lowest_peak(tmp_path, name, lambda work, lines=lines: _run_hayabusa(work, monkeypatch, lines)[1], lines)
        for name, lines in (("small", 1_000), ("large", 3_000))
    }

    assert peaks["large"] < peaks["small"] * 2, f"the peak followed the output: {peaks}"


def test_evtx_dump_peak_memory_does_not_grow_with_the_number_of_events_or_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The events of every EVTX file used to be collected into one list before any was converted."""
    peaks = {
        name: _lowest_peak(tmp_path, name, lambda work, files=files: _run_evtx_dump(work, monkeypatch, files, 500)[1], files * 500)
        for name, files in (("small", 2), ("large", 8))
    }

    assert peaks["large"] < peaks["small"] * 2, f"the peak followed the output: {peaks}"


def test_a_run_that_dropped_rows_is_not_measured(tmp_path: Path) -> None:
    """The lowest peak is only taken from runs that stored what they were given: a run that lost rows would pass the test for the wrong reason."""
    counts = iter([0, 18_000, 18_000])

    def run(work: Path) -> Path:
        database = work / "records.sqlite"
        with sqlite3.connect(database) as conn:
            conn.execute("CREATE TABLE records (id INTEGER)")
            conn.executemany("INSERT INTO records VALUES (?)", [(index,) for index in range(next(counts))])
        return database

    with pytest.raises(AssertionError, match="run 0 of large did not store"):
        _lowest_peak(tmp_path, "large", run, 18_000)


# ---------------------------------------------------------------------------
# MEM-001: the output is not read whole
# ---------------------------------------------------------------------------


def test_neither_runner_reads_a_raw_output_with_read_text_or_read_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_read_text, real_read_bytes = Path.read_text, Path.read_bytes

    def guarded_text(self: Path, *args: object, **kwargs: object) -> str:
        if "raw" in self.parts:
            pytest.fail(f"a raw output was read whole: {self}")
        return real_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

    def guarded_bytes(self: Path) -> bytes:
        if "raw" in self.parts:
            pytest.fail(f"a raw output was read whole: {self}")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_text", guarded_text)
    monkeypatch.setattr(Path, "read_bytes", guarded_bytes)

    (tmp_path / "h").mkdir()
    (tmp_path / "e").mkdir()
    _run_hayabusa(tmp_path / "h", monkeypatch, 5)
    _run_evtx_dump(tmp_path / "e", monkeypatch, 2, 5)


def test_the_readers_hand_out_events_lazily(tmp_path: Path) -> None:
    """A list here is what every later step would have to hold."""
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    first.write_text(_evtx_dump_line(1) + "\n", encoding="utf-8")
    second.write_text(_evtx_dump_line(2) + "\n", encoding="utf-8")
    hayabusa = tmp_path / "h.jsonl"
    hayabusa.write_text(_hayabusa_line(1, tmp_path) + "\n", encoding="utf-8")

    runner = EvtxDumpRunner()
    events = runner.read_evtx_dump_events(first)
    records = chain.from_iterable(runner.build_file_records(path, path.name, _context(tmp_path)) for path in (first, second))

    assert iter(events) is events
    assert iter(records) is records
    assert iter(HayabusaRunner().read_hayabusa_events(hayabusa)) is not None
    assert [(record["record_id"], record["source_file"]) for record in records] == [(1, "a.jsonl"), (2, "b.jsonl")]


# ---------------------------------------------------------------------------
# MEM-003 / MEM-005: what the output says is unchanged
# ---------------------------------------------------------------------------


def test_hayabusa_json_written_one_pretty_object_after_another_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hayabusa's JSON output (``-J``) spreads each record over lines; the parser accepted it before and still does."""
    payload = "".join(json.dumps(json.loads(_hayabusa_line(index, tmp_path / "evtx")), indent=2) + "\n" for index in range(3))

    def fake_hayabusa(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(payload, encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", fake_hayabusa)
    (tmp_path / "evtx").mkdir()
    context = _context(tmp_path)

    normalized = HayabusaRunner().run_from_evtx_dir(context=context, hayabusa_path=tmp_path / "h.exe", evtx_dir=tmp_path / "evtx")

    assert _row_count(normalized) == 3
    assert context.record_count == 3


def test_hayabusa_output_that_is_not_made_of_objects_is_an_error_and_the_store_is_left_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-object value in the output means the output is not Hayabusa's; the rows already stored stay."""
    first = tmp_path / "first"
    first.mkdir()
    _, normalized = _run_hayabusa(first, monkeypatch, 4)
    assert _row_count(normalized) == 4

    def fake_hayabusa(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.write_text(_hayabusa_line(1, evtx_dir) + "\n[1, 2]\n" + _hayabusa_line(2, evtx_dir) + "\n", encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", fake_hayabusa)
    context = _context(first)

    with pytest.raises(TypeError, match="JSON objects only"):
        HayabusaRunner().run_from_evtx_dir(context=context, hayabusa_path=first / "h.exe", evtx_dir=first / "evtx")

    assert _row_count(normalized) == 4


def test_a_bad_line_in_evtx_dump_output_fails_the_run_and_keeps_the_stored_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The failure now happens while the merge is running; the transaction is rolled back, so the earlier rows stay."""
    first = tmp_path / "first"
    first.mkdir()
    _, normalized = _run_evtx_dump(first, monkeypatch, 1, 6)
    assert _row_count(normalized) == 6

    def fake_evtx_dump(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = (evtx_dump_path, evtx_file)
        output_path.write_text(_evtx_dump_line(100) + "\nnot json\n" + _evtx_dump_line(101) + "\n", encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", fake_evtx_dump)

    with pytest.raises(json.JSONDecodeError):
        EvtxDumpRunner().run_from_evtx_dir(context=_context(first), evtx_dump_path=first / "e.exe", evtx_dir=first / "evtx")

    assert _row_count(normalized) == 6
