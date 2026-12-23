# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MTR-008 to MTR-011: every time of a Prefetch, LNK or Jump List row is a child named by ``time_kind`` (ADR-0133).

Two fields holding the same value are two events, and an entry with no time is a parent alone.
"""

# ruff: noqa: S101, SLF001

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.jumplist.jlecmd import JLECmdRunner
from atoami.runners.lnk.lecmd import LECmdRunner
from atoami.runners.prefetch.pecmd import PECmdRunner
from atoami.runners.prefetch.scca import SccaPrefetchRunner
from atoami.runners.schema import CHILD_TABLE_SPECS
from atoami.vocabulary import ArtifactType
from tests.mcp_harness import host_entry, make_context, ok, write_case, write_pattern_b_store
from tests.synthetic_prefetch import Prefetch, build
from tests.tool_output import jlecmd_destlist_row, lecmd_row

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.runners.base import ChildTableRunner

#: FILETIMEs one second apart from 2026-06-09T02:04:15Z.
FIRST, SECOND, THIRD = 134_254_442_550_000_000, 134_254_442_560_000_000, 134_254_442_570_000_000
ISO = {FIRST: "2026-06-09T02:04:15.000000Z", SECOND: "2026-06-09T02:04:16.000000Z", THIRD: "2026-06-09T02:04:17.000000Z"}


def _context(tmp_path: Path, capability: str, artifact_type: ArtifactType) -> RunContext:
    return RunContext(host_id="h", artifact_id="a", artifact_type=artifact_type, capability=capability, output_dir=tmp_path / "out")


def _stored(db_path: Path, capability: str) -> list[tuple[str, str, str]]:
    spec = CHILD_TABLE_SPECS[capability]
    with closing(sqlite3.connect(db_path)) as conn:
        return list(conn.execute(f"SELECT action, timestamp, time_kind FROM records ORDER BY {spec.link_column}, id"))  # noqa: S608


def _merge(runner: ChildTableRunner, context: RunContext, records: list[dict[str, Any]]) -> Path:
    return runner._merge_and_export(context=context, incoming=records)


def _pecmd_events(tmp_path: Path, row: dict[str, object]) -> tuple[list[tuple[str, str, str]], list[str]]:
    context = _context(tmp_path, "prefetch_execution", ArtifactType.PREFETCH_DIR)
    runner = PECmdRunner()
    base = {"ExecutableName": "A.EXE", "SourceFilename": "A.EXE-1.pf", "Hash": "1"}
    db_path = _merge(runner, context, [runner._prefetch_record({**base, **row}, context)])
    return _stored(db_path, "prefetch_execution"), context.warnings


def test_pecmd_names_every_run_time_and_keeps_the_position_of_an_empty_one(tmp_path: Path) -> None:
    """MTR-008: PreviousRun1 is empty and PreviousRun2 is present, so there is a previous_run_2 and no previous_run_1."""
    row = {
        "LastRun": "2026-06-09 02:04:19",
        "PreviousRun0": "2026-06-09 02:04:18",
        "PreviousRun1": "",
        "PreviousRun2": "2026-06-09 02:04:17",
        "PreviousRun6": "2026-06-09 02:04:11",
    }

    events, warnings = _pecmd_events(tmp_path, row)

    assert {kind: (action, timestamp) for action, timestamp, kind in events} == {
        "last_run": ("EXECUTE", "2026-06-09T02:04:19.000000Z"),
        "previous_run_0": ("EXECUTE", "2026-06-09T02:04:18.000000Z"),
        "previous_run_2": ("EXECUTE", "2026-06-09T02:04:17.000000Z"),
        "previous_run_6": ("EXECUTE", "2026-06-09T02:04:11.000000Z"),
    }
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in warnings)


def test_pecmd_keeps_two_run_times_holding_the_same_value(tmp_path: Path) -> None:
    row = {"LastRun": "2026-06-09 02:04:19", "PreviousRun0": "2026-06-09 02:04:19", "PreviousRun1": "2026-06-09 02:04:19"}

    events, warnings = _pecmd_events(tmp_path, row)

    assert [kind for _, _, kind in events] == ["last_run", "previous_run_0", "previous_run_1"]
    assert {timestamp for _, timestamp, _ in events} == {"2026-06-09T02:04:19.000000Z"}
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in warnings)


@pytest.mark.parametrize("version", [17, 23, 30])
def test_scca_names_run_times_by_position_and_skips_a_zero_without_renumbering(tmp_path: Path, version: int) -> None:
    """MTR-008: the first time is last_run; a zero second slot leaves previous_run_0 out and the third stays previous_run_1."""
    # Versions 17 and 23 record one run time; 30 records up to eight.
    run_times = [FIRST, 0, SECOND, SECOND] if version == 30 else [FIRST]
    prefetch_dir = tmp_path / "Prefetch"
    prefetch_dir.mkdir()
    (prefetch_dir / "A.EXE-1.pf").write_bytes(build(Prefetch(version=version, executable="A.EXE", path_hash=1, run_times=run_times)))
    context = _context(tmp_path, "prefetch_execution", ArtifactType.PREFETCH_DIR)

    db_path = SccaPrefetchRunner().run(context=context, tool_path=None, artifact_path=prefetch_dir)

    events = _stored(db_path, "prefetch_execution")
    if version != 30:
        assert events == [("EXECUTE", ISO[FIRST], "last_run")]
    else:
        assert sorted(events, key=lambda event: event[2]) == [
            ("EXECUTE", ISO[FIRST], "last_run"),
            ("EXECUTE", ISO[SECOND], "previous_run_1"),
            ("EXECUTE", ISO[SECOND], "previous_run_2"),
        ]
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in context.warnings)


def test_lecmd_names_each_time_and_keeps_two_equal_ones(tmp_path: Path) -> None:
    """MTR-009: TargetCreated equals TrackerCreatedOn; TargetAccessed is empty."""
    shared = "2026-06-09 05:28:43.2062490"
    row = lecmd_row(TargetCreated=shared, TrackerCreatedOn=shared, TargetModified="2026-05-29 16:31:50", TargetAccessed="")
    context = _context(tmp_path, "lnk_access", ArtifactType.LNK_DIR)
    runner = LECmdRunner()

    db_path = _merge(runner, context, [runner._build_lnk_record(row, context)])

    assert sorted(_stored(db_path, "lnk_access"), key=lambda event: event[2]) == [
        ("CREATE", "2026-06-09T05:28:43.206249Z", "target_created"),
        ("MODIFY", "2026-05-29T16:31:50.000000Z", "target_modified"),
        ("CREATE", "2026-06-09T05:28:43.206249Z", "tracker_created_on"),
    ]
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in context.warnings)


def test_jlecmd_names_six_times_keeps_equal_ones_and_stores_a_timeless_entry(tmp_path: Path) -> None:
    """MTR-010: an entry with six times, one whose TargetAccessed equals LastModified, a timeless one and the one after it."""
    context = _context(tmp_path, "jumplist_access", ArtifactType.JUMPLIST_DIR)
    runner = JLECmdRunner()
    timeless = dict.fromkeys(("TargetCreated", "TargetModified", "TargetAccessed", "TrackerCreatedOn", "CreationTime", "LastModified"), "")
    all_six = {
        "TargetModified": "2026-06-08 06:25:23.9010770",
        "TargetAccessed": "2026-06-08 15:33:07.6113980",
        "TrackerCreatedOn": "2026-06-08 07:49:08.7685780",
    }
    rows = [
        jlecmd_destlist_row(EntryNumber="1", **all_six),
        jlecmd_destlist_row(EntryNumber="2", **{**all_six, "TargetAccessed": "2026-06-12 06:53:47.8135840"}),
        jlecmd_destlist_row(EntryNumber="3", **timeless),
        jlecmd_destlist_row(EntryNumber="4", **all_six),
    ]
    records = [runner._build_jumplist_record(row, context, entry_type="automatic", entry_index=index) for index, row in enumerate(rows)]

    db_path = _merge(runner, context, records)

    with closing(sqlite3.connect(db_path)) as conn:
        kinds = {
            number: sorted(kind for (kind,) in conn.execute("SELECT time_kind FROM records WHERE jumplist_file_id = ?", (parent,)))
            for parent, number in conn.execute("SELECT id, entry_number FROM jumplist_files")
        }
        indexes = dict(conn.execute("SELECT entry_number, entry_index FROM jumplist_files"))
    six = sorted(
        ["target_created", "target_modified", "target_accessed", "tracker_created_on", "destlist_creation_time", "destlist_last_modified"],
    )
    assert kinds[1] == six
    assert kinds[2] == six
    assert kinds[3] == []
    assert kinds[4] == six
    assert indexes == {1: 0, 2: 1, 3: 2, 4: 3}
    assert not any("W_STORE_DUPLICATE_RECORDS" in warning for warning in context.warnings)


def test_a_jump_list_entry_without_a_time_is_returned_once_with_a_null_time(tmp_path: Path) -> None:
    """MTR-010: MCP returns the parent alone as one row with a null time and null time_kind."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("jl-001", "jumplist_dir"),))])
    source = "atoami.runners.jumplist.jlecmd.JLECmdRunner"
    parents = [
        {
            "entry_type": "custom",
            "app_id": "x",
            "entry_index": 0,
            "source_file": "j",
            "events": [("ACCESS", "2024-01-15T09:00:00.000000Z", 1705309200000, "target_accessed")],
        },
        {"entry_type": "custom", "app_id": "x", "entry_index": 1, "source_file": "j"},
    ]
    write_pattern_b_store(case_dir, "DC01", "jl-001", "jumplist_access", parents, source=source)

    body = ok(
        make_context(cases),
        "query_records",
        {"case_id": "IR-1", "capability": "jumplist_access", "fields": ["timestamp", "time_kind"], "order": "time"},
    )

    assert [(item["timestamp"], item["time_kind"]) for item in body["items"]] == [("2024-01-15T09:00:00.000000Z", "target_accessed"), (None, None)]


@pytest.mark.parametrize(
    ("capability", "artifact_type", "source", "parent", "kinds"),
    [
        (
            "prefetch_execution",
            "prefetch_dir",
            "atoami.runners.prefetch.pecmd.PECmdRunner",
            {"executable_name": "A.EXE", "pf_hash": "h", "source_file": "A.pf"},
            ["last_run", "previous_run_0", "previous_run_0"],
        ),
        (
            "lnk_access",
            "lnk_dir",
            "atoami.runners.lnk.lecmd.LECmdRunner",
            {"local_path": "C:\\a", "source_file": "a.lnk"},
            ["target_created", "target_accessed", "target_accessed"],
        ),
        (
            "jumplist_access",
            "jumplist_dir",
            "atoami.runners.jumplist.jlecmd.JLECmdRunner",
            {"entry_type": "custom", "app_id": "x", "entry_index": 0, "source_file": "j"},
            ["destlist_creation_time", "destlist_last_modified", "destlist_last_modified"],
        ),
    ],
)
def test_the_default_projection_has_time_kind_and_summarize_groups_by_it(
    tmp_path: Path, capability: str, artifact_type: str, source: str, parent: dict[str, object], kinds: list[str]
) -> None:
    """MTR-011."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("art-001", artifact_type),))])
    events = [("ACCESS", f"2024-01-15T09:00:0{index}.000000Z", 1705309200000 + index * 1000, kind) for index, kind in enumerate(kinds)]
    write_pattern_b_store(case_dir, "DC01", "art-001", capability, [{**parent, "events": events}], source=source)
    context = make_context(cases)

    rows = ok(context, "query_records", {"case_id": "IR-1", "capability": capability, "limit": 100})
    summary = ok(context, "summarize_records", {"case_id": "IR-1", "capability": capability, "group_by": ["time_kind"]})

    assert "time_kind" in rows["applied_fields"]
    assert {item["time_kind"]: item["count"] for item in summary["items"]} == {kind: kinds.count(kind) for kind in set(kinds)}


def test_the_normalized_json_of_a_prefetch_row_carries_time_kind(tmp_path: Path) -> None:
    context = _context(tmp_path, "prefetch_execution", ArtifactType.PREFETCH_DIR)
    runner = PECmdRunner()
    db_path = _merge(
        runner, context, [runner._prefetch_record({"ExecutableName": "A.EXE", "SourceFilename": "A.pf", "LastRun": "2026-06-09 02:04:19"}, context)]
    )
    json_path = tmp_path / "readback.json"

    runner.export_db_to_json(db_path=db_path, json_path=json_path, capability="prefetch_execution")

    assert [row["time_kind"] for row in json.loads(json_path.read_text(encoding="utf-8"))] == ["last_run"]
