# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Plugins Volatility does not support are skipped, not failed (docs/design/14-quality-and-ops.md VOL-013, VOL-014)."""

# ruff: noqa: S101

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import pytest

from atoami.core.store import load_case_status
from atoami.runners.base import RunnerSkipped
from atoami.runners.memory.unsupported import unsupported_reason
from tests.test_host_values_run import (
    HAYABUSA_FUNC,
    _case,
    _hayabusa_result,
    _meta_entry,
    _run,
)
from tests.test_scheduler import HAYABUSA_ONE_RECORD, _fake_hayabusa_writing
from tests.test_volatility_runner import (
    PROCESSES,
    PSLIST_PLUGIN,
    PSLIST_ROW,
    PSSCAN_PLUGIN,
    _context,
    _install_fake_volatility,
    _read_records,
)
from tests.test_volatility_runner import (
    _run as _run_volatility,
)

if TYPE_CHECKING:
    from pathlib import Path

NOT_IMPLEMENTED = b"""Traceback (most recent call last):
  File "/venv/lib/vol.py", line 10, in run
    plugin.run()
  File "/venv/lib/windows/deskscan.py", line 20, in run
    raise NotImplementedError("This plugin only supports x64 versions of Windows")
NotImplementedError: This plugin only supports x64 versions of Windows
"""
NOT_IMPLEMENTED_THEN_OTHER = b"""Traceback (most recent call last):
  File "/venv/lib/vol.py", line 10, in run
    raise NotImplementedError("x")
NotImplementedError: x

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/venv/lib/vol.py", line 12, in run
    raise ValueError("y")
ValueError: y
"""
KERNEL_ONLY = (
    b"Unable to validate the plugin requirements: ['plugins.ScheduledTasks.kernel.layer_name', 'plugins.ScheduledTasks.kernel.symbol_table_name']\n"
)
KERNEL_AND_OTHER = b"Unable to validate the plugin requirements: ['plugins.ScheduledTasks.kernel.layer_name', 'plugins.ScheduledTasks.pid']\n"


# ---------------------------------------------------------------------------
# VOL-013: what counts as unsupported
# ---------------------------------------------------------------------------


def test_a_traceback_ending_in_not_implemented_error_is_unsupported() -> None:
    reason = unsupported_reason(NOT_IMPLEMENTED.decode(), kernel_known=True)

    assert reason == "NotImplementedError: This plugin only supports x64 versions of Windows"


def test_not_implemented_error_earlier_in_the_chain_is_a_failure() -> None:
    assert unsupported_reason(NOT_IMPLEMENTED_THEN_OTHER.decode(), kernel_known=True) is None


def test_the_last_exception_is_read_through_the_prefix_the_runner_adds() -> None:
    detail = "E_TOOL_EXEC_FAILED: Volatility 3 x exited with code 1: " + NOT_IMPLEMENTED.decode()

    assert unsupported_reason(detail, kernel_known=False) is not None


def test_unmet_kernel_requirements_are_unsupported_only_when_windows_info_succeeded() -> None:
    assert unsupported_reason(KERNEL_ONLY.decode(), kernel_known=True) is not None
    assert unsupported_reason(KERNEL_ONLY.decode(), kernel_known=False) is None


def test_an_unmet_requirement_outside_the_kernel_is_a_failure() -> None:
    assert unsupported_reason(KERNEL_AND_OTHER.decode(), kernel_known=True) is None


def test_any_other_failure_is_a_failure() -> None:
    assert unsupported_reason("plugin exploded", kernel_known=True) is None


# ---------------------------------------------------------------------------
# VOL-014: the outcome of a task
# ---------------------------------------------------------------------------


def test_a_capability_whose_plugins_are_all_unsupported_ends_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, stderr_by_plugin={PSLIST_PLUGIN: NOT_IMPLEMENTED, PSSCAN_PLUGIN: KERNEL_ONLY})

    with pytest.raises(RunnerSkipped, match="E_TOOL_PLUGIN_UNSUPPORTED") as skipped:
        _run_volatility(tmp_path, context)

    assert PSLIST_PLUGIN in str(skipped.value)
    assert "only supports x64" in str(skipped.value)
    assert PSSCAN_PLUGIN in str(skipped.value)


def test_one_unsupported_plugin_is_a_warning_and_the_other_completes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]}, stderr_by_plugin={PSSCAN_PLUGIN: NOT_IMPLEMENTED})

    _run_volatility(tmp_path, context)

    assert [r["source_plugin"] for r in _read_records(context)] == [PSLIST_PLUGIN]
    [warning] = [w for w in context.warnings if w.startswith("W_MEMORY_PLUGIN_UNSUPPORTED")]
    assert PSSCAN_PLUGIN in warning
    assert "only supports x64" in warning
    assert not any(w.startswith("W_MEMORY_PLUGIN_FAILED") for w in context.warnings)


def test_an_unsupported_plugin_and_a_failed_one_fail_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, failing_plugins=(PSLIST_PLUGIN,), stderr_by_plugin={PSSCAN_PLUGIN: NOT_IMPLEMENTED})

    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        _run_volatility(tmp_path, context)


def _raise_skipped(*_args: object, **_kwargs: object) -> None:
    msg = "E_TOOL_PLUGIN_UNSUPPORTED: Volatility does not support the plugins: p: NotImplementedError: x"
    raise RunnerSkipped(msg)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_skipped_task_is_recorded_everywhere_and_runs_again_on_the_next_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SKIP-001"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    monkeypatch.setattr(HAYABUSA_FUNC, _raise_skipped)

    _run(case_id, case_dir, manifest)

    result = _hayabusa_result(case_dir, case_id)
    assert result.status.value == "skipped"
    assert result.error_code == "E_TOOL_PLUGIN_UNSUPPORTED"
    assert "NotImplementedError" in str(result.error)
    assert result.retryable is None
    assert result.record_count is None
    assert result.started_at is not None
    assert result.completed_at is not None
    assert result.completed_at >= result.started_at
    assert load_case_status(case_dir, case_id).status == "completed"
    assert _meta_entry(case_dir)["status"] == "skipped"
    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        finish = conn.execute(
            "SELECT result_status, error_code FROM operation_entries WHERE event_type = 'task_run_finish' ORDER BY timestamp DESC LIMIT 1"
        ).fetchone()
    assert finish == ("rejected", "E_TOOL_PLUGIN_UNSUPPORTED")

    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    _run(case_id, case_dir, manifest)

    assert calls["count"] == 1
    assert _hayabusa_result(case_dir, case_id).status.value == "completed"
    assert _hayabusa_result(case_dir, case_id).error_code is None
    assert _meta_entry(case_dir)["status"] == "completed"
