# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""When the server writes ``access_log.sqlite``, and what it puts there (docs/design/03-data-model.md 3.7節, 14.8 ANN-004/005).

Two promises are tested from opposite sides. A tool annotated ``readOnlyHint: true`` writes nothing under any
configuration, because an annotation is static and has to hold for the operator running ``level: all``. And a
tool that does write writes only the access log, records refused calls as well as served ones, and never puts
the values a caller supplied into it: those values may be evidence-derived text a model copied in.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from atoami.core.operation_log import append_operation_accepted
from atoami.mcp.access_log import access_log_path
from atoami.mcp.server import TOOLS
from tests.mcp_harness import call_tool, error, host_entry, make_context, ok, write_case, write_lock, write_store

EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
QUERY = {"case_id": "IR-1", "capability": "event_timeline", "source": "all"}


def _context(cases: Path, level: str):
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "event_timeline",
        [{"channel": "Security", "event_id": 4624, "record_id": index, "rule_title": "r"} for index in range(3)],
        source=EVTX_DUMP,
    )
    context = make_context(cases)
    context.mcp_config.mcp.access_log.level = level
    return context


#: Reading a WAL-mode database makes SQLite keep its ``-shm`` / ``-wal`` coordination files beside it. They hold no
#: data of the store, so "nothing was written" means no *other* file appeared or changed.
_SQLITE_COORDINATION = ("normalized.sqlite-shm", "normalized.sqlite-wal", "operations_log.sqlite-shm", "operations_log.sqlite-wal")


def _tree(root: Path) -> dict[str, str]:
    """Every file under ``root`` with a digest of its content, leaving out a store's SQLite coordination files."""
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.name.endswith(_SQLITE_COORDINATION)
    }


def _entries(cases: Path) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(access_log_path(cases / "IR-1"))) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT * FROM access_entries ORDER BY id").fetchall()


@pytest.mark.parametrize("level", ["off", "evidence"])
def test_queries_are_not_recorded_below_level_all(tmp_path: Path, level: str) -> None:
    cases = tmp_path / "cases"
    context = _context(cases, level)
    before = _tree(cases)
    ok(context, "query_records", QUERY)
    error(context, "query_records", {**QUERY, "where": {"nope": 1}})
    assert not access_log_path(cases / "IR-1").exists()
    assert _tree(cases) == before


def test_a_read_only_tool_writes_nothing_even_at_level_all(tmp_path: Path) -> None:
    """ANN-004: ``readOnlyHint: true`` has to hold under the configuration that records the most."""
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    read_only = [spec for spec in TOOLS if spec.annotations.read_only_hint]
    assert {spec.name for spec in read_only} >= {
        "list_cases",
        "list_hosts",
        "list_artifacts",
        "list_capabilities",
        "list_intents",
        "get_case_status",
        "get_operation_status",
    }
    arguments = {
        "get_investigation_guide": {"topic": "overview"},
        "list_hosts": {"case_id": "IR-1"},
        "list_artifacts": {"case_id": "IR-1", "host_id": "DC01"},
        "list_capabilities": {"case_id": "IR-1"},
        "list_adhoc_jobs": {"case_id": "IR-1"},
        "get_case_status": {"case_id": "IR-1"},
        "get_operation_status": {"case_id": "IR-1", "operation_ids": ["01JBROP"], "wait_seconds": 0},
    }
    append_operation_accepted(case_dir=cases / "IR-1", case_id="IR-1", operation="run", operation_id="01JBROP", actor_username="alice")
    before = _tree(cases)
    for spec in read_only:
        ok(context, spec.name, arguments.get(spec.name))
        error(context, spec.name, {**arguments.get(spec.name, {}), "nonsense": 1})  # a refused call writes nothing either
    assert _tree(cases) == before
    assert not access_log_path(cases / "IR-1").exists()


def test_a_query_at_level_all_writes_only_the_access_log(tmp_path: Path) -> None:
    """ANN-005: the one write a ``readOnlyHint: false`` retrieval tool makes is the audit append."""
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    before = _tree(cases)
    ok(context, "query_records", QUERY)
    after = _tree(cases)
    new_files = set(after) - set(before)
    assert {name.split("/")[-1].split("-wal")[0].split("-shm")[0] for name in new_files} == {"access_log.sqlite"}
    assert {name: digest for name, digest in after.items() if name in before} == before  # no existing file changed


def test_a_served_query_is_recorded_with_what_was_asked_and_how_many_came_back(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    ok(context, "query_records", {**QUERY, "host_id": "DC01", "limit": 2, "order": "time", "fields": ["event_id"]})
    (entry,) = _entries(cases)
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"], entry["error_code"]) == ("query", "success", None, None)
    assert (entry["requested_scope"], entry["requested_host_id"], entry["requested_artifact_id"], entry["host_id"]) == ("host", "DC01", None, "DC01")
    assert (entry["case_id"], entry["capability"], entry["result_count"]) == ("IR-1", "event_timeline", 2)
    assert entry["actor_origin"] == context.actor_origin == "mcp_stdio"
    assert entry["actor_username"] == context.actor_username
    assert '"order":"time"' in entry["args"]
    assert '"fields":["event_id"]' in entry["args"]


def test_a_count_records_the_count(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    ok(context, "query_records", {**QUERY, "count_only": True})
    assert _entries(cases)[0]["result_count"] == 3


def test_the_clients_own_name_is_recorded_as_a_claim(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    call_tool(context, "query_records", QUERY, client_name="forensics-agent")
    assert _entries(cases)[0]["actor_client"] == "forensics-agent"


def test_the_scope_follows_what_was_named(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    ok(context, "query_records", QUERY)
    ok(context, "query_records", {**QUERY, "artifact_id": "evtx-001"})
    ok(context, "query_records", {**QUERY, "host_id": "DC01", "artifact_id": "evtx-001"})
    assert [(row["requested_scope"], row["requested_host_id"], row["requested_artifact_id"]) for row in _entries(cases)] == [
        ("case", None, None),
        ("artifact", None, "evtx-001"),
        ("artifact", "DC01", "evtx-001"),
    ]


def test_filter_values_never_reach_the_log_only_the_columns_and_operators(tmp_path: Path) -> None:
    """A ``where`` value may be evidence-derived text a model copied in; the allowlist keeps it out of the audit trail."""
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    ok(
        context,
        "query_records",
        {**QUERY, "where": {"channel": "SECRET-VALUE-XYZ", "event_id": {"gte": 99999, "lt": 123456}, "rule_title": ["ALSO-SECRET"]}},
    )
    (entry,) = _entries(cases)
    assert entry["args"] == '{"capability":"event_timeline","source":"all","where":{"channel":["eq"],"event_id":["gte","lt"],"rule_title":["in"]}}'
    raw = access_log_path(cases / "IR-1").read_bytes()
    for secret in (b"SECRET-VALUE-XYZ", b"ALSO-SECRET", b"99999"):
        assert secret not in raw


@pytest.mark.parametrize(
    ("arguments", "code", "phase"),
    [
        ({**QUERY, "where": {"nope": 1}}, "E_QUERY_FIELD_UNKNOWN", "input_invalid"),
        ({**QUERY, "limit": 0}, "E_QUERY_INVALID_PARAM", "input_invalid"),
        ({**QUERY, "nonsense": 1}, "E_QUERY_INVALID_PARAM", "input_invalid"),
        ({**QUERY, "host_id": "NOPE"}, "E_INPUT_NOT_FOUND", "target_not_found"),
        ({**QUERY, "capability": "no_such"}, "E_QUERY_CAPABILITY_NOT_FOUND", "target_not_found"),
        ({**QUERY, "cursor": "garbage"}, "E_QUERY_CURSOR_INVALID", "input_invalid"),
    ],
)
def test_a_refused_query_is_recorded_too(tmp_path: Path, arguments: dict[str, Any], code: str, phase: str) -> None:
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    assert error(context, "query_records", arguments)["error_code"] == code
    (entry,) = _entries(cases)
    assert (entry["result_status"], entry["error_code"], entry["failure_phase"]) == ("error", code, phase)
    assert entry["message"]


def test_a_query_refused_because_a_writer_is_active_is_recorded_as_a_failed_read(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    write_lock(cases / "IR-1", write_hosts=["DC01"])
    assert error(context, "query_records", QUERY)["error_code"] == "E_QUERY_STORE_BUSY"
    (entry,) = _entries(cases)
    assert (entry["result_status"], entry["failure_phase"]) == ("error", "read_failed")


def test_a_call_about_no_case_leaves_nothing_behind(tmp_path: Path) -> None:
    """Nothing to attach the entry to, and an unvalidated identifier must never become a path."""
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    for case_id in ("NOPE", "../escape", ".creating-x"):
        assert error(context, "query_records", {**QUERY, "case_id": case_id})["error_code"] == "E_QUERY_CASE_NOT_FOUND"
    assert not any(path.name == "access_log.sqlite" for path in tmp_path.rglob("*"))


def test_a_log_that_cannot_be_written_does_not_fail_the_read_but_says_so(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    access_log_path(cases / "IR-1").mkdir()  # a directory where the file should be: every append fails
    body = ok(context, "query_records", QUERY)
    assert len(body["items"]) == 3
    assert "W_ACCESS_LOG_WRITE_FAILED" in body["warnings"]
    # a refusal stays the refusal it was; there is no result to carry the warning
    assert error(context, "query_records", {**QUERY, "limit": 0})["error_code"] == "E_QUERY_INVALID_PARAM"


@pytest.mark.parametrize(
    ("extra", "scope", "requested_host", "requested_artifact"),
    [
        ({"host_id": ""}, "host", "", None),
        ({"artifact_id": ""}, "artifact", None, ""),
        ({"host_id": "h", "artifact_id": ""}, "artifact", "h", ""),
        ({"host_id": "", "artifact_id": "a"}, "artifact", "", "a"),
    ],
)
def test_a_refused_empty_identifier_is_recorded_as_the_request_it_was(
    tmp_path: Path, extra: dict[str, str], scope: str, requested_host: str | None, requested_artifact: str | None
) -> None:
    """An empty identifier is a request that named a target: the scope follows what was named, and the refused value is kept."""
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    assert error(context, "query_records", {**QUERY, **extra})["error_code"] == "E_INPUT_NOT_FOUND"
    (entry,) = _entries(cases)
    assert (entry["requested_scope"], entry["requested_host_id"], entry["requested_artifact_id"]) == (scope, requested_host, requested_artifact)
    assert (entry["result_status"], entry["failure_phase"]) == ("error", "target_not_found")


def test_the_other_retrieval_tools_are_recorded_the_same_way(tmp_path: Path) -> None:
    """``query_by_intent`` and ``summarize_records`` share ``query_records``' audit entry; their own arguments are allowlisted, filter values never."""
    cases = tmp_path / "cases"
    context = _context(cases, "all")
    ok(context, "summarize_records", {**QUERY, "group_by": ["channel"], "order_by": "last_seen", "min_count": 2, "where": {"event_id": 424242}})
    ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution", "limit": 5})
    error(context, "summarize_records", {**QUERY, "group_by": ["timestamp"]})
    summarize, intent, refused = _entries(cases)
    assert (
        summarize["args"]
        == '{"capability":"event_timeline","group_by":["channel"],"min_count":2,"order_by":"last_seen","source":"all","where":{"event_id":["eq"]}}'
    )
    assert (summarize["result_count"], summarize["result_status"]) == (0, "success")  # the value matches nothing
    assert (intent["capability"], intent["args"]) == (None, '{"intent":"program_execution","limit":5}')
    assert (refused["result_status"], refused["error_code"], refused["failure_phase"]) == ("error", "E_QUERY_FILTER_UNSUPPORTED", "input_invalid")
    assert b"424242" not in access_log_path(cases / "IR-1").read_bytes()


def test_the_other_retrieval_tools_write_only_the_access_log_and_nothing_below_level_all(tmp_path: Path) -> None:
    """ANN-004 / ANN-005 for the two tools: level ``evidence`` writes nothing, level ``all`` writes the audit entry alone."""
    cases = tmp_path / "cases"
    context = _context(cases, "evidence")
    before = _tree(cases)
    ok(context, "summarize_records", {**QUERY, "group_by": ["channel"]})
    ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution"})
    assert _tree(cases) == before
    assert not access_log_path(cases / "IR-1").exists()

    context.mcp_config.mcp.access_log.level = "all"
    ok(context, "summarize_records", {**QUERY, "group_by": ["channel"]})
    after = _tree(cases)
    assert {name.split("/")[-1].split("-wal")[0].split("-shm")[0] for name in set(after) - set(before)} == {"access_log.sqlite"}
    assert {name: digest for name, digest in after.items() if name in before} == before


def test_rrs_006_a_page_with_the_access_log_warning_stays_within_the_bound(tmp_path: Path) -> None:
    """The warning is added after the rows are fitted, so its room is kept (ADR-0238)."""
    import json  # noqa: PLC0415

    cases = tmp_path / "cases"
    context = _context(cases, "all")
    access_log_path(cases / "IR-1").mkdir()  # every append fails
    whole = ok(context, "query_records", QUERY)
    size = len(json.dumps(whole, ensure_ascii=False))
    for bound in range(size - 120, size + 5):
        context.mcp_config.mcp.query.max_response_chars = bound
        body = ok(context, "query_records", QUERY)
        assert "W_ACCESS_LOG_WRITE_FAILED" in body["warnings"]
        assert len(json.dumps(body, ensure_ascii=False)) <= bound or len(body["items"]) == 1, bound
