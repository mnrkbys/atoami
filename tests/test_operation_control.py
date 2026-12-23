# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Cancellation plumbing shared by every check point (docs/design/07-job-scheduler.md「検出経路」)."""

from __future__ import annotations

from pathlib import Path

from atoami.core.operation_control import (
    _POLL_INTERVAL_SECONDS,
    bind_current_operation,
    clear_cancel_request,
    current_operation_canceled,
    is_cancel_requested,
    request_cancel,
)

OPERATION_ID = "op-1"


def test_nothing_is_canceled_without_a_bound_operation(tmp_path: Path) -> None:
    """An unbound process (a unit-tested runner, an ad-hoc tool run) sees no cancellation."""
    request_cancel(case_dir=tmp_path, operation_id=OPERATION_ID, actor_username="tester")

    assert current_operation_canceled() is False


def test_binding_makes_the_request_visible_to_every_check_point(tmp_path: Path) -> None:
    """Binding is what the extractor and tool_exec check points read back."""
    bind_current_operation(case_dir=tmp_path, operation_id=OPERATION_ID)
    request_cancel(case_dir=tmp_path, operation_id=OPERATION_ID, actor_username="tester")

    assert current_operation_canceled() is True


def test_a_request_for_another_operation_is_ignored(tmp_path: Path) -> None:
    """A stale request must not cancel the operation that follows it."""
    request_cancel(case_dir=tmp_path, operation_id="op-previous", actor_username="tester")
    bind_current_operation(case_dir=tmp_path, operation_id=OPERATION_ID)

    assert current_operation_canceled() is False
    assert is_cancel_requested(case_dir=tmp_path, operation_id="op-previous") is True


def test_the_negative_answer_is_rate_limited(tmp_path: Path, monkeypatch) -> None:
    """The copy loop asks per chunk, so a negative answer must not re-read the file each time."""
    bind_current_operation(case_dir=tmp_path, operation_id=OPERATION_ID)
    assert current_operation_canceled() is False

    reads = 0
    original = Path.read_text

    def counting_read_text(self, *args: object, **kwargs: object) -> str:
        nonlocal reads
        reads += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    for _ in range(100):
        assert current_operation_canceled() is False

    assert reads == 0


def test_the_answer_is_refreshed_once_the_interval_passes(tmp_path: Path, monkeypatch) -> None:
    """Rate limiting delays detection by at most one interval; it must not suppress it."""
    clock = [1000.0]
    monkeypatch.setattr("atoami.core.operation_control.time.monotonic", lambda: clock[0])
    bind_current_operation(case_dir=tmp_path, operation_id=OPERATION_ID)
    assert current_operation_canceled() is False

    request_cancel(case_dir=tmp_path, operation_id=OPERATION_ID, actor_username="tester")
    assert current_operation_canceled() is False

    clock[0] += _POLL_INTERVAL_SECONDS

    assert current_operation_canceled() is True


def test_clearing_the_request_resets_the_cached_answer(tmp_path: Path) -> None:
    """A worker that finishes cancelling must not report the next operation as canceled."""
    bind_current_operation(case_dir=tmp_path, operation_id=OPERATION_ID)
    request_cancel(case_dir=tmp_path, operation_id=OPERATION_ID, actor_username="tester")
    assert current_operation_canceled() is True

    clear_cancel_request(tmp_path, OPERATION_ID)
    bind_current_operation(case_dir=tmp_path, operation_id="op-2")

    assert current_operation_canceled() is False
