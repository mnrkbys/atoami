# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101

"""Rendering tests for the `status` table view (docs/design/11-entrypoints.md 11.1)."""

from __future__ import annotations

from datetime import UTC, datetime

from atoami.cli.status_view import ORPHAN_MARK, render_case_status
from atoami.config import CapabilityMappingConfig
from atoami.core.case import CaseManifest
from atoami.core.store import CaseStatus, TaskResult

HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"


def _mapping() -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "event_timeline": {
                    "artifact_types": ["evtx_dir"],
                    "runners": [
                        {"class": HAYABUSA, "os": ["windows"]},
                        {"class": EVTX_DUMP, "os": ["windows"]},
                    ],
                },
            },
        },
    )


def _manifest(*, artifact_ids: tuple[str, ...] = ("evtx_dir-001",)) -> CaseManifest:
    """Build the manifest directly; canonicalization would require the paths to exist."""
    return CaseManifest.model_validate(
        {
            "schema_version": "1.0",
            "case_id": "IR-VIEW-001",
            "name": "IR-VIEW-001",
            "creation_operation_id": "op-create",
            "created_at": "2026-08-18T04:00:00Z",
            "updated_at": "2026-08-18T04:00:00Z",
            "hosts": [
                {
                    "host_id": "host-01",
                    "os": "windows",
                    "hostname": "win-client",
                    "artifacts": [
                        {
                            "artifact_id": artifact_id,
                            "type": "evtx_dir",
                            "path": "D:/evidence/evtx",
                            "sha256": "0" * 64,
                            "registered_at": "2026-08-18T04:00:00Z",
                        }
                        for artifact_id in artifact_ids
                    ],
                },
            ],
        },
    )


def _task(
    *,
    capability: str,
    runner: str,
    status: str,
    record_count: int | None = None,
    seconds: float = 2.0,
    error_code: str | None = None,
    error: str | None = None,
    retryable: bool | None = None,
) -> TaskResult:
    started = datetime(2026, 8, 18, 4, 52, 5, tzinfo=UTC)
    return TaskResult(
        task_id=f"host-01-evtx_dir-001-{capability}-{runner}",
        runner=runner,
        capability=capability,
        artifact_id="evtx_dir-001",
        host_id="host-01",
        status=status,
        started_at=started,
        completed_at=datetime.fromtimestamp(started.timestamp() + seconds, tz=UTC),
        record_count=record_count,
        error_code=error_code,
        error=error,
        retryable=retryable,
    )


def _status(results: dict[str, dict[str, dict[str, TaskResult]]], **kwargs: object) -> CaseStatus:
    return CaseStatus.model_validate(
        {
            "case_id": "IR-VIEW-001",
            "status": "completed",
            "started_at": "2026-08-18T04:52:05Z",
            "completed_at": "2026-08-18T04:52:12Z",
            "status_counts": {"pending": 0, "running": 0, "completed": 1, "failed": 0, "canceled": 0, "skipped": 0},
            "results": {"host-01": results},
            **kwargs,
        },
    )


def test_completed_run_renders_header_and_progress_table() -> None:
    state = _status(
        {
            "evtx_dir-001": {
                "event_timeline": {
                    HAYABUSA: _task(capability="event_timeline", runner=HAYABUSA, status="completed", record_count=641, seconds=3.6),
                    EVTX_DUMP: _task(capability="event_timeline", runner=EVTX_DUMP, status="completed", record_count=68490, seconds=2.9),
                },
            },
        },
    )

    output = render_case_status(state, _manifest(), _mapping())

    assert "Case   IR-VIEW-001  [completed]" in output
    assert "2026-08-18T04:52:05Z -> 2026-08-18T04:52:12Z  (7.0s)" in output
    assert "host-01  win-client (windows)" in output
    # Runner is shortened to its class name and the count is thousands-separated.
    assert "HayabusaRunner" in output
    assert HAYABUSA not in output
    assert "68,490" in output
    assert "3.6s" in output
    # Only exception sections are suppressed; nothing failed or went unanalyzed here.
    assert "Failures" not in output
    assert "Not analyzed" not in output
    assert "Warnings" not in output


def test_repeated_artifact_and_capability_are_blanked() -> None:
    state = _status(
        {
            "evtx_dir-001": {
                "event_timeline": {
                    HAYABUSA: _task(capability="event_timeline", runner=HAYABUSA, status="completed", record_count=1),
                    EVTX_DUMP: _task(capability="event_timeline", runner=EVTX_DUMP, status="completed", record_count=2),
                },
            },
        },
    )

    lines = render_case_status(state, _manifest(), _mapping()).splitlines()
    runner_rows = [line for line in lines if "Runner" in line and "RUNNER" not in line]

    assert len(runner_rows) == 2
    assert "evtx_dir-001" in runner_rows[0]
    assert "event_timeline" in runner_rows[0]
    # The second runner of the same capability repeats neither identifier.
    assert "evtx_dir-001" not in runner_rows[1]
    assert "event_timeline" not in runner_rows[1]


def test_capability_missing_from_mapping_is_marked() -> None:
    state = _status(
        {
            "evtx_dir-001": {
                "event_summary": {
                    HAYABUSA: _task(capability="event_summary", runner=HAYABUSA, status="completed", record_count=3),
                },
            },
        },
    )

    output = render_case_status(state, _manifest(), _mapping())

    assert f"event_summary {ORPHAN_MARK}" in output
    assert "capability is not in the current config.yaml mapping" in output


def test_failure_section_reports_error_and_retry_command() -> None:
    state = _status(
        {
            "evtx_dir-001": {
                "event_timeline": {
                    HAYABUSA: _task(
                        capability="event_timeline",
                        runner=HAYABUSA,
                        status="failed",
                        error_code="E_TOOL_EXEC_FAILED",
                        error="hayabusa exited with code 2",
                        retryable=True,
                    ),
                },
            },
        },
        warnings=["W_OPERATION_LOG_WRITE_FAILED"],
    )

    output = render_case_status(state, _manifest(), _mapping())

    assert "Failures (1)" in output
    assert "host-01 / evtx_dir-001 / event_timeline / HayabusaRunner" in output
    assert "E_TOOL_EXEC_FAILED  (retryable)" in output
    assert "hayabusa exited with code 2" in output
    assert "reanalyze --case-id IR-VIEW-001 --host-id host-01 --artifact-id evtx_dir-001" in output
    assert "Warnings (1)" in output
    assert "W_OPERATION_LOG_WRITE_FAILED" in output


def test_registered_artifact_without_any_task_is_listed_as_not_analyzed() -> None:
    state = _status(
        {
            "evtx_dir-001": {
                "event_timeline": {
                    HAYABUSA: _task(capability="event_timeline", runner=HAYABUSA, status="completed", record_count=1),
                },
            },
        },
    )

    output = render_case_status(state, _manifest(artifact_ids=("evtx_dir-001", "evtx_dir-002")), _mapping())

    assert "Not analyzed (1)" in output
    assert "host-01 / evtx_dir-002  (evtx_dir)" in output


def test_missing_timestamps_and_counts_render_as_placeholders() -> None:
    pending = TaskResult(
        task_id="host-01-evtx_dir-001-event_timeline-" + HAYABUSA,
        runner=HAYABUSA,
        capability="event_timeline",
        artifact_id="evtx_dir-001",
        host_id="host-01",
        status="pending",
    )
    state = _status({"evtx_dir-001": {"event_timeline": {HAYABUSA: pending}}})

    lines = render_case_status(state, _manifest(), _mapping()).splitlines()
    row = next(line for line in lines if "HayabusaRunner" in line)

    # A task that never ran shows neither a count nor a duration.
    assert row.split()[-1] == "-"
    assert row.split()[-2] == "-"


MULTILINE_TOOL_ERROR = """evtx_dump exited with code 1

Caused by:
  0: broken header
  1: failed to fill buffer"""


def test_multiline_tool_error_is_collapsed_to_one_line() -> None:
    """A tool's stderr dump must not blow up the report; --json keeps the full text."""
    state = _status(
        {
            "evtx_dir-001": {
                "event_timeline": {
                    HAYABUSA: _task(
                        capability="event_timeline",
                        runner=HAYABUSA,
                        status="failed",
                        error_code="E_TOOL_EXEC_FAILED",
                        error=MULTILINE_TOOL_ERROR,
                        retryable=True,
                    ),
                },
            },
        },
    )

    output = render_case_status(state, _manifest(), _mapping())

    assert "evtx_dump exited with code 1" in output
    assert "failed to fill buffer" not in output
    assert "(full message available with --json)" in output


def test_single_line_error_is_shown_without_truncation_notice() -> None:
    state = _status(
        {
            "evtx_dir-001": {
                "event_timeline": {
                    HAYABUSA: _task(
                        capability="event_timeline",
                        runner=HAYABUSA,
                        status="failed",
                        error_code="E_TOOL_EXEC_FAILED",
                        error="hayabusa exited with code 2",
                        retryable=False,
                    ),
                },
            },
        },
    )

    output = render_case_status(state, _manifest(), _mapping())

    assert "hayabusa exited with code 2" in output
    assert "(full message available with --json)" not in output
    assert "(not retryable)" in output
