# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""CaseStatus aggregation against the precedence 3.5 fixes (14.4節 CST-001..CST-007).

The precedence reports the most significant outcome rather than the remaining work,
so a mixed state is decided by the rank of the worse status, not by whether anything
is still queued. Every ordered pair is covered rather than a chosen few: the pair that
was wrong in the implementation -- canceled with pending -- was also the one the
matrix left out, and no single-status test can catch a precedence inversion.
"""

# ruff: noqa: S101

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

import pytest

from atoami.core.store import TaskStatus, load_case_status, status_json_path, update_runner_status

if TYPE_CHECKING:
    from pathlib import Path

CASE_ID = "IR-2026-001"

#: 3.5節「CaseStatus集約規則」: highest rank present wins, zero tasks means pending.
PRECEDENCE = (TaskStatus.FAILED, TaskStatus.RUNNING, TaskStatus.CANCELED, TaskStatus.PENDING)


def _record(case_dir: Path, statuses: list[TaskStatus]) -> None:
    """Give the case one task per status, each under its own capability."""
    for index, status in enumerate(statuses):
        update_runner_status(
            case_dir=case_dir,
            case_id=CASE_ID,
            target=("DC01", "mem-001", f"capability_{index}", f"Runner{index}"),
            update={"status": status.value},
        )


def _expected(statuses: list[TaskStatus]) -> TaskStatus:
    """The status 3.5節's numbered rules give for this multiset."""
    if not statuses:
        return TaskStatus.PENDING
    for status in PRECEDENCE:
        if status in statuses:
            return status
    return TaskStatus.COMPLETED


@pytest.mark.parametrize("status", list(TaskStatus))
def test_a_single_status_aggregates_to_its_own_rank(tmp_path: Path, status: TaskStatus) -> None:
    """CST-001, CST-003, CST-004, CST-005: skipped alone reads as completed."""
    _record(tmp_path, [status])

    assert load_case_status(tmp_path, CASE_ID).status == _expected([status])


@pytest.mark.parametrize(("first", "second"), list(itertools.permutations(list(TaskStatus), 2)))
def test_every_status_pair_follows_the_chapter_precedence(tmp_path: Path, first: TaskStatus, second: TaskStatus) -> None:
    """CST-002, CST-005b, CST-006 and every other pair, in both recording orders."""
    _record(tmp_path, [first, second])

    state = load_case_status(tmp_path, CASE_ID)
    assert state.status == _expected([first, second])
    assert state.status_counts[first.value] == 1
    assert state.status_counts[second.value] == 1


def test_a_canceled_case_with_queued_tasks_reads_as_canceled(tmp_path: Path) -> None:
    """CST-005b: the stopped operation must stay visible in the single status.

    Reporting pending here would describe a case whose last operation was cancelled as
    merely queued. What is still outstanding is read off status_counts and the absent
    completed_at instead.
    """
    _record(tmp_path, [TaskStatus.CANCELED, TaskStatus.PENDING, TaskStatus.COMPLETED])

    state = load_case_status(tmp_path, CASE_ID)
    assert state.status == TaskStatus.CANCELED
    assert state.status_counts == {"pending": 1, "running": 0, "completed": 1, "failed": 0, "canceled": 1, "skipped": 0}
    assert state.completed_at is None


def test_a_fully_canceled_case_records_its_completion_time(tmp_path: Path) -> None:
    """CST-004: cancellation finalizes unsubmitted tasks too (7章「検出経路」)."""
    _record(tmp_path, [TaskStatus.CANCELED, TaskStatus.COMPLETED])

    state = load_case_status(tmp_path, CASE_ID)
    assert state.status == TaskStatus.CANCELED
    assert state.completed_at is not None


def test_a_case_with_no_tasks_reads_as_pending(tmp_path: Path) -> None:
    """CST-007."""
    state = load_case_status(tmp_path, CASE_ID)

    assert state.status == TaskStatus.PENDING
    assert set(state.status_counts.values()) == {0}
    assert state.completed_at is None


def test_status_counts_are_rebuilt_from_results_rather_than_trusted(tmp_path: Path) -> None:
    """CST-008: `results` is authoritative when the two disagree (3.5節)."""
    _record(tmp_path, [TaskStatus.COMPLETED])
    state = load_case_status(tmp_path, CASE_ID)
    state.status_counts["completed"] = 99
    state.status = TaskStatus.FAILED

    status_json_path(tmp_path).write_text(state.model_dump_json(), encoding="utf-8", newline="\n")
    _record(tmp_path, [TaskStatus.COMPLETED])

    repaired = load_case_status(tmp_path, CASE_ID)
    assert repaired.status == TaskStatus.COMPLETED
    assert repaired.status_counts["completed"] == 1
