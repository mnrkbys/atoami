# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Synchronous scheduler for CLI case runs."""

from __future__ import annotations

import concurrent.futures
import contextlib
import multiprocessing
import shutil
import sqlite3
import uuid
from contextlib import closing, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.atomic_io import atomic_write_json, utc_now_z
from atoami.config import current_platform
from atoami.core.browser_decryption import BrowserDecryption, build_decryptions, is_decrypting
from atoami.core.case import resolve_artifact_path, verify_artifact_integrity
from atoami.core.child_lifetime import tied_to_this_process
from atoami.core.failure import (
    classify_runner_failure,
    free_space_below_threshold,
    is_disk_full,
    is_out_of_memory,
    is_retryable,
    resource_message,
    runner_failure_class,
    runner_failure_message,
)
from atoami.core.host_values import RegistryArtifactInput, build_host_values, write_host_values
from atoami.core.meta import NORMALIZED_DB_FILENAME, completed_runner_entries, load_meta_json
from atoami.core.operation_control import is_cancel_requested
from atoami.core.operation_log import ACTOR_ORIGIN_CLI, append_operation_entry
from atoami.core.orphan_cleanup import CleanupRequest, cleanup_orphan_sources
from atoami.core.output_links import find_link, require_no_links
from atoami.core.resolver import (
    ResolvedRunTask,
    SkippedRunTask,
    has_supported_artifact_in_mapping,
    has_unextracted_disk_image,
    resolve_case_tasks,
)
from atoami.core.run_lock import case_run_lock, rewrite_write_hosts
from atoami.core.secrets_file import SecretsFile, load_secrets
from atoami.core.store import (
    W_STATUS_CORRUPT,
    append_case_warnings,
    append_runner_warnings,
    build_task_id,
    load_case_status,
    quarantine_corrupt_case_status,
    replace_runner_warning,
    reset_case_warnings,
    status_json_path,
    update_runner_status,
)
from atoami.runners.base import RunContext, RunnerSkipped
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE, runner_accepted_artifact_types, runner_input_refusal
from atoami.runners.regional_format import check_ez_tools_regional_format
from atoami.runners.schema import NormalizedStoreShape, normalized_store_shape
from atoami.runners.tool_exec import DOTNET_REQUIRED_ERROR, DOTNET_TOOL_KEY, is_dotnet_assembly
from atoami.vocabulary import ArtifactType, Capability

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.config import CapabilityMappingConfig, RunnerConfig
    from atoami.core.case import CaseManifest, HostEntry
    from atoami.core.resolver import ResolvedRunTask
    from atoami.core.store import CaseStatus


# Recorded on CaseStatus when a registered disk_image has not been expanded by the
# extract stage. The run still proceeds for the remaining artifacts.
W_ARTIFACT_REQUIRES_EXTRACT = "W_ARTIFACT_REQUIRES_EXTRACT"

# Recorded on a skipped Runner's TaskResult.warnings when its recorded _meta.json rules_digest and the
# current value are both non-null and differ (docs/design/07「rules_digestの食い違い」, ADR-0130). Refreshed on
# every skip of that Runner via replace_runner_warning, never simply appended: it must disappear again once
# the comparison stops being stale.
W_RULES_DIGEST_STALE = "W_RULES_DIGEST_STALE"

#: Task processes are started with "spawn" on every platform. The parent waits for
#: them in threads, and forking a threaded parent -- the default on Linux -- can leave
#: the child holding a lock no surviving thread will release (docs/design/07).
_TASK_MP_CONTEXT = multiprocessing.get_context("spawn")


@dataclass(frozen=True, slots=True)
class TaskGroupKey:
    host_id: str
    artifact_id: str
    capability: str


@dataclass(frozen=True, slots=True)
class WorkerRunRequest:
    case_dir: Path
    task: ResolvedRunTask
    resolved_tool_paths: dict[str, Path]
    export_normalized_json: bool
    force: bool
    capability_mapping: CapabilityMappingConfig
    #: Why the parent could not retire the runner's completion marker; the worker then must not run it.
    start_error: str | None = None
    #: The marker could not be retired because the disk is full, so the task fails as ``E_DISK_FULL`` and the run stops.
    start_error_disk_full: bool = False
    #: This task's host ``_host_values.json`` content; the worker hands the declared groups to the runner.
    host_values: dict[str, Any] | None = None
    #: What this task decrypts with, for a browser task of a run with ``--secrets``; it goes to the worker in memory and nowhere else.
    browser_decryption: BrowserDecryption | None = field(default=None, repr=False)


class RunStop:
    """Whether the run must stop submitting tasks, and why (docs/design/07-job-scheduler.md「状態を書けないときの停止」).

    The run stops when a task ends with ``E_DISK_FULL`` or when the parent cannot write ``status.json`` or
    ``run.lock``. It then waits for the tasks in flight, applies their results, and ends with ``error()``
    instead of an exception from wherever the write failed (ADR-0089 decisions 4 and 5).
    """

    def __init__(self) -> None:
        self.disk_full = False
        #: ``status.json`` could not be written: later results go to ``_meta.json`` only, and nothing is published.
        self.status_unwritable = False
        #: ``run.lock`` could not be rewritten: it keeps the scope published before, which a smaller one never needs to replace.
        self.publish_failed = False
        self._reason: str | None = None

    @property
    def stopped(self) -> bool:
        return self.disk_full or self._reason is not None

    def note_disk_full_task(self) -> None:
        self.disk_full = True
        self._reason = self._reason or "a task ended with E_DISK_FULL"

    def note_state_failure(self, exc: BaseException) -> None:
        """Remember the first failure to write the run's state; a full disk makes the run end as ``E_DISK_FULL``."""
        self.disk_full = self.disk_full or is_disk_full(exc)
        self._reason = self._reason or f"could not write the run's state: {exc}"

    def note_disk_full_if_so(self, exc: BaseException) -> None:
        """Stop when ``exc`` is a full disk; any other failure of an optional write leaves the run going."""
        if is_disk_full(exc):
            self.note_state_failure(exc)

    def error(self) -> RuntimeError:
        code = "E_DISK_FULL" if self.disk_full else "E_STATUS_SYNC_FAILED"
        return RuntimeError(f"{code}: run stopped, {self._reason}")


class WriteScope:
    """The hosts this run may still write, published in ``run.lock`` and shrunk as each host finishes.

    A reader that takes no lock refuses a read only while its stores intersect this scope
    (docs/design/07-job-scheduler.md「書き込みスコープ」), so the point at which a host leaves it is the point
    after which this run writes nothing of that host's: the parent has applied the host's last task, its
    ``_meta.json`` and ``status.json`` included. A failed or canceled task counts the same, because the task
    list is fixed when the run starts and nothing is retried inside it.
    """

    def __init__(self, *, case_dir: Path, operation_id: str, tasks: list[ResolvedRunTask], stop: RunStop | None = None) -> None:
        self._case_dir = case_dir
        self._operation_id = operation_id
        self._stop = stop or RunStop()
        self._remaining: dict[str, int] = {}
        for task in tasks:
            self._remaining[task.host_id] = self._remaining.get(task.host_id, 0) + 1

    def publish(self) -> None:
        """Write the current scope into the lock; a lock that is no longer ours is left alone.

        A failed write stops the run and leaves the lock with the scope published before. That one is never
        narrower than what the run may still write, because the run submits nothing more; once it has failed,
        or ``status.json`` cannot be written, the scope is not republished (ADR-0089 decision 5).
        """
        if self._stop.publish_failed or self._stop.status_unwritable:
            return
        hosts = sorted(host for host, count in self._remaining.items() if count > 0)
        try:
            rewrite_write_hosts(case_dir=self._case_dir, operation_id=self._operation_id, write_hosts=hosts)
        except (OSError, sqlite3.Error) as exc:
            self._stop.publish_failed = True
            self._stop.note_state_failure(exc)

    def task_finished(self, host_id: str) -> None:
        self._remaining[host_id] -= 1
        if self._remaining[host_id] == 0:
            self.publish()


@dataclass(frozen=True, slots=True)
class RunSettings:
    """Run-wide parameters shared by every task of one ``run_case_schedule`` call."""

    case_id: str
    case_dir: Path
    resolved_tool_paths: dict[str, Path]
    export_normalized_json: bool
    force: bool
    actor_username: str
    actor_origin: str
    operation_id: str
    capability_mapping: CapabilityMappingConfig
    #: The secrets file of this run as validated when the run started (``--secrets``); it lives in memory only and is not printed.
    secrets: SecretsFile | None = field(default=None, repr=False)
    #: ``runner_name -> external tool version`` read once at the start of the run for each runner class that has a task
    #: to execute; ``None`` where the tool's version could not be read (docs/design/08-runner-contract.md「外部ツールの版」).
    tool_versions: dict[str, str | None] = field(default_factory=dict)
    #: What each browser artifact of the run decrypts with, by ``(host_id, artifact_id)``; empty without ``--secrets``. Not printed.
    decryptions: dict[tuple[str, str], BrowserDecryption] = field(default_factory=dict, repr=False)
    #: Shrinks the lock's published write scope as hosts finish; ``None`` before the run has decided its tasks.
    write_scope: WriteScope | None = None
    #: The tasks this operation has recorded an outcome for, so a later cancellation does not overwrite it.
    finished_tasks: set[tuple[str, str, str, str]] = field(default_factory=set)
    #: The ``_host_values.json`` content rebuilt for each host of this scope, keyed by host id.
    host_values: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Set once a task ends with ``E_DISK_FULL`` or the run's state cannot be written; the loops then submit nothing more.
    stop: RunStop = field(default_factory=RunStop)

    def write_status(self, write: Callable[..., object], /, **kwargs: Any) -> Any:  # noqa: ANN401 -- the result type is the callee's
        """Call a function that writes ``status.json``, turning a failed write into a stop of the run.

        Once one write has failed the file is left alone: the result is ``None`` and the task outcomes go to
        ``_meta.json`` only (docs/design/07-job-scheduler.md「状態を書けないときの停止」).
        """
        if self.stop.status_unwritable:
            return None
        try:
            return write(**kwargs)
        except (OSError, sqlite3.Error) as exc:
            self.stop.status_unwritable = True
            self.stop.note_state_failure(exc)
            return None

    def task_finished(self, task: ResolvedRunTask) -> None:
        """Count a task as terminal, after its ``_meta.json`` and ``status.json`` are written (step 6)."""
        self.finished_tasks.add(self.task_target(task))
        if self.write_scope is not None:
            self.write_scope.task_finished(task.host_id)

    @staticmethod
    def task_target(task: ResolvedRunTask | SkippedRunTask) -> tuple[str, str, str, str]:
        """The key identifying this task's entry in ``status.json`` (docs/design/09)."""
        return (task.host_id, task.artifact_id, task.capability, task.runner_name)

    def update_task_status(self, task: ResolvedRunTask | SkippedRunTask, update: dict[str, object]) -> None:
        """Apply one task's status fields."""
        self.write_status(update_runner_status, case_dir=self.case_dir, case_id=self.case_id, target=self.task_target(task), update=update)

    def record_task_event(  # noqa: PLR0913 -- the optional fields are the log columns a task event may carry
        self,
        task: ResolvedRunTask | SkippedRunTask,
        *,
        event_type: str,
        result_status: str,
        error_code: str | None = None,
        retryable: bool | None = None,
        message: str | None = None,
        details: dict[str, object] | None = None,
        warn_at_case: bool = False,
    ) -> None:
        """Log an event about one task, filling in who ran it and which task it was.

        ``warn_at_case`` is for an event recorded before the task starts: starting the task clears its own
        warnings, so a failed append would vanish with them and has to be kept with the case instead.
        """
        warning = append_operation_entry(
            case_dir=self.case_dir,
            case_id=self.case_id,
            event_type=event_type,
            result_status=result_status,
            actor_username=self.actor_username,
            actor_origin=self.actor_origin,
            operation_id=self.operation_id,
            host_id=task.host_id,
            artifact_id=task.artifact_id,
            capability=task.capability,
            runner=task.runner_name,
            task_id=_task_id(task),
            error_code=error_code,
            retryable=retryable,
            message=message,
            details=details,
        )
        if warning is not None:
            # The log is best-effort, so a failed append has to reach status.json:
            # dropping it would hide that the audit trail is incomplete (docs/design/03).
            if warn_at_case:
                self.write_status(append_case_warnings, case_dir=self.case_dir, case_id=self.case_id, warnings=[warning])
            else:
                self.write_status(
                    append_runner_warnings, case_dir=self.case_dir, case_id=self.case_id, target=self.task_target(task), warnings=[warning]
                )

    def record_case_event(
        self,
        *,
        event_type: str,
        result_status: str,
        message: str | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        """Log an event about the run as a whole rather than about one task.

        A failed append is kept with the case warnings; if that write fails too, the run stops
        (``write_status``), which ``record_case_operation`` would swallow.
        """
        warning = append_operation_entry(
            case_dir=self.case_dir,
            case_id=self.case_id,
            event_type=event_type,
            result_status=result_status,
            actor_username=self.actor_username,
            actor_origin=self.actor_origin,
            operation_id=self.operation_id,
            message=message,
            details=details,
        )
        if warning is not None:
            self.write_status(append_case_warnings, case_dir=self.case_dir, case_id=self.case_id, warnings=[warning])


@dataclass(frozen=True, slots=True)
class WorkerRunResult:
    """One task's outcome, as the worker process reports it back.

    Everything after ``status`` defaults to "nothing to report", so each construction
    states only the fields its own outcome actually carries.
    """

    task: ResolvedRunTask
    status: str
    normalized_path: str | None = None
    normalized_output_path: str | None = None
    raw_output_paths: list[str] = field(default_factory=list)
    raw_output_meta_paths: list[str] = field(default_factory=list)
    error_code: str | None = None
    error: str | None = None
    retryable: bool | None = None
    cleanup_notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    started_at: str | None = None
    completed_at: str | None = None
    record_count: int | None = None
    #: Observed by the worker immediately before invoking the Runner (docs/design/08「外部ルールのダイジェスト」,
    #: ADR-0130); ``None`` for a Runner that declares no external rules, or one whose current value could not
    #: be determined. Recorded into ``_meta.json.runners[].rules_digest`` only for a ``completed`` result.
    rules_digest: str | None = None
    #: The raw outputs of a run that failed after it committed rows pointing at them (``RunContext.raw_output_paths``), relative to the
    #: Capability directory; ``None`` when the run committed nothing. ``_meta.json`` must name them, as a cleanup deletes what it names.
    committed_raw_paths: list[str] | None = None


def get_required_tools_for_runners(runner_names: set[str]) -> dict[str, str]:
    """Return required tool key -> missing-tool error for known runner identifiers."""
    required_tools: dict[str, str] = {}
    for runner_name in runner_names:
        dispatch = RUNNER_DISPATCH_TABLE.get(runner_name)
        if dispatch is None:
            continue
        if dispatch.required_tool_key is None:
            continue
        required_tools.setdefault(dispatch.required_tool_key, dispatch.missing_tool_error)
    return required_tools


def _to_case_relative(path: Path, case_dir: Path) -> str:
    try:
        return path.relative_to(case_dir).as_posix()
    except ValueError:
        return path.as_posix()


def _meta_json_path(context: RunContext) -> Path:
    return context.output_dir / context.capability / "_meta.json"


def _completed_runner_entry(meta: dict[str, object], runner_name: str) -> dict[str, object] | None:
    """Return ``runner_name``'s completed ``runners[]`` element, or None when it has none."""
    return next((entry for entry in completed_runner_entries(meta) if entry.get("runner") == runner_name), None)


def _completed_status_from_meta(
    meta: dict[str, object],
    entry: dict[str, object],
    *,
    capability_dir: Path,
    case_dir: Path,
) -> dict[str, object]:
    """Rebuild the status.json fields of a runner ``_meta.json`` already records as done.

    ``_meta.json`` holds capability-relative paths (``path_base=capability_dir``) while
    ``status.json`` holds case-relative ones, so the two output lists are rewritten
    rather than copied (docs/design/09-result-store.md, the _meta.json schema section).
    """
    raw_relative = entry.get("raw_output_paths")
    raw_output_paths = [str(item) for item in raw_relative] if isinstance(raw_relative, list) else []
    normalized = meta.get("normalized_output_path")
    record_count = meta.get("record_count")
    # `_meta.json.record_count` counts the whole capability, so it is this runner's own
    # count only when no other runner contributed rows to the same normalized.sqlite.
    # TaskResult.record_count is per runner, and a wrong number is worse than none.
    only_completed_runner = len(completed_runner_entries(meta)) == 1
    return {
        "status": "completed",
        "normalized_output_path": _to_case_relative(capability_dir / normalized, case_dir) if isinstance(normalized, str) else None,
        "raw_output_paths": [_to_case_relative(capability_dir / relative, case_dir) for relative in raw_output_paths],
        "started_at": entry.get("started_at"),
        "completed_at": entry.get("completed_at"),
        "record_count": record_count if only_completed_runner and isinstance(record_count, int) else None,
        # The version that made the stored rows, copied from the marker rather than read again for this run.
        "tool_version": entry.get("tool_version") if isinstance(entry.get("tool_version"), str) else None,
    }


def _contained_output(capability_dir: Path, relative: object) -> Path | None:
    """Return the path ``relative`` names under ``capability_dir``, or None when it leaves it.

    ``_meta.json`` is a file on disk like any other: whatever wrote it last is what the
    skip decision is read from, so a path out of it is resolved and re-checked here
    rather than joined and used.
    """
    if not isinstance(relative, str) or not relative:
        return None
    candidate = capability_dir / relative
    try:
        candidate.resolve().relative_to(capability_dir.resolve())
    except (ValueError, OSError):
        return None
    return candidate


def _names_the_capability_store(capability_dir: Path, relative: object) -> bool:
    """Return whether ``relative`` is exactly this capability's own ``normalized.sqlite``.

    Full equality against the one canonical path, not a check on the file name: a
    ``sub/normalized.sqlite`` is a different file that merely shares a name, and the
    verification below would then be reading a store no runner of this capability
    writes (docs/design/09-result-store.md「_meta.jsonスキーマ」).
    """
    candidate = _contained_output(capability_dir, relative)
    if candidate is None:
        return False
    try:
        return candidate.resolve() == (capability_dir / NORMALIZED_DB_FILENAME).resolve()
    except OSError:
        return False


def _usable_count(value: object) -> int | None:
    """Return a recorded row count, or None when it is not one that can be compared."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return None
    return value


def _marker_describes_another_task(
    meta: dict[str, object],
    *,
    case_id: str,
    host_id: str,
    artifact_id: str,
    capability: str,
) -> str | None:
    """Return which field names another task, or None when the marker is about this one.

    ``_meta.json`` records the coordinates of the task that wrote it precisely so a file
    found under a capability directory can be told apart from one that merely sits
    there. A store restored from a partial backup, recovered by hand, or copied to the
    wrong place carries its own marker, and the two agree with each other while
    describing a different host or artifact entirely -- so every check downstream of
    here would pass on evidence that belongs to someone else
    (docs/design/09-result-store.md「\\_meta.jsonスキーマ」).
    """
    for name, expected in (("case_id", case_id), ("host_id", host_id), ("artifact_id", artifact_id), ("capability", capability)):
        if meta.get(name) != expected:
            return f"_meta.json describes {name} {meta.get(name)!r}, not {expected!r}"
    return None


def _unverifiable_completion(  # noqa: PLR0913 -- the task's own coordinates are what the marker is checked against
    entry: dict[str, object],
    meta: dict[str, object],
    *,
    capability_dir: Path,
    case_id: str,
    host_id: str,
    artifact_id: str,
    capability: str,
    runner_name: str,
) -> str | None:
    """Return why a completed ``_meta.json`` entry cannot stand, or None when it can.

    A completion marker is a claim about files, and the skip it drives asserts that
    those files hold this runner's results. When they are gone or unreadable -- manual
    recovery, disk failure, an interrupted case move, antivirus quarantine, a partial
    backup restore -- the run must not convert that loss into a successful task
    (docs/design/07-job-scheduler.md「障害時の扱い」).

    Two counts, because the store is shared and the verification is not. Several
    runners of one capability write into one ``normalized.sqlite``, so the capability
    total is not evidence about any single runner: the first runner re-run for a total
    mismatch republishes the post-loss total as the new marker, and a later runner whose
    rows are the ones missing then agrees with it. Each entry therefore also records
    what its own ``_source`` owns, and that is what its own skip is decided on.

    Row ownership is still not required. A runner that parsed an artifact holding
    nothing it models completes with zero rows, so an empty ``_source`` is a real result
    rather than a missing one; what the marker has to agree with is the count it was
    written with, and zero rows are expressed by a marker that says zero.

    Counting is not identifying, either. Every check here is about shape and quantity,
    and another artifact's store of the same capability has the same shape and, for a
    capability with a fixed row count per artifact, the same quantity. So the marker is
    matched against this task's coordinates before the store is trusted, and the rows
    the runner owns are checked to carry this host and artifact rather than merely to
    exist in the right number.
    """
    # ``Capability`` is a StrEnum, so it compares equal to the string _meta.json holds
    # but renders as the member in a message. The reconcile entry names the capability.
    capability = str(capability)
    normalized = capability_dir / NORMALIZED_DB_FILENAME
    if not _names_the_capability_store(capability_dir, meta.get("normalized_output_path")):
        return f"normalized_output_path does not name this capability's {NORMALIZED_DB_FILENAME}: {meta.get('normalized_output_path')!r}"
    if not normalized.is_file():
        return f"normalized output is missing: {_relative_or_name(normalized, capability_dir)}"
    # Before the store is read at all: the layout it is checked against is chosen by
    # the marker's capability, and everything after this trusts the marker to be about
    # this task.
    another_task = _marker_describes_another_task(meta, case_id=case_id, host_id=host_id, artifact_id=artifact_id, capability=capability)
    if another_task is not None:
        return another_task
    record_count = _usable_count(meta.get("record_count"))
    if record_count is None:
        # Nothing to verify the stored rows against. The marker is the only record that
        # this runner finished, so one that cannot be checked is not one to skip on.
        return f"_meta.json records no usable record_count for the completed runner: {meta.get('record_count')!r}"
    unusable = _unusable_normalized_store(
        normalized,
        shape=normalized_store_shape(capability),
        capability=capability,
        record_count=record_count,
        source=runner_name,
        source_record_count=_usable_count(entry.get("record_count")),
        source_parent_record_count=_usable_count(entry.get("parent_record_count")),
        provenance=(host_id, artifact_id),
    )
    if unusable is not None:
        return unusable

    return _missing_raw_output(entry, capability_dir=capability_dir)


def _missing_raw_output(entry: dict[str, object], *, capability_dir: Path) -> str | None:
    """Return why the entry's raw outputs cannot stand, or None when every one is there."""
    declared = entry.get("raw_output_paths")
    for relative in declared if isinstance(declared, list) else []:
        raw_path = _contained_output(capability_dir, relative)
        if raw_path is None:
            return f"raw output path leaves the capability directory: {relative!r}"
        if not raw_path.exists():
            return f"raw output is missing: {relative}"
    return None


def _relative_or_name(path: Path, capability_dir: Path) -> str:
    """Render an output path the way ``_meta.json`` records it, for a reconcile message."""
    try:
        return path.relative_to(capability_dir).as_posix()
    except ValueError:
        return path.name


def _wrong_store_shape(conn: sqlite3.Connection, *, shape: NormalizedStoreShape | None, capability: str) -> str | None:
    """Return why the store is not this capability's own layout, or None when it is.

    Every table the layout declares, not only ``records``. A pattern-B capability keeps
    the record's own fields in the runner-owned parent table, so a store that lost that
    table still has a ``records`` table of the right shape holding the right number of
    event rows -- each one referring to a row that is no longer there
    (docs/design/10-normalized-schema.md「パターンB」).
    """
    if shape is None:
        # Nothing declares what this store should look like, so the only thing that can
        # be said is whether it can be read as one at all.
        readable = {str(row[1]) for row in conn.execute("PRAGMA table_info(records)").fetchall()}
        return None if readable else f"normalized output cannot be read as a result store: {NORMALIZED_DB_FILENAME}"
    for table, expected in shape.tables.items():
        columns = {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}
        if not columns:
            return f"normalized output has no {table!r} table, which {capability!r} declares"
        missing = sorted(expected - columns)
        if missing:
            return f"normalized output is missing the columns {capability!r} declares on {table!r}: {', '.join(missing)}"
    return None


def _unusable_normalized_store(  # noqa: PLR0913 -- the marker's claims are separate inputs, and each is compared on its own
    normalized_path: Path,
    *,
    shape: NormalizedStoreShape | None,
    capability: str,
    record_count: int,
    source: str,
    source_record_count: int | None,
    source_parent_record_count: int | None,
    provenance: tuple[str, str],
) -> str | None:
    """Return why the store cannot back a completion marker, or None when it can.

    Six questions, because a completion marker asserts all six and the file can fail
    any one of them on its own: the pages are readable (``PRAGMA quick_check``), every
    table the capability declares is present with its columns, the store still holds as
    many rows as the capability marker was written with, this runner's own ``_source``
    still holds as many as its own entry was, a pattern-B layout still holds as many
    parent rows as that entry was written with, and those rows name the host and
    artifact the task is running against. A table named ``records`` and a first readable
    page are not evidence that the evidence is there, and the right number of rows is
    not evidence that they are the right rows
    (docs/design/07-job-scheduler.md「障害時の扱い」).

    Read-only because this runs in the parent process before any writer starts, and
    opening a missing or damaged file read-write would create or migrate it; ``closing``
    because a handle left on Windows is what artifact replacement and case deletion
    then have to retry past (see :func:`_record_count`).
    """
    if shape is not None and source_record_count is None:
        # The layout is known, so the entry could have carried its own count and the
        # skip would rest on the shared total alone without it.
        return f"the completed entry for {source} records no usable count of its own rows"
    if shape is not None and shape.count_source_parent_sql is not None and source_parent_record_count is None:
        # Pattern B: without this count, nothing checks the table the records live in.
        return f"the completed entry for {source} records no usable count of its own parent rows"
    try:
        with closing(sqlite3.connect(f"file:{normalized_path.as_posix()}?mode=ro", uri=True)) as conn:
            integrity = conn.execute("PRAGMA quick_check").fetchone()
            if integrity is None or str(integrity[0]).lower() != "ok":
                detail = "no result" if integrity is None else str(integrity[0])
                return f"normalized output fails its integrity check: {NORMALIZED_DB_FILENAME}: {detail}"
            wrong_shape = _wrong_store_shape(conn, shape=shape, capability=capability)
            if wrong_shape is not None:
                return wrong_shape
            stored = int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])
            owned = None if shape is None else int(conn.execute(shape.count_source_sql, (source,)).fetchone()[0])
            parent_sql = None if shape is None else shape.count_source_parent_sql
            owned_parents = None if parent_sql is None else int(conn.execute(parent_sql, (source,)).fetchone()[0])
            foreign = None if shape is None else int(conn.execute(shape.count_foreign_provenance_sql, (source, *provenance)).fetchone()[0])
    except (sqlite3.Error, OSError) as exc:
        return f"normalized output cannot be read as a result store: {NORMALIZED_DB_FILENAME}: {exc}"
    return _store_disagreement(
        stored=stored,
        record_count=record_count,
        owned=owned,
        source=source,
        source_record_count=source_record_count,
        owned_parents=owned_parents,
        source_parent_record_count=source_parent_record_count,
        foreign=foreign,
        provenance=provenance,
    )


def _store_disagreement(  # noqa: PLR0913 -- one parameter per claim the marker makes about the store
    *,
    stored: int,
    record_count: int,
    owned: int | None,
    source: str,
    source_record_count: int | None,
    owned_parents: int | None,
    source_parent_record_count: int | None,
    foreign: int | None,
    provenance: tuple[str, str],
) -> str | None:
    """Return which of the marker's claims the store contradicts, or None when none.

    This runner's own rows are reported before the capability total. Both counts move
    together when a whole capability is lost, and "the rows this runner wrote are gone"
    is the more specific of the two answers. A pattern-B layout is asked about its
    parent rows separately, because that count moves independently of the event count:
    a parent row carrying no timestamp event contributes nothing to ``records``, so
    losing it leaves every count derived from ``records`` unchanged. Provenance is
    reported last because it only arises once the counts agree: a store holding the
    right number of the wrong rows.
    """
    if owned is not None and owned != source_record_count:
        return f"normalized output holds {owned} rows for {source} but its completed entry records {source_record_count}"
    if owned_parents is not None and owned_parents != source_parent_record_count:
        return f"normalized output holds {owned_parents} parent rows for {source} but its completed entry records {source_parent_record_count}"
    if stored != record_count:
        return f"normalized output holds {stored} rows but _meta.json records {record_count}"
    if foreign:
        host_id, artifact_id = provenance
        return f"normalized output holds {foreign} rows for {source} that do not name host {host_id!r} artifact {artifact_id!r}"
    return None


def _record_count(normalized_path: Path) -> int:
    # closing(), not `with sqlite3.connect(...)`: the connection context manager
    # commits but never closes, so the parent process would hold a handle on every
    # normalized.sqlite it has counted.  On Windows that handle is what artifact
    # replacement (4.4節) and case deletion (4.7節) then have to retry past.
    with closing(sqlite3.connect(normalized_path)) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])


def _source_record_count(normalized_path: Path, *, shape: NormalizedStoreShape | None, source: str) -> int | None:
    """Rows one runner's ``_source`` owns, or None when the layout is not declared.

    Counted here rather than taken from ``TaskResult.record_count``: the runner reports
    what its merge stored, which is the same number only while nothing else has touched
    the store since. The marker is compared against the store, so both sides of the
    comparison are read from the store (see :func:`_unverifiable_completion`).
    """
    if shape is None:
        return None
    return _count_for_source(normalized_path, shape.count_source_sql, source)


def _source_parent_record_count(normalized_path: Path, *, shape: NormalizedStoreShape | None, source: str) -> int | None:
    """Parent rows one runner's ``_source`` owns, or None outside a pattern-B layout.

    A second quantity rather than a refinement of the one above. Pattern B keeps the
    record itself in the runner-owned parent table and only its timestamp events in
    ``records``, and a record with no events still writes a parent row. Every count
    taken from ``records`` -- this runner's own and the capability total alike -- is
    therefore blind to the loss of such a row (docs/design/09-result-store.md
    「_meta.jsonスキーマ」).
    """
    if shape is None or shape.count_source_parent_sql is None:
        return None
    return _count_for_source(normalized_path, shape.count_source_parent_sql, source)


def _count_for_source(normalized_path: Path, count_sql: str, source: str) -> int:
    """Run one of the layout's COUNT statements for ``source``."""
    with closing(sqlite3.connect(normalized_path)) as conn:
        return int(conn.execute(count_sql, (source,)).fetchone()[0])


def _write_meta_for_completed_runner(  # noqa: PLR0913
    *,
    case_id: str,
    task: ResolvedRunTask,
    context: RunContext,
    runner_name: str,
    normalized_path: Path,
    raw_output_paths: list[str],
    started_at: str | None,
    completed_at: str | None,
    host_value_digests: dict[str, str] | None = None,
    rules_digest: str | None = None,
    tool_version: str | None = None,
) -> None:
    now = utc_now_z()
    meta_path = _meta_json_path(context)
    meta = load_meta_json(meta_path)
    shape = normalized_store_shape(context.capability)

    runners = meta.get("runners")
    runner_entries = runners if isinstance(runners, list) else []
    filtered_runners = [item for item in runner_entries if isinstance(item, dict) and item.get("runner") != runner_name]
    filtered_runners.append(
        {
            "runner": runner_name,
            "status": "completed",
            "runner_version": RUNNER_DISPATCH_TABLE[runner_name].runner_class.runner_version,
            # Observed by the worker immediately before it invoked the Runner, not recomputed here
            # (docs/design/08「外部ルールのダイジェスト」). A mismatch against the current value does not
            # by itself cause a rerun, unlike runner_version and host_value_digests (docs/design/07「rules_digestの食い違い」).
            "rules_digest": rules_digest,
            # The external tool's version when this run started, null for a runner without a tool or one whose version could not be
            # read. Recorded only: a different version does not make the completion stale (docs/design/08「外部ツールの版」, ADR-0165).
            "tool_version": tool_version,
            # The digests of the groups handed to the runner, {} when it declared none.
            # A completion whose digests differ is not skipped (docs/design/07「差分実行」).
            "host_value_digests": dict(host_value_digests or {}),
            # The page file mapping handed to the runner, null when the artifact sets none. A completion
            # made under another mapping read other swap layers and is not skipped (docs/design/07「差分実行」).
            "swap_files": context.swap_files or None,
            # Measured around the runner execution itself; fall back to the meta write
            # time only when a caller could not observe the execution window.
            "started_at": started_at or now,
            "completed_at": completed_at or now,
            "raw_output_paths": raw_output_paths,
            # What this runner's own `_source` holds, next to the capability total
            # below. The total moves whenever any runner of the capability writes, so
            # it cannot say whether *this* runner's rows are still there.
            "record_count": _source_record_count(normalized_path, shape=shape, source=runner_name),
            # Pattern B only, and null elsewhere: the rows in the runner-owned parent
            # table. A record whose event list is empty is a parent row and nothing
            # else, so the count above cannot speak for it.
            "parent_record_count": _source_parent_record_count(normalized_path, shape=shape, source=runner_name),
        },
    )

    next_meta: dict[str, object] = {
        "case_id": case_id,
        "host_id": task.host_id,
        "artifact_id": task.artifact_id,
        "capability": context.capability,
        "path_base": "capability_dir",
        "updated_at": now,
        "runners": filtered_runners,
        "normalized_output_path": NORMALIZED_DB_FILENAME,
        "record_count": _record_count(normalized_path),
    }
    atomic_write_json(meta_path, next_meta)


def _mark_runner_unfinished_in_meta(
    *, case_id: str, task: ResolvedRunTask, context: RunContext, status: str, committed_raw_paths: list[str] | None = None
) -> None:
    """Record that ``task``'s runner started and has not completed, retiring any earlier completion marker.

    The run removes the runner's raw outputs before it starts, so an earlier ``completed`` marker no longer
    describes what is on disk. Left in place, the next differential run would skip the runner and fix the
    partial output as its result. A runner with no entry gets one, and a case with no ``_meta.json`` gets the
    skeleton the entry sits in: a reader of the case learns from it that the runner was run and did not
    complete, which a missing file cannot say (docs/design/07-job-scheduler.md「部分出力の扱い」).
    An existing entry keeps the figures of the completion whose rows are still in the store.
    """
    meta_path = _meta_json_path(context)
    now = utc_now_z()
    meta = load_meta_json(meta_path)
    runners = meta.get("runners")
    runner_entries = runners if isinstance(runners, list) else []
    entries = [entry for entry in runner_entries if isinstance(entry, dict) and entry.get("runner") == task.runner_name]
    if entries:
        for entry in entries:
            entry["status"] = status
            if committed_raw_paths is not None:
                entry["raw_output_paths"] = list(committed_raw_paths)
    else:
        runner_entries = [
            *runner_entries,
            {
                "runner": task.runner_name,
                "status": status,
                "started_at": now,
                "completed_at": None,
                "raw_output_paths": list(committed_raw_paths or []),
                "record_count": None,
                "parent_record_count": None,
            },
        ]
    next_meta: dict[str, object] = {
        # The coordinates and the store pointer of a meta written by an earlier completion stay as they are;
        # the skeleton has no store yet, so it has no pointer and no count.
        "case_id": case_id,
        "host_id": task.host_id,
        "artifact_id": task.artifact_id,
        "capability": context.capability,
        "path_base": "capability_dir",
        "normalized_output_path": None,
        "record_count": None,
        **meta,
        "updated_at": now,
        "runners": runner_entries,
    }
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(meta_path, next_meta)


def _cleanup_runner_outputs_before_execution(
    *,
    context: RunContext,
    raw_output_paths: list[str],
) -> dict[str, list[str]]:
    capability_dir = context.output_dir / context.capability
    capability_dir.mkdir(parents=True, exist_ok=True)

    removed_raw_paths: list[str] = []
    for relative in raw_output_paths:
        raw_path = capability_dir / relative
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        if raw_path.exists():
            if raw_path.is_dir():
                shutil.rmtree(raw_path)
            else:
                raw_path.unlink()
            removed_raw_paths.append(relative)

    return {"raw": removed_raw_paths}


def _task_id(task: ResolvedRunTask | SkippedRunTask) -> str:
    return build_task_id(task.host_id, task.artifact_id, task.capability, task.runner_name)


def _task_group_key(task: ResolvedRunTask) -> TaskGroupKey:
    return TaskGroupKey(host_id=task.host_id, artifact_id=task.artifact_id, capability=task.capability)


def _resolve_runner_config(
    capability_mapping: CapabilityMappingConfig,
    task: ResolvedRunTask,
) -> RunnerConfig | None:
    """Return the config.yaml entry driving this task, so the runner can read its options."""
    capability_config = capability_mapping.capabilities.get(Capability(task.capability))
    if capability_config is None:
        return None
    for runner in capability_config.runners:
        if runner.runner_name == task.runner_name:
            return runner
    return None


def _declared_host_value_groups(task: ResolvedRunTask) -> tuple[str, ...]:
    """The host value groups ``task``'s runner declared (docs/design/08-runner-contract.md「ホスト共通の値」)."""
    return RUNNER_DISPATCH_TABLE[task.runner_name].runner_class.host_value_groups


def _build_context(  # noqa: PLR0913
    *,
    case_dir: Path,
    task: ResolvedRunTask,
    export_normalized_json: bool,
    capability_mapping: CapabilityMappingConfig | None = None,
    dotnet_path: Path | None = None,
    memprocfs_path: Path | None = None,
    tesseract_path: Path | None = None,
    tessdata_path: Path | None = None,
    host_values: dict[str, Any] | None = None,
    browser_decryption: BrowserDecryption | None = None,
) -> RunContext:
    declared = _declared_host_value_groups(task)
    file_groups = (host_values or {}).get("groups", {})
    # The file keeps the provenance of every value; ch.8「ホスト共通の値」gives the runner the bare shape:
    # entries as key -> value, and conflicts as just the keys excluded for disagreeing sources.
    runner_host_values = {
        name: {
            "entries": {key: entry["value"] for key, entry in file_groups[name]["entries"].items()},
            "conflicts": set(file_groups[name]["conflicts"]),
        }
        for name in declared
        if name in file_groups
    }
    return RunContext(
        host_id=task.host_id,
        artifact_id=task.artifact_id,
        artifact_type=task.artifact_type,
        capability=task.capability,
        output_dir=case_dir / task.host_id / task.artifact_id,
        export_normalized_json=export_normalized_json,
        runner_config=_resolve_runner_config(capability_mapping, task) if capability_mapping is not None else None,
        partition=task.partition,
        host_os=task.host_os,
        swap_files=task.swap_files,
        dotnet_path=dotnet_path,
        memprocfs_path=memprocfs_path,
        tesseract_path=tesseract_path,
        tessdata_path=tessdata_path,
        host_values=runner_host_values,
        browser_decryption=browser_decryption,
    )


def _warn_about_unextracted_disk_image(*, case_dir: Path, case_id: str, case_manifest: CaseManifest) -> None:
    """Record a case-level warning for a disk_image the extract stage has not expanded.

    Such a disk image produces no tasks. When other artifacts are runnable the run
    proceeds normally, so without this the disk image would be silently ignored.

    Must be called *after* task execution: ``_recompute_case_status_fields`` clears
    case-level warnings once the case reaches a terminal state, so an earlier append
    would be discarded.
    """
    if has_unextracted_disk_image(case_manifest):
        append_case_warnings(case_dir=case_dir, case_id=case_id, warnings=[W_ARTIFACT_REQUIRES_EXTRACT])


def _validate_run_inputs(
    *, tasks: list[ResolvedRunTask], resolved_tool_paths: dict[str, Path], secrets_path: Path | None, case_manifest: CaseManifest, case_dir: Path
) -> SecretsFile | None:
    """Refuse the run, before anything starts, for a task whose tool is missing or a secrets file that cannot be used.

    The secrets file is read here once and the validated content is what the run keeps, so that what was checked is what is used.
    Its failure is ``E_SECRETS_FILE_UNREADABLE`` or ``E_SECRETS_FILE_INVALID`` (also for a file inside the case) and no value of the
    file reaches the message (docs/design/11-entrypoints.md「ブラウザ復号の秘密ファイル」).
    """
    _validate_runnable_tasks(tasks=tasks, resolved_tool_paths=resolved_tool_paths)
    if secrets_path is None:
        return None
    return load_secrets(secrets_path, host_ids={host.host_id for host in case_manifest.hosts}, case_dir=case_dir)


def _validate_runnable_tasks(*, tasks: list[ResolvedRunTask], resolved_tool_paths: dict[str, Path]) -> None:
    for task in tasks:
        dispatch = RUNNER_DISPATCH_TABLE.get(task.runner_name)
        if dispatch is None:
            msg = f"E_CONFIG_RUNNER_NOT_IMPLEMENTED: runner is enabled in config but not implemented: {task.runner_name}"
            raise ValueError(msg)
        if dispatch.required_tool_key is not None and dispatch.required_tool_key not in resolved_tool_paths:
            raise ValueError(dispatch.missing_tool_error)
        # A .dll tool runs through tools.dotnet (docs/design/05「run時のtools必須条件」).
        tool_path = None if dispatch.required_tool_key is None else resolved_tool_paths[dispatch.required_tool_key]
        if tool_path is not None and is_dotnet_assembly(tool_path) and DOTNET_TOOL_KEY not in resolved_tool_paths:
            raise ValueError(DOTNET_REQUIRED_ERROR)
    # On Windows, EZ Tools write timestamps in the user's regional format
    # (docs/design/08「.NETツールのカルチャ」).
    check_ez_tools_regional_format(RUNNER_DISPATCH_TABLE[task.runner_name].required_tool_key for task in tasks)


def _verify_task_artifacts(*, case_manifest: CaseManifest, tasks: list[ResolvedRunTask], case_dir: Path) -> None:
    """Verify every artifact this run will read, before the first runner starts.

    Loading the manifest no longer rehashes anything, so this is where ``run`` and
    ``reanalyze`` meet the ADR-0002 requirement to check evidence immediately before
    consuming it. Artifacts shared by several tasks are hashed once.
    """
    entries = {(host.host_id, artifact.artifact_id): artifact for host in case_manifest.hosts for artifact in host.artifacts}
    for key in dict.fromkeys((task.host_id, task.artifact_id) for task in tasks):
        artifact = entries.get(key)
        if artifact is not None:
            verify_artifact_integrity(artifact, case_dir, key[0])


_REGISTRY_ARTIFACT_TYPES = frozenset({"registry_dir", "registry_hive"})


def _hosts_in_scope(case_manifest: CaseManifest, *, scope_host_id: str | None, scope_artifact_id: str | None) -> list[HostEntry]:
    """The hosts whose artifacts the run's scope holds (docs/design/07-job-scheduler.md「対象のホスト」)."""
    hosts = case_manifest.hosts
    if scope_host_id is not None:
        return [host for host in hosts if host.host_id == scope_host_id]
    if scope_artifact_id is not None:
        return [host for host in hosts if any(artifact.artifact_id == scope_artifact_id for artifact in host.artifacts)]
    return list(hosts)


def _registry_artifact_inputs(host: HostEntry, case_dir: Path) -> list[RegistryArtifactInput]:
    """The host's registry artifacts, hash-verified the way the run verifies what it consumes.

    A derived artifact whose entity ``prune-extracted`` removed is handed over unmaterialed
    rather than verified: there is nothing to hash, and ``build_host_values`` records the
    reason in ``sources[]`` (docs/design/07-job-scheduler.md「完全性」).
    """
    inputs: list[RegistryArtifactInput] = []
    for artifact in host.artifacts:
        if artifact.type not in _REGISTRY_ARTIFACT_TYPES:
            continue
        resolved_path = resolve_artifact_path(artifact, case_dir)
        if not resolved_path.exists() and "derived_from" in artifact.metadata:
            inputs.append(RegistryArtifactInput(artifact_id=artifact.artifact_id, path=resolved_path, materialized=False))
            continue
        verify_artifact_integrity(artifact, case_dir, host.host_id)
        inputs.append(RegistryArtifactInput(artifact_id=artifact.artifact_id, path=resolved_path))
    return inputs


def _registry_inputs_in_scope(
    case_manifest: CaseManifest,
    *,
    case_dir: Path,
    scope_host_id: str | None,
    scope_artifact_id: str | None,
) -> dict[str, list[RegistryArtifactInput]]:
    """The verified registry inputs of every host the scope holds, keyed by host id.

    Registry artifacts are consumed by the host values this run hands to runners, so they
    pass the same integrity check as the task inputs -- and before the status recovery
    that a rejected input must not leave quarantined (docs/design/09-result-store.md
    「status.jsonの読み出し規約」).
    """
    hosts = _hosts_in_scope(case_manifest, scope_host_id=scope_host_id, scope_artifact_id=scope_artifact_id)
    return {host.host_id: _registry_artifact_inputs(host, case_dir) for host in hosts}


def _build_host_values_for_run(*, settings: RunSettings, host_value_inputs: dict[str, list[RegistryArtifactInput]]) -> None:
    """Rebuild every in-scope host's ``_host_values.json`` before any task is decided or dispatched.

    The file is written fresh at this point on every run -- never read from the previous
    one -- and a host whose SOFTWARE lives in another host's artifact is not this
    scheduler's problem to reach (docs/design/07-job-scheduler.md「ホスト共通の値の構築」).
    A write failure fails the run here, before the first task: running a runner against
    values that differ from the file would make its recorded digests name nothing.
    """
    for host_id, registry_inputs in host_value_inputs.items():
        content = build_host_values(settings.case_id, host_id, registry_inputs)
        try:
            write_host_values(settings.case_dir, content)
        except OSError as exc:
            msg = f"E_HOST_VALUES_WRITE_FAILED: could not write _host_values.json for host {host_id}: {exc}"
            raise ValueError(msg) from exc
        settings.host_values[host_id] = content


def _record_task_run_start(settings: RunSettings, task: ResolvedRunTask) -> None:
    settings.update_task_status(
        task,
        {
            "status": "running",
            "normalized_output_path": None,
            "raw_output_paths": [],
            # This execution's warnings are appended as it runs; the previous run's
            # would otherwise survive forever (docs/design/14-quality-and-ops.md).
            "warnings": [],
        },
    )
    settings.record_task_event(task, event_type="task_run_start", result_status="success", message="runner task started")


def _rows_without_marker(meta: dict[str, object], *, capability_dir: Path, capability: str, runner_name: str) -> str | None:
    """Return what disagrees when the store holds ``runner_name``'s rows but ``_meta.json`` has no entry for it.

    Every runner that starts leaves an entry (completed or not), so rows with none mean the marker was lost or
    damaged. It is not regenerated: the store cannot say when the rows were written, where the raw output is, or
    whether the run completed, and a marker built from a guess could fix a partial result as a finished one
    (docs/design/07-job-scheduler.md「障害時の扱い」「整合」). The runner runs again; this only says why.
    A first run, or a runner joining a store another runner wrote, has no rows of its own and is no disagreement.
    """
    runners = meta.get("runners")
    entries = runners if isinstance(runners, list) else []
    if any(isinstance(entry, dict) and entry.get("runner") == runner_name for entry in entries):
        return None
    store = capability_dir / NORMALIZED_DB_FILENAME
    if not store.is_file():
        return None
    shape = normalized_store_shape(capability)
    try:
        counts = (_source_record_count(store, shape=shape, source=runner_name), _source_parent_record_count(store, shape=shape, source=runner_name))
    except sqlite3.Error:
        return None
    rows = sum(count or 0 for count in counts)
    return f"the store holds {rows} rows of the runner but _meta.json has no entry for it" if rows else None


def _host_value_digest_mismatches(settings: RunSettings, task: ResolvedRunTask, completed: dict[str, Any] | None) -> list[str]:
    """The groups the runner declares whose recorded digest is not the current one.

    A completion made without the record counts as a difference for a declaring runner:
    the file it was built from is unknown, exactly like a completion recorded before
    versions existed. A runner that declares nothing is never compared, record or no
    record (docs/design/07「差分実行」).
    """
    declared = _declared_host_value_groups(task)
    if not declared or completed is None:
        return []
    recorded = completed.get("host_value_digests")
    recorded = recorded if isinstance(recorded, dict) else {}
    current = settings.host_values.get(task.host_id, {}).get("groups", {})
    return [name for name in declared if recorded.get(name) != current.get(name, {}).get("digest")]


def _swap_files_changed(task: ResolvedRunTask, completed: dict[str, Any] | None) -> bool:
    """Whether the page file mapping of the completion differs from the one ``case.yaml`` holds now.

    Unset and absent both read as null, so a completion recorded before the field existed matches an
    artifact that sets none (docs/design/07「差分実行」).
    """
    return completed is not None and (completed.get("swap_files") or None) != (task.swap_files or None)


def _declared_host_value_digests(settings: RunSettings, task: ResolvedRunTask) -> dict[str, str]:
    """The digest per group this run hands the runner, for the ``_meta.json`` completion entry."""
    current = settings.host_values.get(task.host_id, {}).get("groups", {})
    return {name: current[name]["digest"] for name in _declared_host_value_groups(task) if name in current}


def _current_rules_digest_for_skip_decision(settings: RunSettings, task: ResolvedRunTask, context: RunContext) -> str | None:
    """``current_rules_digest()`` for the comparison only -- never the value recorded at completion.

    The worker observes its own value immediately before invoking the Runner (docs/design/08「外部ルールの
    ダイジェスト」, ADR-0130); this is a separate call, made here purely to decide whether a skip is stale.
    """
    dispatch = RUNNER_DISPATCH_TABLE[task.runner_name]
    tool_path = Path() if dispatch.required_tool_key is None else settings.resolved_tool_paths.get(dispatch.required_tool_key)
    if tool_path is None:
        return None
    return dispatch.runner_class.current_rules_digest(tool_path=tool_path, runner_config=context.runner_config)


def _rules_digest_recorded_mismatch(settings: RunSettings, task: ResolvedRunTask, context: RunContext, completed: dict[str, Any] | None) -> None:
    """Refresh ``W_RULES_DIGEST_STALE`` on a skip: compare the recorded value against ``current_rules_digest()``, then replace, never accumulate.

    Called on every skip of a candidate task, not only the first stale one: a value that stops being
    stale (a match, or the current value becoming undeterminable) must clear the entry on the very next
    skip, and a value that keeps changing while staying stale must not pile up one message per value
    ever seen (reviewer finding, ADR-0130 Alternatives Considered).

    Always calls :func:`replace_runner_warning`, even when both the recorded and current values are
    ``None`` right now: a completion that once had a non-null ``rules_digest`` can still have an existing
    ``W_RULES_DIGEST_STALE`` entry from an earlier skip, and ``_meta.json``'s ``rules_digest`` field can
    change between skips without the Runner re-running (its content, unlike the recorded ``runner_version``,
    is not otherwise protected from being edited or restored to an older value). Only reading what is
    actually stored can tell that apart from "never had one" (reviewer finding: an early return here left
    a stale entry behind once the recorded value was removed while the current one was also unavailable).
    ``replace_runner_warning`` itself writes nothing when nothing would change, so the common case of a
    Runner this code never applies to still costs no disk write, only the one status.json read.
    """
    recorded_digest = completed.get("rules_digest") if completed is not None else None
    current_digest = _current_rules_digest_for_skip_decision(settings, task, context)
    message = None
    if isinstance(recorded_digest, str) and isinstance(current_digest, str) and recorded_digest != current_digest:
        message = f"{W_RULES_DIGEST_STALE}: capability={task.capability} source={task.runner_name} recorded={recorded_digest[:12]} current={current_digest[:12]}"
    settings.write_status(
        replace_runner_warning,
        case_dir=settings.case_dir,
        case_id=settings.case_id,
        target=settings.task_target(task),
        code=W_RULES_DIGEST_STALE,
        message=message,
    )


def _apply_skip_decision(settings: RunSettings, task: ResolvedRunTask) -> bool:
    """Decide whether ``task`` is skipped, record the decision, and return ``True`` for a skip.

    A task is skipped when ``_meta.json`` already records the runner as completed, the run is not
    forced, and the outputs that marker describes are still there; the skip is recorded in the
    operation log and republished to status.json. A completion whose outputs cannot be verified is
    not a skip: the runner stays on the run list and the rejection is logged.
    """
    context = _build_context(
        case_dir=settings.case_dir,
        task=task,
        export_normalized_json=settings.export_normalized_json,
        capability_mapping=settings.capability_mapping,
    )
    meta_path = _meta_json_path(context)
    # A run with --secrets runs the decrypting browser capabilities again: no digest of a secret is kept to tell the same ones were used.
    rerun = settings.force or (settings.secrets is not None and is_decrypting(task.capability))
    meta = {} if rerun else load_meta_json(meta_path)
    completed = _completed_runner_entry(meta, task.runner_name)
    current_version = RUNNER_DISPATCH_TABLE[task.runner_name].runner_class.runner_version
    stale_version = completed is not None and completed.get("runner_version") != current_version
    mismatched_groups = _host_value_digest_mismatches(settings, task, completed)
    swap_files_changed = _swap_files_changed(task, completed)
    unverifiable = (
        None
        if completed is None or stale_version or swap_files_changed
        else _unverifiable_completion(
            completed,
            meta,
            capability_dir=meta_path.parent,
            case_id=settings.case_id,
            host_id=task.host_id,
            artifact_id=task.artifact_id,
            capability=task.capability,
            runner_name=task.runner_name,
        )
    )
    if stale_version:
        # Not a fault: the runner's own code/output changed since it completed (8章「Runner自身の版」), so the
        # old result is healthy but out of date. Recorded, but not a case warning.
        settings.record_task_event(
            task,
            event_type="scheduler_reconcile",
            result_status="rejected",
            message=(
                f"_meta.json marks the runner completed under runner_version {completed.get('runner_version')!r} "  # type: ignore[union-attr]
                f"but the current version is {current_version}, so it runs again"
            ),
        )
    elif mismatched_groups:
        # Not a fault either: the names in the completed output were earned from different
        # host values than the file built for this run carries (docs/design/07「差分実行」).
        settings.record_task_event(
            task,
            event_type="scheduler_reconcile",
            result_status="rejected",
            message=f"_meta.json marks the runner completed under host values that differ for {', '.join(mismatched_groups)}, so it runs again",
        )
    elif swap_files_changed:
        # Not a fault either: the page files were mapped to other table elements when it completed.
        settings.record_task_event(
            task,
            event_type="scheduler_reconcile",
            result_status="rejected",
            message="_meta.json marks the runner completed under another metadata.swap_files than case.yaml holds now, so it runs again",
        )
    elif unverifiable is not None:
        # The reconciliation record: the marker was read, rejected, and the runner put back
        # on the run list (docs/design/07-job-scheduler.md「障害時の扱い」「整合」).
        settings.record_task_event(
            task,
            event_type="scheduler_reconcile",
            result_status="rejected",
            message=f"_meta.json marks the runner completed but its output is unusable, so it runs again: {unverifiable}",
            warn_at_case=True,
        )
    elif (
        completed is None
        and not rerun
        and (orphaned := _rows_without_marker(meta, capability_dir=meta_path.parent, capability=str(task.capability), runner_name=task.runner_name))
    ):
        settings.record_task_event(
            task,
            event_type="scheduler_reconcile",
            result_status="rejected",
            message=f"_meta.json has no completion marker for the runner, so it runs again: {orphaned}",
            warn_at_case=True,
        )
    elif completed is not None:
        # Skipping is not the same as having nothing to say: `_meta.json` is the durable
        # record that this runner finished, so status.json is rewritten from it rather
        # than left as whatever the previous run got as far as writing. That is what
        # makes the documented recovery real -- a case whose status.json was lost or
        # quarantined would otherwise end the run with its completed outputs missing
        # from the status entirely (docs/design/07-job-scheduler.md「障害時の扱い」).
        settings.update_task_status(
            task,
            _completed_status_from_meta(meta, completed, capability_dir=meta_path.parent, case_dir=settings.case_dir),
        )
        settings.record_task_event(
            task,
            event_type="task_run_finish",
            result_status="success",
            message="skipped because _meta.json marks runner completed",
        )
        # Not part of the skip/rerun decision itself (docs/design/07「`rules_digest`の食い違い」, ADR-0130): the
        # result stands as completed either way, this only keeps W_RULES_DIGEST_STALE in step with the current comparison.
        _rules_digest_recorded_mismatch(settings, task, context, completed)
        return True
    return False


def _tasks_to_run(settings: RunSettings, tasks: list[ResolvedRunTask]) -> list[ResolvedRunTask]:
    """Apply the differential-run decision to every candidate before the first one is dispatched.

    One batch, ahead of dispatch (docs/design/07-job-scheduler.md「差分実行」): the hosts that appear in what
    is left are the hosts this run can write, and that is what the lock publishes. Deciding per task just
    before it starts would leave a host whose tasks are all skipped in the published scope until the run ends,
    and every read of it would be refused for nothing.
    """
    return [task for task in tasks if not _apply_skip_decision(settings, task)]


def _read_tool_versions(settings: RunSettings, tasks: list[ResolvedRunTask]) -> dict[str, str | None]:
    """Read the external tool's version once for each runner class that has a task to execute (docs/design/08「外部ツールの版」).

    A runner without an external tool is not asked. A version that cannot be read is ``None`` and no reason to fail
    a task; the attempt is stopped after 30 seconds. The value goes to every task of the runner, so a runner with dozens
    of tasks (``VolatilityRunner``) starts its tool once.
    """
    versions: dict[str, str | None] = {}
    for runner_name in dict.fromkeys(task.runner_name for task in tasks):
        dispatch = RUNNER_DISPATCH_TABLE[runner_name]
        tool_path = settings.resolved_tool_paths.get(dispatch.required_tool_key) if dispatch.required_tool_key is not None else None
        if tool_path is None:
            continue
        versions[runner_name] = dispatch.runner_class.read_tool_version(
            tool_path=tool_path, dotnet_path=settings.resolved_tool_paths.get(DOTNET_TOOL_KEY)
        )
    return versions


def _start_task(settings: RunSettings, task: ResolvedRunTask) -> WorkerRunRequest | None:
    """Mark a task as running and return its worker request, or ``None`` when that stopped the run.

    A write that fails while the task is being marked stops the run before its tool is started: nothing is
    submitted once the state cannot be written (docs/design/07-job-scheduler.md「状態を書けないときの停止」).

    The runner's earlier ``completed`` marker is retired here, before the worker removes the raw outputs
    it describes. Retiring it only afterwards would leave it authoritative whenever that write fails
    (or the run dies in between), and the next differential run would skip a half-written result.
    """
    _record_task_run_start(settings, task)
    if settings.stop.stopped:
        return None
    host_values = settings.host_values.get(task.host_id)
    decryption = settings.decryptions.get((task.host_id, task.artifact_id))
    context = _build_context(case_dir=settings.case_dir, task=task, export_normalized_json=settings.export_normalized_json, host_values=host_values)
    start_error = None
    start_error_disk_full = False
    try:
        _mark_runner_unfinished_in_meta(case_id=settings.case_id, task=task, context=context, status="running")
    except (OSError, ValueError) as exc:
        start_error = str(exc)
        start_error_disk_full = is_disk_full(exc)
    return WorkerRunRequest(
        case_dir=settings.case_dir,
        task=task,
        resolved_tool_paths=settings.resolved_tool_paths,
        export_normalized_json=settings.export_normalized_json,
        force=settings.force,
        capability_mapping=settings.capability_mapping,
        start_error=start_error,
        start_error_disk_full=start_error_disk_full,
        host_values=host_values,
        browser_decryption=decryption,
    )


def _run_runnable_task_worker(request: WorkerRunRequest) -> WorkerRunResult:  # noqa: PLR0911 -- one return per outcome the worker can end in
    task = request.task
    if request.start_error is not None:
        error_code = "E_DISK_FULL" if request.start_error_disk_full else "E_META_SYNC_FAILED"
        return WorkerRunResult(
            task=task,
            status="failed",
            error_code=error_code,
            error=f"meta_sync_failed: {request.start_error}",
            retryable=is_retryable(error_code),
        )
    context = _build_context(
        case_dir=request.case_dir,
        task=task,
        export_normalized_json=request.export_normalized_json,
        capability_mapping=request.capability_mapping,
        dotnet_path=request.resolved_tool_paths.get(DOTNET_TOOL_KEY),
        memprocfs_path=request.resolved_tool_paths.get("memprocfs"),
        tesseract_path=request.resolved_tool_paths.get("tesseract"),
        tessdata_path=request.resolved_tool_paths.get("tessdata"),
        host_values=request.host_values,
        browser_decryption=request.browser_decryption,
    )

    dispatch = RUNNER_DISPATCH_TABLE.get(task.runner_name)
    if dispatch is None:
        return WorkerRunResult(
            task=task,
            status="failed",
            error_code="E_CONFIG_RUNNER_NOT_IMPLEMENTED",
            error=f"runner is enabled in config but not implemented: {task.runner_name}",
            retryable=False,
        )

    # Runners without an external tool still receive a path argument (the entrypoint
    # signature is uniform, docs/design/08); they ignore it.
    tool_path = Path() if dispatch.required_tool_key is None else request.resolved_tool_paths.get(dispatch.required_tool_key)
    if tool_path is None:
        return WorkerRunResult(
            task=task,
            status="failed",
            error_code=dispatch.missing_tool_error_code,
            error=dispatch.missing_tool_error,
            retryable=False,
        )

    raw_relative_paths = list(dispatch.raw_output_paths)
    try:
        cleanup_result = _cleanup_runner_outputs_before_execution(
            context=context,
            raw_output_paths=raw_relative_paths,
        )
    except (OSError, MemoryError) as exc:
        # The earlier raw output could not be removed, so the runner must not write over what is left. A failure here has to end
        # this task, not the run (ADR-0089 decision 7).
        error_code = "E_DISK_FULL" if is_disk_full(exc) else "E_RESOURCE_EXHAUSTED" if is_out_of_memory(exc) else "E_RAW_WRITE_FAILED"
        return WorkerRunResult(
            task=task,
            status="failed",
            error_code=error_code,
            error=(
                resource_message(exc) if error_code == "E_RESOURCE_EXHAUSTED" else f"{error_code}: could not remove the previous raw output: {exc}"
            ),
            retryable=is_retryable(error_code),
        )

    cleanup_notes: list[str] = []
    if cleanup_result["raw"]:
        cleanup_notes.append(f"removed raw outputs: {', '.join(cleanup_result['raw'])}")

    started_at = utc_now_z()
    capability_dir = context.output_dir / context.capability
    # Observed immediately before the Runner is invoked, not read again after it finishes: this is as close
    # as the worker can get to "what the rules looked like when the tool started reading them" (docs/design/07
    # 「rules_digestの食い違い」, docs/design/08「外部ルールのダイジェスト」, ADR-0130). A rule change while the
    # external tool itself is still running is a known, undetected residual limitation, not something this
    # observation point can close.
    try:
        rules_digest = dispatch.runner_class.current_rules_digest(tool_path=tool_path, runner_config=context.runner_config)
        normalized_path = dispatch.runner_class().run(context=context, tool_path=tool_path, artifact_path=task.artifact_path)
    except RunnerSkipped as exc:
        message = str(exc)
        return WorkerRunResult(
            task=task,
            status="skipped",
            error_code=classify_runner_failure(message)[0],
            error=message,
            cleanup_notes=cleanup_notes,
            started_at=started_at,
            completed_at=utc_now_z(),
            committed_raw_paths=context.raw_output_paths,
        )
    except Exception as exc:  # noqa: BLE001 -- every runner failure is classified, never propagated
        # A host out of memory is told by the OS's reason alone: ``str(exc)`` holds the file an OSError was given, and the error is stored
        # and returned by get_case_status (ADR-0186). Any other failure keeps its message.
        message = runner_failure_message(exc)
        # The runner states its own failure class in the message prefix; a config or
        # input problem must not be re-submitted on every run (docs/design/14.2).
        error_code, retryable = runner_failure_class(exc, message)
        return _check_free_space_after_run(
            WorkerRunResult(
                task=task,
                status="canceled" if error_code.startswith("E_CANCELED_") else "failed",
                error_code=error_code,
                error=message,
                retryable=retryable,
                cleanup_notes=cleanup_notes,
                started_at=started_at,
                completed_at=utc_now_z(),
                committed_raw_paths=context.raw_output_paths,
            ),
            capability_dir,
        )

    completed_at = utc_now_z()

    if context.raw_output_paths is not None:
        raw_relative_paths = list(context.raw_output_paths)
    raw_paths = [context.output_dir / context.capability / relative for relative in raw_relative_paths]
    return _check_free_space_after_run(
        WorkerRunResult(
            task=task,
            status="completed",
            normalized_path=str(normalized_path),
            normalized_output_path=_to_case_relative(normalized_path, request.case_dir),
            raw_output_paths=[_to_case_relative(path, request.case_dir) for path in raw_paths],
            raw_output_meta_paths=raw_relative_paths,
            cleanup_notes=cleanup_notes,
            warnings=list(context.warnings),
            started_at=started_at,
            completed_at=completed_at,
            record_count=context.record_count,
            rules_digest=rules_digest,
        ),
        capability_dir,
    )


def _check_free_space_after_run(result: WorkerRunResult, capability_dir: Path) -> WorkerRunResult:
    """Turn a run that left the Capability's filesystem nearly full into an ``E_DISK_FULL`` failure.

    An external tool may stop writing and still exit 0, or exit non-zero for want of space, so the error alone does not tell
    (docs/design/14-quality-and-ops.md 14.2 "容量不足の判定", ADR-0089 decision 3). A canceled or skipped task is not judged.
    The rows a successful run committed stay, and its raw outputs are named in ``_meta.json`` so a cleanup still finds them.
    """
    if result.status not in {"completed", "failed"}:
        return result
    below, free_bytes = free_space_below_threshold(capability_dir)
    if not below:
        return result
    message = f"E_DISK_FULL: {free_bytes} bytes free on the filesystem holding {capability_dir}, so the output of this task may have been cut short"
    if result.status == "failed" and result.error:
        message = result.error if result.error_code == "E_DISK_FULL" else f"{message}; original error: {result.error}"
    return replace(
        result,
        status="failed",
        normalized_path=None,
        normalized_output_path=None,
        raw_output_paths=[],
        raw_output_meta_paths=[],
        error_code="E_DISK_FULL",
        error=message,
        retryable=is_retryable("E_DISK_FULL"),
        warnings=[],
        record_count=None,
        committed_raw_paths=result.committed_raw_paths if result.status == "failed" else result.raw_output_meta_paths,
    )


def _record_task_outcome(  # noqa: PLR0913 -- one parameter per column the status entry and its log line share
    settings: RunSettings,
    result: WorkerRunResult,
    *,
    status: str,
    error_code: str,
    message: str,
    retryable: bool | None,
    details: dict[str, object] | None = None,
) -> None:
    """Write one unsuccessful outcome to both status.json and the operation log.

    The two sides carry the same verdict and have to agree on it, so every failure path
    states it once here rather than repeating the pair of calls
    (docs/design/07-job-scheduler.md).  A cancellation is a failure to status.json but a
    successfully handled event to the log, which is why ``result_status`` is derived
    from ``status`` instead of being passed in.
    """
    settings.update_task_status(
        result.task,
        {
            "status": status,
            "error_code": error_code,
            "error": message,
            "retryable": retryable,
            "started_at": result.started_at,
            "completed_at": result.completed_at,
        },
    )
    settings.record_task_event(
        result.task,
        event_type="task_run_finish",
        result_status={"canceled": "success", "skipped": "rejected"}.get(status, "failed"),
        error_code=error_code,
        retryable=retryable,
        message=message,
        details=details,
    )


def _retire_meta_marker(settings: RunSettings, result: WorkerRunResult) -> dict[str, object] | None:
    """Mark the runner unfinished in ``_meta.json`` when its run began, returning log details on a write failure.

    ``started_at`` is set only once the runner's raw outputs were removed; a task that failed before
    that (no tool, no dispatch entry) left an earlier completed result intact, so its marker stays.
    """
    if result.started_at is None:
        return None
    task = result.task
    context = _build_context(
        case_dir=settings.case_dir,
        task=task,
        export_normalized_json=settings.export_normalized_json,
        host_values=settings.host_values.get(task.host_id),
    )
    try:
        _mark_runner_unfinished_in_meta(
            case_id=settings.case_id, task=task, context=context, status=result.status, committed_raw_paths=result.committed_raw_paths
        )
    except (OSError, ValueError) as exc:
        # The task keeps its own outcome and code; only a full disk, which the next task would meet too, also stops the run.
        settings.stop.note_disk_full_if_so(exc)
        return {"meta_update_failed": str(exc)}
    return None


def _apply_worker_result(settings: RunSettings, result: WorkerRunResult) -> str | None:
    """Persist one task's outcome; returns its error code when the task failed."""
    task = result.task
    if result.cleanup_notes:
        settings.record_task_event(
            task,
            event_type="scheduler_reconcile",
            result_status="success",
            message="; ".join(result.cleanup_notes),
        )

    if result.status != "completed":
        error_code = result.error_code or "E_TOOL_EXEC_FAILED"
        # A canceled or skipped task has no retryable: a re-run is not a retry of a failure (docs/design/03-data-model.md 3.4).
        has_retryable = result.status == "failed"
        marker_details = _retire_meta_marker(settings, result)
        _record_task_outcome(
            settings,
            result,
            status=result.status,
            error_code=error_code,
            message=result.error or "runner execution failed",
            retryable=(result.retryable if result.retryable is not None else True) if has_retryable else None,
            details=marker_details,
        )
        return error_code if has_retryable else None

    context = _build_context(
        case_dir=settings.case_dir,
        task=task,
        export_normalized_json=settings.export_normalized_json,
        host_values=settings.host_values.get(task.host_id),
    )
    normalized_path = Path(str(result.normalized_path))
    try:
        _write_meta_for_completed_runner(
            case_id=settings.case_id,
            task=task,
            context=context,
            runner_name=task.runner_name,
            normalized_path=normalized_path,
            raw_output_paths=result.raw_output_meta_paths,
            started_at=result.started_at,
            completed_at=result.completed_at,
            host_value_digests=_declared_host_value_digests(settings, task),
            rules_digest=result.rules_digest,
            tool_version=settings.tool_versions.get(task.runner_name),
        )
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        # The rows are committed and point at this run's raw outputs, so the marker names them though it cannot say completed (it stays
        # ``running``, as a sync failure leaves it, docs/design/07「部分出力の扱い」): a cleanup deletes what the marker names, and the
        # earlier run's outputs may be gone already. Best effort: a meta that cannot be written for completion may not take this either.
        with contextlib.suppress(OSError, ValueError):
            _mark_runner_unfinished_in_meta(
                case_id=settings.case_id, task=task, context=context, status="running", committed_raw_paths=result.raw_output_meta_paths
            )
        error_code = "E_DISK_FULL" if is_disk_full(exc) else "E_META_SYNC_FAILED"
        _record_task_outcome(
            settings,
            result,
            status="failed",
            error_code=error_code,
            message=f"meta_sync_failed: {exc}" if error_code == "E_DISK_FULL" else "meta_sync_failed",
            retryable=is_retryable(error_code),
            details={"exception": str(exc)},
        )
        return error_code

    settings.update_task_status(
        task,
        {
            "status": "completed",
            "normalized_output_path": str(result.normalized_output_path),
            "raw_output_paths": result.raw_output_paths,
            "started_at": result.started_at,
            "completed_at": result.completed_at,
            "record_count": result.record_count,
            "tool_version": settings.tool_versions.get(task.runner_name),
        },
    )
    details: dict[str, object] = {
        "normalized_output_path": str(result.normalized_output_path),
        "raw_output_paths": result.raw_output_paths,
    }
    if result.warnings:
        settings.write_status(
            append_runner_warnings,
            case_dir=settings.case_dir,
            case_id=settings.case_id,
            target=settings.task_target(task),
            warnings=result.warnings,
        )
        # Carried on the same entry so the log shows that a completed task also warned,
        # without a reader having to open status.json to find out.
        details |= {
            "warnings_count": len(result.warnings),
            "warning_capability": task.capability,
            "warning_source": task.runner_name,
        }

    settings.record_task_event(
        task,
        event_type="task_run_finish",
        result_status="success",
        message="runner task completed",
        details=details,
    )
    return None


def _finish_task(settings: RunSettings, task: ResolvedRunTask, result: WorkerRunResult, failures: list[str]) -> None:
    """Apply one task's result and count it as terminal; a task that ended on a full disk stops the run."""
    error_code = _apply_worker_result(settings, result)
    settings.task_finished(task)
    if error_code is not None:
        failures.append(error_code)
    if error_code == "E_DISK_FULL":
        settings.stop.note_disk_full_task()


def _run_sequential_runnable_tasks(settings: RunSettings, tasks: list[ResolvedRunTask]) -> list[str]:
    """Run each task in its own child process and return the error codes of the failed ones."""
    failures: list[str] = []
    for task in tasks:
        if settings.stop.stopped or is_cancel_requested(case_dir=settings.case_dir, operation_id=settings.operation_id):
            break
        request = _start_task(settings, task)
        if request is None:
            break
        try:
            result = _run_task_in_own_process(request)
        except Exception as exc:  # noqa: BLE001 -- a broken pool must fail the task, not the run
            result = _worker_result_for_broken_future(task, exc)
        _finish_task(settings, task, result, failures)
    return failures


class _GroupedTaskQueue:
    """Hands out tasks so at most one per (host, artifact, capability) group is in flight.

    A group's runners share one ``normalized.sqlite`` and the store contract allows a
    single writer per file (docs/design/08), so group members must not run concurrently.
    """

    def __init__(self, tasks: list[ResolvedRunTask]) -> None:
        self._groups: dict[TaskGroupKey, list[ResolvedRunTask]] = {}
        for task in tasks:
            self._groups.setdefault(_task_group_key(task), []).append(task)
        self._offsets = dict.fromkeys(self._groups, 0)
        self._inflight: set[TaskGroupKey] = set()

    def claim(self) -> tuple[TaskGroupKey, ResolvedRunTask] | None:
        """Return the next runnable task and reserve its group, or None when blocked."""
        for key, group in self._groups.items():
            if key in self._inflight:
                continue
            index = self._offsets[key]
            if index < len(group):
                self._offsets[key] = index + 1
                self._inflight.add(key)
                return key, group[index]
        return None

    def release(self, key: TaskGroupKey) -> None:
        """Allow the next task of a group to be claimed."""
        self._inflight.discard(key)


def _worker_result_for_broken_future(task: ResolvedRunTask, exc: BaseException) -> WorkerRunResult:
    """Turn a worker-level failure (crashed or unpicklable worker) into a failed task result."""
    return WorkerRunResult(
        task=task,
        status="failed",
        error_code="E_TOOL_EXEC_FAILED",
        error=str(exc),
        retryable=True,
    )


def _run_task_in_own_process(request: WorkerRunRequest) -> WorkerRunResult:
    """Run one task in a child process that lives only as long as that task.

    A pool reused across the whole case run never releases an idle worker, so once
    the short tasks are done the remaining long ones leave ``max_workers`` resident
    processes consuming nothing until the run ends (docs/design/07-job-scheduler.md
    「並列化の方針」).  A one-shot executor keeps the live child count equal to the
    number of running tasks instead.

    The child ends with this process (``atoami.core.child_lifetime``), so this thread waits for it.
    """
    with tied_to_this_process() as tie, concurrent.futures.ProcessPoolExecutor(max_workers=1, mp_context=_TASK_MP_CONTEXT, **tie) as one_shot:
        return one_shot.submit(_run_runnable_task_worker, request).result()


def _run_parallel_runnable_tasks(settings: RunSettings, tasks: list[ResolvedRunTask], *, max_workers: int) -> list[str]:
    """Run tasks in parallel child processes and return the error codes of the failed ones.

    The parent waits in threads rather than processes: waiting is I/O-bound and holds
    no GIL, while each task's own work runs in the child process started for it.
    """
    queue = _GroupedTaskQueue(tasks)
    future_to_task: dict[concurrent.futures.Future[WorkerRunResult], tuple[ResolvedRunTask, TaskGroupKey]] = {}
    failures: list[str] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:

        def _submit_available_tasks() -> None:
            if settings.stop.stopped or is_cancel_requested(case_dir=settings.case_dir, operation_id=settings.operation_id):
                return
            while len(future_to_task) < max_workers:
                claimed = queue.claim()
                if claimed is None:
                    return
                group_key, task = claimed

                request = _start_task(settings, task)
                if request is None:
                    queue.release(group_key)
                    return
                future_to_task[executor.submit(_run_task_in_own_process, request)] = (task, group_key)
                if settings.stop.stopped:
                    return

        _submit_available_tasks()

        while future_to_task:
            done, _ = concurrent.futures.wait(set(future_to_task), return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                task, group_key = future_to_task.pop(future)
                queue.release(group_key)
                try:
                    result = future.result()
                except Exception as exc:  # noqa: BLE001 -- a broken pool must fail the task, not the run
                    result = _worker_result_for_broken_future(task, exc)

                _finish_task(settings, task, result, failures)

            _submit_available_tasks()

    return failures


def _run_tasks(settings: RunSettings, tasks: list[ResolvedRunTask], *, max_workers: int) -> list[str]:
    if max_workers == 1:
        return _run_sequential_runnable_tasks(settings, tasks)
    return _run_parallel_runnable_tasks(settings, tasks, max_workers=max_workers)


def _task_already_completed(state: CaseStatus, task: ResolvedRunTask) -> bool:
    """Whether this task already finished, so cancellation must leave its result alone."""
    host_results = state.results.get(task.host_id, {})
    artifact_results = host_results.get(task.artifact_id, {})
    existing = artifact_results.get(task.capability, {}).get(task.runner_name)
    return existing is not None and existing.status.value == "completed"


def _record_resolver_skips(settings: RunSettings, skipped_tasks: list[SkippedRunTask]) -> None:
    """Publish the tasks the resolver dropped, with their reasons, before anything runs."""
    for task in skipped_tasks:
        settings.update_task_status(
            task,
            {
                "status": "skipped",
                "error_code": task.error_code,
                "error": task.error,
            },
        )
        settings.record_task_event(
            task,
            event_type="task_run_finish",
            result_status="rejected",
            error_code=task.error_code,
            retryable=False,
            message=task.error,
        )


def _mark_unfinished_tasks_canceled(settings: RunSettings, tasks: list[ResolvedRunTask]) -> None:
    """Make every task not completed by the canceled operation visible in status.json."""
    state = load_case_status(settings.case_dir, settings.case_id)
    for task in tasks:
        # A task this operation already ended keeps its own verdict (e.g. E_CANCELED_DURING_TOOL_RUN,
        # which operations_log.sqlite records too); only the tasks that never ran are canceled here.
        if settings.task_target(task) in settings.finished_tasks or _task_already_completed(state, task):
            continue
        settings.update_task_status(
            task,
            {
                "status": "canceled",
                "error_code": "E_CANCELED_BY_USER",
                "error": "cancellation requested by user",
                "retryable": None,
                "record_count": None,
            },
        )


def _open_run_state(settings: RunSettings, *, case_dir: Path, startup_warnings: list[str] | None) -> None:
    """Recover and reset the case's status for this run; a write that fails stops the run through ``settings.stop``.

    No task starts before the checks that follow (docs/design/07-job-scheduler.md「状態を書けないときの停止」).
    """
    case_id = settings.case_id
    # The single explicit recovery from a corrupt status.json, run once here: after
    # everything that can still refuse the run, and immediately before the first
    # writer reads the file. Quarantining earlier moved the case's only status
    # record aside even when validation then rejected the run, leaving neither a
    # replacement status nor the warning saying why (docs/design/09-result-store.md
    # 「status.jsonの読み出し規約」).
    quarantined_status = settings.write_status(quarantine_corrupt_case_status, case_dir=case_dir, case_id=case_id)

    # Case-level warnings describe this run, so clear the previous run's before starting.
    # Runner warnings are left alone here: each task clears its own in _record_task_run_start,
    # so tasks outside this run's scope keep the warnings from when they last executed.
    settings.write_status(reset_case_warnings, case_dir=case_dir, case_id=case_id)

    settings.write_status(
        _record_opening_warnings,
        case_dir=case_dir,
        case_id=case_id,
        startup_warnings=startup_warnings,
        quarantined_status=quarantined_status,
    )


def _finish_canceled_run(settings: RunSettings, tasks: list[ResolvedRunTask]) -> None:
    """Record the cancellation, or raise when the run is stopped or cannot record it.

    A run that already stopped keeps the state of the tasks it never submitted (they are not canceled), and one
    that cannot write what the cancellation changes fails instead of reporting a cancellation that is not recorded.
    """
    if not settings.stop.stopped:
        _mark_unfinished_tasks_canceled(settings, tasks)
    _raise_if_stopped(settings)


def _raise_if_stopped(settings: RunSettings) -> None:
    """End the run before its first task when the state it was about to rely on could not be written."""
    if settings.stop.stopped:
        raise settings.stop.error()


def _refresh_case_started_at_for_force(*, case_dir: Path, case_id: str) -> None:
    state = load_case_status(case_dir, case_id)
    state.started_at = datetime.now(UTC)
    atomic_write_json(status_json_path(case_dir), state.model_dump(mode="json"))


def _record_opening_warnings(*, case_dir: Path, case_id: str, startup_warnings: list[str] | None, quarantined_status: Path | None) -> None:
    """Case warnings that describe how this run began, applied after the previous run's were cleared."""
    opening = list(startup_warnings or [])
    if quarantined_status is not None:
        opening.append(f"{W_STATUS_CORRUPT}: previous status.json was unreadable and kept as {quarantined_status.name}")
    if opening:
        append_case_warnings(case_dir=case_dir, case_id=case_id, warnings=opening)


def _linked_outputs(
    case_manifest: CaseManifest, *, case_dir: Path, scope_host_id: str | None, scope_artifact_id: str | None
) -> dict[tuple[str, str], str]:
    """The artifacts in scope whose output directory is reached through a link or holds one, with the error for their tasks.

    Looked at once, before the run writes or removes anything under them (docs/design/07-job-scheduler.md「出力先の検査」).
    """
    refused: dict[tuple[str, str], str] = {}
    for host in _hosts_in_scope(case_manifest, scope_host_id=scope_host_id, scope_artifact_id=scope_artifact_id):
        for artifact in host.artifacts:
            if scope_artifact_id is not None and artifact.artifact_id != scope_artifact_id:
                continue
            try:
                require_no_links(case_dir, case_dir / host.host_id / artifact.artifact_id, tree=True)
            except ValueError as exc:
                refused[(host.host_id, artifact.artifact_id)] = str(exc)
    return refused


def _fail_refused_tasks(
    settings: RunSettings, tasks: list[ResolvedRunTask], refused: dict[tuple[str, str], str]
) -> tuple[list[ResolvedRunTask], list[str]]:
    """Record the tasks of the refused artifacts as failed without starting them.

    Returns the other tasks and the error codes of the failed ones.
    """
    allowed: list[ResolvedRunTask] = []
    codes: list[str] = []
    for task in tasks:
        message = refused.get((task.host_id, task.artifact_id))
        if message is None:
            allowed.append(task)
            continue
        error_code = "E_CASE_SCHEMA_INVALID"
        result = WorkerRunResult(task=task, status="failed", error_code=error_code, error=message, retryable=is_retryable(error_code))
        codes.append(_apply_worker_result(settings, result) or error_code)
    return allowed, codes


def _clean_stores_before_skip_decision(  # noqa: PLR0913
    settings: RunSettings,
    *,
    case_manifest: CaseManifest,
    scope_host_id: str | None,
    scope_artifact_id: str | None,
    keep_orphan_sources: str | None,
    host_value_inputs: dict[str, list[RegistryArtifactInput]],
    refused: dict[tuple[str, str], str],
) -> None:
    """Clear orphan sources, sweep expired jobs and rebuild the host values, before this run decides any task.

    The stores inside the scope are still the whole case's to write at this point (docs/design/07 「差分実行」).
    """
    cleanup_orphan_sources(
        CleanupRequest(
            case_id=settings.case_id,
            case_dir=settings.case_dir,
            capability_mapping=settings.capability_mapping,
            actor_username=settings.actor_username,
            actor_origin=settings.actor_origin,
            operation_id=settings.operation_id,
            keep_reason=keep_orphan_sources,
            refused=frozenset(refused),
        ),
        case_manifest=case_manifest,
        host_id=scope_host_id,
        artifact_id=scope_artifact_id,
    )
    # After the cleanup and before the skip decision and the first task, while the
    # write scope still covers the whole case (docs/design/07「ホスト共通の値の構築」).
    writable = {host_id: inputs for host_id, inputs in host_value_inputs.items() if find_link(settings.case_dir, settings.case_dir / host_id) is None}
    _build_host_values_for_run(settings=settings, host_value_inputs=writable)


def run_case_schedule(  # noqa: PLR0913
    *,
    case_id: str,
    case_dir: Path,
    case_manifest: CaseManifest,
    tool_paths: dict[str, Path] | None = None,
    capability_mapping: CapabilityMappingConfig,
    export_normalized_json: bool = True,
    force: bool = False,
    actor_username: str = "system",
    actor_origin: str = ACTOR_ORIGIN_CLI,
    operation_id: str | None = None,
    max_workers: int = 1,
    resolved_runnable_tasks: list[ResolvedRunTask] | None = None,
    resolved_skipped_tasks: list[SkippedRunTask] | None = None,
    adopt_reservation: bool = False,
    startup_warnings: list[str] | None = None,
    lock_held: bool = False,
    scope_host_id: str | None = None,
    scope_artifact_id: str | None = None,
    keep_orphan_sources: str | None = None,
    secrets_path: Path | None = None,
) -> bool:
    """Resolve and execute tasks for a case in a single process; ``True`` when a cancellation ended the run.

    A canceled run returns normally (the CLI's ``cancel`` is a success), so the return value is how the caller
    learns to record the operation as canceled rather than completed (docs/design/09-result-store.md「enum規約」).

    ``lock_held`` says the caller already holds this operation's case lock and releases it, which is how a caller
    records how the run ended *before* the lock goes (docs/design/07-job-scheduler.md「バックグラウンド実行」).

    ``startup_warnings`` are case warnings that arose while this run was being started (an acceptance record
    that could not be written); the run clears the previous run's warnings when it begins, so these are applied
    after that and survive it.

    Before any task is dispatched the rows of sources the configuration no longer enables are cleared from the stores
    inside the scope (``scope_host_id`` / ``scope_artifact_id``), unless ``keep_orphan_sources`` gives a reason to keep
    them (docs/design/08-runner-contract.md「Runner構成変更時のクリーンアップ規約」). A store that cannot be cleared fails
    the run with ``E_NORMALIZED_WRITE_FAILED`` and no task starts.

    ``secrets_path`` is the browser decryption secrets file of this run. It is read and checked once the case lock is held and
    before anything is cleared or started, so an unreadable or invalid file fails the run with no task begun
    (docs/design/07-job-scheduler.md, docs/design/11-entrypoints.md「ブラウザ復号の秘密ファイル」).

    When ``resolved_runnable_tasks`` is provided, internal resolution is
    skipped and the supplied lists are used directly (useful for scoped
    operations such as :py:func:`reanalyze`).
    """
    has_supported = has_supported_artifact_in_mapping(case_manifest, capability_mapping)

    if not has_supported:
        msg = "E_NO_SUPPORTED_ARTIFACT: no supported artifact found in case manifest"
        raise ValueError(msg)

    effective_operation_id = operation_id or uuid.uuid4().hex

    # Held across the whole run: the serialization contract above is enforced inside
    # this process only, so a second scheduler on the same case would write the same
    # normalized.sqlite and status.json concurrently (docs/design/07-job-scheduler.md).
    with (
        nullcontext()
        if lock_held
        else case_run_lock(
            case_dir=case_dir,
            case_id=case_id,
            operation="reanalyze" if force else "run",
            operation_id=effective_operation_id,
            actor_username=actor_username,
            adopt_reservation=adopt_reservation,
        )
    ):
        if resolved_runnable_tasks is not None:
            runnable_tasks = resolved_runnable_tasks
            skipped_tasks = resolved_skipped_tasks or []
        else:
            resolution = resolve_case_tasks(
                case_manifest,
                capability_mapping,
                case_dir=case_dir,
                runner_artifact_types=runner_accepted_artifact_types(),
                platform=current_platform(),
                runner_input_refusal=runner_input_refusal,
            )
            runnable_tasks = resolution.runnable_tasks
            skipped_tasks = resolution.skipped_tasks
        resolved_tool_paths = tool_paths or {}

        if max_workers < 1:
            msg = "E_CONFIG_CONCURRENCY_INVALID: max_workers must be >= 1"
            raise ValueError(msg)

        run_secrets = _validate_run_inputs(
            tasks=runnable_tasks,
            resolved_tool_paths=resolved_tool_paths,
            secrets_path=secrets_path,
            case_manifest=case_manifest,
            case_dir=case_dir,
        )
        _verify_task_artifacts(case_manifest=case_manifest, tasks=runnable_tasks, case_dir=case_dir)
        # The registry artifacts behind the host values are inputs of this run like any other, and
        # ch.9「status.jsonの読み出し規約」wants their integrity checked before status recovery,
        # not when the file is about to be written.
        host_value_inputs = _registry_inputs_in_scope(
            case_manifest, case_dir=case_dir, scope_host_id=scope_host_id, scope_artifact_id=scope_artifact_id
        )

        settings = RunSettings(
            case_id=case_id,
            case_dir=case_dir,
            resolved_tool_paths=resolved_tool_paths,
            export_normalized_json=export_normalized_json,
            force=force,
            actor_username=actor_username,
            actor_origin=actor_origin,
            operation_id=effective_operation_id,
            capability_mapping=capability_mapping,
            secrets=run_secrets,
            decryptions=build_decryptions(
                case_manifest,
                run_secrets,
                case_dir=case_dir,
                browsers={(task.host_id, task.artifact_id) for task in runnable_tasks if task.artifact_type is ArtifactType.BROWSER_DIR},
            ),
        )

        _open_run_state(settings, case_dir=case_dir, startup_warnings=startup_warnings)

        settings.record_case_event(
            event_type="case_run_start",
            result_status="success",
            message=f"case run started (force={str(force).lower()})",
            details={"force": force},
        )
        if force:
            settings.write_status(_refresh_case_started_at_for_force, case_dir=case_dir, case_id=case_id)
        _raise_if_stopped(settings)

        # A cancellation accepted before the run began is observed first: a canceled run deletes
        # nothing (docs/design/08), and it decides nothing about tasks it will not run (CA-003 F-0069).
        canceled_before_start = is_cancel_requested(case_dir=case_dir, operation_id=effective_operation_id)
        refused = _linked_outputs(case_manifest, case_dir=case_dir, scope_host_id=scope_host_id, scope_artifact_id=scope_artifact_id)
        if not canceled_before_start:
            _clean_stores_before_skip_decision(
                settings,
                case_manifest=case_manifest,
                scope_host_id=scope_host_id,
                scope_artifact_id=scope_artifact_id,
                keep_orphan_sources=keep_orphan_sources,
                host_value_inputs=host_value_inputs,
                refused=refused,
            )

        _record_resolver_skips(settings, skipped_tasks)

        if canceled_before_start:
            # The candidates will not run, so they get no differential decision: comparing their
            # recorded host-value digests against values that were never built would reconcile
            # mismatches that never happened and explain a re-run that will not (F-0069). The
            # tasks keep the same terminal state the cancel path already gives a task that
            # never started.
            _finish_canceled_run(settings, runnable_tasks)
            return True

        # What will actually run is decided here, for every candidate, before the first dispatch; the
        # hosts left in it are the scope the lock publishes until each one finishes.
        allowed_tasks, refused_failures = _fail_refused_tasks(settings, runnable_tasks, refused)
        tasks_to_run = _tasks_to_run(settings, allowed_tasks)
        write_scope = WriteScope(case_dir=case_dir, operation_id=effective_operation_id, tasks=tasks_to_run, stop=settings.stop)
        settings = replace(settings, write_scope=write_scope, tool_versions=_read_tool_versions(settings, tasks_to_run))
        write_scope.publish()
        _raise_if_stopped(settings)

        # Both paths run every task before failing the case, so the failure semantics do
        # not depend on max_workers (docs/design/07 "タスク失敗時のケース実行継続").
        failures = [*refused_failures, *_run_tasks(settings, tasks_to_run, max_workers=max_workers)]

        if is_cancel_requested(case_dir=case_dir, operation_id=effective_operation_id):
            _finish_canceled_run(settings, runnable_tasks)
            return True

        _raise_if_stopped(settings)
        settings.write_status(_warn_about_unextracted_disk_image, case_dir=case_dir, case_id=case_id, case_manifest=case_manifest)
        _raise_if_stopped(settings)
        if failures:
            # The per-task codes are already in status.json; repeating the distinct ones
            # here keeps the case-level failure actionable without reading that file.
            msg = f"E_CASE_RUN_FAILED: one or more runner tasks failed ({', '.join(dict.fromkeys(failures))})"
            raise RuntimeError(msg)
    return False
