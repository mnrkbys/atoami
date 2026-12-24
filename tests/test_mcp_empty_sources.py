# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``W_QUERY_SOURCE_EMPTY`` against docs/mcp/02-query-contract.md「行を1件も出さなかったソース」 (14.80, ESR-001 to ESR-007).

A source whose run completed and produced no rows answers zero whatever the conditions, and the query says so,
so that zero does not read as "nothing matched these conditions". The stores are looked at as well as
``_meta.json``: a store can keep rows whose entry is missing, and those rows are still returned.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.mcp_harness import host_entry, make_context, ok, write_case, write_meta, write_pattern_b_store, write_prefetch_store, write_store

HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
AMCACHE = "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"
SCCA = "atoami.runners.prefetch.scca.SccaPrefetchRunner"
WARNING = "W_QUERY_SOURCE_EMPTY"
NOT_COMPLETED = "W_QUERY_SOURCE_NOT_COMPLETED"
BASE = {"case_id": "IR-1", "capability": "event_timeline"}


def _event(number: int) -> dict[str, Any]:
    return {
        "channel": "Security",
        "event_id": 4624,
        "record_id": number,
        "rule_title": "r",
        "computer": "dc01",
        "timestamp": f"2024-01-15T09:00:{number:02d}.000000Z",
        "timestamp_unix_ms": 1705309200000 + number * 1000,
        "target_user": "alice",
    }


@pytest.fixture
def case_dir(tmp_path: Path) -> Path:
    """DC01/evtx-001 completed with no rows; DC01/evtx-002 and WS01/evtx-001 have nothing yet."""
    case = write_case(
        tmp_path / "cases",
        "IR-1",
        hosts=[
            host_entry(
                "DC01", artifacts=(("evtx-001", "evtx_dir"), ("evtx-002", "evtx_dir"), ("amc-001", "amcache_dir"), ("pf-001", "prefetch_dir"))
            ),
            host_entry("WS01", artifacts=(("evtx-001", "evtx_dir"),)),
        ],
    )
    write_store(case, "DC01", "evtx-001", "event_timeline", [], source=EVTX_DUMP)
    return case


def _call(case: Path, tool: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(make_context(case.parent), tool, arguments)


def _query(case: Path, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return _call(case, "query_records", **{**BASE, **arguments})


def _drop_meta(case: Path, host: str, artifact: str, capability: str) -> None:
    (case / host / artifact / capability / "_meta.json").unlink()


def test_esr_001_an_empty_source_warns_with_and_without_conditions(case_dir: Path) -> None:
    plain = _query(case_dir, source=EVTX_DUMP)
    filtered = _query(case_dir, source=EVTX_DUMP, where={"event_id": {"eq": 4625}}, **{"from": "2024-01-01T00:00:00Z"})
    counted = _query(case_dir, source=EVTX_DUMP, count_only=True)
    summarized = _call(case_dir, "summarize_records", case_id="IR-1", capability="event_timeline", source=EVTX_DUMP, group_by=["event_id"])

    for body in (plain, filtered, counted, summarized):
        assert body["items"] == []
        assert WARNING in body["warnings"]
        assert "incomplete_sources" not in body
    assert counted["count"] == 0


def test_esr_002_a_zero_the_conditions_produced_does_not_warn(case_dir: Path) -> None:
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(1), _event(2)], source=EVTX_DUMP)

    body = _query(case_dir, source=EVTX_DUMP, where={"event_id": {"eq": 4625}})

    assert body["items"] == []
    assert WARNING not in body["warnings"]


def test_esr_003_parent_rows_without_times_are_not_an_empty_source(case_dir: Path) -> None:
    # record_count counts the time rows of a pattern-B store, so it is 0 here although a parent row exists.
    write_pattern_b_store(
        case_dir, "DC01", "amc-001", "amcache_file_entries", [{"source_file": "Amcache.hve", "row_index": 0, "full_path": "C:/a.exe"}], source=AMCACHE
    )

    body = _call(case_dir, "query_records", case_id="IR-1", capability="amcache_file_entries")

    assert len(body["items"]) == 1
    assert WARNING not in body["warnings"]


def test_esr_004_one_artifact_with_rows_prevents_the_warning(case_dir: Path) -> None:
    write_store(case_dir, "WS01", "evtx-001", "event_timeline", [_event(1)], source=EVTX_DUMP)

    body = _query(case_dir, source=EVTX_DUMP)

    assert len(body["items"]) == 1
    assert WARNING not in body["warnings"]


def test_esr_004_an_artifact_with_neither_an_entry_nor_rows_is_not_counted(case_dir: Path) -> None:
    # DC01/evtx-002 and WS01/evtx-001 have no _meta.json and no store.
    assert WARNING in _query(case_dir, source=EVTX_DUMP)["warnings"]


@pytest.mark.parametrize("missing", ["meta", "entry"])
def test_esr_004_rows_left_without_an_entry_are_returned_and_prevent_the_warning(case_dir: Path, missing: str) -> None:
    write_store(case_dir, "WS01", "evtx-001", "event_timeline", [_event(1)], source=EVTX_DUMP)
    if missing == "meta":
        _drop_meta(case_dir, "WS01", "evtx-001", "event_timeline")
    else:
        write_meta(case_dir, "WS01", "evtx-001", "event_timeline", [(HAYABUSA, "completed")])

    body = _query(case_dir, source=EVTX_DUMP)

    assert len(body["items"]) == 1
    assert WARNING not in body["warnings"]


def test_esr_004_no_entry_anywhere_does_not_warn(case_dir: Path) -> None:
    _drop_meta(case_dir, "DC01", "evtx-001", "event_timeline")

    assert WARNING not in _query(case_dir, source=EVTX_DUMP)["warnings"]


def test_esr_005_an_unfinished_source_warns_only_that_it_did_not_complete(case_dir: Path) -> None:
    write_meta(case_dir, "WS01", "evtx-001", "event_timeline", [(EVTX_DUMP, "failed")])

    body = _query(case_dir, source=EVTX_DUMP)

    assert NOT_COMPLETED in body["warnings"]
    assert WARNING not in body["warnings"]


def test_esr_006_only_the_sources_read_decide(case_dir: Path) -> None:
    # One store, two runners: EvtxDump completed with no rows, Hayabusa wrote one.
    meta_path = case_dir / "DC01" / "evtx-001" / "event_timeline" / "_meta.json"
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [{**_event(1), "_source": HAYABUSA}], source=EVTX_DUMP)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["runners"].append({"runner": EVTX_DUMP, "status": "completed", "record_count": 0, "parent_record_count": None})
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    assert WARNING in _query(case_dir, source=EVTX_DUMP)["warnings"]
    assert WARNING not in _query(case_dir, source=HAYABUSA)["warnings"]
    assert WARNING not in _query(case_dir, source="all")["warnings"]


def test_esr_007_query_by_intent_warns_only_when_every_capability_is_empty(case_dir: Path) -> None:
    write_pattern_b_store(case_dir, "DC01", "amc-001", "amcache_file_entries", [], source=AMCACHE)

    all_empty = _call(case_dir, "query_by_intent", case_id="IR-1", intent="program_execution")
    write_prefetch_store(
        case_dir,
        "DC01",
        "pf-001",
        [{"source_file": "A.EXE-1.pf", "executable_name": "A.EXE", "events": [(None, "2024-01-15T09:00:00.000000Z", 1705309200000, "last_run")]}],
        source=SCCA,
    )
    one_with_rows = _call(case_dir, "query_by_intent", case_id="IR-1", intent="program_execution")

    assert all_empty["items"] == []
    assert WARNING in all_empty["warnings"]
    assert one_with_rows["items"]
    assert WARNING not in one_with_rows["warnings"]
