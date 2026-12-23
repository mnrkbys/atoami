# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``started_at`` / ``completed_at`` describe the latest execution window (docs/design/03-data-model.md 3.4).

A task that is skipped never runs, so it has no execution to measure; the window is the instant the decision
was made, and each new decision replaces the previous one instead of keeping the first run's start.
"""

# ruff: noqa: S101

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.core.store import TaskResult, load_case_status, update_runner_status

if TYPE_CHECKING:
    from pathlib import Path

CASE_ID = "IR-2026-002"
TARGET = ("DC01", "disk-001", "logfile_transactions", "Runner")


def _record(case_dir: Path, status: str, **update: object) -> TaskResult:
    update_runner_status(case_dir=case_dir, case_id=CASE_ID, target=TARGET, update={"status": status, **update})
    return load_case_status(case_dir, CASE_ID).results["DC01"]["disk-001"]["logfile_transactions"]["Runner"]


def test_a_skipped_task_restamps_its_window_on_every_decision(tmp_path: Path) -> None:
    first = _record(tmp_path, "skipped", error_code="E_NO_RUNNER_FOR_PLATFORM")
    second = _record(tmp_path, "skipped", error_code="E_NO_RUNNER_FOR_PLATFORM")

    assert first.started_at is not None
    assert second.started_at is not None
    # Not the first decision's start with a newer end: the whole window moves.
    assert second.started_at > first.started_at
    assert second.started_at == second.completed_at


def test_a_task_skipped_after_it_ran_does_not_keep_the_earlier_start(tmp_path: Path) -> None:
    ran = _record(tmp_path, "completed", started_at="2026-01-01T00:00:00Z", completed_at="2026-01-01T00:01:00Z")
    skipped = _record(tmp_path, "skipped")

    assert ran.started_at is not None
    assert skipped.started_at is not None
    assert skipped.started_at > ran.completed_at  # type: ignore[operator]
    assert skipped.started_at == skipped.completed_at


def test_a_skipped_task_that_runs_again_is_restamped_when_it_starts(tmp_path: Path) -> None:
    skipped = _record(tmp_path, "skipped")
    running = _record(tmp_path, "running")
    done = _record(tmp_path, "completed", started_at="2026-02-01T00:00:00Z", completed_at="2026-02-01T00:00:05Z")

    assert running.started_at is not None
    assert skipped.started_at is not None
    assert running.started_at > skipped.started_at
    assert running.completed_at is None
    # The measured window of the run replaces the restamp, as for any task.
    assert (done.started_at.isoformat(), done.completed_at.isoformat()) == ("2026-02-01T00:00:00+00:00", "2026-02-01T00:00:05+00:00")  # type: ignore[union-attr]


def test_a_task_canceled_before_it_was_submitted_does_not_keep_the_earlier_window(tmp_path: Path) -> None:
    ran = _record(tmp_path, "completed", started_at="2026-01-01T00:00:00Z", completed_at="2026-01-01T00:01:00Z")
    canceled = _record(tmp_path, "canceled", error_code="E_CANCELED_BY_USER")

    assert ran.completed_at is not None
    assert canceled.started_at is not None
    assert canceled.started_at > ran.completed_at
    assert canceled.started_at == canceled.completed_at


def test_a_task_canceled_while_running_keeps_the_window_that_was_measured(tmp_path: Path) -> None:
    _record(tmp_path, "running")
    canceled = _record(
        tmp_path, "canceled", error_code="E_CANCELED_DURING_TOOL_RUN", started_at="2026-03-01T00:00:00Z", completed_at="2026-03-01T00:00:09Z"
    )

    assert (canceled.started_at.isoformat(), canceled.completed_at.isoformat()) == ("2026-03-01T00:00:00+00:00", "2026-03-01T00:00:09+00:00")  # type: ignore[union-attr]
