# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""EVT-001 to EVT-006: ``event_timeline`` names the EVTX file and the rule, keys a row on them, and keeps ``level`` null without a rule (ADR-0137)."""

# ruff: noqa: S101

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.evtx.evtx_dump import EvtxDumpRunner
from atoami.runners.evtx.hayabusa import HayabusaRunner
from atoami.runners.source_files import W_SOURCE_FILE_OUTSIDE_ARTIFACT
from atoami.vocabulary import ArtifactType
from tests.mcp_harness import host_entry, make_context, ok, write_case, write_store

if TYPE_CHECKING:
    from pathlib import Path


HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
NO_DUPLICATES = "W_STORE_DUPLICATE_RECORDS"


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def _rows(db_path: Path, *columns: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(f"SELECT {', '.join(columns)} FROM records ORDER BY id").fetchall()  # noqa: S608 -- literal column names


def _hayabusa(**fields: object) -> str:
    event = {
        "Timestamp": "2026-03-31T23:13:04.893666Z",
        "RuleTitle": "Rule",
        "Level": "info",
        "Computer": "h1",
        "Channel": "Security",
        "EventID": 4624,
        "AllFieldInfo": {},
    }
    return json.dumps({**event, **fields})


def _run_hayabusa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: list[str]) -> tuple[RunContext, Path]:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    def _fake(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake)
    context = _context(tmp_path)
    db_path = HayabusaRunner().run_from_evtx_dir(context, hayabusa_path=tmp_path / "hayabusa.exe", evtx_dir=evtx_dir)
    return context, db_path


def _evtx_dump_event(record_id: int, **event_data: object) -> str:
    system = {
        "TimeCreated": {"#attributes": {"SystemTime": "2026-03-31T23:13:04.893666Z"}},
        "Level": 4,
        "Channel": "Security",
        "EventID": 4624,
        "EventRecordID": record_id,
        "Computer": "host-1",
    }
    body: dict[str, Any] = {"System": system}
    if event_data:
        body["EventData"] = event_data
    return json.dumps({"Event": body})


def _run_evtx_dump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, list[str]]) -> tuple[RunContext, Path]:
    """Run EvtxDumpRunner over an ``evtx_dir`` holding the named files (relative path -> the JSONL lines evtx_dump would print for it)."""
    evtx_dir = tmp_path / "evtx"
    for name in files:
        (evtx_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (evtx_dir / name).write_text("dummy", encoding="utf-8")

    def _fake(*, evtx_dump_path: Path, evtx_file: Path, output_path: Path) -> None:
        _ = evtx_dump_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(files[evtx_file.relative_to(evtx_dir).as_posix()]) + "\n", encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.evtx_dump.run_evtx_dump_on_file", _fake)
    context = _context(tmp_path)
    db_path = EvtxDumpRunner().run_from_evtx_dir(context, evtx_dump_path=tmp_path / "evtx_dump.exe", evtx_dir=evtx_dir)
    return context, db_path


def test_hayabusa_names_the_file_relative_to_the_artifact_and_the_rule_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EVT-001: the tool's path under the root, in a subdirectory and outside it; the outside one is counted once."""
    root, outside = tmp_path / "evtx", tmp_path / "elsewhere"
    lines = [
        _hayabusa(RecordID=1, EvtxFile=str(root / "Security.evtx"), RuleID="rule-a"),
        _hayabusa(RecordID=2, EvtxFile=str(root / "sub" / "System.evtx"), RuleID="rule-b"),
        _hayabusa(RecordID=3, EvtxFile=str(outside / "Other.evtx"), RuleID="rule-c"),
        _hayabusa(RecordID=4, EvtxFile=str(outside / "More.evtx"), RuleID="rule-d"),
    ]

    context, db_path = _run_hayabusa(tmp_path, monkeypatch, lines)

    assert _rows(db_path, "source_file", "rule_id") == [
        ("Security.evtx", "rule-a"),
        ("sub/System.evtx", "rule-b"),
        (str(outside / "Other.evtx"), "rule-c"),
        (str(outside / "More.evtx"), "rule-d"),
    ]
    [warning] = [warning for warning in context.warnings if warning.startswith(W_SOURCE_FILE_OUTSIDE_ARTIFACT)]
    assert warning == f"{W_SOURCE_FILE_OUTSIDE_ARTIFACT}: capability=event_timeline source={HAYABUSA} count=2 first={outside / 'Other.evtx'}"


def test_evtx_dump_names_each_file_it_read_and_leaves_the_rule_columns_null(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EVT-002."""
    files = {"Security.evtx": [_evtx_dump_event(1, ProcessId="0x1f4")], "sub/System.evtx": [_evtx_dump_event(1)]}

    context, db_path = _run_evtx_dump(tmp_path, monkeypatch, files)

    assert _rows(db_path, "source_file", "level", "rule_title", "rule_id") == [
        ("Security.evtx", None, None, None),
        ("sub/System.evtx", None, None, None),
    ]
    with closing(sqlite3.connect(db_path)) as conn:
        assert [json.loads(details)["raw_event_level"] for (details,) in conn.execute("SELECT details FROM records")] == ["4 (Information)"] * 2
    assert not any(W_SOURCE_FILE_OUTSIDE_ARTIFACT in warning for warning in context.warnings)


def test_rows_of_two_files_of_one_channel_and_two_rules_of_one_title_are_all_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EVT-003: a log cleared restarts record numbers, so ``Security.evtx`` and its archive can share them."""
    files = {"Security.evtx": [_evtx_dump_event(1), _evtx_dump_event(2)], "Archive-Security-2026.evtx": [_evtx_dump_event(1)]}
    dump_context, dump_db = _run_evtx_dump(tmp_path / "dump", monkeypatch, files)
    root = tmp_path / "hay" / "evtx"
    lines = [
        _hayabusa(RecordID=7, RuleTitle="Same title", RuleID="rule-a", EvtxFile=str(root / "Security.evtx")),
        _hayabusa(RecordID=7, RuleTitle="Same title", RuleID="rule-b", EvtxFile=str(root / "Security.evtx")),
        _hayabusa(RecordID=7, RuleTitle="Same title", RuleID="rule-a", EvtxFile=str(root / "Archive-Security-2026.evtx")),
    ]
    hay_context, hay_db = _run_hayabusa(tmp_path / "hay", monkeypatch, lines)

    assert sorted(_rows(dump_db, "source_file", "record_id")) == [("Archive-Security-2026.evtx", 1), ("Security.evtx", 1), ("Security.evtx", 2)]
    assert _rows(hay_db, "source_file", "record_id", "rule_id") == [
        ("Security.evtx", 7, "rule-a"),
        ("Security.evtx", 7, "rule-b"),
        ("Archive-Security-2026.evtx", 7, "rule-a"),
    ]
    assert not any(NO_DUPLICATES in warning for warning in [*dump_context.warnings, *hay_context.warnings])


def test_the_same_rule_matching_the_same_record_twice_is_still_a_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "evtx"
    line = _hayabusa(RecordID=7, RuleID="rule-a", EvtxFile=str(root / "Security.evtx"))

    context, db_path = _run_hayabusa(tmp_path, monkeypatch, [line, line])

    assert len(_rows(db_path, "id")) == 1
    assert [warning for warning in context.warnings if NO_DUPLICATES in warning]


def test_the_hayabusa_level_is_mapped_and_unknown_is_left_for_an_unmapped_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EVT-004."""
    root = tmp_path / "evtx"
    levels = ["crit", "critical", "informational", "no such level"]
    lines = [_hayabusa(RecordID=index, Level=level, RuleID=f"r{index}", EvtxFile=str(root / "Security.evtx")) for index, level in enumerate(levels)]

    _, db_path = _run_hayabusa(tmp_path, monkeypatch, lines)

    assert [level for (level,) in _rows(db_path, "level")] == ["critical", "critical", "info", "unknown"]


def test_a_process_id_is_an_integer_whatever_its_spelling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EVT-005: a number, decimal text, ``0x`` hexadecimal text, text that is no number, and none."""
    # 0 is a process ID in every spelling; a number SQLite cannot hold, however long its text, is null and does not stop the task.
    huge = "9" * 5000
    spellings: list[object] = [
        1234,
        "1234",
        "0x1f4",
        "abc",
        None,
        "0xZZ",
        -5,
        "12.5",
        0,
        "0",
        "0x0",
        huge,
        "0x" + "f" * 5000,
        2**63,
        "0" * 5000,
        "0" * 5000 + "1",
        "0x" + "0" * 5000 + "1",
    ]
    events = [_evtx_dump_event(index, **({} if value is None else {"ProcessId": value})) for index, value in enumerate(spellings)]

    _, db_path = _run_evtx_dump(tmp_path, monkeypatch, {"Security.evtx": events})

    assert [pid for (pid,) in _rows(db_path, "process_id")] == [1234, 1234, 500, None, None, None, None, None, 0, 0, 0, None, None, None, 0, 1, 1]
    with closing(sqlite3.connect(db_path)) as conn:
        assert {kind for (kind,) in conn.execute("SELECT typeof(process_id) FROM records")} == {"integer", "null"}


def test_summarize_keeps_the_rows_without_a_rule_apart_from_those_with_an_unmapped_level(tmp_path: Path) -> None:
    """EVT-006: ``level`` null (evtx_dump) and ``unknown`` (a Hayabusa level the table does not cover) are two groups."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    base = {"channel": "Security", "event_id": 4624, "timestamp": "2024-01-15T09:00:00.000000Z", "timestamp_unix_ms": 1705309200000}
    rows = [
        {**base, "record_id": 1, "source_file": "Security.evtx", "level": None, "_source": EVTX_DUMP},
        {**base, "record_id": 2, "source_file": "Security.evtx", "level": None, "_source": EVTX_DUMP},
        {**base, "record_id": 3, "source_file": "Security.evtx", "level": "unknown", "rule_id": "r-3", "_source": HAYABUSA},
        {**base, "record_id": 4, "source_file": "Security.evtx", "level": "high", "rule_id": "r-4", "_source": HAYABUSA},
    ]
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", rows, source=EVTX_DUMP)
    context = make_context(cases)

    body = ok(context, "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "group_by": ["level"]})
    nulls = ok(
        context,
        "query_records",
        {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "where": {"level": {"is_null": True}}, "fields": ["record_id"]},
    )

    assert {item["level"]: item["count"] for item in body["items"]} == {None: 2, "unknown": 1, "high": 1}
    assert sorted(item["record_id"] for item in nulls["items"]) == [1, 2]


def test_a_process_id_filter_takes_the_operators_of_an_integer(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    base = {"channel": "Security", "event_id": 4624, "timestamp": "2024-01-15T09:00:00.000000Z", "timestamp_unix_ms": 1705309200000}
    rows = [{**base, "record_id": index, "source_file": "Security.evtx", "process_id": pid} for index, pid in enumerate((100, 500, None), start=1)]
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", rows, source=EVTX_DUMP)
    context = make_context(cases)

    body = ok(
        context,
        "query_records",
        {
            "case_id": "IR-1",
            "capability": "event_timeline",
            "source": "all",
            "where": {"process_id": {"gte": 200}},
            "fields": ["record_id", "process_id"],
        },
    )

    assert [(item["record_id"], item["process_id"]) for item in body["items"]] == [(2, 500)]


@pytest.mark.parametrize("fields", [{}, {"EvtxFile": ""}, {"EvtxFile": "  "}], ids=["missing", "empty", "blank"])
def test_a_hayabusa_row_without_the_file_is_not_a_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields: dict[str, str]) -> None:
    """The verbose profile names the file of every row, and the file is part of the row's identity: none is made up for it."""
    line = _hayabusa(RecordID=1, RuleID="r", **fields)

    with pytest.raises(ValueError, match="E_PARSE_FAILED: a Hayabusa row has no EvtxFile"):
        _run_hayabusa(tmp_path, monkeypatch, [line])


def test_two_hayabusa_rows_of_different_files_and_channels_are_never_merged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "evtx"
    lines = [
        _hayabusa(RecordID=1, RuleID="r", RuleTitle="same", Channel="Security", EvtxFile=str(root / "Security.evtx")),
        _hayabusa(RecordID=1, RuleID="r", RuleTitle="same", Channel="System", EvtxFile=str(root / "System.evtx")),
    ]

    context, db_path = _run_hayabusa(tmp_path, monkeypatch, lines)

    assert _rows(db_path, "channel", "source_file") == [("Security", "Security.evtx"), ("System", "System.evtx")]
    assert not any(NO_DUPLICATES in warning for warning in context.warnings)
