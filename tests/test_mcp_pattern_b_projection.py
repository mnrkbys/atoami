# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MTR-012: a pattern-B capability always returns ``timestamp`` and ``time_kind`` (docs/mcp/02-query-contract.md「パターンBの読み取り」, ADR-0187).

A result row is one child row of its parent, so a projection without the two columns would show a timed row as untimed. They are added
after the requested columns, listed in ``applied_fields``, and change no row, no count and no aggregate.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.mcp.query_profile import identifying_columns, query_profile
from atoami.mcp.query_records import _projection  # noqa: PLC2701 -- the projection rule under test
from atoami.runners.schema import CAPABILITY_UNIQUE_COLUMNS, CHILD_TABLE_SPECS, PATTERN_B_CAPABILITIES
from tests.mcp_harness import host_entry, make_context, ok, write_case, write_pattern_b_store

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

UAL_CHILD_RUNNER = "atoami.runners.ual.ual.UalChildTableRunner"
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)


def _event(seconds: int, kind: str) -> tuple[None, str, int, str]:
    moment = BASE + timedelta(seconds=seconds)
    return (None, moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), int(moment.timestamp() * 1000), kind)


@pytest.fixture
def context(tmp_path: Path) -> McpContext:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("ual-001", "ual_dir"),))])
    rows = [
        {"role_guid": "g-a", "role_name": "A", "source_file": "a.mdb", "row_index": 0, "events": [_event(10, "first_seen"), _event(30, "last_seen")]},
        {"role_guid": "g-b", "role_name": "B", "source_file": "a.mdb", "row_index": 1},
        {"role_guid": "g-c", "role_name": "C", "source_file": "a.mdb", "row_index": 2, "events": [_event(20, "first_seen")]},
    ]
    write_pattern_b_store(case_dir, "DC01", "ual-001", "ual_role_access", rows, source=UAL_CHILD_RUNNER)
    return make_context(cases)


def _query(context: McpContext, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return ok(context, "query_records", {"case_id": "IR-1", "capability": "ual_role_access", "limit": 100, **arguments})


@pytest.mark.parametrize(
    ("requested", "applied"),
    [
        (["role_name"], ["role_name", "timestamp", "time_kind"]),
        (["role_name", "timestamp"], ["role_name", "timestamp", "time_kind"]),
        (["role_name", "time_kind"], ["role_name", "time_kind", "timestamp"]),
        (["time_kind", "role_name"], ["time_kind", "role_name", "timestamp"]),
        (["time_kind", "timestamp", "role_name"], ["time_kind", "timestamp", "role_name"]),
        (["timestamp", "time_kind", "role_name"], ["timestamp", "time_kind", "role_name"]),
    ],
)
def test_the_two_time_columns_follow_the_requested_ones_and_are_applied_fields(context: McpContext, requested: list[str], applied: list[str]) -> None:
    body = _query(context, fields=requested)

    assert body["applied_fields"] == applied
    for item in body["items"]:
        assert {"timestamp", "time_kind", "role_name"} <= set(item)


def test_the_rows_are_the_same_whatever_fields_asks_for(context: McpContext) -> None:
    narrow = _query(context, fields=["role_name"])
    wide = _query(context, fields=["role_name", "timestamp", "time_kind"])
    default = _query(context)

    assert narrow["items"] == wide["items"]
    assert len(default["items"]) == len(wide["items"]) == 4  # the untimed parent is one row, as before
    assert [(item["role_name"], item["time_kind"]) for item in narrow["items"]] == [
        (item["role_name"], item["time_kind"]) for item in default["items"]
    ]


def test_counts_and_aggregates_do_not_depend_on_the_projection(context: McpContext) -> None:
    arguments = {"case_id": "IR-1", "capability": "ual_role_access"}
    counted = ok(context, "query_records", {**arguments, "count_only": True})
    summarized = ok(context, "summarize_records", {**arguments, "group_by": ["time_kind"]})

    assert counted["count"] == len(_query(context, fields=["role_name"])["items"]) == 4
    assert sum(group["count"] for group in summarized["items"]) == 4


def test_a_pattern_a_capability_gets_the_identifying_columns_and_no_time_columns() -> None:
    profile = query_profile("event_timeline")

    assert _projection(profile, {"fields": ["channel"]}) == ["channel", "record_id"]
    assert _projection(profile, {"fields": ["record_id", "channel"]}) == ["record_id", "channel"]  # where it was asked for
    assert "source_file" not in _projection(profile, {})  # the server fills the omissible key columns (ADR-0262)


def test_every_pattern_a_projection_holds_its_identifying_columns_in_key_order() -> None:
    for capability in CAPABILITY_UNIQUE_COLUMNS:
        identifying = identifying_columns(capability)
        if not identifying:
            continue
        profile = query_profile(capability)
        other = next(name for name in profile.fields if name not in identifying)
        assert _projection(profile, {"fields": [other]}) == [other, *identifying], capability
        assert set(identifying) <= set(_projection(profile, {})), capability
    assert identifying_columns("volume_info") == []
    assert identifying_columns("registry_entries") == []


def test_every_pattern_b_capability_has_the_two_columns_and_gets_them_whatever_the_projection() -> None:
    assert frozenset(CHILD_TABLE_SPECS) == PATTERN_B_CAPABILITIES
    for capability in sorted(PATTERN_B_CAPABILITIES):
        profile = query_profile(capability)
        assert {"timestamp", "time_kind"} <= set(profile.field_types), capability
        some = next(name for name in profile.fields if name not in {"timestamp", "time_kind"})
        for arguments in ({}, {"fields": [some]}):
            applied = _projection(profile, arguments)
            assert {"timestamp", "time_kind"} <= set(applied), (capability, arguments)
            assert len(applied) == len(set(applied)), (capability, arguments)


def test_the_default_of_a_capability_without_the_columns_gets_them_after_its_own_columns() -> None:
    profile = query_profile("firefox_local_storage")

    assert _projection(profile, {}) == [*profile.default_fields, "timestamp", "time_kind"]
