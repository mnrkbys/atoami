# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Human-readable rendering of ``CaseStatus`` for the ``status`` CLI command.

The layout is defined in docs/design/11-entrypoints.md ("status表示仕様"): a case
header, one progress table per host, and the exception sections (failures, not
analyzed, warnings) which are omitted when they would be empty.

Output is deliberately ASCII-only so it survives a cp932 Windows console.
"""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from atoami.core.store import TaskStatus

if TYPE_CHECKING:
    from collections.abc import Sequence

    from atoami.config import CapabilityMappingConfig
    from atoami.core.adhoc_jobs import ActiveJob
    from atoami.core.case import CaseManifest
    from atoami.core.store import CaseStatus, TaskResult

#: Appended to a capability that config.yaml no longer maps to any runner.
ORPHAN_MARK = "(!)"
ORPHAN_LEGEND = f"{ORPHAN_MARK} capability is not in the current config.yaml mapping"

_HEADERS = ("ARTIFACT", "CAPABILITY", "RUNNER", "STATUS", "RECORDS", "TIME")
#: Columns whose values read better flush right (counts and durations).
_RIGHT_ALIGNED = frozenset({4, 5})
_JOB_HEADERS = ("OPERATION ID", "STATE", "HOST", "ARTIFACT", "TOOL", "ACCEPTED", "ELAPSED")
_JOB_RIGHT_ALIGNED = frozenset({6})

_SECONDS_PER_MINUTE = 60
_MINUTES_PER_HOUR = 60

#: External tools report failures as multi-line stderr dumps; the table shows the
#: first line only and points at --json for the rest.
_ERROR_PREVIEW_LIMIT = 160


def _display_width(text: str) -> int:
    """Return the terminal column count of ``text``, counting CJK glyphs as two."""
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)


def _pad(text: str, width: int, *, right: bool = False) -> str:
    filler = " " * max(0, width - _display_width(text))
    return filler + text if right else text + filler


def _format_timestamp(value: datetime | None) -> str:
    return "-" if value is None else value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_duration(start: datetime | None, end: datetime | None) -> str:
    """Return the elapsed time between two stamps, or ``-`` when it is unknown."""
    if start is None or end is None:
        return "-"
    seconds = (end - start).total_seconds()
    if seconds < 0:
        return "-"
    if seconds < _SECONDS_PER_MINUTE:
        return f"{seconds:.1f}s"
    minutes, remainder = divmod(int(seconds), _SECONDS_PER_MINUTE)
    if minutes < _MINUTES_PER_HOUR:
        return f"{minutes}m {remainder:02d}s"
    hours, minutes = divmod(minutes, _MINUTES_PER_HOUR)
    return f"{hours}h {minutes:02d}m"


def _short_runner(fqcn: str) -> str:
    """Return just the class name; the full path belongs to --json output."""
    return fqcn.rsplit(".", maxsplit=1)[-1]


def _format_count(value: int | None) -> str:
    return "-" if value is None else f"{value:,}"


def _render_table(rows: list[list[str]], headers: tuple[str, ...] = _HEADERS, right_aligned: frozenset[int] = _RIGHT_ALIGNED) -> list[str]:
    """Render header + rows as a two-space separated, column-aligned block."""
    grid = [list(headers), *rows]
    widths = [max(_display_width(row[column]) for row in grid) for column in range(len(headers))]
    return ["  " + "  ".join(_pad(cell, widths[column], right=column in right_aligned) for column, cell in enumerate(row)).rstrip() for row in grid]


def _adhoc_job_section(jobs: Sequence[ActiveJob], case_id: str, now: datetime) -> list[str]:
    if not jobs:
        return []
    rows = []
    for job in jobs:
        accepted = datetime.fromisoformat(job.accepted_at)
        rows.append(
            [
                job.operation_id,
                job.state,
                job.host_id or "-",
                job.artifact_id or "-",
                job.tool,
                _format_timestamp(accepted),
                _format_duration(accepted, now),
            ]
        )
    return [
        "",
        f"Active ad-hoc jobs ({len(jobs)})",
        *_render_table(rows, _JOB_HEADERS, _JOB_RIGHT_ALIGNED),
        f"  Stop one with: atoami cancel --case-id {case_id} --operation-id <OPERATION ID>",
    ]


def _host_label(manifest: CaseManifest, host_id: str) -> str:
    """Return ``host_id`` decorated with the hostname and OS when the manifest knows them."""
    for host in manifest.hosts:
        if host.host_id == host_id:
            hostname = host.hostname or host_id
            return f"{host_id}  {hostname} ({host.os})"
    return host_id


def _case_header(status: CaseStatus) -> list[str]:
    counts = "   ".join(f"{name} {count}" for name, count in status.status_counts.items() if count)
    total = sum(status.status_counts.values())
    started = _format_timestamp(status.started_at)
    finished = _format_timestamp(status.completed_at)
    duration = _format_duration(status.started_at, status.completed_at)
    return [
        f"Case   {status.case_id}  [{status.status}]",
        f"Run    {started} -> {finished}  ({duration})",
        f"Tasks  {total} total   {counts or 'none'}",
    ]


def _progress_tables(
    status: CaseStatus,
    manifest: CaseManifest,
    mapping: CapabilityMappingConfig,
) -> tuple[list[str], bool]:
    """Return the per-host progress blocks and whether any orphaned capability was shown."""
    lines: list[str] = []
    has_orphan = False

    for host_id, artifacts in status.results.items():
        rows: list[list[str]] = []
        previous_artifact = ""
        previous_capability = ""

        for artifact_id, capabilities in artifacts.items():
            for capability, runners in capabilities.items():
                orphan = capability not in mapping.capabilities
                has_orphan = has_orphan or orphan
                label = f"{capability} {ORPHAN_MARK}" if orphan else capability

                for runner_fqcn, result in runners.items():
                    rows.append(
                        [
                            "" if artifact_id == previous_artifact else artifact_id,
                            "" if label == previous_capability else label,
                            _short_runner(runner_fqcn),
                            str(result.status),
                            _format_count(result.record_count),
                            _format_duration(result.started_at, result.completed_at),
                        ],
                    )
                    previous_artifact = artifact_id
                    previous_capability = label

        if rows:
            lines.extend(["", _host_label(manifest, host_id), *_render_table(rows)])

    return lines, has_orphan


def _iter_failures(status: CaseStatus) -> list[tuple[str, str, str, str, TaskResult]]:
    return [
        (host_id, artifact_id, capability, runner_fqcn, result)
        for host_id, artifacts in status.results.items()
        for artifact_id, capabilities in artifacts.items()
        for capability, runners in capabilities.items()
        for runner_fqcn, result in runners.items()
        if result.status is TaskStatus.FAILED
    ]


def _error_preview(error: str) -> tuple[str, bool]:
    """Return the error's first line and whether anything was left out."""
    lines = error.strip().splitlines()
    if not lines:
        return "", False
    head = lines[0].strip()
    if len(head) > _ERROR_PREVIEW_LIMIT:
        return head[: _ERROR_PREVIEW_LIMIT - 3] + "...", True
    return head, len(lines) > 1


def _retry_hint(result: TaskResult) -> str:
    if result.retryable is None:
        return ""
    return "  (retryable)" if result.retryable else "  (not retryable)"


def _failure_section(status: CaseStatus) -> list[str]:
    failures = _iter_failures(status)
    if not failures:
        return []

    lines = ["", f"Failures ({len(failures)})"]
    for host_id, artifact_id, capability, runner_fqcn, result in failures:
        lines.append(f"  {host_id} / {artifact_id} / {capability} / {_short_runner(runner_fqcn)}")
        lines.append(f"    {result.error_code or 'unknown error'}{_retry_hint(result)}")
        if result.error:
            preview, truncated = _error_preview(result.error)
            if preview:
                lines.append(f"    {preview}")
            if truncated:
                lines.append("    (full message available with --json)")
        lines.append(
            f"    retry: atoami reanalyze --case-id {status.case_id} --host-id {host_id} --artifact-id {artifact_id}",
        )
    return lines


def _not_analyzed_section(status: CaseStatus, manifest: CaseManifest) -> list[str]:
    """List artifacts registered in case.yaml that carry no task at all.

    This is what separates "never analyzed" from "analyzed and found nothing"
    (docs/design/07-job-scheduler.md).
    """
    missing = [
        (host.host_id, artifact.artifact_id, str(artifact.type))
        for host in manifest.hosts
        for artifact in host.artifacts
        if not status.results.get(host.host_id, {}).get(artifact.artifact_id)
    ]
    if not missing:
        return []

    return [
        "",
        f"Not analyzed ({len(missing)})",
        *(f"  {host_id} / {artifact_id}  ({artifact_type})" for host_id, artifact_id, artifact_type in missing),
    ]


def _warning_section(status: CaseStatus) -> list[str]:
    if not status.warnings:
        return []
    return ["", f"Warnings ({len(status.warnings)})", *(f"  {code}" for code in status.warnings)]


def render_case_status(
    status: CaseStatus,
    manifest: CaseManifest,
    mapping: CapabilityMappingConfig,
    *,
    adhoc_jobs: Sequence[ActiveJob] = (),
    now: datetime | None = None,
) -> str:
    """Render one case's status as the operator-facing report (docs/design/11-entrypoints.md 11.1)."""
    tables, has_orphan = _progress_tables(status, manifest, mapping)
    lines = [
        *_case_header(status),
        *(_adhoc_job_section(adhoc_jobs, status.case_id, now or datetime.now(UTC))),
        *tables,
        *(["", ORPHAN_LEGEND] if has_orphan else []),
        *_failure_section(status),
        *_not_analyzed_section(status, manifest),
        *_warning_section(status),
    ]
    return "\n".join(lines)
