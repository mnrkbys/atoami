# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Job directories, locks, states and removal for Volatility's ad-hoc jobs.

``runners/memory/adhoc.py`` validates what acceptance publishes; this module owns ``adhoc/``
itself -- the accept lock, ``job.json``, the job lock, the states read out of them, and every
removal (docs/design/07-job-scheduler.md「アドホックジョブ」, docs/design/09-result-store.md「`adhoc/`」).

Judging a state means reading ``job.json``, trying the job lock and comparing the clock to the
start deadline, and every one of those -- ``get_operation_status`` included -- happens inside the
accept lock: read and decide outside it, and a worker starts between the two, turning a job that
is running into one judged expired. The same lock is what ``started_at`` and ``abandoned_at`` are
written inside, so a job the lock holder judged expired can never start afterwards. Functions
whose docstrings say "caller holds the accept lock" rely on the caller; :func:`accept_lock` and
:func:`purge_expired_jobs` are the two that take it themselves.
"""

from __future__ import annotations

import contextlib
import json
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from atoami.atomic_io import atomic_write_json, read_text_with_retry, utc_now
from atoami.core.case import load_case_manifest
from atoami.core.operation_control import is_safe_operation_id
from atoami.core.operation_log import (
    ACTOR_ORIGIN_CLI,
    OperationEntry,
    OperationLogUnreadableError,
    append_operation_entry,
    has_operation_entry,
    record_operation_aborted,
)
from atoami.core.output_links import require_no_links
from atoami.runners import file_lock

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
    from pathlib import Path

ADHOC_DIRNAME = "adhoc"

#: The directory of a dump job that Volatility writes into (``-o``); promotion moves it into the case (docs/design/09-result-store.md).
DUMP_FILES_DIRNAME = "files"
ACCEPT_LOCK_FILENAME = "accept.lock"
JOB_JSON_FILENAME = "job.json"
JOB_LOCK_FILENAME = "job.lock"
RESULT_JSONL_FILENAME = "result.jsonl"

#: A worker never starts later than this after acceptance, so an operation with no ``started_at``
#: past it is answered about as good as dead (docs/mcp/07-tool-catalog.md「状態の導出」).
START_DEADLINE_SECONDS = 60

E_OPERATION_WORKER_EXITED_BEFORE_START = "E_OPERATION_WORKER_EXITED_BEFORE_START"
E_OPERATION_RECORD_INCOMPLETE = "E_OPERATION_RECORD_INCOMPLETE"


class JobState(StrEnum):
    """The four states of docs/design/07-job-scheduler.md「ジョブの状態」."""

    PENDING = "pending"
    RUNNING = "running"
    FINISHED = "finished"
    EXPIRED = "expired"


#: Active means the job is started or about to be: operations deleting what the job reads refuse
#: a target with one of these (docs/design/07-job-scheduler.md「削除する操作との排他」).
ACTIVE_STATES = frozenset({JobState.PENDING, JobState.RUNNING})

#: The acceptance record's ``details.operation`` of a job.
#: A search of the whole case for indicators (docs/mcp/06「IOCの一括検索」): a job without a host or an artifact of its own.
SEARCH_OPERATION = "indicator_search"
JOB_OPERATIONS = ("adhoc_analysis", "adhoc_derivation", SEARCH_OPERATION)


class WorkerStart(StrEnum):
    """What :func:`worker_start_check` decided about the worker asking."""

    STARTED = "started"
    ABANDONED = "abandoned"
    GONE = "gone"


@dataclass(frozen=True)
class MemoryPluginStatus:
    """The ``state`` and ``error_code`` of docs/mcp/07-tool-catalog.md「状態の導出」lines 4-7."""

    state: str
    error_code: str | None


@dataclass(frozen=True)
class JobPurgeResult:
    """Why a target purge did not clear the field: ``active`` blocks the caller's operation,
    ``undeleted`` is an expired or finished directory that would not go and stays for the next occasion.
    ``searches`` are the indicator searches with a result that the purge takes with it (or, on a dry run, would)."""

    active: list[str] = field(default_factory=list)
    undeleted: list[str] = field(default_factory=list)
    searches: list[str] = field(default_factory=list)


def adhoc_dir(case_dir: Path) -> Path:
    return case_dir / ADHOC_DIRNAME


def accept_lock_path(case_dir: Path) -> Path:
    return adhoc_dir(case_dir) / ACCEPT_LOCK_FILENAME


def job_dir(case_dir: Path, operation_id: str) -> Path:
    """One job directory inside ``adhoc/``, and never anything else.

    ``is_safe_operation_id`` checks the character set written for request file names, where ``.``
    and ``..`` cannot appear as a whole name; addressed as a bare directory component they would
    step out of ``adhoc/``, so the two are refused here before every path helper and removal.
    """
    if operation_id in {".", ".."} or not is_safe_operation_id(operation_id):
        msg = f"operation_id is not usable as a directory name: {operation_id!r}"
        raise ValueError(msg)
    return adhoc_dir(case_dir) / operation_id


def job_json_path(case_dir: Path, operation_id: str) -> Path:
    return job_dir(case_dir, operation_id) / JOB_JSON_FILENAME


def job_lock_path(case_dir: Path, operation_id: str) -> Path:
    """The job's lock, to be opened: a link on the way to it raises (ADR-0305)."""
    path = job_dir(case_dir, operation_id) / JOB_LOCK_FILENAME
    require_no_links(case_dir, path)
    return path


def result_jsonl_path(case_dir: Path, operation_id: str) -> Path:
    return job_dir(case_dir, operation_id) / RESULT_JSONL_FILENAME


@contextmanager
def accept_lock(case_dir: Path) -> Iterator[None]:
    """Hold the case's job accept lock, serializing validation-and-publish, start-and-expire and removal checks.

    Creates ``adhoc/accept.lock`` and never removes it, creating only the ``adhoc/`` directory
    under the existing case directory -- an acceptance or a delayed worker arriving after a
    delete-case must not re-grow the deleted case (AHM-021「ケースディレクトリを作り直さない」) and
    instead fails with ``FileNotFoundError``. A reader that only wants to answer a status must
    first check whether the file exists at all: a case that never accepted a job has no lock file
    and must not grow one just to be asked (docs/mcp/07-tool-catalog.md「状態の導出」).
    """
    require_no_links(case_dir, accept_lock_path(case_dir))
    adhoc_dir(case_dir).mkdir(exist_ok=True)
    with file_lock.exclusive(accept_lock_path(case_dir)):
        yield


def job_lock_held(case_dir: Path, operation_id: str) -> bool:
    """Whether a worker holds the job lock. Holding it is being alive: the OS drops the lock however the holder dies.

    Tries the lock and, when free, releases it and closes the handle right away -- on Windows a
    file with a locked open handle cannot be deleted, and a removal that kept the lock would
    fail against a job nobody runs anymore.
    """
    lock = job_lock_path(case_dir, operation_id)
    return lock.exists() and not file_lock.try_exclusive(lock)


def _stamp(now: datetime | None) -> str:
    return (utc_now() if now is None else now).isoformat().replace("+00:00", "Z")


def create_job(  # noqa: PLR0913 -- the fields acceptance publishes, stored verbatim
    case_dir: Path,
    *,
    operation_id: str,
    host_id: str | None,
    artifact_id: str | None,
    operation: str,
    tool: str,
    args: dict[str, Any],
    basis: list[dict[str, Any]] | None = None,
    max_bytes: int | None = None,
    path: str | None = None,
    input_ref: dict[str, Any] | None = None,
    ref_max_bytes: int | None = None,
    rule_set: dict[str, Any] | None = None,
    max_output_bytes: int | None = None,
    max_memory_mb: int | None = None,
    max_output_files: int | None = None,
    emulation_seconds: int | None = None,
    max_report_bytes: int | None = None,
    extra: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Create the job directory and ``job.json`` with the fields acceptance stores; caller holds the accept lock.

    The caller published the acceptance record in the same lock (docs/mcp/06-evidence-access.md
    「受理の条件」); the whole directory disappears again when that record could not be written.
    ``args`` is the request's plugin arguments as the worker will read them (docs/design/03-data-model.md).
    ``operation`` is ``adhoc_analysis`` or ``adhoc_derivation``, which the worker and ``list_adhoc_jobs`` read back.
    ``basis`` is the request's validated ``{operation_id, row}`` list (docs/mcp/06-evidence-access.md「根拠の記録」), kept as given.
    ``max_bytes`` is given for a dump job only (``start_adhoc_derivation``) and is what marks the job as one: the most it may write.
    ``path`` is given for a job that reads one file of the artifact only: the file's path inside it, as the request named it.
    ``input_ref`` is given instead of ``path`` for a job whose input is a value a tool returned: the reference as the request wrote it.
    ``ref_max_bytes`` goes with it: the largest value the detached worker may read for it (``mcp.adhoc.refs.max_bytes`` when it was accepted).
    ``rule_set`` is given for a ``yara_x.scan`` job that names a rule set: its ``name``, the ``path`` the server resolved it to and,
    for YARA Forge, its ``version``; the worker adds the ``sha256`` of the compiled rules when it finishes.
    ``max_output_bytes``, ``max_memory_mb`` and ``max_output_files`` are given for a ``cyberchef.bake`` job only: the bounds of ``mcp.adhoc.cyberchef`` it runs
    under, which the detached worker cannot read from the server's configuration. A ``speakeasy.emulate`` job also gets ``max_memory_mb``
    and the two it alone has: ``emulation_seconds`` (the emulator's own limit) and ``max_report_bytes``.
    ``extra`` is what only an indicator search keeps: the tasks expected of the case and ``skips_extraction``.
    """
    job: dict[str, Any] = {
        "operation_id": operation_id,
        "host_id": host_id,
        "artifact_id": artifact_id,
        "operation": operation,
        "tool": tool,
        "args": args,
        "basis": [] if basis is None else basis,
        "accepted_at": _stamp(now),
    }
    # What only some jobs have; a field that was not given is not stored.
    optional = {
        "max_bytes": max_bytes,
        "path": path,
        "input_ref": input_ref,
        "ref_max_bytes": ref_max_bytes,
        "rule_set": rule_set,
        "max_output_bytes": max_output_bytes,
        "max_memory_mb": max_memory_mb,
        "max_output_files": max_output_files,
        "emulation_seconds": emulation_seconds,
        "max_report_bytes": max_report_bytes,
    }
    job.update({name: value for name, value in optional.items() if value is not None})
    job.update(extra or {})
    require_no_links(case_dir, job_dir(case_dir, operation_id))
    job_dir(case_dir, operation_id).mkdir()
    atomic_write_json(job_json_path(case_dir, operation_id), job)
    return job


def read_job(case_dir: Path, operation_id: str) -> dict[str, Any] | None:
    """Return the stored fields of ``job.json``, or None when the job directory is gone.

    A ``job.json`` that will not parse answers as a deleted one: the status derivation calls the
    operation ``indeterminate`` and no worker starts from it, which is where both already end up.
    """
    try:
        return json.loads(read_text_with_retry(job_json_path(case_dir, operation_id), missing_waits=()))
    except (OSError, ValueError):
        return None


def update_job(case_dir: Path, operation_id: str, **fields: Any) -> dict[str, Any]:  # noqa: ANN401 -- JSON scalars, the arrays job.json keeps, and datetimes to store as its timestamp text
    """Replace all of ``job.json`` with the stored fields plus ``fields``, atomically; caller holds the accept lock.

    A ``datetime`` field is stored as the trailing-Z text the rest of the store uses, so the
    injected clock a caller passes is what lands in the file.
    """
    job = read_job(case_dir, operation_id)
    if job is None:
        msg = f"job.json is gone for operation {operation_id}"
        raise FileNotFoundError(msg)
    for key, value in fields.items():
        job[key] = _stamp(value) if isinstance(value, datetime) else value
    atomic_write_json(job_json_path(case_dir, operation_id), job)
    return job


def _parse(stored: str) -> datetime:
    return datetime.fromisoformat(stored)


def job_state(case_dir: Path, operation_id: str, job: dict[str, Any], *, now: datetime | None = None, lock_held: bool | None = None) -> JobState:
    """Decide the state table of docs/design/07-job-scheduler.md「ジョブの状態」. Caller holds the accept lock.

    The state is asked by the job directory's name, not by what ``job.json`` claims, so a stored
    field can never aim the job-lock check at somebody else's directory. The job lock answers for
    a job that started; the deadline answers for one that never did, so a delayed worker holding
    the job lock while it waits for this lock cannot keep an expired job from being expired.

    A caller that already observed the lock -- as status derivation must, to keep the observation
    and its log read in one order -- passes ``lock_held`` and no second observation happens.
    """
    now = utc_now() if now is None else now
    if job.get("started_at") is not None:
        held = job_lock_held(case_dir, operation_id) if lock_held is None else lock_held
        return JobState.RUNNING if held else JobState.FINISHED
    if job.get("abandoned_at") is not None:
        return JobState.EXPIRED
    if now - _parse(job["accepted_at"]) > timedelta(seconds=START_DEADLINE_SECONDS):
        return JobState.EXPIRED
    return JobState.PENDING


def adhoc_job_status(case_dir: Path, operation_id: str, *, now: datetime | None = None, lock_held: bool | None = None) -> MemoryPluginStatus:
    """Answer lines 4-7 of docs/mcp/07-tool-catalog.md「状態の導出」for an operation with no ``adhoc_analysis_finish`` yet.

    The caller took the accept lock, checked that the finish record is absent, and passes the
    same ``now`` it compared nothing else with; the worker that starts in this very moment holds
    the same lock, so either it wrote ``started_at`` before this read or it will not until after.
    A line 1-3 answer (the finish record) belongs to the status derivation, not here.
    """
    job = read_job(case_dir, operation_id)
    if job is None:
        return MemoryPluginStatus("indeterminate", E_OPERATION_RECORD_INCOMPLETE)
    state = job_state(case_dir, operation_id, job, now=now, lock_held=lock_held)
    if state is JobState.RUNNING:
        return MemoryPluginStatus("running", None)
    if state is JobState.FINISHED:
        return MemoryPluginStatus("indeterminate", E_OPERATION_RECORD_INCOMPLETE)
    if state is JobState.PENDING:
        return MemoryPluginStatus("accepted", None)
    return MemoryPluginStatus("failed", E_OPERATION_WORKER_EXITED_BEFORE_START)


def is_job_end(entry: OperationEntry, operation: str) -> bool:
    """Whether ``entry`` is an end record of a job whose acceptance names ``operation``."""
    return entry.event_type in {f"{operation}_finish", "operation_aborted"}


def deciding_end(ends: Sequence[OperationEntry]) -> tuple[Literal["completed", "canceled", "failed"], OperationEntry]:
    """Lines 1-3 of docs/mcp/07-tool-catalog.md「状態の導出」: the state the end records give, and the record that decided it.

    ``ends`` is not empty and is in the log's order.
    """
    finished = [entry for entry in ends if entry.event_type != "operation_aborted"]
    completed = next((entry for entry in finished if entry.result_status == "success"), None)
    if completed is not None:
        return "completed", completed
    canceled = next((entry for entry in finished if entry.result_status == "failed" and (entry.error_code or "").startswith("E_CANCELED_")), None)
    return ("canceled", canceled) if canceled is not None else ("failed", ends[-1])


def job_worker_alive(case_dir: Path, operation_id: str) -> bool:
    """Whether the worker of a job already seen started still holds its lock; never waits and creates nothing.

    Only for waiting on such a job: its lock is taken once and never again, so no accept lock is needed to read it,
    and somebody else holding the accept lock cannot keep an ended job looking alive. A job or a case that is gone
    has no worker to wait for.
    """
    try:
        return not file_lock.try_exclusive(job_lock_path(case_dir, operation_id), create=False)
    except FileNotFoundError:
        return False


@dataclass(frozen=True)
class ActiveJob:
    """One accepted or running job, as ``status`` shows it."""

    operation_id: str
    operation: str
    tool: str
    #: Both ``None`` for an indicator search, which is of the whole case.
    host_id: str | None
    artifact_id: str | None
    state: Literal["accepted", "running"]
    accepted_at: str


@dataclass(frozen=True)
class ActiveJobListing:
    """What :func:`list_active_jobs` found, and what it could not judge: a whole-case ``failure``, or single ``unchecked`` jobs."""

    jobs: list[ActiveJob] = field(default_factory=list)
    unchecked: dict[str, str] = field(default_factory=dict)
    failure: str | None = None


def list_active_jobs(case_dir: Path, *, now: datetime | None = None) -> ActiveJobListing:
    """The active jobs of the case, oldest acceptance first, without creating or writing anything (docs/design/11-entrypoints.md「`status`表示仕様」).

    Judged from ``job.json`` and the job lock only, inside the accept lock. The operation log is not opened, because SQLite
    may create files beside it even to read it. A case without an accept lock file has never held a job.
    """
    found: list[tuple[datetime, ActiveJob]] = []
    unchecked: dict[str, str] = {}
    try:
        require_no_links(case_dir, accept_lock_path(case_dir))
        with file_lock.exclusive(accept_lock_path(case_dir), create=False):
            now = utc_now() if now is None else now
            for name in _job_directories(case_dir):
                try:
                    active = _active_job(case_dir, name, now=now)
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    unchecked[name] = f"job.json is not usable ({type(exc).__name__}: {exc})"
                    continue
                if active is not None:
                    found.append(active)
    except FileNotFoundError:
        return ActiveJobListing()
    except (OSError, ValueError) as exc:
        return ActiveJobListing(failure=str(exc))
    found.sort(key=lambda item: (item[0], item[1].operation_id))
    return ActiveJobListing(jobs=[job for _, job in found], unchecked=unchecked)


def _active_job(case_dir: Path, operation_id: str, *, now: datetime) -> tuple[datetime, ActiveJob] | None:
    """One job directory's entry in the listing, or None when it holds no active job. Caller holds the accept lock."""
    try:
        job = json.loads(read_text_with_retry(job_json_path(case_dir, operation_id), missing_waits=()))
    except FileNotFoundError:
        return None  # what is left of a removal
    except OSError as exc:
        # This job's file only: a lock that will not open is what stops the whole listing.
        msg = f"job.json could not be read: {exc}"
        raise ValueError(msg) from exc
    if not isinstance(job, dict):
        msg = "not an object"
        raise TypeError(msg)
    if job.get("finished_at") is not None or job.get("abandoned_at") is not None:
        return None
    held = False
    if job.get("started_at") is not None:
        with contextlib.suppress(FileNotFoundError):
            held = not file_lock.try_exclusive(job_lock_path(case_dir, operation_id), create=False)
    state = job_state(case_dir, operation_id, job, now=now, lock_held=held)
    if state not in ACTIVE_STATES:
        return None
    fields = {name: job[name] for name in ("operation", "tool", "host_id", "artifact_id", "accepted_at")}
    nameless = ("host_id", "artifact_id") if fields["operation"] == SEARCH_OPERATION else ()
    if not all(value is None if name in nameless else isinstance(value, str) for name, value in fields.items()):
        msg = "a field is not text"
        raise TypeError(msg)
    accepted = ActiveJob(operation_id=operation_id, state="running" if state is JobState.RUNNING else "accepted", **fields)
    at = _parse(accepted.accepted_at)
    if at.tzinfo is None:
        msg = "accepted_at has no time zone"
        raise ValueError(msg)
    return at.astimezone(UTC), accepted


def abandon_job(  # noqa: PLR0913 -- the fields one abandonment needs and the three words its record carries
    case_dir: Path,
    *,
    case_id: str,
    operation_id: str,
    job: dict[str, Any],
    actor_username: str,
    now: datetime | None,
    actor_origin: str = ACTOR_ORIGIN_CLI,
    error_code: str = E_OPERATION_WORKER_EXITED_BEFORE_START,
    message: str = "the ad-hoc job expired before its worker started",
) -> None:
    """Write ``abandoned_at`` once and record ``operation_aborted`` once, for a job that expired without starting.

    Caller holds the accept lock. Idempotent in both halves: a job that already carries ``abandoned_at`` keeps it,
    and a record already in the log is not written again, so a call that finds only one of the two repairs the other.
    """
    if job.get("abandoned_at") is None:
        job["abandoned_at"] = _stamp(now)
        atomic_write_json(job_json_path(case_dir, operation_id), job)
    try:
        recorded = has_operation_entry(case_dir=case_dir, event_type="operation_aborted", result_status="failed", operation_id=operation_id)
    except OperationLogUnreadableError:
        # A log that will not open cannot show the entry is missing, and could not take it either;
        # the status derivation already reports such a log rather than pretending it is empty.
        recorded = True
    if not recorded:
        record_operation_aborted(
            case_dir=case_dir,
            case_id=case_id,
            operation_id=operation_id,
            actor_username=actor_username,
            actor_origin=actor_origin,
            error_code=error_code,
            message=message,
        )


def worker_start_check(  # noqa: PLR0913 -- the job's address and the actor its abandonment would be recorded under
    case_dir: Path, *, case_id: str, operation_id: str, actor_username: str, actor_origin: str = ACTOR_ORIGIN_CLI, now: datetime | None = None
) -> WorkerStart:
    """Decide whether the worker holding the job lock may start. Caller holds the accept lock (docs/mcp/06-evidence-access.md「ジョブの実行」step 2).

    A deleted job directory is ``gone``; an expired one gets ``abandoned_at`` and one
    ``operation_aborted`` -- no second copy when it already carries either -- and never reaches
    Volatility; a worker delayed past the deadline starts neither. Anything else writes
    ``started_at`` and starts, and that write inside this lock is what makes an expired job
    unable to start afterwards.
    """
    now = utc_now() if now is None else now
    job = read_job(case_dir, operation_id)
    if job is None:
        return WorkerStart.GONE
    state = job_state(case_dir, operation_id, job, now=now)
    if state is JobState.EXPIRED:
        abandon_job(case_dir, case_id=case_id, operation_id=operation_id, job=job, actor_username=actor_username, actor_origin=actor_origin, now=now)
        return WorkerStart.ABANDONED
    if state is JobState.PENDING:
        update_job(case_dir, operation_id, started_at=_stamp(now))
    return WorkerStart.STARTED


def _job_directories(case_dir: Path) -> list[str]:
    base = adhoc_dir(case_dir)
    if not base.is_dir():
        return []
    return sorted(entry.name for entry in base.iterdir() if entry.is_dir() and is_safe_operation_id(entry.name))


def is_search(job: Mapping[str, Any]) -> bool:
    return job.get("operation") == SEARCH_OPERATION


def _search_in_scope(job: dict[str, Any], host_id: str | None, artifact_ids: Collection[str] | None) -> bool:
    """A search that may still run reads the whole case; one that ended is of the sources it read (06章「結果の削除」)."""
    if (host_id is None and artifact_ids is None) or (job.get("finished_at") is None and job.get("abandoned_at") is None):
        return True
    return any(
        record.get("read")
        and (host_id is None or record["source"].get("host_id") == host_id)
        and (artifact_ids is None or record["source"].get("artifact_id") in artifact_ids)
        for record in job.get("sources") or []
    )


def _in_scope(job: dict[str, Any], host_id: str | None, artifact_ids: Collection[str] | None) -> bool:
    if is_search(job):
        return _search_in_scope(job, host_id, artifact_ids)
    if artifact_ids is not None:
        return job.get("artifact_id") in artifact_ids and (host_id is None or job.get("host_id") == host_id)
    return host_id is None or job.get("host_id") == host_id


def find_active_jobs(
    case_dir: Path,
    *,
    host_id: str | None = None,
    artifact_id: str | None = None,
    include: Callable[[dict[str, Any]], bool] | None = None,
    now: datetime | None = None,
) -> list[str]:
    """List the operation IDs of active jobs in scope (one artifact, one host, or the whole case). Caller holds the accept lock.

    Acceptance counts these against the limit of the job's own kind (``mcp.adhoc.memory.max_concurrent`` or
    ``mcp.adhoc.files.max_concurrent``) and narrows them with ``include``, which is given each job's ``job.json``;
    a deleting operation refuses its target over all of them.
    """
    active = []
    for name in _job_directories(case_dir):
        job = read_job(case_dir, name)
        if job is None or not _in_scope(job, host_id, None if artifact_id is None else {artifact_id}) or (include is not None and not include(job)):
            continue
        if job_state(case_dir, name, job, now=now) in ACTIVE_STATES:
            active.append(name)
    return active


def delete_job_dir(case_dir: Path, *, case_id: str, operation_id: str, actor_username: str, now: datetime | None = None) -> bool:
    """Run steps 1-3 of docs/design/07-job-scheduler.md「ジョブディレクトリの削除」. Caller holds the accept lock.

    Confirms the job is neither running nor about-to-start (trying the job lock and closing it
    again), expires an abandoned-at-absent job that never started, and removes the directory. A
    directory a delayed worker keeps open on Windows, and a job that cannot be given its
    ``abandoned_at``, are left in place and answered False -- not an error to raise, only a reason
    to try again at the next occasion.
    """
    now = utc_now() if now is None else now
    require_no_links(case_dir, job_dir(case_dir, operation_id), tree=True)
    job = read_job(case_dir, operation_id)
    if job is not None and job_state(case_dir, operation_id, job, now=now) in ACTIVE_STATES:
        return False
    if job is not None and job.get("started_at") is None:
        try:
            abandon_job(case_dir, case_id=case_id, operation_id=operation_id, job=job, actor_username=actor_username, now=now)
        except OSError:
            return False
    directory = job_dir(case_dir, operation_id)
    if not directory.exists():
        return True
    try:
        shutil.rmtree(directory)
    except OSError:
        return False
    return not directory.exists()


def purge_target_jobs(  # noqa: PLR0913 -- the scope and dry-run switch the deleting operations hand down
    case_dir: Path,
    *,
    case_id: str,
    actor_username: str,
    host_id: str | None = None,
    artifact_id: str | None = None,
    artifact_ids: Collection[str] | None = None,
    dry_run: bool = False,
    extraction: bool = False,
    now: datetime | None = None,
) -> JobPurgeResult:
    """Step 2 of docs/design/07-job-scheduler.md「削除する操作との排他」for one target. Caller holds the accept lock.

    Every in-scope job is judged before anything is removed: one active job refuses the whole
    purge, and a refused purge must leave the target as the caller's refusal response found it,
    so a refused delete takes none of the target's finished jobs with it. Only when the active
    list came back empty are the rest removed with :func:`delete_job_dir`, and a directory that
    would not go is reported undeleted without failing the purge. ``dry_run`` only reports.
    ``artifact_id`` and ``artifact_ids`` together name the artifacts whose jobs are in scope: the target and the artifacts
    that go with it (the extractions of a deleted image, the dumps of a deleted memory image).
    ``extraction`` says the caller is ``extract``: a search accepted while one was running (``skips_extraction``) reads nothing it can
    remove, and does not stand in its way while active.
    A leftover directory without a readable ``job.json`` belongs to no host and no artifact, so
    a scoped purge leaves it to a whole-case one.
    """
    scoped = None if artifact_id is None and artifact_ids is None else {*([artifact_id] if artifact_id is not None else []), *(artifact_ids or ())}
    active: list[str] = []
    removable: list[str] = []
    searches: list[str] = []
    for name in _job_directories(case_dir):
        job = read_job(case_dir, name)
        if job is None and (host_id is not None or scoped is not None):
            continue
        if job is not None and not _in_scope(job, host_id, scoped):
            continue
        if job is not None and job_state(case_dir, name, job, now=now) in ACTIVE_STATES:
            if not (extraction and job.get("skips_extraction")):
                active.append(name)
            continue
        removable.append(name)
        if job is not None and is_search(job) and result_jsonl_path(case_dir, name).is_file():
            searches.append(name)
    if active or dry_run:
        return JobPurgeResult(active=active, searches=[] if active else searches)
    for name in removable:
        require_no_links(case_dir, job_dir(case_dir, name), tree=True)
    undeleted = [
        name for name in removable if not delete_job_dir(case_dir, case_id=case_id, operation_id=name, actor_username=actor_username, now=now)
    ]
    return JobPurgeResult(undeleted=undeleted, searches=[name for name in searches if name not in undeleted])


@dataclass(frozen=True)
class JobDeletion:
    """What :func:`delete_jobs` found: the ids it could not act on, or the jobs it deleted (or would delete, for a dry run)."""

    missing: list[str] = field(default_factory=list)
    active: list[str] = field(default_factory=list)
    #: ``operation_id -> referenced_by``: the active jobs whose ``input_ref`` points at the job, and the registered artifacts whose
    #: ``derived_from.basis`` or ``derived_from.input_ref`` does.
    referenced: dict[str, list[str]] = field(default_factory=dict)
    undeleted: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)

    @property
    def refused(self) -> bool:
        return bool(self.missing or self.active or self.referenced or self.undeleted)


def delete_jobs(  # noqa: PLR0913 -- the case, the ids, the actor and the dry-run switch of one ``delete-adhoc-job``
    case_dir: Path,
    *,
    case_id: str,
    operation_ids: list[str],
    actor_username: str,
    dry_run: bool = False,
    now: datetime | None = None,
) -> JobDeletion:
    """Delete the named jobs' directories, all or none (docs/design/07-job-scheduler.md「`delete-adhoc-job`」). Caller holds the accept lock.

    A job without a directory is ``missing``, an active one is ``active`` and one that an active job's ``input_ref`` or a registered
    artifact's ``derived_from.basis`` / ``derived_from.input_ref`` points at is ``referenced`` (the consumer has to end, or the artifact
    be deleted, first); any of them refuses the whole request before anything is removed. The active jobs are looked at first and
    ``case.yaml`` after: a promotion writes ``case.yaml`` before it releases its job lock, so a consumer that is not active at the first
    look has already registered at the second, and neither sees it only if the order is reversed. A directory that will not go (Windows, a delayed worker's open ``job.lock``) is ``undeleted``
    and stays for the next occasion. Each deletion is recorded as ``adhoc_job_delete`` under the job's own
    ``operation_id`` and host and artifact, best-effort like every record of a job; ``case.yaml`` is not written.
    """
    for name in operation_ids:
        require_no_links(case_dir, job_dir(case_dir, name), tree=True)
    missing = [name for name in operation_ids if not job_dir(case_dir, name).is_dir()]
    jobs = {name: read_job(case_dir, name) for name in operation_ids if name not in missing}
    active = [name for name, job in jobs.items() if job is not None and job_state(case_dir, name, job, now=now) in ACTIVE_STATES]
    pending = _active_consumers(case_dir, list(jobs), now=now)
    registered = _manifest_references(case_dir, list(jobs))
    referenced = {name: sorted({*pending.get(name, []), *registered.get(name, [])}) for name in {*pending, *registered}}
    if missing or active or referenced or dry_run:
        return JobDeletion(missing=missing, active=active, referenced=referenced, deleted=[] if missing or active or referenced else list(jobs))
    undeleted: list[str] = []
    deleted: list[str] = []
    for name, job in jobs.items():
        if not delete_job_dir(case_dir, case_id=case_id, operation_id=name, actor_username=actor_username, now=now):
            undeleted.append(name)
            continue
        deleted.append(name)
        with contextlib.suppress(OSError):
            append_operation_entry(
                case_dir=case_dir,
                case_id=case_id,
                event_type="adhoc_job_delete",
                result_status="success",
                actor_username=actor_username,
                actor_origin=ACTOR_ORIGIN_CLI,
                operation_id=name,
                host_id=None if job is None else job.get("host_id"),
                artifact_id=None if job is None else job.get("artifact_id"),
                message="ad-hoc job deleted",
            )
    return JobDeletion(undeleted=undeleted, deleted=deleted)


def _adhoc_target(job: dict[str, Any]) -> str | None:
    """The ``operation_id`` an ``input_ref`` of the ``adhoc`` form points at, or ``None`` for a job (or definition) with another input."""
    reference = job.get("input_ref")
    body = reference.get("adhoc") if isinstance(reference, dict) else None
    return body.get("operation_id") if isinstance(body, dict) and isinstance(body.get("operation_id"), str) else None


def _active_consumers(case_dir: Path, operation_ids: list[str], *, now: datetime | None) -> dict[str, list[str]]:
    """The active jobs (from waiting to start until the promotion ends) whose ``input_ref`` points at each of ``operation_ids``."""
    wanted = set(operation_ids)
    found: dict[str, list[str]] = {}
    for name in _job_directories(case_dir):
        job = read_job(case_dir, name)
        target = None if job is None else _adhoc_target(job)
        if job is not None and target in wanted and job_state(case_dir, name, job, now=now) in ACTIVE_STATES:
            found.setdefault(str(target), []).append(name)
    return {target: sorted(consumers) for target, consumers in found.items()}


def _manifest_references(case_dir: Path, operation_ids: list[str]) -> dict[str, list[str]]:
    """The registered artifacts whose ``metadata.derived_from.basis`` or ``derived_from.input_ref`` names each of ``operation_ids``, read from ``case.yaml``."""
    wanted = set(operation_ids)
    manifest = load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)
    referenced: dict[str, list[str]] = {}
    for host in manifest.hosts:
        for artifact in host.artifacts:
            derived = artifact.metadata.get("derived_from")
            basis = derived.get("basis") if isinstance(derived, dict) else None
            for entry in basis if isinstance(basis, list) else []:
                if isinstance(entry, dict) and entry.get("operation_id") in wanted:
                    referenced.setdefault(entry["operation_id"], []).append(artifact.artifact_id)
            target = _adhoc_target(derived) if isinstance(derived, dict) else None
            if target in wanted:
                referenced.setdefault(str(target), []).append(artifact.artifact_id)
    return {operation_id: sorted(set(artifact_ids)) for operation_id, artifact_ids in referenced.items()}


def purge_expired_jobs(case_dir: Path, *, case_id: str, actor_username: str, now: datetime | None = None) -> None:
    """Remove the directories of jobs that expired without starting (docs/design/07-job-scheduler.md「結果の保持」).

    A finished job keeps its directory until ``delete-adhoc-job`` or a deleting operation removes it; only a job
    that never started has no result to keep, and its acceptance and expiry stay in the operation log. Takes the
    accept lock itself, so ``start_adhoc_analysis`` and ``start_adhoc_derivation`` call it from outside the lock before
    they accept. Anything that cannot be gotten through -- the lock, the listing, or a directory -- stays for the next
    occasion and the sweep returns without raising.
    """
    try:
        with accept_lock(case_dir):
            now = utc_now() if now is None else now
            for name in _job_directories(case_dir):
                # A job behind a link stays for the operator; the sweep goes on with the others.
                with contextlib.suppress(ValueError):
                    job = read_job(case_dir, name)
                    if job is not None and job_state(case_dir, name, job, now=now) is not JobState.EXPIRED:
                        continue
                    delete_job_dir(case_dir, case_id=case_id, operation_id=name, actor_username=actor_username, now=now)
    except OSError:
        return
