# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A ``boolean`` column takes ``0`` / ``1`` as well as ``true`` / ``false`` in ``eq`` and ``ne`` (ADR-0193, 14.66 G11-001, G11-002)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_store

COLUMN = "is_dir"


def _context(tmp_path: Path) -> Any:  # noqa: ANN401 -- an McpContext
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("mft-001", "ntfs_metadata_dir"),))])
    rows = [{"mft_entry": index, "sequence": 1, "file_name": f"f{index}", COLUMN: int(index % 3 == 0)} for index in range(1, 10)]
    write_store(case_dir, "DC01", "mft-001", "mft_entries", rows)
    return make_context(cases)


def _records(context: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return ok(
        context, "query_records", {"case_id": "IR-1", "capability": "mft_entries", "source": "all", "fields": ["mft_entry", COLUMN], **arguments}
    )


def _entries(body: dict[str, Any]) -> list[int]:
    return sorted(item["mft_entry"] for item in body["items"])


def test_g11_001_query_records_treats_zero_and_one_as_false_and_true(tmp_path: Path) -> None:
    context = _context(tmp_path)
    directories, files = [3, 6, 9], [1, 2, 4, 5, 7, 8]
    for spelled in (True, 1):
        assert _entries(_records(context, where={COLUMN: spelled})) == directories
        assert _entries(_records(context, where={COLUMN: {"eq": spelled}})) == directories
        assert _entries(_records(context, where={COLUMN: {"ne": spelled}})) == files
    for spelled in (False, 0):
        assert _entries(_records(context, where={COLUMN: spelled})) == files
        assert _entries(_records(context, where={COLUMN: {"ne": spelled}})) == directories


@pytest.mark.parametrize("value", [2, -1, 0.5, "1", "true", None])
def test_g11_001_any_other_value_is_refused_with_the_field_and_operator(tmp_path: Path, value: object) -> None:
    context = _context(tmp_path)
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "mft_entries", "where": {COLUMN: {"eq": value}}})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert (body["details"]["field"], body["details"]["operator"]) == (COLUMN, "eq")
    if value is not None:
        assert "0 or 1" in body["message"]


@pytest.mark.parametrize("operator", ["in", "not_in"])
def test_g11_001_membership_stays_unsupported(tmp_path: Path, operator: str) -> None:
    context = _context(tmp_path)
    body = error(context, "query_records", {"case_id": "IR-1", "capability": "mft_entries", "where": {COLUMN: {operator: [1]}}})
    assert body["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"


def test_g11_001_summarize_records_takes_the_same_scalar_equality_only(tmp_path: Path) -> None:
    context = _context(tmp_path)

    def counts(*, value: object) -> list[tuple[Any, int]]:
        body = ok(
            context,
            "summarize_records",
            {"case_id": "IR-1", "capability": "mft_entries", "source": "all", "group_by": [COLUMN], "where": {COLUMN: value}},
        )
        return [(item[COLUMN], item["count"]) for item in body["items"]]

    assert counts(value=True) == counts(value=1) == [(1, 3)]
    assert counts(value=False) == counts(value=0) == [(0, 6)]
    for refused in ({"eq": 1}, [1], 2):
        body = error(
            context,
            "summarize_records",
            {"case_id": "IR-1", "capability": "mft_entries", "source": "all", "group_by": [COLUMN], "where": {COLUMN: refused}},
        )
        assert body["error_code"] == "E_QUERY_INVALID_PARAM"


def test_g11_002_a_cursor_issued_for_true_continues_with_one(tmp_path: Path) -> None:
    context = _context(tmp_path)
    first = _records(context, where={COLUMN: True}, limit=2)
    cursor = first["page"]["next_cursor"]
    assert cursor is not None
    rest = _records(context, where={COLUMN: 1}, limit=2, cursor=cursor)
    assert _entries(first) + _entries(rest) == [3, 6, 9]
    other = error(
        context,
        "query_records",
        {"case_id": "IR-1", "capability": "mft_entries", "source": "all", "where": {COLUMN: 0}, "limit": 2, "cursor": cursor},
    )
    assert other["error_code"] == "E_QUERY_CURSOR_INVALID"
    assert json.dumps(other["details"]).count("where") >= 1
