# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The discovery tools: case listing, the case catalog, and Capability / intent listing.

Discovery is where an investigation starts, so what these tests protect is *silent omission*:
a case, host or artifact that drops out of a listing is read by the caller as "not registered"
and narrows every query after it (docs/mcp/02-query-contract.md「ケース発見のページング」,
docs/mcp/07-tool-catalog.md「ケース目録のページング」, 14.8 INV-001 to 007).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.mcp import discovery
from atoami.vocabulary import Capability
from tests.mcp_harness import call_tool, error, host_entry, make_context, ok, write_case, write_meta

HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "mcp" / "04-examples.md"


def _drain(context, name: str, arguments: dict[str, Any], *, key: str) -> list[str]:
    """Page through ``name`` to the end and return the ``key`` of every item, asserting no page repeats or runs on."""
    seen: list[str] = []
    cursor = None
    for _ in range(1000):
        body = ok(context, name, {**arguments, **({"cursor": cursor} if cursor else {})})
        seen += [item[key] for item in body["items"]]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return seen
    pytest.fail("paging did not terminate")


# --- list_cases -------------------------------------------------------------------------


def test_cases_are_listed_ascending_by_case_id_with_their_names(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    for case_id in ("IR-2", "IR-10", "IR-1"):
        write_case(cases, case_id, name=f"name of {case_id}")
    body = ok(make_context(cases), "list_cases")
    assert body["items"] == [{"case_id": case_id, "name": f"name of {case_id}"} for case_id in ("IR-1", "IR-10", "IR-2")]
    assert body["page"] == {"limit": 20, "next_cursor": None}


def test_names_that_are_not_cases_are_not_listed(tmp_path: Path) -> None:
    """A staging or withdrawn tree holds a ``case.yaml`` but is no case yet / any more (4.1節); a bare directory is no case."""
    cases = tmp_path / "cases"
    write_case(cases, "IR-1")
    write_case(cases, ".creating-abc")
    write_case(cases, ".DELETING-abc")
    write_case(cases, "_audit_archive")
    (cases / "no-manifest").mkdir()
    (cases / "stray-file.txt").write_text("x", encoding="utf-8")
    assert [item["case_id"] for item in ok(make_context(cases), "list_cases")["items"]] == ["IR-1"]


def test_a_missing_cases_directory_lists_no_cases(tmp_path: Path) -> None:
    assert ok(make_context(tmp_path / "absent"), "list_cases")["items"] == []


def test_cases_are_paged_without_repeats_or_gaps(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    ids = [f"IR-{index:02d}" for index in range(7)]
    for case_id in ids:
        write_case(cases, case_id)
    context = make_context(cases, default_limit=3)
    first = ok(context, "list_cases")
    assert [item["case_id"] for item in first["items"]] == ids[:3]
    assert first["page"]["next_cursor"] is not None
    assert _drain(context, "list_cases", {}, key="case_id") == ids
    # limit may change between pages: it does not change the result set.
    second = ok(context, "list_cases", {"cursor": first["page"]["next_cursor"], "limit": 1})
    assert [item["case_id"] for item in second["items"]] == ids[3:4]


def test_the_last_full_page_has_no_next_cursor(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    for case_id in ("a", "b"):
        write_case(cases, case_id)
    assert ok(make_context(cases), "list_cases", {"limit": 2})["page"]["next_cursor"] is None


def _first_page_cursor(context) -> str:
    return ok(context, "list_cases", {"limit": 1})["page"]["next_cursor"]


def _assert_case_set_changed(context, cursor: str) -> None:
    body = error(context, "list_cases", {"cursor": cursor})
    assert body["error_code"] == "E_QUERY_CASE_SET_CHANGED"
    assert body["details"]["restart_from_first_page"] is True


def test_a_case_created_between_pages_is_not_skipped_silently(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1")
    write_case(cases, "IR-3")
    context = make_context(cases)
    cursor = _first_page_cursor(context)
    write_case(cases, "IR-2")  # sorts into the part already read past; resuming by position alone would never show it
    _assert_case_set_changed(context, cursor)


def test_a_case_deleted_between_pages_is_detected(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    for case_id in ("IR-1", "IR-2", "IR-3"):
        write_case(cases, case_id)
    context = make_context(cases)
    cursor = _first_page_cursor(context)
    shutil.rmtree(cases / "IR-2")  # the rest would shift forward and IR-3 would be skipped
    _assert_case_set_changed(context, cursor)


def test_a_case_deleted_and_recreated_under_the_same_name_is_detected(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", name="same", creation_operation_id="op-original")
    write_case(cases, "IR-2")
    context = make_context(cases)
    cursor = _first_page_cursor(context)
    shutil.rmtree(cases / "IR-1")
    write_case(cases, "IR-1", name="same", creation_operation_id="op-recreated")
    _assert_case_set_changed(context, cursor)


def test_an_unchanged_case_set_continues_even_if_a_case_was_rewritten_in_place(tmp_path: Path) -> None:
    """Editing a case's hosts is not a change of the case set: ``updated_at`` is not part of its generation."""
    cases = tmp_path / "cases"
    write_case(cases, "IR-1")
    write_case(cases, "IR-2")
    context = make_context(cases)
    cursor = _first_page_cursor(context)
    write_case(cases, "IR-1", updated_at="2026-02-02T00:00:00Z", hosts=[host_entry("DC01")])
    assert [item["case_id"] for item in ok(context, "list_cases", {"cursor": cursor})["items"]] == ["IR-2"]


def test_a_case_created_while_a_page_is_being_built_refuses_the_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The change lands between the two observations that bracket the page, so the page describes a set that never existed."""
    cases = tmp_path / "cases"
    write_case(cases, "IR-1")
    context = make_context(cases)
    real = discovery.sample_visible_cases
    calls = []

    def sampling_then_creating(cases_dir):
        result = real(cases_dir)
        calls.append(1)
        if len(calls) == 1:
            write_case(cases, "IR-0")
        return result

    monkeypatch.setattr(discovery, "sample_visible_cases", sampling_then_creating)
    body = error(context, "list_cases")
    assert body["error_code"] == "E_QUERY_CASE_SET_CHANGED"
    assert body["details"]["restart_from_first_page"] is True


@pytest.mark.parametrize(
    "manifest",
    [
        {"case_id": "IR-1", "name": "n"},  # no creation_operation_id
        {"case_id": "IR-1", "creation_operation_id": ""},
        {"case_id": "OTHER", "name": "n", "creation_operation_id": "op"},  # names another case
        {"case_id": "IR-1", "name": 7, "creation_operation_id": "op"},
        ["not", "a", "mapping"],
    ],
)
def test_a_damaged_visible_case_fails_the_listing_and_names_it(tmp_path: Path, manifest) -> None:
    """A visible case that cannot be sampled is not skipped: skipping it would read as "that case does not exist"."""
    cases = tmp_path / "cases"
    write_case(cases, "IR-0")
    (cases / "IR-1").mkdir()
    (cases / "IR-1" / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    body = error(make_context(cases), "list_cases")
    assert body["error_code"] == "E_INTERNAL"
    assert body["details"] == {"case_id": "IR-1"}


def test_a_case_with_unparsable_yaml_fails_the_listing(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    (cases / "IR-1").mkdir(parents=True)
    (cases / "IR-1" / "case.yaml").write_text("a: [unclosed", encoding="utf-8")
    assert error(make_context(cases), "list_cases")["details"] == {"case_id": "IR-1"}


# --- list_hosts / list_artifacts (the case catalog) -----------------------------------------


def _host_ids(count: int) -> list[str]:
    return [f"h{index:04d}" for index in range(count)]


def test_hosts_beyond_the_page_size_ceiling_are_all_reachable(tmp_path: Path) -> None:
    """INV-001: "finite" does not mean "fits": more hosts than ``max_limit`` must still all be listed."""
    cases = tmp_path / "cases"
    ids = _host_ids(250)
    write_case(cases, "IR-1", hosts=[host_entry(host_id) for host_id in reversed(ids)])
    context = make_context(cases)
    assert context.mcp_config.mcp.query.max_limit < len(ids)
    assert _drain(context, "list_hosts", {"case_id": "IR-1", "limit": context.mcp_config.mcp.query.max_limit}, key="host_id") == ids


def test_artifacts_beyond_the_page_size_ceiling_are_all_reachable(tmp_path: Path) -> None:
    """INV-002."""
    cases = tmp_path / "cases"
    ids = [f"evtx-{index:04d}" for index in range(130)]
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=tuple((artifact_id, "evtx_dir") for artifact_id in reversed(ids)))])
    context = make_context(cases)
    assert _drain(context, "list_artifacts", {"case_id": "IR-1", "host_id": "DC01", "limit": 100}, key="artifact_id") == ids


def test_the_default_page_size_applies_and_the_rest_continues(tmp_path: Path) -> None:
    """INV-003."""
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry(host_id) for host_id in _host_ids(45)])
    context = make_context(cases)
    body = ok(context, "list_hosts", {"case_id": "IR-1"})
    assert len(body["items"]) == 20
    assert body["page"]["limit"] == 20
    assert body["page"]["next_cursor"] is not None
    assert len(_drain(context, "list_hosts", {"case_id": "IR-1"}, key="host_id")) == 45


def test_host_fields_are_returned_as_registered(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(
        cases,
        "IR-1",
        hosts=[host_entry("WS01", os="linux"), host_entry("DC01", hostname="dc01.corp.local", artifacts=(("evtx-001", "evtx_dir"),))],
    )
    assert ok(make_context(cases), "list_hosts", {"case_id": "IR-1"})["items"] == [
        {"host_id": "DC01", "hostname": "dc01.corp.local", "os": "windows"},
        {"host_id": "WS01", "hostname": None, "os": "linux"},
    ]


def test_artifacts_carry_only_id_type_and_origin_never_a_filesystem_path(tmp_path: Path) -> None:
    """The listed artifact's file does not exist here either: discovery reads the registration, not the evidence."""
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("reg-001", "registry_dir"), ("evtx-001", "evtx_dir")))])
    body = ok(make_context(cases), "list_artifacts", {"case_id": "IR-1", "host_id": "DC01"})
    assert body["items"] == [
        {"artifact_id": "evtx-001", "type": "evtx_dir", "derived_from": None},
        {"artifact_id": "reg-001", "type": "registry_dir", "derived_from": None},
    ]


def test_artifacts_can_be_filtered_by_type(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("reg-001", "registry_dir"), ("evtx-001", "evtx_dir"), ("evtx-002", "evtx_dir")))])
    body = ok(make_context(cases), "list_artifacts", {"case_id": "IR-1", "host_id": "DC01", "type": "evtx_dir"})
    assert [item["artifact_id"] for item in body["items"]] == ["evtx-001", "evtx-002"]


def _write_hosts(cases: Path, ids: list[str], *, updated_at: str) -> None:
    write_case(
        cases,
        "IR-1",
        hosts=[host_entry(host_id, artifacts=(("a-1", "evtx_dir"), ("a-2", "evtx_dir"), ("a-3", "evtx_dir"))) for host_id in ids],
        updated_at=updated_at,
    )


def _assert_manifest_changed(body: dict[str, Any]) -> None:
    assert body["error_code"] == "E_QUERY_CASE_MANIFEST_CHANGED"
    assert body["details"] == {"case_id": "IR-1", "restart_from_first_page": True}


def test_a_host_added_between_pages_is_not_skipped_silently(tmp_path: Path) -> None:
    """INV-004."""
    cases = tmp_path / "cases"
    _write_hosts(cases, ["h1", "h3", "h4"], updated_at="2026-01-01T00:00:00Z")
    context = make_context(cases)
    cursor = ok(context, "list_hosts", {"case_id": "IR-1", "limit": 1})["page"]["next_cursor"]
    _write_hosts(cases, ["h1", "h2", "h3", "h4"], updated_at="2026-01-02T00:00:00Z")  # h2 sorts into the already-read range
    _assert_manifest_changed(error(context, "list_hosts", {"case_id": "IR-1", "cursor": cursor}))


def test_an_artifact_deleted_between_pages_is_not_skipped_silently(tmp_path: Path) -> None:
    """INV-005."""
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("a-1", "evtx_dir"), ("a-2", "evtx_dir"), ("a-3", "evtx_dir")))])
    context = make_context(cases)
    arguments = {"case_id": "IR-1", "host_id": "DC01"}
    cursor = ok(context, "list_artifacts", {**arguments, "limit": 1})["page"]["next_cursor"]
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("a-1", "evtx_dir"), ("a-3", "evtx_dir")))], updated_at="2026-01-02T00:00:00Z")
    _assert_manifest_changed(error(context, "list_artifacts", {**arguments, "cursor": cursor}))


def test_identifiers_sort_ascending_regardless_of_registration_order(tmp_path: Path) -> None:
    """INV-006: neither registration order nor display name decides the order."""
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("h2", hostname="aaa"), host_entry("h10", hostname="zzz"), host_entry("h1", hostname="mmm")])
    assert _drain(make_context(cases, default_limit=1), "list_hosts", {"case_id": "IR-1"}, key="host_id") == ["h1", "h10", "h2"]


def test_a_cursor_does_not_carry_over_to_another_query(tmp_path: Path) -> None:
    """INV-007, and the same rule for a different case, a different tool and a different host."""
    cases = tmp_path / "cases"
    for case_id in ("IR-1", "IR-2"):
        write_case(
            cases,
            case_id,
            hosts=[host_entry(host_id, artifacts=(("a-1", "evtx_dir"), ("a-2", "registry_dir"), ("a-3", "evtx_dir"))) for host_id in ("h1", "h2")],
        )
    context = make_context(cases)
    typed = ok(context, "list_artifacts", {"case_id": "IR-1", "host_id": "h1", "type": "evtx_dir", "limit": 1})["page"]["next_cursor"]
    hosts = ok(context, "list_hosts", {"case_id": "IR-1", "limit": 1})["page"]["next_cursor"]
    case_page = ok(context, "list_cases", {"limit": 1})["page"]["next_cursor"]
    differ = "arguments_differ"
    for name, arguments, details in (
        ("list_artifacts", {"case_id": "IR-1", "host_id": "h1", "type": "registry_dir", "cursor": typed}, (differ, ["type"])),
        ("list_artifacts", {"case_id": "IR-1", "host_id": "h1", "cursor": typed}, (differ, ["type"])),
        ("list_artifacts", {"case_id": "IR-1", "host_id": "h2", "type": "evtx_dir", "cursor": typed}, (differ, ["host_id"])),
        ("list_hosts", {"case_id": "IR-2", "cursor": hosts}, (differ, ["case_id"])),
        ("list_hosts", {"case_id": "IR-1", "cursor": typed}, ("other_tool", None)),
        ("list_cases", {"cursor": hosts}, ("other_tool", None)),
        ("list_hosts", {"case_id": "IR-1", "cursor": case_page}, ("other_tool", None)),
        ("list_cases", {"cursor": "not-a-cursor"}, ("undecodable", None)),
    ):
        body = error(context, name, arguments)
        assert body["error_code"] == "E_QUERY_CURSOR_INVALID", (name, arguments)
        reason, names = details
        assert body["details"] == {"reason": reason, **({"mismatched_arguments": names} if names else {})}, (name, arguments)


def test_limit_and_nothing_else_may_change_between_pages(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry(host_id) for host_id in _host_ids(5)])
    context = make_context(cases)
    cursor = ok(context, "list_hosts", {"case_id": "IR-1", "limit": 2})["page"]["next_cursor"]
    assert [item["host_id"] for item in ok(context, "list_hosts", {"case_id": "IR-1", "cursor": cursor, "limit": 1})["items"]] == ["h0002"]


def test_an_unknown_case_is_not_found(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1")
    context = make_context(cases)
    for case_id in ("IR-9", "../escape", ".creating-x", "_audit_archive", "a/b", ""):
        for name, arguments in (("list_hosts", {}), ("list_artifacts", {"host_id": "h"}), ("list_capabilities", {})):
            body = error(context, name, {**arguments, "case_id": case_id})
            assert body["error_code"] == "E_QUERY_CASE_NOT_FOUND", (name, case_id)
            assert body["details"] == {"case_id": case_id}


def test_an_unknown_host_is_not_found(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01")])
    body = error(make_context(cases), "list_artifacts", {"case_id": "IR-1", "host_id": "NOPE"})
    assert body["error_code"] == "E_INPUT_NOT_FOUND"
    assert body["details"] == {"case_id": "IR-1", "host_id": "NOPE"}


@pytest.mark.parametrize(
    "mutation",
    [
        lambda manifest: manifest["hosts"][0].update(os="plan9"),
        lambda manifest: manifest["hosts"][0]["artifacts"][0].update(type="nonsense"),
        lambda manifest: manifest["hosts"][0].update(host_id="../escape"),
        lambda manifest: manifest["hosts"][0]["artifacts"][0].update(artifact_id=""),
        lambda manifest: manifest.pop("updated_at"),
        lambda manifest: manifest.update(hosts="oops"),
    ],
)
def test_a_damaged_case_manifest_is_an_internal_error_naming_the_case(tmp_path: Path, mutation) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    mutation(manifest)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    body = error(make_context(cases), "list_hosts", {"case_id": "IR-1"})
    assert body["error_code"] == "E_INTERNAL"
    assert body["details"] == {"case_id": "IR-1"}


# --- list_capabilities ------------------------------------------------------------------------


def _by_capability(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["capability"]: item for item in body["items"]}


def _names(body: dict[str, Any]) -> list[str]:
    """The Capability names a call without ``capability`` lists, across its prefix groups."""
    return [name for group in body["items"] for name in group["capabilities"]]


def _sources(context: Any, capability: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- a context and the tool's own arguments
    return ok(context, "list_capabilities", {**arguments, "capability": capability})["items"][0]["sources"]


def _detail_items(context: Any, capability: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- as _sources
    """The handler's own answer for one Capability: the loops over every Capability skip the client round trip."""
    from atoami.mcp.discovery import _list_capabilities  # noqa: PLC0415

    return [item.model_dump() for item in _list_capabilities(context, {**arguments, "capability": capability}).items]


def test_without_a_case_every_configured_source_is_listed(tmp_path: Path) -> None:
    context = make_context(tmp_path / "cases")
    listed = _names(ok(context, "list_capabilities"))
    expected = []
    for capability in Capability:
        mapping = context.runtime_config.capabilities.get(capability)
        enabled = [runner.class_name for runner in mapping.runners if runner.enabled] if mapping else []
        if not enabled:
            continue  # a capability switched off in the shipped configuration (mftscan) has no source to list
        expected.append(capability.value)
        assert [source["source"] for source in _detail_items(context, capability.value)[0]["sources"]] == enabled
    assert sorted(listed) == sorted(expected)


def test_a_capability_is_described_from_its_profile(tmp_path: Path) -> None:
    from atoami.mcp.query_profile import query_profile  # noqa: PLC0415

    item = _by_capability(ok(make_context(tmp_path / "cases"), "list_capabilities", {"capability": "event_timeline"}))["event_timeline"]
    profile = query_profile("event_timeline")
    assert item["schema_version"] == "1.0"
    assert item["time_field"] == "timestamp"
    assert item["evidence_derived"] is True
    assert item["fields"] == list(profile.fields)
    assert item["default_fields"] == list(profile.default_fields)
    assert item["filterable"] == {name: list(operators) for name, operators in profile.filterable.items()}
    assert item["adhoc"] is None
    assert [(source["source"], source["coverage"], source["primary"]) for source in item["sources"]] == [
        (HAYABUSA, "detection_filtered", True),
        (EVTX_DUMP, "full", False),
    ]


def test_without_capability_only_the_names_are_returned_grouped_by_prefix(tmp_path: Path) -> None:
    """BRF-001: names only, one group per prefix in order of first appearance, declaration order within a group (ADR-0235)."""
    context = make_context(tmp_path / "cases")
    declared = [capability.value for capability in Capability]
    for arguments in ({}, {"case_id": "IR-1"}):
        if arguments:
            case_dir = write_case(
                context.cases_dir, "IR-1", name="n", hosts=[host_entry("DC01", hostname="dc01", artifacts=(("evtx-001", "evtx_dir"),))]
            )
            write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(HAYABUSA, "completed")])
        items = ok(context, "list_capabilities", arguments)["items"]
        assert items
        prefixes = [item["prefix"] for item in items]
        assert len(prefixes) == len(set(prefixes))
        names = _names({"items": items})
        assert len(names) == len(set(names))
        for item in items:
            assert set(item) == {"prefix", "capabilities"}
            assert all(name.startswith(item["prefix"]) and name.index("_") + 1 == len(item["prefix"]) for name in item["capabilities"])
            assert item["capabilities"] == sorted(item["capabilities"], key=declared.index)
        firsts = [min(declared.index(name) for name in item["capabilities"]) for item in items]
        assert firsts == sorted(firsts)
        # The same Capabilities qualify for the detail: every listed name gives one item, an unlisted one none.
        for name in declared:
            assert len(_detail_items(context, name, **arguments)) == (name in names)
    assert _names(ok(context, "list_capabilities", {"case_id": "IR-1"})) == ["event_timeline"]
    detail = ok(context, "list_capabilities", {"capability": "event_timeline"})["items"][0]
    assert {"schema_version", "time_field", "evidence_derived", "sources", "fields", "default_fields", "filterable", "adhoc"} <= set(detail)
    assert all("summarizable_fields" in source for source in detail["sources"])


def test_a_prefix_declared_in_two_places_is_one_group(tmp_path: Path) -> None:
    groups = {item["prefix"]: item["capabilities"] for item in ok(make_context(tmp_path / "cases"), "list_capabilities")["items"]}
    assert {"chromium_visits", "chromium_session_navigations"} <= set(groups["chromium_"])
    assert {"firefox_visits", "firefox_cache"} <= set(groups["firefox_"])


def test_a_capability_without_a_time_axis_reports_none(tmp_path: Path) -> None:
    context = make_context(tmp_path / "cases")

    def detail(name: str) -> dict[str, Any]:
        return ok(context, "list_capabilities", {"capability": name})["items"][0]

    assert detail("mft_entries")["time_field"] is None
    assert detail("vol_windows_malware_malfind")["time_field"] is None
    assert detail("vol_windows_processes")["time_field"] == "timestamp"  # pattern B: the child rows' time


def test_the_capability_filter_narrows_to_one_and_rejects_an_unknown_name(tmp_path: Path) -> None:
    context = make_context(tmp_path / "cases")
    assert [item["capability"] for item in ok(context, "list_capabilities", {"capability": "prefetch_execution"})["items"]] == ["prefetch_execution"]
    body = error(context, "list_capabilities", {"capability": "prefetch"})
    assert body["error_code"] == "E_QUERY_CAPABILITY_NOT_FOUND"
    assert body["details"]["available_capabilities"] == [capability.value for capability in Capability]


def test_every_source_is_primary_when_no_default_source_is_configured(tmp_path: Path) -> None:
    """With no ``primary_source`` an omitted ``source`` returns every source (02章「既定ソース規約」), so each is the default."""
    context = make_context(tmp_path / "cases")
    context.mcp_config.mcp.primary_source.clear()
    sources = _by_capability(ok(context, "list_capabilities", {"capability": "event_timeline"}))["event_timeline"]["sources"]
    assert [source["primary"] for source in sources] == [True, True]


def test_with_a_case_only_sources_that_completed_in_it_are_listed(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"), ("reg-001", "registry_dir")))])
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(HAYABUSA, "completed"), (EVTX_DUMP, "running")])
    write_meta(case_dir, "DC01", "reg-001", "registry_entries", [("atoami.runners.registry.recmd.RECmdRunner", "failed")])
    context = make_context(cases)
    assert _names(ok(context, "list_capabilities", {"case_id": "IR-1"})) == ["event_timeline"]
    assert [source["source"] for source in _sources(context, "event_timeline", case_id="IR-1")] == [HAYABUSA]
    assert ok(context, "list_capabilities", {"case_id": "IR-1", "capability": "registry_entries"})["items"] == []


def test_a_case_with_no_results_lists_no_capabilities(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    assert ok(make_context(cases), "list_capabilities", {"case_id": "IR-1"})["items"] == []


def test_a_source_is_listed_once_however_many_artifacts_produced_it(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"), ("evtx-002", "evtx_dir")))])
    for artifact_id in ("evtx-001", "evtx-002"):
        write_meta(case_dir, "DC01", artifact_id, "event_timeline", [(EVTX_DUMP, "completed")])
    sources = _sources(make_context(cases), "event_timeline", case_id="IR-1")
    assert [source["source"] for source in sources] == [EVTX_DUMP]


def test_an_unreadable_meta_file_is_an_internal_error_not_an_empty_listing(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [])
    (case_dir / "DC01" / "evtx-001" / "event_timeline" / "_meta.json").write_text("{not json", encoding="utf-8")
    body = error(make_context(cases), "list_capabilities", {"case_id": "IR-1"})
    assert body["error_code"] == "E_INTERNAL"
    assert body["details"] == {"case_id": "IR-1"}


# --- list_intents -------------------------------------------------------------------------------


def test_intents_are_the_configured_ones_unchanged(tmp_path: Path) -> None:
    context = make_context(tmp_path / "cases")
    body = ok(context, "list_intents")
    assert body["items"] == [
        {"intent": name, "description": intent.description, "required_tags": intent.required_tags}
        for name, intent in context.mcp_config.intents.items()
    ]
    assert body["items"], "the repository's mcp.yaml defines at least one intent"


# --- contract examples run against the server -----------------------------------------------------


def _documented_calls() -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """Every ``tool:`` call in 04-examples.md for a discovery tool, with the result block that follows it."""
    import json  # noqa: PLC0415

    text = EXAMPLES.read_text(encoding="utf-8")
    pattern = re.compile(r"```text\ntool: (\w+)\n(.*?)\n```\n\n```json\n(.*?)\n```", re.DOTALL)
    return [(name, json.loads(arguments), json.loads(result)) for name, arguments, result in pattern.findall(text) if name.startswith("list_")]


def test_the_documented_discovery_examples_are_what_the_server_returns(tmp_path: Path) -> None:
    """04-examples.md shows the starting calls of an investigation; a client author copies them, so the server must return exactly that.

    The one documented omission is ``filterable`` of ``list_capabilities`` (the chapter says so
    under the example), which is checked against the profile in its own test above.
    """
    cases = tmp_path / "cases"
    case_dir = write_case(
        cases,
        "IR-2024-001",
        name="Initial Investigation",
        hosts=[host_entry("DC01", hostname="dc01.corp.local", artifacts=(("evtx-001", "evtx_dir"),))],
    )
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(HAYABUSA, "completed"), (EVTX_DUMP, "completed")])
    context = make_context(cases)

    calls = _documented_calls()
    assert {name for name, _, _ in calls} == {"list_cases", "list_hosts", "list_capabilities"}
    for name, arguments, documented in calls:
        result = call_tool(context, name, arguments)
        assert not result.is_error, (name, result.structured_content)
        actual = result.structured_content
        for item in actual["items"]:
            item.pop("filterable", None)
        assert actual == documented, name


# --- review round 1 ---------------------------------------------------------------------------------


def test_an_integral_float_limit_is_accepted_as_the_integer_it_is(tmp_path: Path) -> None:
    """JSON Schema's ``integer`` accepts ``1.0``; the handler must not then fail slicing with it."""
    cases = tmp_path / "cases"
    for case_id in ("a", "b", "c"):
        write_case(cases, case_id, hosts=[host_entry("h1", artifacts=(("x-1", "evtx_dir"), ("x-2", "evtx_dir"), ("x-3", "evtx_dir")))])
    context = make_context(cases)
    assert len(ok(context, "list_cases", {"limit": 2.0})["items"]) == 2
    assert len(ok(context, "list_hosts", {"case_id": "a", "limit": 1.0})["items"]) == 1
    assert len(ok(context, "list_artifacts", {"case_id": "a", "host_id": "h1", "limit": 2.0})["items"]) == 2


def test_a_case_without_a_name_fails_the_listing_rather_than_borrowing_its_id(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    (cases / "IR-1").mkdir(parents=True)
    (cases / "IR-1" / "case.yaml").write_text(yaml.safe_dump({"case_id": "IR-1", "creation_operation_id": "op"}), encoding="utf-8")
    body = error(make_context(cases), "list_cases")
    assert body["error_code"] == "E_INTERNAL"
    assert body["details"] == {"case_id": "IR-1"}


def test_the_host_of_a_continuation_page_deleted_between_pages_is_a_manifest_change(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("a-1", "evtx_dir"), ("a-2", "evtx_dir")))])
    context = make_context(cases)
    arguments = {"case_id": "IR-1", "host_id": "DC01"}
    cursor = ok(context, "list_artifacts", {**arguments, "limit": 1})["page"]["next_cursor"]
    write_case(cases, "IR-1", hosts=[], updated_at="2026-01-02T00:00:00Z")
    body = error(context, "list_artifacts", {**arguments, "cursor": cursor})
    assert body["error_code"] == "E_QUERY_CASE_MANIFEST_CHANGED"
    assert body["details"] == {"case_id": "IR-1", "restart_from_first_page": True}
    # Without a cursor the same host really is unknown.
    assert error(context, "list_artifacts", arguments)["error_code"] == "E_INPUT_NOT_FOUND"


def test_a_case_lists_completed_results_of_a_runner_disabled_since(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(HAYABUSA, "completed")])
    context = make_context(cases)
    for runner in context.runtime_config.capabilities[Capability.EVENT_TIMELINE].runners:
        if runner.class_name == HAYABUSA:
            runner.enabled = False
    sources = _sources(context, "event_timeline", case_id="IR-1")
    assert [source["source"] for source in sources] == [HAYABUSA]
    # Without a case the disabled runner is not offered: nothing will run it next.
    general = _sources(context, "event_timeline")
    assert [source["source"] for source in general] == [EVTX_DUMP]


def test_a_case_lists_completed_results_of_a_runner_removed_from_the_config(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(HAYABUSA, "completed")])
    context = make_context(cases)
    mapping = context.runtime_config.capabilities[Capability.EVENT_TIMELINE]
    mapping.runners = [runner for runner in mapping.runners if runner.class_name != HAYABUSA]
    sources = _sources(context, "event_timeline", case_id="IR-1")
    assert [source["source"] for source in sources] == [HAYABUSA]


def test_a_case_lists_held_results_of_a_capability_removed_from_the_config(tmp_path: Path) -> None:
    """What a case holds does not depend on the config's capability or artifact-type mapping at all."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(HAYABUSA, "completed")])
    context = make_context(cases)
    del context.runtime_config.capabilities[Capability.EVENT_TIMELINE]
    sources = _sources(context, "event_timeline", case_id="IR-1")
    assert [source["source"] for source in sources] == [HAYABUSA]


def test_a_held_result_is_listed_even_if_the_artifact_type_is_no_longer_mapped(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(HAYABUSA, "completed")])
    context = make_context(cases)
    context.runtime_config.capabilities[Capability.EVENT_TIMELINE].artifact_types = []
    assert _names(ok(context, "list_capabilities", {"case_id": "IR-1"})) == ["event_timeline"]


def test_a_held_source_with_no_coverage_declaration_is_left_out(tmp_path: Path) -> None:
    """Only a runner that no longer exists in the code can lack one; coverage cannot be stated for it, so it is not guessed."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_meta(case_dir, "DC01", "evtx-001", "event_timeline", [(HAYABUSA, "completed"), ("atoami.runners.gone.GoneRunner", "completed")])
    sources = _sources(make_context(cases), "event_timeline", case_id="IR-1")
    assert [source["source"] for source in sources] == [HAYABUSA]


def test_derived_artifacts_return_their_origin_without_the_dump_arguments_or_the_partition(tmp_path: Path) -> None:
    """MDP-017: a dump's origin is its source, the operation handle and the plugin; an extraction's is its image and partition."""
    cases = tmp_path / "cases"
    entry = host_entry(
        "DC01",
        artifacts=(
            ("evtx_dir-001", "evtx_dir"),
            ("derived_files-001", "derived_files"),
            ("derived_files-002", "derived_files"),
            ("reg-001", "registry_dir"),
        ),
    )
    artifacts = {artifact["artifact_id"]: artifact for artifact in entry["artifacts"]}
    artifacts["evtx_dir-001"]["metadata"] = {
        "path_base": "case_root",
        "derived_from": {"artifact_id": "disk_image-001", "partition_key": "p2"},
        "partition": {"volume_label": "Windows", "partition_key": "p2"},
    }
    artifacts["derived_files-001"]["metadata"] = {
        "path_base": "case_root",
        "derived_from": {
            "artifact_id": "memory_dir-001",
            "operation_id": "01JBR",
            "tool": "windows.dumpfiles.DumpFiles",
            "args": {"pid": 4, "filter": "x" * 500},
        },
    }
    artifacts["derived_files-002"]["metadata"] = {"derived_from": {"artifact_id": "memory_dir-001", "operation_id": 5, "tool": ["not text"]}}
    write_case(cases, "IR-1", hosts=[entry])

    body = ok(make_context(cases), "list_artifacts", {"case_id": "IR-1", "host_id": "DC01"})

    by_id = {item["artifact_id"]: item for item in body["items"]}
    assert by_id["evtx_dir-001"]["derived_from"] == {"artifact_id": "disk_image-001", "partition_key": "p2"}
    assert by_id["derived_files-001"]["derived_from"] == {
        "artifact_id": "memory_dir-001",
        "operation_id": "01JBR",
        "tool": "windows.dumpfiles.DumpFiles",
    }
    assert by_id["derived_files-002"]["derived_from"] == {"artifact_id": "memory_dir-001"}
    assert by_id["reg-001"]["derived_from"] is None
    assert "content_trust" not in body
    assert "volume_label" not in json.dumps(body)
    assert "xxxx" not in json.dumps(body)

    only_dumps = ok(make_context(cases), "list_artifacts", {"case_id": "IR-1", "host_id": "DC01", "type": "derived_files"})
    assert [item["artifact_id"] for item in only_dumps["items"]] == ["derived_files-001", "derived_files-002"]
