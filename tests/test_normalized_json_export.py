# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The compatibility JSON export is incremental and byte-identical (14章 MEM-004).

The fixtures under ``tests/fixtures/normalized_json`` were written by the export as it was before it stopped
reading every row into a list, so equality with them is equality with the old output, not with a second run
of the new code.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import sqlite3
import tracemalloc
from pathlib import Path

import pytest

from atoami import atomic_io
from atoami.atomic_io import atomic_write_json, atomic_write_json_array
from atoami.runners.base import RunContext
from atoami.runners.evtx.evtx_dump import EvtxDumpRunner
from atoami.runners.registry.amcache_parser import AmcacheParserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.normalized_json_cases import CASES

_FIXTURES = Path(__file__).parent / "fixtures" / "normalized_json"


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_export_is_the_same_bytes_the_list_based_export_wrote(tmp_path: Path, case: str) -> None:
    db_path = tmp_path / "normalized.sqlite"
    runner = CASES[case](db_path)

    runner.export_db_to_json(db_path, tmp_path / "normalized.json")

    assert (tmp_path / "normalized.json").read_bytes() == (_FIXTURES / f"{case}.json").read_bytes()


def test_a_pattern_b_record_with_no_time_is_exported_once_without_one(tmp_path: Path) -> None:
    """ADR-0082: the export reads the parent with its children, outer, so a row that records no time is not lost."""
    db_path = tmp_path / "normalized.sqlite"
    base = {
        "_host_id": "host-1",
        "_artifact_id": "art-001",
        "_source": "AmcacheParserChildTableRunner",
        "source_file": "Amcache.hve",
        "is_associated": 0,
    }
    runner = AmcacheParserChildTableRunner()
    runner._merge_records(  # noqa: SLF001 -- the merge the Runner's own run performs
        normalized_db_path=db_path,
        incoming=[
            {**base, "row_index": 0, "full_path": "C:\\timed.exe", "events": [(None, "2026-04-15T01:29:30Z", "file_key_last_write_timestamp")]},
            {**base, "row_index": 1, "full_path": "C:\\untimed.exe", "events": []},
        ],
        context=RunContext(
            host_id="host-1", artifact_id="art-001", artifact_type=ArtifactType.AMCACHE_DIR, capability="amcache_file_entries", output_dir=tmp_path
        ),
    )

    runner.export_db_to_json(db_path, tmp_path / "normalized.json", capability="amcache_file_entries")

    exported = json.loads((tmp_path / "normalized.json").read_text(encoding="utf-8"))
    assert [(row["full_path"], row["time_kind"], row["timestamp"]) for row in exported] == [
        ("C:\\timed.exe", "file_key_last_write_timestamp", "2026-04-15T01:29:30Z"),
        ("C:\\untimed.exe", None, None),
    ]


# ---------------------------------------------------------------------------
# The writer against json.dump, on shapes the Runners do not happen to produce
# ---------------------------------------------------------------------------

_SHAPES: list[list[object]] = [
    [],
    [{}],
    [[]],
    [{"a": {}}, {"a": []}, {"a": [{}]}],
    [{"s": "é日本語\U0001f600", "t": 'q"\\/\b\f\n\r\t', "c": "\u0000\u001f\u007f\u2028\u2029"}],
    [{"n": None, "t": True, "f": False, "i": -(2**70), "x": 1.5, "e": 1e-7, "big": 1e22}],
    [{"k": [1, [2, [3, [4, {"d": {"e": []}}]]]]}, 5, "x", None],
    [{"b": 1, "a": 2, "": 3, "é": 4}],
    [{"deep": {"a": {"b": {"c": {"d": {"e": {"f": [{"g": 1}]}}}}}}} for _ in range(3)],
]


@pytest.mark.parametrize("items", _SHAPES, ids=range(len(_SHAPES)))
def test_the_array_writer_writes_what_json_dump_writes(tmp_path: Path, items: list[object]) -> None:
    streamed, whole = tmp_path / "streamed.json", tmp_path / "whole.json"

    atomic_write_json_array(streamed, iter(items))
    atomic_write_json(whole, items)

    assert streamed.read_bytes() == whole.read_bytes()


def test_both_writers_keep_a_lone_surrogate_as_an_escape(tmp_path: Path) -> None:
    items = [{"name": "a\ud800b", "other": "caf\u00e9"}]

    atomic_write_json(tmp_path / "plain.json", items)
    atomic_write_json_array(tmp_path / "array.json", iter(items))

    for name in ("plain.json", "array.json"):
        text = (tmp_path / name).read_text(encoding="utf-8")
        assert "\\ud800" in text
        assert "caf\u00e9" in text
        assert json.loads(text) == items
    assert (tmp_path / "plain.json").read_bytes() == (tmp_path / "array.json").read_bytes()


def test_the_array_writer_takes_any_iterable_once(tmp_path: Path) -> None:
    def generate() -> object:
        yield from ({"i": index} for index in range(3))

    atomic_write_json_array(tmp_path / "a.json", generate())  # type: ignore[arg-type]

    assert json.loads((tmp_path / "a.json").read_text(encoding="utf-8")) == [{"i": 0}, {"i": 1}, {"i": 2}]


# ---------------------------------------------------------------------------
# A failure leaves the export as it was
# ---------------------------------------------------------------------------


def test_a_failure_part_way_keeps_the_previous_export_and_leaves_no_draft(tmp_path: Path) -> None:
    target = tmp_path / "normalized.json"
    target.write_text('["previous"]\n', encoding="utf-8")

    def failing() -> object:
        yield {"i": 1}
        yield {"i": 2}
        msg = "the cursor broke"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="the cursor broke"):
        atomic_write_json_array(target, failing())  # type: ignore[arg-type]

    assert target.read_text(encoding="utf-8") == '["previous"]\n'
    assert sorted(path.name for path in tmp_path.iterdir()) == ["normalized.json"]


def test_a_failure_to_replace_keeps_the_previous_export_and_leaves_no_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "normalized.json"
    target.write_text("[]\n", encoding="utf-8")

    def refuse(_tmp: Path, _path: Path) -> None:
        msg = "cannot replace"
        raise OSError(msg)

    monkeypatch.setattr(atomic_io, "replace_with_retry", refuse)

    with pytest.raises(OSError, match="cannot replace"):
        atomic_write_json_array(target, iter([{"a": 1}]))

    assert target.read_text(encoding="utf-8") == "[]\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["normalized.json"]


def test_an_export_of_a_database_that_is_not_a_store_fails_and_writes_nothing(tmp_path: Path) -> None:
    db_path = tmp_path / "other.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE records (a TEXT)")
    target = tmp_path / "normalized.json"
    target.write_text("[]\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="E_NORMALIZED_DB_SCHEMA_UNKNOWN"):
        EvtxDumpRunner.export_db_to_json(db_path, target)

    assert target.read_text(encoding="utf-8") == "[]\n"
    assert not [path for path in tmp_path.iterdir() if path.name.endswith(".tmp")]


# ---------------------------------------------------------------------------
# MEM-004: the memory does not follow the number of rows
# ---------------------------------------------------------------------------


def _store_with_rows(db_path: Path, rows: int) -> None:
    base = {"_host_id": "h", "_artifact_id": "a", "_source": "EvtxDumpRunner", "action": None}
    records = (
        {
            **base,
            "timestamp": f"2026-05-01T12:00:{index % 60:02d}Z",
            "timestamp_unix_ms": index,
            "event_id": index,
            "record_id": index,
            "details": {"text": "x" * 300, "n": [index] * 10},
        }
        for index in range(rows)
    )
    from atoami.runners.base import RunContext  # noqa: PLC0415
    from atoami.vocabulary import ArtifactType  # noqa: PLC0415

    context = RunContext(host_id="h", artifact_id="a", artifact_type=ArtifactType.EVTX_DIR, capability="event_timeline", output_dir=db_path.parent)
    EvtxDumpRunner().merge_normalized_records(db_path, "event_timeline", records, context, return_records=False)


def _export_peak(db_path: Path, json_path: Path) -> int:
    tracemalloc.start()
    try:
        EvtxDumpRunner.export_db_to_json(db_path, json_path)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_the_peak_memory_of_the_export_does_not_grow_with_the_number_of_rows(tmp_path: Path) -> None:
    small_db, large_db = tmp_path / "small.sqlite", tmp_path / "large.sqlite"
    _store_with_rows(small_db, 5_000)
    _store_with_rows(large_db, 20_000)

    small_peak = _export_peak(small_db, tmp_path / "small.json")
    large_peak = _export_peak(large_db, tmp_path / "large.json")

    assert (tmp_path / "large.json").stat().st_size > 3 * (tmp_path / "small.json").stat().st_size
    assert large_peak < small_peak * 2, f"the export held the rows: {small_peak} -> {large_peak}"
    assert large_peak < (tmp_path / "large.json").stat().st_size / 10, "the peak is a fraction of the JSON, so it was not built whole"
