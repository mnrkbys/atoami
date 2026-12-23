# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``get_adhoc_result`` returns the ``coverage`` of a ``pe_headers`` job unchanged on every page (14章 PEH-015, ADR-0212)."""

# ruff: noqa: S101

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.core import adhoc_jobs
from tests.test_adhoc_result_filter import _call, _job

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

COVERAGE: dict[str, Any] = {
    "processes": [
        {
            "pid": 100,
            "process_name": "evil.exe",
            "mapped": True,
            "regions": 12,
            "regions_absent": 5,
            "pages_present": 40,
            "unbacked_executable": {"regions": 2, "first_page_absent": 2, "absent": 1},
        },
        {"pid": 7, "process_name": "gone.exe", "mapped": False},
    ],
    "pids_not_found": [999],
}


def _with_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, str]:
    context, case_dir, operation_id = _job(tmp_path, monkeypatch)
    adhoc_jobs.update_job(case_dir, operation_id, coverage=COVERAGE)
    return context, operation_id


def test_the_coverage_is_returned_whatever_the_rows_are_filtered_to(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-015: no rows after ``where``, one column of ``fields`` and a ``limit`` of 1 all return the same ``coverage``, and no incomplete-input warning."""
    context, operation_id = _with_coverage(tmp_path, monkeypatch)

    plain = _call(context, operation_id)
    no_rows = _call(context, operation_id, where={"pid": {"gte": 100000}})
    narrow = _call(context, operation_id, fields=["pid"], limit=1)

    assert no_rows.items == []
    assert plain.coverage == no_rows.coverage == narrow.coverage == COVERAGE
    assert "W_ADHOC_INPUT_INCOMPLETE" not in {*plain.warnings, *no_rows.warnings, *narrow.warnings}


def test_every_page_of_a_paged_result_carries_the_same_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, operation_id = _with_coverage(tmp_path, monkeypatch)

    first = _call(context, operation_id, limit=4)
    second = _call(context, operation_id, limit=4, cursor=first.page.next_cursor)

    assert second.page.first_row == 4
    assert first.coverage == second.coverage == COVERAGE


def test_the_coverage_is_in_the_serialized_response_and_a_result_before_it_has_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-015: a job finished before this change has no ``coverage`` key at all, and still pages and filters as it did."""
    context, case_dir, operation_id = _job(tmp_path, monkeypatch)

    legacy = _call(context, operation_id, limit=4)
    paged = _call(context, operation_id, limit=4, cursor=legacy.page.next_cursor)
    filtered = _call(context, operation_id, where={"pid": {"gte": 104}})

    assert "coverage" not in legacy.model_dump(mode="json")
    assert [row["pid"] for row in paged.items] == [104, 105]
    assert [row["pid"] for row in filtered.items] == [104, 105]
    adhoc_jobs.update_job(case_dir, operation_id, coverage=COVERAGE)
    assert _call(context, operation_id).model_dump(mode="json")["coverage"] == COVERAGE
