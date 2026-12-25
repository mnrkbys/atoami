# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Result store helpers for case-level status persistence.

``status.json`` is the serialized form of :class:`CaseStatus`
(docs/design/03-data-model.md 3.5).  Timestamps are held as aware UTC datetimes
and serialized with the trailing ``Z`` the rest of the codebase uses.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_serializer

from atoami.atomic_io import BRIEF_MISSING_WAIT, atomic_write_json, read_text_with_retry, utc_now

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from pathlib import Path


class TaskStatus(StrEnum):
    """Lifecycle state of a single runner task (docs/design/03-data-model.md 3.4)."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    SKIPPED = "skipped"


#: Statuses that close a task; reaching one stamps ``completed_at``.
TERMINAL_STATUSES = frozenset({TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELED, TaskStatus.SKIPPED})

PATH_BASE_CASE_ROOT = "case_root"

#: Raised when ``status.json`` is present but cannot be read back (docs/design/14.2).
E_STATUS_CORRUPT = "E_STORE_STATUS_CORRUPT"

#: Recorded once on the run that quarantined an unparsable ``status.json``.
W_STATUS_CORRUPT = "W_STORE_STATUS_CORRUPT"


class CorruptCaseStatusError(ValueError):
    """``status.json`` exists but does not describe a :class:`CaseStatus`."""


def _dedupe(values: Iterable[str]) -> list[str]:
    """Return the values in first-seen order without duplicates."""
    return list(dict.fromkeys(values))


def build_task_id(host_id: str, artifact_id: str, capability: str, runner: str) -> str:
    """Return the key that joins a status.json entry to its operations_log.sqlite rows.

    Defined once on purpose: status.json and the log are written by separate code
    paths, and a task whose id differs between them cannot be correlated at all
    (docs/design/09-result-store.md). The value is not parsed back -- ids may
    themselves contain hyphens -- so only the two writers agreeing matters.
    """
    return f"{host_id}-{artifact_id}-{capability}-{runner}"


class TaskResult(BaseModel):
    """One runner's outcome for one (host, artifact, capability)."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    runner: str
    capability: str
    artifact_id: str
    host_id: str
    status: TaskStatus
    #: Base the output paths below are relative to.
    path_base: str = PATH_BASE_CASE_ROOT
    started_at: datetime | None = None
    completed_at: datetime | None = None
    raw_output_paths: list[str] = Field(default_factory=list)
    normalized_output_path: str | None = None
    error_code: str | None = None
    error: str | None = None
    retryable: bool | None = None
    warnings: list[str] = Field(default_factory=list)
    tool_version: str | None = None
    record_count: int | None = None

    @field_serializer("started_at", "completed_at")
    def _serialize_timestamp(self, value: datetime | None) -> str | None:
        return None if value is None else value.astimezone(UTC).isoformat().replace("+00:00", "Z")


class CaseStatus(BaseModel):
    """Aggregate state of one case, persisted as ``status.json``."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    status: TaskStatus = TaskStatus.PENDING
    started_at: datetime | None = None
    completed_at: datetime | None = None
    status_counts: dict[str, int] = Field(default_factory=lambda: {str(status): 0 for status in TaskStatus})
    #: Derived: case_warnings + every TaskResult.warnings, de-duplicated.
    warnings: list[str] = Field(default_factory=list)
    #: Warnings that belong to the case rather than to any runner task.
    case_warnings: list[str] = Field(default_factory=list)
    #: host_id -> artifact_id -> capability -> runner -> TaskResult
    results: dict[str, dict[str, dict[str, dict[str, TaskResult]]]] = Field(default_factory=dict)

    @field_serializer("started_at", "completed_at")
    def _serialize_timestamp(self, value: datetime | None) -> str | None:
        return None if value is None else value.astimezone(UTC).isoformat().replace("+00:00", "Z")

    def iter_results(self) -> Iterator[TaskResult]:
        """Yield every stored TaskResult in insertion order."""
        for host in self.results.values():
            for artifact in host.values():
                for capability in artifact.values():
                    yield from capability.values()

    def aggregate_runner_warnings(self) -> list[str]:
        """Collect every runner's warnings from the results tree, de-duplicated in order."""
        return _dedupe(warning for result in self.iter_results() for warning in result.warnings)


def default_case_status(case_id: str) -> CaseStatus:
    """Return the status of a case that has not been run yet."""
    return CaseStatus(case_id=case_id)


def status_json_path(case_dir: Path) -> Path:
    return case_dir / "status.json"


def _read_case_status(path: Path, case_id: str) -> CaseStatus:
    """Parse ``status.json`` and require it to be the status of ``case_id``.

    A file copied or restored from another case parses perfectly and describes a
    different investigation. Accepting it publishes that case's identifier, task
    result tree and warnings as this case's current state, and the next writer then
    updates it in place: correct-looking results correlated to the wrong evidence.
    Identity is therefore checked at the load boundary, where every reader passes
    through (docs/design/09-result-store.md「status.jsonの読み出し規約」).

    Raises :class:`CorruptCaseStatusError` for both failure kinds, so the single
    explicit recovery in ``run_case_schedule`` covers a foreign file as well as an
    unreadable one.
    """
    try:
        state = CaseStatus.model_validate(json.loads(read_text_with_retry(path, missing_waits=BRIEF_MISSING_WAIT)))
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        msg = f"{E_STATUS_CORRUPT}: cannot parse case status: {path}"
        raise CorruptCaseStatusError(msg) from exc
    if state.case_id != case_id:
        msg = f"{E_STATUS_CORRUPT}: case status describes case {state.case_id!r}, not {case_id!r}: {path}"
        raise CorruptCaseStatusError(msg)
    return state


def load_case_status(case_dir: Path, case_id: str) -> CaseStatus:
    """Read ``status.json``, falling back to a fresh status only when it is absent.

    An absent file means the case has not been run; a file that exists but does not
    parse, or does not describe this case, means the recorded results cannot be
    trusted as this case's. Collapsing either into the first silently republished
    something over completed work, so both raise :class:`CorruptCaseStatusError` and
    only the explicit recovery in ``run_case_schedule`` may reset the file
    (docs/design/09-result-store.md).
    """
    path = status_json_path(case_dir)
    # No ``exists()`` first: that one look can fall on a replacement and answer "not run" over recorded results.
    try:
        return _read_case_status(path, case_id)
    except (FileNotFoundError, NotADirectoryError):
        return default_case_status(case_id)


def quarantine_corrupt_case_status(case_dir: Path, case_id: str) -> Path | None:
    """Move a ``status.json`` this case cannot use aside and return where it was kept.

    Returns None when the file is absent or is this case's own readable status, so the
    caller can run this unconditionally at the start of a run. The file is preserved
    rather than deleted: it is the only record of what the interrupted run had written,
    or of which case the misplaced one came from.
    """
    path = status_json_path(case_dir)
    if not path.exists():
        return None
    try:
        _read_case_status(path, case_id)
    except CorruptCaseStatusError:
        stamp = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
        quarantined = path.with_name(f"{path.name}.corrupt-{stamp}")
        path.replace(quarantined)
        return quarantined
    return None


def _save(case_dir: Path, state: CaseStatus) -> CaseStatus:
    atomic_write_json(status_json_path(case_dir), state.model_dump(mode="json"))
    return state


def _derive_case_status(counts: dict[str, int]) -> TaskStatus:
    """Collapse the per-status counts into one case status (docs/design/03-data-model.md 3.5).

    The order is the chapter's fixed precedence, and it reports the most significant
    outcome rather than the work that remains -- which is why ``failed`` outranks
    ``running`` and ``canceled`` outranks ``pending``. Ranking ``pending`` above
    ``canceled`` would describe a case whose last operation was stopped as merely
    queued, and the two are what an operator acts on differently. What remains is
    read off ``status_counts``, which the same recomputation always rebuilds.
    """
    if counts[TaskStatus.FAILED] > 0:
        return TaskStatus.FAILED
    if counts[TaskStatus.RUNNING] > 0:
        return TaskStatus.RUNNING
    if counts[TaskStatus.CANCELED] > 0:
        return TaskStatus.CANCELED
    if counts[TaskStatus.PENDING] > 0:
        return TaskStatus.PENDING
    if counts[TaskStatus.COMPLETED] > 0 or counts[TaskStatus.SKIPPED] > 0:
        return TaskStatus.COMPLETED
    return TaskStatus.PENDING


def _recompute_case_status_fields(state: CaseStatus, *, now: datetime) -> None:
    """Rebuild every derived field from ``results`` plus ``case_warnings``."""
    counts: dict[str, int] = {str(status): 0 for status in TaskStatus}
    for result in state.iter_results():
        counts[result.status] += 1

    state.status_counts = {str(status): count for status, count in counts.items()}
    state.status = _derive_case_status(counts)

    unfinished = counts[TaskStatus.RUNNING] + counts[TaskStatus.PENDING]
    state.completed_at = now if unfinished == 0 and any(counts.values()) else None

    # docs/design/03-data-model.md 3.5: `warnings` is the de-duplicated aggregation of
    # every TaskResult.warnings, plus the case-level warnings that have no owning task.
    # Rebuilding from `results` (rather than appending) is what keeps stale warnings
    # from surviving a re-run: a re-executed runner replaces its own warnings list.
    state.warnings = _dedupe([*state.case_warnings, *state.aggregate_runner_warnings()])


def _resolve_runner(state: CaseStatus, target: tuple[str, str, str, str]) -> TaskResult:
    """Return the TaskResult for ``target``, creating a pending one when it is new."""
    host_id, artifact_id, capability, runner_name = target
    capability_results = state.results.setdefault(host_id, {}).setdefault(artifact_id, {}).setdefault(capability, {})
    existing = capability_results.get(runner_name)
    if existing is not None:
        return existing

    created = TaskResult(
        task_id=build_task_id(host_id, artifact_id, capability, runner_name),
        runner=runner_name,
        capability=capability,
        artifact_id=artifact_id,
        host_id=host_id,
        status=TaskStatus.PENDING,
    )
    capability_results[runner_name] = created
    return created


def _coerce_timestamp(value: object) -> datetime | None:
    """Accept the ISO-8601 strings workers report as well as datetimes."""
    if value is None:
        return None
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def _apply_runner_update_fields(runner: TaskResult, update: Mapping[str, Any], *, now: datetime) -> None:
    """Apply one status update; absent keys are left untouched, explicit None clears."""
    runner.status = TaskStatus(str(update["status"]))

    # docs/design/03-data-model.md 3.4: the timestamps describe the LATEST execution.
    # Entering RUNNING restamps the clock so a re-run does not keep the first run's
    # start time; the worker's measured window then replaces it when the task ends. A SKIPPED
    # or CANCELED task that never entered RUNNING has no measured window, so the instant of the
    # decision is both ends of it (started_at == completed_at below) and nothing of an earlier
    # run is kept. A task canceled while running passes its measured start in ``update``.
    if runner.status in (TaskStatus.RUNNING, TaskStatus.SKIPPED, TaskStatus.CANCELED) or runner.started_at is None:
        runner.started_at = now
    measured_start = _coerce_timestamp(update.get("started_at"))
    if measured_start is not None:
        runner.started_at = measured_start

    if "normalized_output_path" in update:
        value = update["normalized_output_path"]
        runner.normalized_output_path = None if value is None else str(value)

    if "raw_output_paths" in update:
        value = update["raw_output_paths"]
        runner.raw_output_paths = [] if value is None else [str(item) for item in value]

    # Replaced, not appended: warnings describe the runner's latest execution, so a
    # re-run that no longer emits one has to drop it (docs/design/14-quality-and-ops.md).
    # append_runner_warnings() is the additive path used during a run.
    if "warnings" in update:
        value = update["warnings"]
        runner.warnings = [] if value is None else _dedupe([str(item) for item in value])

    if runner.status in TERMINAL_STATUSES:
        measured_end = _coerce_timestamp(update.get("completed_at"))
        runner.completed_at = measured_end if measured_end is not None else now
    else:
        # A re-run in flight must not keep advertising the previous run's end time.
        runner.completed_at = None

    error_code = update.get("error_code")
    runner.error_code = None if error_code is None else str(error_code)
    error = update.get("error")
    runner.error = None if error is None else str(error)

    # Set on failure, cleared otherwise (docs/design/03-data-model.md 3.4).
    retryable = update.get("retryable")
    runner.retryable = None if retryable is None else bool(retryable)

    # Rows this runner's `_source` owns -- not the capability total held by _meta.json.
    record_count = update.get("record_count")
    runner.record_count = None if record_count is None else int(record_count)

    # The tool version that produced the stored rows (docs/design/08-runner-contract.md「外部ツールの版」): set with a
    # completed result, so a task that is running again or ended otherwise does not keep the earlier run's.
    tool_version = update.get("tool_version")
    runner.tool_version = None if tool_version is None else str(tool_version)


def update_runner_status(
    *,
    case_dir: Path,
    case_id: str,
    target: tuple[str, str, str, str],
    update: Mapping[str, Any],
) -> CaseStatus:
    """Record one runner's new status and rewrite the derived case-level fields."""
    state = load_case_status(case_dir, case_id)
    now = utc_now()

    if state.started_at is None:
        state.started_at = now

    runner = _resolve_runner(state, target)
    _apply_runner_update_fields(runner, update, now=now)

    # `state.warnings` is derived, never appended to directly.
    _recompute_case_status_fields(state, now=now)
    return _save(case_dir, state)


def append_case_warnings(*, case_dir: Path, case_id: str, warnings: list[str]) -> CaseStatus:
    """Record warnings that belong to the case rather than to any runner task.

    These survive the terminal-state recompute because they are stored in
    ``case_warnings`` and merged into ``warnings`` from there.
    """
    state = load_case_status(case_dir, case_id)
    state.case_warnings = _dedupe([*state.case_warnings, *warnings])
    state.warnings = _dedupe([*state.case_warnings, *state.aggregate_runner_warnings()])
    return _save(case_dir, state)


def reset_case_warnings(*, case_dir: Path, case_id: str) -> CaseStatus:
    """Drop case-level warnings so a new run does not inherit stale ones.

    Runner warnings are not touched: they live in ``results`` and are replaced when
    the owning runner re-executes.
    """
    state = load_case_status(case_dir, case_id)
    state.case_warnings = []
    state.warnings = state.aggregate_runner_warnings()
    return _save(case_dir, state)


def append_runner_warnings(
    *,
    case_dir: Path,
    case_id: str,
    target: tuple[str, str, str, str],
    warnings: list[str],
) -> CaseStatus:
    """Add warnings to one runner's result and refresh the case-level aggregation."""
    state = load_case_status(case_dir, case_id)
    runner = _resolve_runner(state, target)
    runner.warnings = _dedupe([*runner.warnings, *warnings])
    state.warnings = _dedupe([*state.case_warnings, *state.aggregate_runner_warnings()])
    return _save(case_dir, state)


def replace_runner_warning(
    *,
    case_dir: Path,
    case_id: str,
    target: tuple[str, str, str, str],
    code: str,
    message: str | None,
) -> CaseStatus:
    """Replace one warning code's entry in a runner's result, leaving every other code untouched.

    Unlike :func:`append_runner_warnings` (purely additive), this can also remove: a skipped task never
    transitions through ``running`` (14.2節「``TaskResult.warnings``」の例外), so nothing else clears a
    warning whose truth can revert from one skip to the next (``W_RULES_DIGEST_STALE``, ADR-0130). Every
    existing entry starting with ``f"{code}:"`` is dropped first; ``message`` is then added only if it is
    not ``None``, so a call with ``message=None`` removes the code's entry outright.

    Writes nothing, and returns the unchanged state, when the result would be identical to what is
    already there -- the common case of a Runner this code never applies to. The caller must still call
    this on every in-scope skip regardless of what it currently believes the recorded or current value
    to be: a prior skip's warning can only be told apart from "never had one" by reading what is actually
    stored, which is exactly what this does before deciding whether a write is needed at all.
    """
    state = load_case_status(case_dir, case_id)
    runner = _resolve_runner(state, target)
    kept = [warning for warning in runner.warnings if not warning.startswith(f"{code}:")]
    next_warnings = _dedupe([*kept, message] if message is not None else kept)
    if next_warnings == runner.warnings:
        return state
    runner.warnings = next_warnings
    state.warnings = _dedupe([*state.case_warnings, *state.aggregate_runner_warnings()])
    return _save(case_dir, state)


def remove_host_status(
    *,
    case_dir: Path,
    case_id: str,
    host_id: str,
) -> CaseStatus:
    """Remove every runner result of one host and recalculate status (4.5節)."""
    state = load_case_status(case_dir, case_id)
    state.results.pop(host_id, None)
    _recompute_case_status_fields(state, now=utc_now())
    return _save(case_dir, state)


def remove_runner_status(
    *,
    case_dir: Path,
    case_id: str,
    target: tuple[str, str, str, str],
) -> CaseStatus:
    """Remove one runner's result (``host, artifact, capability, runner``) and recalculate status.

    Used when the runner is no longer configured and its rows were cleaned up (docs/design/08-runner-contract.md
    「Runner構成変更時のクリーンアップ規約」): the result would otherwise keep reporting output that is gone.
    """
    host_id, artifact_id, capability, runner = target
    state = load_case_status(case_dir, case_id)
    capability_results = state.results.get(host_id, {}).get(artifact_id, {}).get(capability)
    if capability_results is None or runner not in capability_results:
        return state
    del capability_results[runner]
    # Prune what the removal left empty, innermost first, so no empty branch lingers in status.json.
    if not capability_results:
        del state.results[host_id][artifact_id][capability]
        if not state.results[host_id][artifact_id]:
            del state.results[host_id][artifact_id]
            if not state.results[host_id]:
                del state.results[host_id]
    _recompute_case_status_fields(state, now=utc_now())
    return _save(case_dir, state)


def remove_artifact_status(
    *,
    case_dir: Path,
    case_id: str,
    host_id: str,
    artifact_id: str,
) -> CaseStatus:
    """Remove all runner results for a specific artifact and recalculate status.

    Used before re-analysis after artifact replacement to prevent stale entries
    from causing double-counting or incorrect state display in status.json.
    """
    state = load_case_status(case_dir, case_id)
    host_results = state.results.get(host_id, {})

    if artifact_id in host_results:
        del host_results[artifact_id]
        if not host_results:
            state.results.pop(host_id, None)

    # Share the single recompute path with update_runner_status so status/counts,
    # completed_at and the derived `warnings` stay consistent; the removed runners'
    # warnings drop out of the aggregation here rather than lingering as stale entries.
    _recompute_case_status_fields(state, now=utc_now())
    return _save(case_dir, state)
