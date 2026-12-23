# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``query_by_intent`` (docs/mcp/02-query-contract.md「`query_by_intent`の契約」, 14.8 PAGE-006, TRUST-009).

An intent resolves to several Capabilities, and what a paged read of them must not do is the same thing it must not
do for one: repeat a row, drop a row, or change its order between pages. The Capabilities' own keys cannot be compared
with each other, so the cursor position leads with the Capability name; the paging tests below run every order over a
case that mixes a Capability without a time axis, rows with a missing time, and a parent/child Capability, at page
sizes that put the page boundary on either side of every Capability change.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from atoami.mcp import query_by_intent as intent_module
from atoami.mcp.errors import ToolFailure
from tests.mcp_harness import (
    error,
    host_entry,
    make_context,
    ok,
    rewrite_store,
    write_case,
    write_lock,
    write_pattern_b_store,
    write_prefetch_store,
    write_registry_store,
    write_store,
)

RECMD = "atoami.runners.registry.recmd.RECmdRunner"
AMCACHE = "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"
VOLATILITY = "atoami.runners.memory.volatility.VolatilityRunner"
MALFIND = "vol_windows_malware_malfind"
CONNECTIONS = "vol_windows_connections"
PECMD = "atoami.runners.prefetch.pecmd.PECmdRunner"
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)
ARGS = {"case_id": "IR-1", "intent": "program_execution"}


def _stamp(seconds: int) -> dict[str, Any]:
    moment = BASE + timedelta(seconds=seconds)
    return {"timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "timestamp_unix_ms": int(moment.timestamp() * 1000)}


def _case(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    """DC01 holds prefetch, registry, amcache and memory-injection results; WS01 holds a registry store."""
    case_dir = write_case(
        cases,
        "IR-1",
        hosts=[
            host_entry(
                "DC01", artifacts=(("pf-001", "prefetch_dir"), ("reg-001", "registry_dir"), ("amc-001", "amcache_dir"), ("mem-001", "memory_dir"))
            ),
            host_entry("WS01", artifacts=(("reg-001", "registry_dir"),)),
        ],
    )
    files = [
        {
            "executable_name": f"APP{i}.EXE",
            "pf_hash": f"h{i}",
            "source_file": f"APP{i}.pf",
            "run_count": i,
            "events": [("exec", _stamp(10 * i + n)["timestamp"], _stamp(10 * i + n)["timestamp_unix_ms"], "last_run") for n in range(2)],
        }
        for i in range(3)
    ]
    write_prefetch_store(case_dir, "DC01", "pf-001", files)
    registry = [
        {
            "hive_path": "SOFTWARE",
            "key_path": f"Run/k{i}",
            "value_name": "v",
            "sub_category": "s",
            "category": category,
            **({} if i % 2 else _stamp(i)),
        }
        for i, category in enumerate(["execution", "persistence", "execution", "network", "execution", "execution"])
    ]
    write_registry_store(case_dir, "DC01", "reg-001", registry, source=RECMD)
    write_registry_store(
        case_dir,
        "WS01",
        "reg-001",
        [{"hive_path": "SOFTWARE", "key_path": "Run/ws", "value_name": "v", "sub_category": "s", "category": "execution", **_stamp(3)}],
        source=RECMD,
    )
    write_pattern_b_store(
        case_dir,
        "DC01",
        "amc-001",
        "amcache_file_entries",
        [
            {
                "source_file": "Amcache.hve",
                "row_index": i,
                "full_path": f"C:/a{i}.exe",
                "events": [(None, _stamp(i * 2)["timestamp"], _stamp(i * 2)["timestamp_unix_ms"], "file_key_last_write_timestamp")],
            }
            for i in range(4)
        ],
        source=AMCACHE,
    )
    write_store(
        case_dir,
        "DC01",
        "mem-001",
        MALFIND,
        [{"source_plugin": "windows.malware.malfind.Malfind", "row_index": i, "pid": 100 + i, "start_vpn": i, "process": f"p{i}"} for i in range(3)],
        source=VOLATILITY,
    )
    return make_context(cases)


@pytest.fixture
def context(tmp_path: Path):
    return _case(tmp_path / "cases")


def _drain(context, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- the arguments are the tool's own
    items: list[dict[str, Any]] = []
    cursor = arguments.pop("cursor", None)
    for _ in range(500):
        body = ok(context, "query_by_intent", {**ARGS, **arguments, **({"cursor": cursor} if cursor else {})})
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return items
    pytest.fail("paging did not terminate")


# --- resolution and shape ------------------------------------------------------------------------------------


def test_the_result_covers_exactly_the_capabilities_that_carry_every_required_tag(context) -> None:
    items = _drain(context, limit=100)
    assert {item["capability"] for item in items} == {"prefetch_execution", "registry_entries", "amcache_file_entries", MALFIND}
    # registry rows come only from the categories the intent resolves to (``execution``), never ``persistence`` / ``network``.
    registry = [item for item in items if item["capability"] == "registry_entries"]
    assert len(registry) == 5
    assert {item["record"]["category"] for item in registry} == {"execution"}


def test_each_item_wraps_one_default_projected_record_and_says_so(context) -> None:
    body = ok(context, "query_by_intent", {**ARGS, "limit": 100})
    assert body["content_trust"] == "untrusted_evidence"
    assert "W_QUERY_FIELDS_OMITTED" in body["warnings"]
    assert set(body) == {"content_trust", "items", "page", "warnings"}
    from atoami.mcp.query_profile import identifying_columns, query_profile  # noqa: PLC0415

    for item in body["items"]:
        assert set(item) == {"capability", "record"}
        capability = item["capability"]
        expected = {"_host_id", "_artifact_id", "_source", "_ref", *query_profile(capability).default_fields, *identifying_columns(capability)}
        assert set(item["record"]) == expected


def test_fields_are_not_accepted(context) -> None:
    body = error(context, "query_by_intent", {**ARGS, "fields": ["pid"]})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert "fields" in body["details"]["unknown_parameters"]


def test_an_unknown_intent_names_the_defined_ones(context) -> None:
    body = error(context, "query_by_intent", {**ARGS, "intent": "program_execution_typo"})
    assert body["error_code"] == "E_QUERY_INTENT_NOT_FOUND"
    assert "program_execution" in body["details"]["available_intents"]


def test_a_host_filter_narrows_and_an_unregistered_host_is_an_error(context) -> None:
    ws = _drain(context, host_id="WS01", limit=100)
    assert {(item["capability"], item["record"]["_host_id"]) for item in ws} == {("registry_entries", "WS01")}
    assert error(context, "query_by_intent", {**ARGS, "host_id": "NOPE"})["error_code"] == "E_INPUT_NOT_FOUND"


def test_no_results_yet_is_an_empty_complete_answer(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("pf-001", "prefetch_dir"),))])
    body = ok(make_context(cases), "query_by_intent", ARGS)
    assert body["items"] == []
    assert body["page"] == {"limit": 20, "next_cursor": None}


# --- sources -------------------------------------------------------------------------------------------------


def test_source_all_and_a_named_source(context) -> None:
    only_pecmd = _drain(context, source=PECMD, limit=100)
    assert {item["capability"] for item in only_pecmd} == {"prefetch_execution"}
    assert {item["record"]["_source"] for item in only_pecmd} == {PECMD}
    assert {item["capability"] for item in _drain(context, source="all", limit=100)} == {
        "prefetch_execution",
        "registry_entries",
        "amcache_file_entries",
        MALFIND,
    }


def test_a_source_that_belongs_to_no_covered_capability_lists_the_valid_ones(context) -> None:
    body = error(context, "query_by_intent", {**ARGS, "source": "no.such.Runner"})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert PECMD in body["details"]["available_sources"]
    assert "all" in body["details"]["available_sources"]
    # a real runner of a Capability the intent does not cover is not "a source of this intent" either
    assert (
        error(context, "query_by_intent", {**ARGS, "source": "atoami.runners.evtx.hayabusa.HayabusaRunner"})["error_code"] == "E_QUERY_INVALID_PARAM"
    )


# --- time ----------------------------------------------------------------------------------------------------


def test_a_time_bound_applies_where_there_is_a_time_and_says_where_there_is_none(context) -> None:
    body = ok(context, "query_by_intent", {**ARGS, "limit": 100, "from": _stamp(8)["timestamp"].replace(".000000Z", "Z")})
    timed = [item for item in body["items"] if item["capability"] != MALFIND]
    assert timed
    assert all((item["record"].get("timestamp") or "9999") >= _stamp(8)["timestamp"] or item["capability"] == "registry_entries" for item in timed)
    # malfind has no time axis: returned unfiltered, and the answer says the bound did not apply to it
    assert len([item for item in body["items"] if item["capability"] == MALFIND]) == 3
    assert "W_QUERY_TIME_FILTER_NOT_APPLIED" in body["warnings"]
    assert "W_QUERY_TIME_FILTER_NOT_APPLIED" not in ok(context, "query_by_intent", {**ARGS, "limit": 100})["warnings"]


def test_the_time_bound_warning_is_judged_per_page(context) -> None:
    """A Capability without a time axis takes part in the read, but only a page that holds its rows warns."""
    arguments = {**ARGS, "limit": 2, "from": _stamp(0)["timestamp"]}
    first = ok(context, "query_by_intent", arguments)
    assert {item["capability"] for item in first["items"]} == {"amcache_file_entries"}
    assert first["page"]["next_cursor"]
    assert "W_QUERY_TIME_FILTER_NOT_APPLIED" not in first["warnings"]
    warned = False
    while first["page"]["next_cursor"]:
        first = ok(context, "query_by_intent", {**arguments, "cursor": first["page"]["next_cursor"]})
        has_malfind = any(item["capability"] == MALFIND for item in first["items"])
        assert ("W_QUERY_TIME_FILTER_NOT_APPLIED" in first["warnings"]) == has_malfind
        warned = warned or has_malfind
    assert warned


def test_a_time_bound_without_an_offset_is_refused(context) -> None:
    assert error(context, "query_by_intent", {**ARGS, "from": "2024-01-15T09:00:00"})["error_code"] == "E_QUERY_DATETIME_INVALID"


# --- order and paging ----------------------------------------------------------------------------------------------


def _keys(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(item["capability"], item["record"]["_host_id"], item["record"]["_artifact_id"], item["record"]["_source"]) for item in items]


@pytest.mark.parametrize("order", ["provenance", "time", "time_desc"])
@pytest.mark.parametrize("limit", [1, 2, 3, 4, 5, 7, 100])
def test_the_pages_together_are_exactly_the_whole_result_in_order(context, order: str, limit: int) -> None:
    """PAGE-006: Capability boundaries on either side of a page edge must not repeat or drop a row."""
    everything = _drain(context, order=order, limit=100)
    paged = _drain(context, order=order, limit=limit)
    assert paged == everything
    assert len(everything) == 6 + 5 + 4 + 3  # prefetch events, execution registry rows, amcache, injected


def test_provenance_order_groups_by_capability_first(context) -> None:
    capabilities = [item["capability"] for item in _drain(context, limit=100)]
    assert capabilities == sorted(capabilities)


def test_time_order_puts_missing_times_last_and_time_desc_is_its_exact_reverse(context) -> None:
    ascending = _drain(context, order="time", limit=3)
    descending = _drain(context, order="time_desc", limit=3)
    assert descending == list(reversed(ascending))
    times = [item["record"].get("timestamp") or item["record"].get("start_time") for item in ascending]
    present = [stamp for stamp in times if stamp is not None]
    assert times == sorted(present) + [None] * (len(times) - len(present))
    # the Capability with no time axis, and the registry rows whose time is missing, are all at the end
    assert {item["capability"] for item in ascending[len(present) :]} >= {MALFIND}


def test_a_cursor_does_not_carry_over_to_another_query(context) -> None:
    cursor = ok(context, "query_by_intent", {**ARGS, "limit": 2})["page"]["next_cursor"]
    for change, names in (
        ({"order": "time"}, ["order"]),
        ({"host_id": "DC01"}, ["host_id"]),
        ({"source": PECMD}, ["source"]),
        ({"intent": "program_execution", "from": "2024-01-15T09:00:00Z"}, ["from"]),
        ({"to": "2024-01-15T09:00:00Z"}, ["to"]),
    ):
        body = error(context, "query_by_intent", {**ARGS, "cursor": cursor, **change})
        assert body["error_code"] == "E_QUERY_CURSOR_INVALID", change
        assert body["details"] == {"reason": "arguments_differ", "mismatched_arguments": names}, change
    records_cursor = ok(context, "query_records", {"case_id": "IR-1", "capability": "amcache_file_entries", "limit": 1})["page"]["next_cursor"]
    body = error(context, "query_by_intent", {**ARGS, "cursor": records_cursor})
    assert (body["error_code"], body["details"]) == ("E_QUERY_CURSOR_INVALID", {"reason": "other_tool"})
    assert error(context, "query_by_intent", {**ARGS, "cursor": "garbage"})["details"] == {"reason": "undecodable"}
    assert ok(context, "query_by_intent", {**ARGS, "cursor": cursor, "limit": 5})["items"]  # limit may change


JUNK = [None, True, 1, 1.5, "x", "", [], {}, [None], 2**100, "\ud800"]


ALLOWED = {None, "E_QUERY_CURSOR_INVALID", "E_QUERY_STORE_CHANGED"}


def _run_edited(context, arguments: dict[str, Any], payload: dict[str, Any]) -> None:
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    try:
        intent_module.query_by_intent(context, {**arguments, "cursor": encoded})
    except ToolFailure as failure:
        assert failure.error_object.error_code in ALLOWED, (payload, failure)  # noqa: PT017


@pytest.mark.parametrize("order", ["provenance", "time"])
def test_no_edit_of_a_cursor_can_reach_an_internal_failure(context, order: str) -> None:
    arguments = {**ARGS, "order": order}
    cursor = ok(context, "query_by_intent", {**arguments, "limit": 3})["page"]["next_cursor"]
    base = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    for key in base:
        for junk in JUNK:
            _run_edited(context, arguments, {**base, key: junk})
        _run_edited(context, arguments, {name: value for name, value in base.items() if name != key})
    for index in range(len(base["position"])):
        for junk in JUNK:
            _run_edited(context, arguments, {**base, "position": [*base["position"][:index], junk, *base["position"][index + 1 :]]})
    _run_edited(context, arguments, {**base, "position": base["position"][:-1]})
    _run_edited(context, arguments, {**base, "position": [*base["position"], 1]})


# --- the generation protocol ---------------------------------------------------------------------------------------


def _store(cases: Path, capability: str, host: str = "DC01", artifact: str = "amc-001") -> Path:
    return cases / "IR-1" / host / artifact / capability / "normalized.sqlite"


def test_a_store_that_changed_between_pages_names_its_capability(context) -> None:
    cursor = ok(context, "query_by_intent", {**ARGS, "limit": 2})["page"]["next_cursor"]
    rewrite_store(_store(context.cases_dir, "amcache_file_entries"))
    body = error(context, "query_by_intent", {**ARGS, "cursor": cursor})
    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert {"host_id": "DC01", "artifact_id": "amc-001", "capability": "amcache_file_entries"} in body["details"]["changed_stores"]
    assert body["details"]["detected_at"] == "page_boundary"
    assert body["details"]["restart_from_first_page"] is True


def test_a_write_during_the_read_returns_no_page(context, monkeypatch: pytest.MonkeyPatch) -> None:
    real = intent_module.read_store
    calls: list[Path] = []

    def reading_then_writing(path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards read_store's own signature
        calls.append(path)
        result = real(path, *args, **kwargs)
        if len(calls) == 1:
            rewrite_store(_store(context.cases_dir, MALFIND, artifact="mem-001"))
        return result

    monkeypatch.setattr(intent_module, "read_store", reading_then_writing)
    body = error(context, "query_by_intent", ARGS)
    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert body["details"]["detected_at"] == "read_interval"


def test_a_lock_whose_scope_covers_the_stores_refuses_the_read(context) -> None:
    write_lock(context.cases_dir / "IR-1", write_hosts=["DC01"])
    body = error(context, "query_by_intent", ARGS)
    assert body["error_code"] == "E_QUERY_STORE_BUSY"
    assert body["details"]["write_hosts"] == ["DC01"]
    # a host the lock does not write is served
    assert ok(context, "query_by_intent", {**ARGS, "host_id": "WS01"})["items"]


# --- mft_entries is not an intent's Capability ----------------------------------------------------------------------


def _file_context(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    """A case holding both NTFS views, and an intent over ``file_access``."""
    from atoami.config import McpIntentConfig  # noqa: PLC0415

    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("ntfs-001", "ntfs_metadata_dir"),))])
    events = [{"time_kind": "created", "path": f"C:/f{i}", "inode": f"{i}-1", **_stamp(i)} for i in range(3)]
    write_store(case_dir, "DC01", "ntfs-001", "file_timeline", events, source="atoami.runners.disk.mftecmd.MFTECmdRunner")
    entries = [{"mft_entry": i, "sequence": 1, "created": _stamp(i)["timestamp"]} for i in range(3)]
    write_store(case_dir, "DC01", "ntfs-001", "mft_entries", entries, source="atoami.runners.disk.mftecmd.MFTECmdRunner")
    context = make_context(cases)
    context.mcp_config.intents["file_activity"] = McpIntentConfig(description="file activity", required_tags=["file_access"])
    return context


def _file_capabilities(context, **arguments: Any) -> tuple[set[str], list[str]]:  # noqa: ANN401 -- the arguments are the tool's own
    body = ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "file_activity", "limit": 100, **arguments})
    return {item["capability"] for item in body["items"]}, body["warnings"]


def test_an_intent_over_file_access_returns_the_events_and_not_mft_entries(tmp_path: Path) -> None:
    context = _file_context(tmp_path / "cases")
    for arguments in ({}, {"from": _stamp(0)["timestamp"], "to": _stamp(10)["timestamp"]}):
        capabilities, warnings = _file_capabilities(context, **arguments)
        assert capabilities == {"file_timeline"}
        assert "W_QUERY_TIME_FILTER_NOT_APPLIED" not in warnings


def test_a_capability_without_a_time_axis_is_returned_unbounded_with_a_warning_through_an_intent(tmp_path: Path) -> None:
    """The general route covers ``mft_entries`` too, should it be tagged again."""
    from atoami.vocabulary import Capability  # noqa: PLC0415

    context = _file_context(tmp_path / "cases")
    context.mcp_config.capability_tags[Capability.MFT_ENTRIES] = ["file_access"]
    capabilities, warnings = _file_capabilities(context, **{"from": _stamp(100)["timestamp"]})
    assert capabilities == {"mft_entries"}, "file_timeline has nothing from that time; mft_entries is returned without the bound"
    assert "W_QUERY_TIME_FILTER_NOT_APPLIED" in warnings


def _drain_intent(context, intent: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- the arguments are the tool's own
    items: list[dict[str, Any]] = []
    cursor = None
    for _ in range(100):
        body = ok(
            context,
            "query_by_intent",
            {"case_id": "IR-1", "intent": intent, "limit": arguments.pop("limit", 100), **arguments, **({"cursor": cursor} if cursor else {})},
        )
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return items
    pytest.fail("paging did not terminate")


def test_the_described_way_to_read_metadata_keeps_two_volumes_with_the_same_entry_apart(tmp_path: Path) -> None:
    """file_timeline with ``inode`` in ``fields``, then mft_entries per ``_host_id`` / ``_artifact_id`` (the tools' descriptions)."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("ntfs-a", "ntfs_metadata_dir"), ("ntfs-b", "ntfs_metadata_dir")))])
    runner = "atoami.runners.disk.mftecmd.MFTECmdRunner"
    for artifact, deleted in (("ntfs-a", 0), ("ntfs-b", 1)):
        write_store(
            case_dir, "DC01", artifact, "file_timeline", [{"time_kind": "created", "path": "C:/f", "inode": "42-1", **_stamp(1)}], source=runner
        )
        write_store(case_dir, "DC01", artifact, "mft_entries", [{"mft_entry": 42, "sequence": 1, "is_deleted": deleted}], source=runner)
    context = make_context(cases)

    events = ok(context, "query_records", {"case_id": "IR-1", "capability": "file_timeline", "fields": ["inode"]})["items"]
    assert sorted((event["_artifact_id"], event["inode"]) for event in events) == [("ntfs-a", "42-1"), ("ntfs-b", "42-1")]
    for event in events:
        entry_number, sequence = event["inode"].split("-")
        rows = ok(
            context,
            "query_records",
            {
                "case_id": "IR-1",
                "capability": "mft_entries",
                "host_id": event["_host_id"],
                "artifact_id": event["_artifact_id"],
                "where": {"mft_entry": {"in": [int(entry_number)]}},
                "fields": ["mft_entry", "sequence", "is_deleted"],
            },
        )["items"]
        assert [(row["sequence"], row["is_deleted"]) for row in rows if row["sequence"] == int(sequence)] == [
            (1, 1 if event["_artifact_id"] == "ntfs-b" else 0)
        ]


def test_query_records_refuses_a_time_bound_on_mft_entries_and_names_file_timeline(tmp_path: Path) -> None:
    context = _file_context(tmp_path / "cases")
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "mft_entries", "from": "2024-01-15T09:00:00Z"})
    assert body["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"
    assert body["details"]["suggested_capability"] == "file_timeline"


# --- the documented example is what the server returns --------------------------------------------------------------


def test_the_documented_intent_example_is_what_the_server_returns(tmp_path: Path) -> None:
    """docs/mcp/04-examples.md「intentによる横断取得」: a client author copies it, so the server has to answer exactly that."""
    import re  # noqa: PLC0415

    text = (Path(__file__).resolve().parents[1] / "docs" / "mcp" / "04-examples.md").read_text(encoding="utf-8")
    section = text.split("## intentによる横断取得", 1)[1].split("\n## ", 1)[0]
    request = json.loads(re.search(r"```text\ntool: query_by_intent\n(.*?)\n```", section, re.DOTALL).group(1))
    documented = json.loads(re.search(r"```json\n(.*?)\n```", section, re.DOTALL).group(1))

    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-2024-001", hosts=[host_entry("DC01", artifacts=(("prefetch-001", "prefetch_dir"),))])
    only = documented["items"][0]["record"]
    write_prefetch_store(
        case_dir,
        "DC01",
        "prefetch-001",
        [
            {
                "executable_name": only["executable_name"],
                "detected_full_path": only["detected_full_path"],
                "pf_hash": "h",
                "source_file": "POWERSHELL.EXE.pf",
                "run_count": only["run_count"],
                "size": only["size"],
                "events": [("exec", only["timestamp"], 1705309200000, "last_run")],
            }
        ],
        source=only["_source"],
    )
    answered = ok(make_context(cases), "query_by_intent", request)
    # A `_ref` names the row and the store's generation, so the document shows its shape and the server's value is checked for that shape.
    for item in [*answered["items"], *documented["items"]]:
        assert item["record"].pop("_ref").startswith("r2:")
    assert answered == documented


# --- review round 1 -------------------------------------------------------------------------------------------------


def _mixed_time_context(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    """An intent covering three Capabilities that each store some rows without a time: a memory one, event_timeline and registry rows."""
    from atoami.config import McpIntentConfig  # noqa: PLC0415
    from atoami.vocabulary import Capability  # noqa: PLC0415

    case_dir = write_case(
        cases,
        "IR-1",
        hosts=[host_entry("DC01", artifacts=(("mem-001", "memory_dir"), ("evtx-001", "evtx_dir"), ("reg-001", "registry_dir")))],
    )
    write_store(
        case_dir,
        "DC01",
        "mem-001",
        CONNECTIONS,
        [
            {
                "source_plugin": "windows.netscan.NetScan",
                "row_index": i,
                **(
                    {"created": None, "created_unix_ms": None}
                    if i % 3 == 0
                    else {"created": _stamp(i)["timestamp"], "created_unix_ms": _stamp(i)["timestamp_unix_ms"]}
                ),
            }
            for i in range(6)
        ],
        source=VOLATILITY,
    )
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "event_timeline",
        [{"channel": "Security", "record_id": i, "rule_title": "r", **(_stamp(i + 3) if i % 4 else {})} for i in range(6)],
        source="atoami.runners.evtx.hayabusa.HayabusaRunner",  # the configured default source of event_timeline
    )
    write_registry_store(
        case_dir,
        "DC01",
        "reg-001",
        [
            {"hive_path": "S", "key_path": f"k{i}", "value_name": "v", "sub_category": "s", "category": "network", **({} if i % 2 else _stamp(i + 1))}
            for i in range(4)
        ],
        source=RECMD,
    )
    context = make_context(cases)
    context.mcp_config.capability_tags[Capability.EVENT_TIMELINE] = ["network"]
    context.mcp_config.intents["net"] = McpIntentConfig(description="network", required_tags=["network"])
    return context


@pytest.mark.parametrize("order", ["time", "time_desc"])
@pytest.mark.parametrize("limit", [1, 2, 3, 100])
def test_capabilities_with_and_without_times_still_order_and_page_together(tmp_path: Path, order: str, limit: int) -> None:
    """Rows with and without a time, from three Capabilities: the cross-Capability order places them and pages them identically."""
    context = _mixed_time_context(tmp_path / "cases")
    everything = _drain_intent(context, "net", order=order, limit=100)
    assert {item["capability"] for item in everything} == {CONNECTIONS, "event_timeline", "registry_entries"}
    assert _drain_intent(context, "net", order=order, limit=limit) == everything
    assert len(everything) == 6 + 6 + 4


def _statements_of(monkeypatch: pytest.MonkeyPatch, call) -> list[tuple[Path, str]]:  # noqa: ANN001 -- a callable running the tool
    """Every ordered ``SELECT`` each store receives while ``call`` runs, with its parameters expanded."""
    from atoami.mcp import record_sql  # noqa: PLC0415

    seen: list[tuple[Path, str]] = []
    real = record_sql.open_store

    def tracing(path: Path) -> Any:  # noqa: ANN401 -- returns the connection open_store returns
        conn = real(path)
        conn.set_trace_callback(
            lambda statement, path=path: (
                seen.append((path, statement)) if statement.lstrip().startswith("SELECT") and "ORDER BY" in statement else None
            )
        )
        return conn

    monkeypatch.setattr(record_sql, "open_store", tracing)
    call()
    return seen


@pytest.mark.parametrize("order", ["time", "time_desc"])
def test_a_time_ordered_page_walks_the_stores_time_index_not_the_whole_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: str) -> None:
    """The first page and a continuation page of an epoch-twin Capability are range scans of ``records_time_*``, never a full sort."""
    import sqlite3  # noqa: PLC0415
    from contextlib import closing  # noqa: PLC0415

    context = _mixed_time_context(tmp_path / "cases")
    first: dict[str, Any] = {}

    def first_page() -> None:
        first.update(ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "net", "order": order, "limit": 3}))

    statements = _statements_of(monkeypatch, first_page)
    statements += _statements_of(
        monkeypatch,
        lambda: ok(
            context, "query_by_intent", {"case_id": "IR-1", "intent": "net", "order": order, "limit": 3, "cursor": first["page"]["next_cursor"]}
        ),
    )
    store = context.cases_dir / "IR-1" / "DC01" / "evtx-001" / "event_timeline" / "normalized.sqlite"
    # The rows that have a time. The rows without one are fetched by ``IS NULL`` and ordered by their keys: that sort
    # covers only those rows, which is what the contract means by sorting just the ties (docs/mcp/02 「複数ストアの併合」).
    event_statements = [
        statement
        for path, statement in statements
        if path == store and 'r."timestamp_unix_ms"' in statement and 'r."timestamp_unix_ms" IS NULL' not in statement
    ]
    assert len(event_statements) >= 2
    with closing(sqlite3.connect(store)) as conn:
        for statement in event_statements:
            plan = " | ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {statement}"))
            assert "records_time_event_timeline" in plan, plan
            if 'r."timestamp_unix_ms" = ' in statement:
                continue  # the rows tied with the cursor's time: an equality search, sorted among themselves
            assert "TEMP B-TREE FOR ORDER BY" not in plan, plan  # a sort of the ties ("LAST n TERMS"), never of the whole store


# --- a continuation whose position holds a NULL key column does work in proportion to the page, not the remainder -----------


def _vm_steps(path: Path, call) -> int:  # noqa: ANN001 -- a callable running the tool
    """Count the SQLite virtual-machine steps spent on ``path`` while ``call`` runs."""
    from atoami.mcp import record_sql  # noqa: PLC0415

    steps = [0]
    real = record_sql.open_store

    def counting(opened: Path) -> Any:  # noqa: ANN401 -- returns the connection open_store returns
        conn = real(opened)
        if opened == path:
            conn.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1) or 0, 1)
        return conn

    record_sql.open_store = counting
    try:
        call()
    finally:
        record_sql.open_store = real
    return steps[0]


@pytest.mark.parametrize("order", ["time", "time_desc"])
def test_continuing_from_a_position_with_a_null_key_column_does_not_read_the_remainder(tmp_path: Path, order: str) -> None:
    """``plugin_detail_index`` is part of registry_entries' UNIQUE key and NULL for most rows: the null-aware keyset predicate
    must only ever meet the rows tied on time, never turn every continuation into a sort of everything that is left."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("reg-001", "registry_dir"),))])
    rows = [
        {"hive_path": "S", "key_path": f"k{i:05d}", "value_name": "v", "sub_category": "s", "category": "execution", **_stamp(i)} for i in range(5000)
    ]
    store = write_registry_store(case_dir, "DC01", "reg-001", rows, source=RECMD)
    context = make_context(cases)
    arguments = {"case_id": "IR-1", "intent": "program_execution", "order": order, "limit": 1}
    state: dict[str, Any] = {}

    def first() -> None:
        state.update(ok(context, "query_by_intent", arguments))

    first_steps = _vm_steps(store, first)
    cursor = state["page"]["next_cursor"]
    second_steps = _vm_steps(store, lambda: ok(context, "query_by_intent", {**arguments, "cursor": cursor}))
    assert second_steps < first_steps * 5 + 2000, (first_steps, second_steps)  # the old plan spent ~1700x the first page


# --- SRUM is outside the default program_execution scope ------------------------------------------------------------

SRUM_RUNNER = "atoami.runners.srum.srum.SrumRunner"
SRUM_CHILD_RUNNER = "atoami.runners.srum.srum.SrumChildTableRunner"
SRUM = ("srum_app_resource_usage", "srum_app_timeline", "srum_network_usage")


def _srum_context(cases: Path) -> Any:  # noqa: ANN401 -- returns the context
    """DC01 holds Prefetch and the three SRUM Capabilities the shipped ``config/mcp.yaml`` used to tag ``execution``."""
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("pf-001", "prefetch_dir"), ("srum-001", "srum_dir")))])
    write_prefetch_store(
        case_dir,
        "DC01",
        "pf-001",
        [
            {
                "executable_name": "APP.EXE",
                "pf_hash": "h",
                "source_file": "APP.pf",
                "events": [("exec", _stamp(1)["timestamp"], _stamp(1)["timestamp_unix_ms"], "last_run")],
            }
        ],
    )
    for capability in ("srum_app_resource_usage", "srum_network_usage"):
        write_store(case_dir, "DC01", "srum-001", capability, [{"app_name": "app", **_stamp(2)}], source=SRUM_RUNNER)
    write_pattern_b_store(
        case_dir,
        "DC01",
        "srum-001",
        "srum_app_timeline",
        [{"app_name": "app", "events": [(None, _stamp(2)["timestamp"], _stamp(2)["timestamp_unix_ms"], "timestamp")]}],
        source=SRUM_CHILD_RUNNER,
    )
    return make_context(cases)


def test_the_shipped_program_execution_intent_does_not_resolve_to_srum(tmp_path: Path) -> None:
    context = _srum_context(tmp_path / "cases")
    items = _drain(context, limit=100)
    assert {item["capability"] for item in items} == {"prefetch_execution"}


def test_the_srum_capabilities_are_read_by_query_records(tmp_path: Path) -> None:
    context = _srum_context(tmp_path / "cases")
    for capability in SRUM:
        body = ok(context, "query_records", {"case_id": "IR-1", "capability": capability})
        assert body["items"], capability
        # and by the source the shipped config.yaml configures for it
        source = SRUM_CHILD_RUNNER if capability == "srum_app_timeline" else SRUM_RUNNER
        assert ok(context, "query_records", {"case_id": "IR-1", "capability": capability, "source": source})["items"], capability
