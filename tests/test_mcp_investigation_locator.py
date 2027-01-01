# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The locator of a cited observation, per tool, and the call that reopens it (ADR-0260, IVR-012)."""

# ruff: noqa: S101, PLR2004

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core.adhoc_jobs import result_jsonl_path
from atoami.mcp import investigation_locator, query_profile
from atoami.mcp.errors import ToolFailure
from atoami.mcp.investigation_record import RECORD_DESCRIPTION
from atoami.mcp.row_value import RefChanged
from atoami.mcp.server import TOOLS
from atoami.runners.schema import CAPABILITY_UNIQUE_COLUMNS
from atoami.version import get_version
from tests import test_mcp_search_strings as strings_tests
from tests.mcp_harness import host_entry, make_context, ok, rewrite_store, write_case, write_store
from tests.test_mcp_investigation_record import CASE, HOST, Investigation, code, details, obs

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
ARTIFACT = "evtx-001"
MEM = "mem-001"
SPECS = {spec.name: spec for spec in TOOLS}


def make_case(tmp_path: Path) -> tuple[McpContext, Path]:
    cases = tmp_path / "cases"
    case_dir = write_case(
        cases,
        CASE,
        hosts=[
            host_entry(
                HOST,
                artifacts=(
                    (ARTIFACT, "evtx_dir"),
                    ("evtx-002", "evtx_dir"),
                    (MEM, "memory_dir"),
                    ("reg-dir", "registry_dir"),
                    ("reg-hive", "registry_hive"),
                ),
            )
        ],
    )
    write_store(
        case_dir,
        HOST,
        ARTIFACT,
        "event_timeline",
        [
            {
                "channel": "Security",
                "event_id": 4624,
                "record_id": number,
                "source_file": "Security.evtx",
                "rule_id": None,
                "computer": "dc01",
                "timestamp": f"2026-01-01T00:00:0{number}.000000Z",
                "timestamp_unix_ms": 1767225600000 + number * 1000,
            }
            for number in (1, 2, 3)
        ],
        source=EVTX_DUMP,
    )
    write_store(
        case_dir,
        HOST,
        "evtx-002",
        "event_timeline",
        [
            {
                "channel": "Security",
                "event_id": 4624,
                "record_id": 1,
                "source_file": "Other.evtx",
                "rule_id": None,
                "computer": "dc02",
                "timestamp": "2026-01-01T00:00:09.000000Z",
                "timestamp_unix_ms": 1767225609000,
            }
        ],
        source=EVTX_DUMP,
    )
    return make_context(cases), case_dir


def observe(  # noqa: PLR0913 -- one observation is fully described by these
    investigation: Investigation,
    tool: str,
    locator: dict[str, Any],
    *,
    arguments: dict[str, Any] | None = None,
    artifact_id: str = ARTIFACT,
    **extra: Any,  # noqa: ANN401 -- more observation fields
) -> dict[str, Any]:
    operation = {**obs("o1"), "tool": tool, "arguments": arguments or {"cited": tool}, "artifact_id": artifact_id, "locator": locator, **extra}
    investigation.start(operation) if investigation.base == 0 else investigation.write("checkpoint", [operation])
    return investigation.read("observations", id=operation["id"])["items"][0]


def row_locator(context: McpContext, record_id: int = 2) -> dict[str, Any]:
    items = ok(
        context,
        "query_records",
        {
            "case_id": CASE,
            "capability": "event_timeline",
            "host_id": HOST,
            "source": "all",
            "where": {"record_id": record_id},
            "fields": ["source_file", "record_id", "rule_id"],
        },
    )["items"]
    (item,) = items
    return {
        "kind": "row",
        "capability": "event_timeline",
        "source": item["_source"],
        "where": {"source_file": {"eq": item["source_file"]}, "record_id": {"eq": item["record_id"]}, "rule_id": {"is_null": True}},
        "ref": item["_ref"],
    }


# --- a stored locator is turned back into the call that reads it again -------------------------------------------------------


def test_a_cited_store_row_reopens_as_the_query_that_returns_exactly_that_row(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    investigation = Investigation(context)
    locator = row_locator(context)
    item = observe(investigation, "query_records", locator)
    reopen = item["reopen"]
    assert reopen["available"] is True
    assert reopen["tool"] == "query_records"
    again = ok(context, reopen["tool"], reopen["arguments"])["items"]
    assert [row["_ref"] for row in again] == [locator["ref"]]


# --- the server refuses a shape that does not belong to the tool -------------------------------------------------------------


def _row(context: McpContext) -> dict[str, Any]:
    return row_locator(context)


def test_the_tool_description_example_pins_the_same_columns_a_real_row_does(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    match = re.search(r"例: `(\{.*?\})`。", RECORD_DESCRIPTION)
    assert match
    example = json.loads(match.group(1))
    assert set(example["where"]) == set(row_locator(context)["where"]) - set(query_profile.OMISSIBLE_KEY_COLUMNS) | {"source_file"}
    assert all(set(condition) in ({"eq"}, {"is_null"}) for condition in example["where"].values())
    assert set(example) == {"kind", "capability", "source", "ref", "where"}
    assert "そのまま写す" in RECORD_DESCRIPTION  # the where values come from the cited row, as the mismatch refusal enforces


def test_a_store_row_needs_its_identifying_columns_a_real_ref_and_the_right_source(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    good = row_locator(context)

    def refused(locator: dict[str, Any]) -> ToolFailure:
        return Investigation(context, "x").fail(
            "checkpoint",
            [{"op": "open_investigation", "title": "t"}, {**obs("o1"), "tool": "query_records", "artifact_id": ARTIFACT, "locator": locator}],
        )

    missing = refused({**good, "where": {"source_file": {"eq": "Security.evtx"}}}).error_object
    assert missing.error_code == "E_RECORD_INVALID"  # record_id identifies the row, so the caller writes it
    assert {"source_file", "record_id", "rule_id"} <= set(missing.details["unique_key"])  # the error names the key
    assert "record_id" in missing.message
    assert code(refused({**good, "where": {}})) == "E_RECORD_INVALID"
    assert code(refused({**good, "where": {**good["where"], "source_file": {"eq": "Other.evtx"}}})) == "E_RECORD_INVALID"
    assert code(refused({**good, "where": {**good["where"], "record_id": {"gt": 1}}})) == "E_RECORD_INVALID"  # not exact
    assert (
        code(refused({**good, "where": {**good["where"], "no_such_column": {"eq": 1}}})) == "E_RECORD_INVALID"
    )  # not a condition query_records takes
    assert code(refused({**good, "ref": "r2:not/a/real/ref"})) == "E_RECORD_INVALID"
    assert (
        code(refused({**good, "source": "atoami.runners.evtx.hayabusa.HayabusaRunner", "ref": good["ref"]})) == "E_RECORD_INVALID"
    )  # the ref names another source
    assert code(refused({**good, "source": "NoSuchRunner"})) == "E_RECORD_INVALID"
    assert code(refused({**good, "field": "nope"})) == "E_RECORD_INVALID"
    assert code(refused({**good, "pointer": "/a"})) == "E_RECORD_INVALID"  # a pointer needs its field
    other_host = {**good, "ref": good["ref"].replace(f"/{HOST}/", "/OTHER/")}
    assert code(refused(other_host)) == "E_RECORD_INVALID"
    other_case = {**good, "ref": good["ref"].replace("r2:IR-1/", "r2:IR-9/")}
    assert code(refused(other_case)) == "E_RECORD_INVALID"


# --- the key columns that only say where a row came from are filled from the row (ADR-0262) -----------------------------------


def test_the_columns_left_out_are_filled_from_the_cited_row(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    full = row_locator(context, 2)
    investigation = Investigation(context)
    short = {**full, "where": {"record_id": {"eq": 2}}}
    item = observe(investigation, "query_records", short)
    assert item["reopen"]["arguments"]["where"] == full["where"]  # the string as eq, the null rule_id as is_null
    assert short["where"] == {"record_id": {"eq": 2}}
    (again,) = ok(context, item["reopen"]["tool"], item["reopen"]["arguments"])["items"]
    assert again["_ref"] == full["ref"]


def test_the_same_row_written_another_way_is_the_same_observation(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    full = row_locator(context, 2)
    investigation = Investigation(context)
    observe(investigation, "query_records", full)
    spellings = (
        {"record_id": {"eq": 2}},
        {"source_file": "Security.evtx", "record_id": 2},
        {**full["where"], "computer": {"eq": "dc01"}},
    )
    for where in spellings:
        operation = {**obs("o2"), "tool": "query_records", "arguments": {"cited": "query_records"}, "artifact_id": ARTIFACT}
        failure = investigation.fail("checkpoint", [{**operation, "locator": {**full, "where": where}}])
        assert details(failure)["existing_id"] == "o1"


def test_every_public_key_keeps_a_column_that_identifies_the_row() -> None:
    for capability in CAPABILITY_UNIQUE_COLUMNS:
        key = query_profile.key_columns(capability)
        if key:
            assert query_profile.identifying_columns(capability), capability
    assert query_profile.key_columns("volume_info") == []
    # One row per file: the file is the row, though elsewhere ``source_file`` only says where a row came from.
    assert query_profile.identifying_columns("event_log_coverage") == ["source_file"]


def test_a_row_without_a_public_key_is_cited_by_an_ordinary_column(tmp_path: Path) -> None:
    context, case_dir = make_case(tmp_path)
    boot = "atoami.runners.disk.boot_sector.VolumeInfoRunner"
    write_store(case_dir, HOST, ARTIFACT, "volume_info", [{"file_system": "NTFS", "cluster_size": 4096}], source=boot)
    (row,) = ok(context, "query_records", {"case_id": CASE, "capability": "volume_info", "host_id": HOST, "source": "all"})["items"]
    locator = {
        "kind": "row",
        "capability": "volume_info",
        "source": row["_source"],
        "where": {"file_system": {"eq": "NTFS"}},
        "ref": row["_ref"],
    }
    item = observe(Investigation(context), "query_records", locator)
    assert item["reopen"]["arguments"]["where"] == locator["where"]  # nothing to fill
    (again,) = ok(context, item["reopen"]["tool"], item["reopen"]["arguments"])["items"]
    assert again["_ref"] == row["_ref"]
    mismatched = {**locator, "where": {"file_system": {"eq": "FAT32"}}}
    assert code(_cite(context, mismatched, investigation_id="m")) == "E_RECORD_INVALID"


# --- the marker: a reopen call that no longer reads what was cited ------------------------------------------------------------


def test_the_server_version_that_wrote_an_update_is_recorded(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    import sqlite3  # noqa: PLC0415 -- only this test reads the file itself
    from contextlib import closing  # noqa: PLC0415 -- see above

    from tests.test_mcp_investigation_record import store_file  # noqa: PLC0415 -- the shared helper

    with closing(sqlite3.connect(store_file(context))) as conn:
        assert conn.execute("SELECT server_version FROM updates").fetchone()[0] == get_version()


def test_a_row_cited_before_a_reanalysis_is_marked_and_the_record_is_still_read(tmp_path: Path) -> None:
    context, case_dir = make_case(tmp_path)
    investigation = Investigation(context)
    observe(investigation, "query_records", row_locator(context))
    assert investigation.read("observations", id="o1")["items"][0]["reopen"]["available"] is True
    rewrite_store(case_dir / HOST / ARTIFACT / "event_timeline" / "normalized.sqlite")  # a re-analysis moved the store's generation
    item = investigation.read("observations", id="o1")["items"][0]
    assert item["reopen"] == {"available": False, "reason": "store_generation_changed", "written_by_version": get_version()}
    assert item["body"]["fact"] == "fact of o1"
    assert investigation.read("status")["items"][0]["counts"]["observation"]["live"] == 1


# --- review follow-ups: what the reopen call has to carry to read the same thing --------------------------------------------


def _cite(  # noqa: PLR0913 -- one citation is fully described by these
    context: McpContext,
    locator: dict[str, Any],
    *,
    tool: str = "query_records",
    artifact: str = ARTIFACT,
    investigation_id: str = "x",
    arguments: dict[str, Any] | None = None,
) -> ToolFailure:
    operation = {**obs("o1"), "tool": tool, "artifact_id": artifact, "locator": locator, **({"arguments": arguments} if arguments else {})}
    return Investigation(context, investigation_id).fail("checkpoint", [{"op": "open_investigation", "title": "t"}, operation])


def test_a_row_must_be_the_row_its_ref_names(tmp_path: Path) -> None:
    context, case_dir = make_case(tmp_path)
    good = row_locator(context, 2)
    other = row_locator(context, 3)
    mixed = {**good, "where": other["where"]}  # a real ref of record 2 with the complete key of record 3
    failure = _cite(context, mixed)
    assert code(failure) == "E_RECORD_INVALID"
    assert "same row" in failure.error_object.message
    # A ref read before a re-analysis is refused when it is cited: the key can no longer be checked against that row.
    rewrite_store(case_dir / HOST / ARTIFACT / "event_timeline" / "normalized.sqlite")
    assert "earlier generation" in _cite(context, good, investigation_id="y").error_object.message


def test_a_cited_column_is_read_back_as_that_column(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    investigation = Investigation(context)
    item = observe(investigation, "query_records", {**row_locator(context, 2), "field": "computer"})
    assert item["reopen"]["arguments"]["fields"] == ["computer"]
    (row,) = ok(context, item["reopen"]["tool"], item["reopen"]["arguments"])["items"]
    assert row["computer"] == "dc01"


def test_a_corrected_observation_is_checked_like_a_new_one(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    investigation = Investigation(context)
    observe(investigation, "query_records", row_locator(context, 2))
    foreign = {**row_locator(context, 2)}
    foreign["ref"] = foreign["ref"].replace("r2:IR-1/", "r2:IR-9/")
    revised = {**obs("o1"), "op": "revise_observation", "tool": "query_records", "locator": foreign, "reason": "typo"}
    failure = investigation.fail("correction", [revised])
    assert code(failure) == "E_RECORD_INVALID"
    other_row = {**row_locator(context, 3)}
    mismatched = {**revised, "locator": {**other_row, "where": row_locator(context, 2)["where"]}}
    assert code(investigation.fail("correction", [mismatched])) == "E_RECORD_INVALID"


def test_a_pattern_b_row_cited_by_one_of_its_times_is_found_again_among_its_rows(tmp_path: Path) -> None:
    from tests.mcp_harness import write_pattern_b_store  # noqa: PLC0415 -- only this test lays out a pattern-B store

    context, case_dir = make_case(tmp_path)
    recmd = "atoami.runners.registry.recmd.RECmdRunner"
    parent = {
        "hive_path": "SOFTWARE",
        "key_path": "Microsoft\\Windows\\CurrentVersion\\Run",
        "value_name": "coreupdate",
        "sub_category": "s",
        "category": "persistence",
        "events": [
            (None, "2026-01-01T00:00:01.000000Z", 1767225601000, "key_last_write_timestamp"),
            (None, "2026-01-01T00:00:09.000000Z", 1767225609000, "key_last_write_timestamp"),
        ],
    }
    write_pattern_b_store(case_dir, HOST, "reg-dir", "registry_entries", [parent], source=recmd)
    rows = ok(context, "query_records", {"case_id": CASE, "capability": "registry_entries", "host_id": HOST, "source": "all"})["items"]
    assert len(rows) == 2  # one row for each time of the same value
    cited = rows[1]
    locator = {
        "kind": "row",
        "capability": "registry_entries",
        "source": cited["_source"],
        "where": {"hive_path": {"eq": "SOFTWARE"}, "key_path": {"eq": parent["key_path"]}, "value_name": {"eq": "coreupdate"}},
        "ref": cited["_ref"],
    }
    item = observe(Investigation(context), "query_records", locator, artifact_id="reg-dir")
    again = ok(context, item["reopen"]["tool"], item["reopen"]["arguments"])["items"]
    assert cited["_ref"] in [row["_ref"] for row in again]
    mismatched = {**locator, "where": {**locator["where"], "value_name": {"eq": "other"}}}
    assert code(_cite(context, mismatched, artifact="reg-dir", investigation_id="m")) == "E_RECORD_INVALID"


def test_a_row_key_takes_only_conditions_a_reopen_can_check_against_the_ref(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    good = row_locator(context, 2)
    extra = {**good, "where": {**good["where"], "computer": {"ne": "dc01"}}}
    failure = _cite(context, extra)
    assert code(failure) == "E_RECORD_INVALID"
    assert "eq or is_null" in failure.error_object.message


def test_a_ref_that_changes_while_checked_is_a_record_error_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = make_case(tmp_path)
    locator = row_locator(context, 2)

    def changed(*_args: object, **_kwargs: object) -> None:
        raise RefChanged

    monkeypatch.setattr("atoami.mcp.investigation_ops.read_row_value", changed)
    investigation = Investigation(context)
    failure = investigation.fail(
        "checkpoint", [{"op": "open_investigation", "title": "t"}, {**obs("o1"), "tool": "query_records", "locator": locator}]
    )
    assert code(failure) == "E_RECORD_INVALID"
    monkeypatch.undo()
    with pytest.raises(ToolFailure) as caught:  # the whole batch rolled back, the investigation was not even opened
        investigation.read("observations")
    assert code(caught.value) == "E_RECORD_NOT_FOUND"


def test_a_cut_identifying_value_is_cited_from_a_reread_of_the_whole_value(tmp_path: Path) -> None:
    context, case_dir = make_case(tmp_path)
    source = "atoami.runners.wmi.ccm_rua.CcmRecentlyUsedAppsRunner"
    key = "ProductGuid=" + "a" * 60
    write_store(case_dir, HOST, ARTIFACT, "ccm_recently_used_apps", [{"namespace": "root\\ccm", "instance_key": key}], source=source)
    query = {"case_id": CASE, "capability": "ccm_recently_used_apps", "host_id": HOST, "source": "all", "fields": ["path"]}
    (cut,) = ok(context, "query_records", {**query, "max_value_chars": 20})["items"]
    (whole,) = ok(context, "query_records", query)["items"]
    assert "/instance_key" in cut["_truncated"]
    locator = {"kind": "row", "capability": "ccm_recently_used_apps", "source": cut["_source"], "ref": cut["_ref"]}
    namespace = {"eq": whole["namespace"]}
    fragment = {**locator, "where": {"namespace": namespace, "instance_key": {"eq": cut["instance_key"]}}}
    assert code(_cite(context, fragment, investigation_id="c")) == "E_RECORD_INVALID"
    item = observe(
        Investigation(context), "query_records", {**locator, "where": {"namespace": namespace, "instance_key": {"eq": whole["instance_key"]}}}
    )
    assert item["reopen"]["available"] is True


# --- every other citation stores the call as it was made, and the item's identity in its result -------------------------------


def _call(tool: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401, ARG001 -- the call's own arguments; the tool is named for the reader
    return {"case_id": CASE, "host_id": HOST, **arguments}


def _refusal(context: McpContext, tool: str, arguments: dict[str, Any]) -> ToolFailure:
    """What the tool itself says to these arguments."""
    with pytest.raises(ToolFailure) as caught:
        SPECS[tool].handler(context, arguments)
    return caught.value


WIDE = _call("summarize_records", capability="event_timeline", source="all", group_by=["event_id"])


def test_a_summary_over_two_artifacts_is_reopened_as_the_same_wide_call(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    (group,) = ok(context, "summarize_records", WIDE)["items"]
    assert group["count"] == 4  # three rows of one artifact and one of another
    item = observe(Investigation(context), "summarize_records", {"kind": "group", "group": {"event_id": 4624}}, arguments=WIDE)
    reopen = item["reopen"]
    assert reopen == {"available": True, "tool": "summarize_records", "arguments": WIDE, "select": {"group": {"event_id": 4624}}}
    again = ok(context, reopen["tool"], reopen["arguments"])["items"]
    (cited,) = [row for row in again if all(row[column] == value for column, value in reopen["select"]["group"].items())]
    assert cited["count"] == 4


def test_a_group_names_each_column_it_was_keyed_by_and_may_hold_a_null(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    wide = {**WIDE, "group_by": ["event_id", "computer"]}
    for group in ({"event_id": 4624}, {"event_id": 4624, "computer": "dc01", "channel": "x"}, {}, "event_id"):
        assert code(_cite(context, {"kind": "group", "group": group}, tool="summarize_records", arguments=wide)) == "E_RECORD_INVALID"
    observe(Investigation(context), "summarize_records", {"kind": "group", "group": {"event_id": 4624, "computer": None}}, arguments=wide)


def test_a_call_the_tool_would_refuse_is_refused_with_the_tools_own_error(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    for tool, locator, arguments in (
        ("summarize_records", {"kind": "group", "group": {"details": "x"}}, {**WIDE, "group_by": ["details"]}),
        ("summarize_records", {"kind": "group", "group": {"event_id": 1}}, {**WIDE, "min_count": 0}),
        ("read_evidence_file", {"kind": "call"}, _call("read_evidence_file", artifact_id=ARTIFACT, path="x", bogus=1)),
    ):
        refused = _cite(context, locator, tool=tool, arguments=arguments, investigation_id=f"i{len(arguments)}{tool[:3]}")
        expected = _refusal(context, tool, arguments) if tool != "read_evidence_file" else None
        if expected is not None:
            assert refused.error_object.error_code == expected.error_object.error_code
        else:
            assert code(refused) == "E_QUERY_INVALID_PARAM"
        assert details(refused)["op"] == 1


def test_a_call_of_another_case_or_missing_a_required_argument_is_refused(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    locator = {"kind": "group", "group": {"event_id": 4624}}
    other = {**WIDE, "case_id": "IR-2"}
    # The helper writes the record's own case into the cited call; a call of another case is sent as the raw operation.
    operation = {**obs("o1"), "tool": "summarize_records", "arguments": other, "locator": locator}
    investigation = Investigation(context)
    investigation.case_id = CASE
    arguments = {"case_id": CASE, "investigation_id": "raw", "update_id": "u1", "kind": "checkpoint", "base": 0}
    arguments["ops"] = [{"op": "open_investigation", "title": "t"}, operation]
    with pytest.raises(ToolFailure) as caught:
        SPECS["record_investigation"].handler(context, arguments)
    assert code(caught.value) == "E_RECORD_INVALID"
    without = {key: value for key, value in WIDE.items() if key != "group_by"}
    assert code(_cite(context, locator, tool="summarize_records", arguments=without, investigation_id="n")) == "E_RECORD_INVALID"


def _strings(tmp_path: Path) -> tuple[McpContext, dict[str, Any]]:
    """The case and strings store the search_strings tests use: host WS01, artifact mem-001, one string at offset 5 and one at 40."""
    cases = tmp_path / "cases"
    case_dir = strings_tests._case(cases)
    strings_tests._store(case_dir, "WS01", "mem-001", {"mem.raw": [(5, "ASCII", "needle"), (40, "ASCII", "a haystack with a needle")]})
    return strings_tests._context(cases, tmp_path), {"case_id": CASE, "host_id": "WS01", "artifact_id": "mem-001"}


def _hit_op(call: dict[str, Any], **locator: Any) -> dict[str, Any]:  # noqa: ANN401 -- the hit's own fields
    place = {"kind": "hit", "artifact_id": "mem-001", "path": "mem.raw", "offset": 5, **locator}
    return {**obs("o1"), "host_id": "WS01", "artifact_id": "mem-001", "tool": "search_strings", "arguments": call, "locator": place}


def test_a_search_without_a_pattern_is_reopened_as_that_range_and_the_hit_is_selected(tmp_path: Path) -> None:
    context, scope = _strings(tmp_path)
    call = {**scope, "path": "mem.raw", "offset_from": 5, "offset_to": 10}
    investigation = Investigation(context)
    investigation.start(_hit_op(call))
    reopen = investigation.read("observations", id="o1")["items"][0]["reopen"]
    assert reopen == {
        "available": True,
        "tool": "search_strings",
        "arguments": call,
        "select": {"artifact_id": "mem-001", "path": "mem.raw", "offset": 5},
    }
    hits = ok(context, reopen["tool"], reopen["arguments"])["items"]
    assert [hit["offset"] for hit in hits] == [5]


@strings_tests.requires_rg
def test_a_literal_of_the_least_length_and_a_one_character_regex_are_reopened_as_stored(tmp_path: Path) -> None:
    context, scope = _strings(tmp_path)
    for number, extra in enumerate(({"pattern": "nee"}, {"pattern": "n", "regex": True})):
        call = {**scope, **extra}
        investigation = Investigation(context, f"s{number}")
        investigation.start(_hit_op(call))
        reopen = investigation.read("observations", id="o1")["items"][0]["reopen"]
        assert reopen["arguments"] == call
        assert 5 in [hit["offset"] for hit in ok(context, reopen["tool"], reopen["arguments"])["items"]]


def test_a_search_takes_the_calls_the_tool_takes_and_no_others(tmp_path: Path) -> None:
    context, scope = _strings(tmp_path)
    for number, bad in enumerate(({"pattern": "n"}, {"pattern": "a\tb"}, {"pattern": "a\nb", "regex": True}, {})):
        call = {**scope, **bad}
        failure = Investigation(context, f"b{number}").fail("checkpoint", [{"op": "open_investigation", "title": "t"}, _hit_op(call)])
        assert failure.error_object.error_code != "E_RECORD_INVALID"  # the tool's own error, as it gives it
        assert details(failure)["op"] == 1
        with pytest.raises(ToolFailure) as expected:
            SPECS["search_strings"].handler(context, call)
        assert failure.error_object.error_code == expected.value.error_object.error_code


def test_a_hit_names_its_place_in_the_terms_the_item_gave(tmp_path: Path) -> None:
    context, scope = _strings(tmp_path)
    call = {**scope, "path": "mem.raw", "offset_from": 5, "offset_to": 10}
    store = {"offset_space": "physical", "encoding": "ASCII", "line": 3}
    investigation = Investigation(context)
    investigation.start(_hit_op(call, **store))
    select = investigation.read("observations", id="o1")["items"][0]["reopen"]["select"]
    assert select == {"artifact_id": "mem-001", "path": "mem.raw", "offset": 5, **store}
    for number, odd in enumerate(
        (
            {"offset": -1},
            {"line": 0},
            {"path": "../x"},
            {"offset_space": "file"},
            {"store_id": None},
            {"artifact_id": "mem-002"},
            {"artifact_id": None},
        )
    ):
        failure = Investigation(context, f"h{number}").fail(
            "checkpoint", [{"op": "open_investigation", "title": "t"}, _hit_op(call, **{**store, **odd})]
        )
        assert code(failure) == "E_RECORD_INVALID"
    alone = Investigation(context, "alone").fail(
        "checkpoint", [{"op": "open_investigation", "title": "t"}, _hit_op(call, offset_space="compressed_store")]
    )
    assert code(alone) == "E_RECORD_INVALID"


def test_a_hit_may_leave_out_the_artifact_of_its_observation(tmp_path: Path) -> None:
    context, scope = _strings(tmp_path)
    call = {**scope, "path": "mem.raw", "offset_from": 5, "offset_to": 10}
    operation = _hit_op(call)
    del operation["locator"]["artifact_id"]
    investigation = Investigation(context)
    investigation.start(operation)
    item = investigation.read("observations", id="o1")["items"][0]
    assert item["reopen"]["select"] == {"artifact_id": "mem-001", "path": "mem.raw", "offset": 5}


def test_the_other_tools_keep_their_call_verbatim(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    cases = (
        (
            "read_evidence_file",
            {"kind": "call"},
            _call("read_evidence_file", artifact_id=ARTIFACT, path="Logs/Security.evtx", offset=0, length=16),
            ARTIFACT,
            None,
        ),
        (
            "query_registry_adhoc",
            {"kind": "call"},
            _call("query_registry_adhoc", artifact_id="reg-hive", mode="key", query="Run"),
            "reg-hive",
            None,
        ),
        (
            "list_memory_region_coverage",
            {"kind": "memory_region", "region_id": f"{MEM}:4:0x1000"},
            _call("list_memory_region_coverage", artifact_id=MEM, pid=[4]),
            MEM,
            {"region_id": f"{MEM}:4:0x1000"},
        ),
        (
            "list_evidence_files",
            {"kind": "evidence_entry", "path": "Windows"},
            _call("list_evidence_files", artifact_id=ARTIFACT),
            ARTIFACT,
            {"path": "Windows"},
        ),
    )
    for number, (tool, locator, call, artifact, select) in enumerate(cases):
        item = observe(Investigation(context, f"v{number}"), tool, locator, arguments=call, artifact_id=artifact)
        expected = {"available": True, "tool": tool, "arguments": call, **({"select": select} if select else {})}
        assert item["reopen"] == expected
    assert (
        code(
            _cite(context, {"kind": "memory_region", "region_id": "no-pid"}, tool="list_memory_region_coverage", arguments=cases[2][2], artifact=MEM)
        )
        == "E_RECORD_INVALID"
    )


def test_an_adhoc_row_is_reopened_as_the_stored_call_and_found_by_its_row_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_adhoc_result_filter import _job  # noqa: PLC0415 -- a finished job with six rows, as the tool's own tests build it
    from tests.test_mcp_adhoc_memory import ARTIFACT_ID, CASE_ID, HOST_ID  # noqa: PLC0415 -- the case that job lives in

    context, case_dir, operation_id = _job(tmp_path, monkeypatch)
    call = {"case_id": CASE_ID, "operation_id": operation_id, "where": {"signed": {"eq": 1}}}  # rows 1, 3 and 5 match
    investigation = Investigation(context, "adhoc", case_id=CASE_ID)
    investigation.start(
        {
            **obs("o1"),
            "tool": "get_adhoc_result",
            "host_id": HOST_ID,
            "artifact_id": ARTIFACT_ID,
            "arguments": call,
            "locator": {"kind": "adhoc_row", "row": 3},
        }
    )
    reopen = investigation.read("observations", id="o1")["items"][0]["reopen"]
    assert reopen == {"available": True, "tool": "get_adhoc_result", "arguments": call, "select": {"_row": 3}}
    rows = [item["_row"] for item in ok(context, reopen["tool"], reopen["arguments"])["items"]]
    assert reopen["select"]["_row"] in rows
    # The result file gone while the job's record is still there is the deletion get_adhoc_result itself reports.
    result_jsonl_path(case_dir, operation_id).unlink()
    assert investigation.read("observations", id="o1")["items"][0]["reopen"]["reason"] == "adhoc_result_deleted"


def test_an_adhoc_result_deleted_after_it_was_cited_is_marked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_adhoc_result_filter import _job  # noqa: PLC0415 -- a finished job with six rows, as the tool's own tests build it
    from tests.test_mcp_adhoc_memory import ARTIFACT_ID, CASE_ID, HOST_ID  # noqa: PLC0415 -- the case that job lives in

    context, case_dir, operation_id = _job(tmp_path, monkeypatch)
    call = {"case_id": CASE_ID, "operation_id": operation_id}
    investigation = Investigation(context, case_id=CASE_ID)
    investigation.start({**obs("o1"), **_adhoc(call, 0, HOST_ID, ARTIFACT_ID)})
    assert investigation.read("observations", id="o1")["items"][0]["reopen"]["available"] is True
    shutil.rmtree(result_jsonl_path(case_dir, operation_id).parent)
    assert investigation.read("observations", id="o1")["items"][0]["reopen"] == {
        "available": False,
        "reason": "adhoc_result_deleted",
        "written_by_version": get_version(),
    }


def _adhoc(call: dict[str, Any], row: int, host_id: str, artifact_id: str) -> dict[str, Any]:
    locator = {"kind": "adhoc_row", "row": row}
    return {"tool": "get_adhoc_result", "arguments": call, "locator": locator, "host_id": host_id, "artifact_id": artifact_id}


def test_an_adhoc_row_must_be_a_row_a_completed_job_of_the_case_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.mcp import adhoc_memory  # noqa: PLC0415 -- the tool that starts the job that is left running
    from tests.test_adhoc_result_filter import _job  # noqa: PLC0415 -- a finished job with six rows
    from tests.test_mcp_adhoc_memory import ARTIFACT_ID, CASE_ID, HOST_ID, _arguments, _dispatched  # noqa: PLC0415 -- its case

    context, case_dir, done = _job(tmp_path, monkeypatch)
    running = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(args={"pid": 5})).operation_id
    investigation = Investigation(context, case_id=CASE_ID)
    investigation.start()

    def refusal(operation_id: str, row: int = 0) -> str:
        call = {"case_id": CASE_ID, "operation_id": operation_id}
        failed = investigation.fail("checkpoint", [{**obs("o2"), **_adhoc(call, row, HOST_ID, ARTIFACT_ID)}])
        assert code(failed) == "E_RECORD_INVALID"
        return failed.error_object.message

    assert "is not a job of this case" in refusal("no-such-operation")  # another case's job is not in this case's log either
    assert "is not a job of this case" in refusal("../escape")
    assert "is not completed" in refusal(running)
    assert "outside the 6 rows" in refusal(done, 6)
    # The last row is accepted from the recorded count: the result file is not read.
    result_jsonl_path(case_dir, done).write_text("", encoding="utf-8")
    investigation.write("checkpoint", [{**obs("o1"), **_adhoc({"case_id": CASE_ID, "operation_id": done}, 5, HOST_ID, ARTIFACT_ID)}])
    result_jsonl_path(case_dir, done).unlink()
    assert "has been deleted" in refusal(done)


def test_the_same_item_of_two_different_calls_is_two_observations(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    investigation = Investigation(context)
    locator = {"kind": "group", "group": {"event_id": 4624}}
    observe(investigation, "summarize_records", locator, arguments=WIDE)
    narrow = {**WIDE, "artifact_id": ARTIFACT}
    investigation.write("checkpoint", [{**obs("o2"), "tool": "summarize_records", "arguments": narrow, "locator": locator}])
    again = {**obs("o3"), "tool": "summarize_records", "arguments": WIDE, "locator": locator}
    assert details(investigation.fail("checkpoint", [again]))["existing_id"] == "o1"


def test_a_removed_tool_or_a_call_it_no_longer_takes_leaves_the_record_readable_with_a_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, _ = make_case(tmp_path)
    investigation = Investigation(context)
    investigation.start(
        obs("o1"),
        {
            **obs("o2"),
            "tool": "list_evidence_files",
            "arguments": _call("list_evidence_files", artifact_id=ARTIFACT),
            "locator": {"kind": "evidence_entry", "path": "x"},
        },
    )
    kinds = {key: value for key, value in investigation_locator.TOOL_KINDS.items() if key != "read_evidence_file"}
    monkeypatch.setattr("atoami.mcp.investigation_views.TOOL_KINDS", kinds)
    by_id = {item["id"]: item for item in investigation.read("observations")["items"]}
    assert by_id["o1"]["reopen"] == {"available": False, "reason": "tool_unknown", "written_by_version": get_version()}
    assert by_id["o2"]["reopen"]["available"] is True
    monkeypatch.undo()
    shapes = dict(investigation_locator.KIND_FIELDS)
    shapes["call"] = (("kind", "checksum"), ())  # a later version asks for one more field
    monkeypatch.setattr(investigation_locator, "KIND_FIELDS", shapes)
    assert investigation.read("observations", id="o1")["items"][0]["reopen"] == {
        "available": False,
        "reason": "locator_shape_mismatch",
        "written_by_version": get_version(),
    }
    assert investigation.read("status")["items"][0]["counts"]["observation"]["live"] == 2


def test_a_hit_of_a_wide_search_is_selected_by_the_artifact_too_and_takes_a_physical_offset(tmp_path: Path) -> None:
    context, scope = _strings(tmp_path)
    wide = {key: value for key, value in scope.items() if key != "artifact_id"} | {"pattern": "needle"}
    cited = {"artifact_id": "mem-001", "path": "mem.raw", "offset": 5, "encoding": "ascii", "offset_space": "physical"}
    investigation = Investigation(context)
    investigation.start(_hit_op(wide, **cited))
    reopen = investigation.read("observations", id="o1")["items"][0]["reopen"]
    assert reopen["arguments"] == wide  # not narrowed to the cited artifact
    assert reopen["select"] == cited
    assert Investigation(context, "p").fail("checkpoint", [{"op": "open_investigation", "title": "t"}, _hit_op(wide, **{**cited, "store_id": "s"})])
    assert strings_tests.requires_rg is not None


def test_a_call_is_checked_by_the_tools_own_contract_even_where_the_schema_allows_it(tmp_path: Path) -> None:
    context, _ = make_case(tmp_path)
    cases = (
        ("list_memory_region_coverage", {"kind": "memory_region", "region_id": f"{MEM}:4:0x1000"}, MEM, {"pid": []}, "E_QUERY_INVALID_PARAM"),
        ("query_registry_adhoc", {"kind": "call"}, "reg-hive", {"mode": "key"}, "E_ADHOC_PARAM_INVALID"),
        ("query_registry_adhoc", {"kind": "call"}, "reg-hive", {"mode": "written_keys", "query": "Run"}, "E_ADHOC_PARAM_INVALID"),
        ("read_evidence_file", {"kind": "call"}, ARTIFACT, {"path": "../x"}, "E_EVIDENCE_PATH_INVALID"),
        ("read_evidence_file", {"kind": "call"}, ARTIFACT, {"path": "a", "length": 2**40}, "E_EVIDENCE_TOO_LARGE"),
        ("list_evidence_files", {"kind": "evidence_entry", "path": ""}, ARTIFACT, {"path": "/etc"}, "E_EVIDENCE_PATH_INVALID"),
    )
    for number, (tool, locator, artifact, extra, expected) in enumerate(cases):
        arguments = _call("x", artifact_id=artifact, **extra)
        failure = _cite(context, locator, tool=tool, artifact=artifact, arguments=arguments, investigation_id=f"c{number}")
        assert failure.error_object.error_code == expected, (tool, arguments)
        assert details(failure)["op"] == 1
    # The tool itself says the same where it asks before it opens anything.
    assert _refusal(context, "list_memory_region_coverage", _call("x", artifact_id=MEM, pid=[])).error_object.error_code == "E_QUERY_INVALID_PARAM"


def test_a_summary_cited_before_its_stores_changed_is_marked(tmp_path: Path) -> None:
    context, case_dir = make_case(tmp_path)
    investigation = Investigation(context)
    observe(investigation, "summarize_records", {"kind": "group", "group": {"event_id": 4624}}, arguments=WIDE)
    assert investigation.read("observations", id="o1")["items"][0]["reopen"]["available"] is True
    extra = {
        "channel": "Security",
        "event_id": 4624,
        "record_id": 9,
        "source_file": "Other.evtx",
        "rule_id": None,
        "computer": "dc02",
        "timestamp": "2026-01-01T00:00:10.000000Z",
        "timestamp_unix_ms": 1767225610000,
    }
    rewrite_store(case_dir / HOST / "evtx-002" / "event_timeline" / "normalized.sqlite", extra_row=extra)  # a re-analysis added a row
    marker = investigation.read("observations", id="o1")["items"][0]["reopen"]
    assert marker == {"available": False, "reason": "store_generation_changed", "written_by_version": get_version()}
    (group,) = ok(context, "summarize_records", WIDE)["items"]
    assert group["count"] == 5  # what the marker is about


def test_a_row_and_a_summary_of_one_store_are_judged_alone_and_together(tmp_path: Path) -> None:
    """The two questions are about the same store and have different answers' shapes: neither may reuse the other's cached answer."""
    context, case_dir = make_case(tmp_path)
    investigation = Investigation(context)
    narrow = {**WIDE, "artifact_id": ARTIFACT}
    investigation.start(
        {**obs("o1"), "tool": "query_records", "arguments": {"cited": 1}, "locator": row_locator(context)},
        {**obs("o2"), "tool": "summarize_records", "arguments": narrow, "locator": {"kind": "group", "group": {"event_id": 4624}}},
    )

    def reopen(**arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the read's own arguments
        return {item["id"]: item["reopen"] for item in investigation.read("observations", **arguments)["items"]}

    assert reopen(id="o1")["o1"]["available"]  # each alone
    assert reopen(id="o2")["o2"]["available"]
    assert all(marker["available"] for marker in reopen().values())  # both on one page
    assert all(marker["available"] for marker in reversed(list(reopen().values())))
    rewrite_store(case_dir / HOST / ARTIFACT / "event_timeline" / "normalized.sqlite")  # a re-analysis
    assert {marker["reason"] for marker in reopen().values()} == {"store_generation_changed"}
    assert reopen(id="o1")["o1"]["reason"] == reopen(id="o2")["o2"]["reason"] == "store_generation_changed"


def test_a_hit_in_a_compression_store_is_marked_when_that_store_is_gone(tmp_path: Path) -> None:
    from tests import test_mcp_store_strings as store_tests  # noqa: PLC0415 -- the fixture that builds a compression store

    cases = tmp_path / "cases"
    store_tests._build(cases)
    context = strings_tests._context(cases, tmp_path, rg=None)
    call = {
        "case_id": CASE,
        "host_id": "WS01",
        "artifact_id": "mem-001",
        "path": "mem.raw",
        "offset_space": "compressed_store",
        "store_id": store_tests._MARK,
        "offset_from": 16,
        "offset_to": 20,
    }
    hit = {"offset": 16, "offset_space": "compressed_store", "store_id": store_tests._MARK}
    investigation = Investigation(context)
    investigation.start(_hit_op(call, **hit))
    assert investigation.read("observations", id="o1")["items"][0]["reopen"]["available"] is True
    with closing(sqlite3.connect(cases / "IR-1" / "WS01" / "mem-001" / "binary_strings" / "normalized.sqlite")) as conn:
        conn.execute(
            "UPDATE records SET raw_file = replace(raw_file, ?, ?) WHERE offset_space = 'compressed_store'",
            (store_tests._MARK, "20260202T000000Z-2-00000002"),
        )
        conn.commit()  # analyzed again: the offsets of the earlier run mean nothing
    marker = investigation.read("observations", id="o1")["items"][0]["reopen"]
    assert marker == {"available": False, "reason": "store_generation_changed", "written_by_version": get_version()}


def _evidence(tmp_path: Path) -> tuple[McpContext, Path, Path, Investigation]:
    """A real directory artifact with the integrity table the pipeline writes for it."""
    from tests import mcp_evidence_harness as harness  # noqa: PLC0415 -- the helper that registers real evidence

    context, case_dir, root = harness.evidence_case(tmp_path, {"a.txt": "one", "sub/b.txt": "two"})
    harness.give_table(case_dir, root)
    return context, case_dir, root, Investigation(context, case_id=harness.CASE_ID)


def _cite_file(investigation: Investigation, observation_id: str, tool: str, locator: dict[str, Any], **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the call's own arguments
    call = {"case_id": investigation.case_id, "host_id": HOST, "artifact_id": "file_collection-001", **arguments}
    operation = {**obs(observation_id), "tool": tool, "arguments": call, "artifact_id": "file_collection-001", "locator": locator}
    investigation.start(operation) if investigation.base == 0 else investigation.write("checkpoint", [operation])
    return investigation.read("observations", id=observation_id)["items"][0]


def test_a_file_read_is_pinned_by_the_digest_its_table_records_and_marked_when_the_file_changes(tmp_path: Path) -> None:
    context, case_dir, root, investigation = _evidence(tmp_path)
    from atoami.core.integrity import scan_tree, tree_sha256  # noqa: PLC0415 -- to register a replacement the way the pipeline does

    by_read = _cite_file(investigation, "o1", "read_evidence_file", {"kind": "call"}, path="./a.txt")  # the tools normalize it, so does the pin
    by_list = _cite_file(investigation, "o2", "list_evidence_files", {"kind": "evidence_entry", "path": "a.txt"}, path="")
    by_dir = _cite_file(investigation, "o3", "list_evidence_files", {"kind": "evidence_entry", "path": "sub"})
    digests = {entry.path: entry.sha256 for entry in scan_tree(root)}
    assert by_read["body"]["pinned"] == {"file_sha256": digests["a.txt"]}
    assert by_list["body"]["pinned"] == {"file_sha256": digests["a.txt"]}  # the cited entry, not the listed directory
    assert by_dir["body"]["pinned"] == {"file_sha256": None}  # a directory has no digest: said, not invented
    assert by_read["reopen"]["arguments"]["path"] == "./a.txt"  # the call is kept as it was made
    assert all(item["reopen"]["available"] for item in investigation.read("observations")["items"])
    # The file changes and the artifact is registered again with its new table.
    (root / "a.txt").write_text("changed", encoding="utf-8")
    entries = scan_tree(root)
    import yaml  # noqa: PLC0415 -- the manifest is rewritten as a registration would

    manifest = case_dir / "case.yaml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["hosts"][0]["artifacts"][0]["sha256"] = tree_sha256(entries)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    from atoami.core.integrity import write_integrity_table  # noqa: PLC0415 -- the table of the new registration

    write_integrity_table(case_dir, HOST, "file_collection-001", tree_sha256(entries), entries)
    markers = {item["id"]: item["reopen"] for item in investigation.read("observations")["items"]}
    assert markers["o1"]["reason"] == markers["o2"]["reason"] == "artifact_changed"
    assert markers["o3"]["available"] is True  # nothing was recorded for a directory, so nothing to compare


def test_an_old_table_left_after_the_artifact_was_replaced_pins_nothing_and_marks_the_change(tmp_path: Path) -> None:
    context, case_dir, root, investigation = _evidence(tmp_path)
    item = _cite_file(investigation, "o1", "read_evidence_file", {"kind": "call"}, path="a.txt")
    assert item["body"]["pinned"]["file_sha256"]
    import yaml  # noqa: PLC0415 -- the manifest is rewritten as a registration would

    manifest = case_dir / "case.yaml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["hosts"][0]["artifacts"][0]["sha256"] = "f" * 64  # replaced: the table on disk is the old one and no longer adds up
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert investigation.read("observations", id="o1")["items"][0]["reopen"]["reason"] == "artifact_changed"


def test_a_file_system_that_cannot_be_read_is_not_a_change_and_does_not_fail_the_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, root, investigation = _evidence(tmp_path)
    _cite_file(investigation, "o1", "read_evidence_file", {"kind": "call"}, path="a.txt")

    def unreadable(*_args: object, **_kwargs: object) -> str:
        raise ToolFailure(error_code="E_EVIDENCE_UNREADABLE", message="no permission", details={})

    monkeypatch.setattr("atoami.mcp.investigation_pins.kind_of", unreadable)
    item = investigation.read("observations", id="o1")["items"][0]  # the read does not fail
    assert item["reopen"]["available"] is True  # and the question is unanswered, not answered no
    assert investigation.read("status")["items"][0]["counts"]["observation"]["live"] == 1


@pytest.mark.parametrize("damage", ["unreadable", "garbage", "deleted"])
def test_a_table_that_cannot_be_trusted_right_now_is_not_a_change(tmp_path: Path, damage: str) -> None:
    """The real table, damaged in place: the evidence and the registration are as they were, so the citation stays available."""
    from atoami.core.integrity import integrity_table_path  # noqa: PLC0415 -- where the pipeline keeps the table

    _, case_dir, _, investigation = _evidence(tmp_path)
    _cite_file(investigation, "o1", "read_evidence_file", {"kind": "call"}, path="a.txt")
    table = integrity_table_path(case_dir, HOST, "file_collection-001")
    if damage == "unreadable":
        if os.name == "nt":
            pytest.skip("chmod does not take away the permission to read on Windows")
        table.chmod(0)
    elif damage == "garbage":
        table.write_text("{not json", encoding="utf-8")
    else:
        table.unlink()
    try:
        item = investigation.read("observations", id="o1")["items"][0]
        assert item["reopen"]["available"] is True
        assert (
            item["reopen"]["pin"] == "unverifiable" or damage == "deleted"
        )  # a deleted table of a directory: nothing to check against, said the same
        assert investigation.read("status")["items"][0]["counts"]["observation"]["live"] == 1
    finally:
        if damage == "unreadable":
            table.chmod(0o600)


def test_a_table_whose_rows_do_not_fold_into_its_own_header_is_unverifiable_not_a_change(tmp_path: Path) -> None:
    """A valid-looking table (schema and hashes well formed) edited so it no longer adds up: it can say nothing about a change."""
    import json as json_module  # noqa: PLC0415 -- the table is edited as a file

    from atoami.core.integrity import integrity_table_path  # noqa: PLC0415 -- where the pipeline keeps the table

    _, case_dir, _, investigation = _evidence(tmp_path)
    _cite_file(investigation, "o1", "read_evidence_file", {"kind": "call"}, path="a.txt")
    table = integrity_table_path(case_dir, HOST, "file_collection-001")
    data = json_module.loads(table.read_text(encoding="utf-8"))
    row = next(entry for entry in data["entries"] if entry["path"] == "a.txt")
    row["sha256"] = "e" * 64  # another valid 64-hex value
    table.write_text(json_module.dumps(data), encoding="utf-8")
    reopen = investigation.read("observations", id="o1")["items"][0]["reopen"]
    assert reopen["available"] is True
    assert reopen["pin"] == "unverifiable"
