# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``W_QUERY_SOURCE_NOT_COMPLETED`` against docs/mcp/02-query-contract.md「最後の実行が完了していないソース」.

A source whose last run was canceled, failed or never recorded its end keeps either the rows of an earlier
completion or no rows, and the query must say so without dropping the rows. The unit is the source, only the
sources the query reads count, and a first run that left no store at all is the case that matters most: zero
rows there must not read as "no match".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_meta, write_pattern_b_store, write_store

HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
AMCACHE = "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"
WARNING = "W_QUERY_SOURCE_NOT_COMPLETED"
BASE = {"case_id": "IR-1", "capability": "event_timeline"}


def _event(number: int, **columns: Any) -> dict[str, Any]:  # noqa: ANN401 -- a row sets whichever columns the test cares about
    return {
        "channel": "Security",
        "event_id": 4624,
        "record_id": number,
        "rule_title": "r",
        "computer": "dc01",
        "timestamp": f"2024-01-15T09:00:{number:02d}.000000Z",
        "timestamp_unix_ms": 1705309200000 + number * 1000,
        "target_user": "alice",
        **columns,
    }


@pytest.fixture
def case_dir(tmp_path: Path) -> Path:
    """DC01/evtx-001 holds rows of both event_timeline runners; DC01/evtx-002 has no store; WS01 holds one."""
    case = write_case(
        tmp_path / "cases",
        "IR-1",
        hosts=[
            host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"), ("evtx-002", "evtx_dir"), ("amc-001", "amcache_dir"))),
            host_entry("WS01", artifacts=(("evtx-001", "evtx_dir"),)),
        ],
    )
    write_store(case, "DC01", "evtx-001", "event_timeline", [_event(n) for n in range(1, 4)], source=EVTX_DUMP)
    write_store(case, "WS01", "evtx-001", "event_timeline", [_event(n) for n in range(1, 3)], source=EVTX_DUMP)
    return case


def _mark(case: Path, host: str, artifact: str, capability: str, *entries: tuple[str, str]) -> None:
    write_meta(case, host, artifact, capability, list(entries))


def _query(case: Path, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(make_context(case.parent), "query_records", {**BASE, **arguments})


def _unfinished(host: str, artifact: str, source: str, status: str, capability: str = "event_timeline") -> dict[str, str]:
    return {"host_id": host, "artifact_id": artifact, "capability": capability, "source": source, "status": status}


def test_a_query_over_completed_sources_carries_no_warning_and_no_key(case_dir: Path) -> None:
    body = _query(case_dir, source="all")

    assert WARNING not in body["warnings"]
    assert "incomplete_sources" not in body


@pytest.mark.parametrize("status", ["canceled", "failed", "running", "skipped"])
def test_each_unfinished_status_warns_and_the_rows_are_still_returned(case_dir: Path, status: str) -> None:
    _mark(case_dir, "DC01", "evtx-001", "event_timeline", (EVTX_DUMP, status))

    body = _query(case_dir, source=EVTX_DUMP, host_id="DC01", artifact_id="evtx-001")

    assert len(body["items"]) == 3
    assert WARNING in body["warnings"]
    assert body["incomplete_sources"] == [_unfinished("DC01", "evtx-001", EVTX_DUMP, status)]


def test_only_the_sources_the_query_reads_count(case_dir: Path) -> None:
    # One store, two runners: Hayabusa completed, EvtxDump was interrupted.
    _mark(case_dir, "DC01", "evtx-001", "event_timeline", (HAYABUSA, "completed"), (EVTX_DUMP, "canceled"))

    reads_the_complete_source = _query(case_dir, source=HAYABUSA, host_id="DC01", artifact_id="evtx-001")
    reads_the_interrupted_source = _query(case_dir, source=EVTX_DUMP, host_id="DC01", artifact_id="evtx-001")
    reads_every_source = _query(case_dir, source="all", host_id="DC01", artifact_id="evtx-001")

    assert WARNING not in reads_the_complete_source["warnings"]
    assert "incomplete_sources" not in reads_the_complete_source
    assert reads_the_interrupted_source["incomplete_sources"] == [_unfinished("DC01", "evtx-001", EVTX_DUMP, "canceled")]
    assert reads_every_source["incomplete_sources"] == reads_the_interrupted_source["incomplete_sources"]


def test_the_scope_of_the_query_decides_which_artifacts_are_looked_at(case_dir: Path) -> None:
    _mark(case_dir, "DC01", "evtx-001", "event_timeline", (EVTX_DUMP, "failed"))

    elsewhere = _query(case_dir, source="all", host_id="WS01")
    everywhere = _query(case_dir, source="all")

    assert WARNING not in elsewhere["warnings"]
    assert everywhere["incomplete_sources"] == [_unfinished("DC01", "evtx-001", EVTX_DUMP, "failed")]


def test_a_first_run_that_left_no_store_warns_on_zero_rows(case_dir: Path) -> None:
    # Canceled on its first run: the runner writes its store only at the end, so there is none (and no rows).
    _mark(case_dir, "DC01", "amc-001", "amcache_file_entries", (AMCACHE, "canceled"))
    assert not (case_dir / "DC01" / "amc-001" / "amcache_file_entries" / "normalized.sqlite").exists()

    body = ok(make_context(case_dir.parent), "query_records", {"case_id": "IR-1", "capability": "amcache_file_entries"})

    assert body["items"] == []
    assert WARNING in body["warnings"]
    assert body["incomplete_sources"] == [_unfinished("DC01", "amc-001", AMCACHE, "canceled", capability="amcache_file_entries")]


def test_an_artifact_the_runner_never_started_on_has_nothing_to_warn_about(case_dir: Path) -> None:
    body = ok(make_context(case_dir.parent), "query_records", {"case_id": "IR-1", "capability": "amcache_file_entries"})

    assert body["items"] == []
    assert WARNING not in body["warnings"]


def test_a_count_only_answer_carries_the_warning_too(case_dir: Path) -> None:
    _mark(case_dir, "DC01", "evtx-001", "event_timeline", (EVTX_DUMP, "failed"))

    body = _query(case_dir, source=EVTX_DUMP, count_only=True)

    assert body["count"] == 5
    assert WARNING in body["warnings"]
    assert body["incomplete_sources"] == [_unfinished("DC01", "evtx-001", EVTX_DUMP, "failed")]


def test_every_page_carries_the_warning(case_dir: Path) -> None:
    _mark(case_dir, "DC01", "evtx-001", "event_timeline", (EVTX_DUMP, "canceled"))
    context = make_context(case_dir.parent)
    cursor = None
    pages = 0
    while True:
        body = ok(context, "query_records", {**BASE, "source": EVTX_DUMP, "limit": 2, **({"cursor": cursor} if cursor else {})})
        assert WARNING in body["warnings"]
        assert body["incomplete_sources"] == [_unfinished("DC01", "evtx-001", EVTX_DUMP, "canceled")]
        pages += 1
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break

    assert pages == 3  # five rows, two a page


def test_the_unfinished_sources_are_listed_in_a_fixed_order(case_dir: Path) -> None:
    _mark(case_dir, "WS01", "evtx-001", "event_timeline", (EVTX_DUMP, "failed"), (HAYABUSA, "canceled"))
    _mark(case_dir, "DC01", "evtx-001", "event_timeline", (EVTX_DUMP, "canceled"))

    body = _query(case_dir, source="all")

    assert [(item["host_id"], item["source"]) for item in body["incomplete_sources"]] == [
        ("DC01", EVTX_DUMP),
        ("WS01", EVTX_DUMP),
        ("WS01", HAYABUSA),
    ]


def test_summarize_records_warns_for_the_sources_it_aggregates(case_dir: Path) -> None:
    _mark(case_dir, "DC01", "evtx-001", "event_timeline", (EVTX_DUMP, "canceled"))
    context = make_context(case_dir.parent)

    body = ok(context, "summarize_records", {**BASE, "group_by": ["channel"], "source": EVTX_DUMP})
    other = ok(context, "summarize_records", {**BASE, "group_by": ["channel"], "source": HAYABUSA})

    assert body["items"][0]["count"] == 5  # the earlier rows are still counted
    assert WARNING in body["warnings"]
    assert body["incomplete_sources"] == [_unfinished("DC01", "evtx-001", EVTX_DUMP, "canceled")]
    assert WARNING not in other["warnings"]


def test_summarize_records_warns_on_a_first_run_without_a_store(case_dir: Path) -> None:
    _mark(case_dir, "DC01", "amc-001", "amcache_file_entries", (AMCACHE, "failed"))

    body = ok(
        make_context(case_dir.parent), "summarize_records", {"case_id": "IR-1", "capability": "amcache_file_entries", "group_by": ["is_associated"]}
    )

    assert body["items"] == []
    assert body["incomplete_sources"] == [_unfinished("DC01", "amc-001", AMCACHE, "failed", capability="amcache_file_entries")]


def test_query_by_intent_names_the_capability_of_each_unfinished_source(case_dir: Path) -> None:
    # An intent reads several Capabilities, so the capability is part of every element.
    write_pattern_b_store(
        case_dir, "DC01", "amc-001", "amcache_file_entries", [{"source_file": "Amcache.hve", "row_index": 0, "full_path": "C:/a.exe"}], source=AMCACHE
    )
    _mark(case_dir, "DC01", "amc-001", "amcache_file_entries", (AMCACHE, "canceled"))

    body = ok(make_context(case_dir.parent), "query_by_intent", {"case_id": "IR-1", "intent": "program_execution"})

    assert WARNING in body["warnings"]
    assert body["incomplete_sources"] == [_unfinished("DC01", "amc-001", AMCACHE, "canceled", capability="amcache_file_entries")]


def test_query_by_intent_warns_on_a_first_run_without_a_store(case_dir: Path) -> None:
    _mark(case_dir, "DC01", "amc-001", "amcache_file_entries", (AMCACHE, "canceled"))

    body = ok(make_context(case_dir.parent), "query_by_intent", {"case_id": "IR-1", "intent": "program_execution"})

    assert body["items"] == []
    assert body["incomplete_sources"] == [_unfinished("DC01", "amc-001", AMCACHE, "canceled", capability="amcache_file_entries")]


def test_a_status_change_reaches_the_generation_fingerprint_through_updated_at(case_dir: Path) -> None:
    """The fingerprint is not extended for the warning: the new ``updated_at`` of the rewritten ``_meta.json`` is already in it."""
    context = make_context(case_dir.parent)
    first = ok(context, "query_records", {**BASE, "source": EVTX_DUMP, "limit": 2})
    meta_path = case_dir / "DC01" / "evtx-001" / "event_timeline" / "_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["runners"][0]["status"] = "canceled"
    meta["updated_at"] = "2026-01-02T00:00:00Z"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    # The cursor binds the stores' digests, and the rewrite changed them: a continuation restarts, as for any rewrite.
    refused = error(context, "query_records", {**BASE, "source": EVTX_DUMP, "limit": 2, "cursor": first["page"]["next_cursor"]})
    assert refused["error_code"] == "E_QUERY_STORE_CHANGED"
