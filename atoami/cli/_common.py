# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Common helper functions for CLI commands."""

from __future__ import annotations

import gc
import json
import re
import shutil
import sqlite3
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.atomic_io import atomic_write_json, utc_now_z
from atoami.core.adhoc_jobs import accept_lock, accept_lock_path, find_active_jobs, is_search, purge_target_jobs
from atoami.core.case import (
    AUDIT_ARCHIVE_DIR_NAME,
    WITHDRAWN_DIR_PREFIX,
    ArtifactEntry,
    CaseManifest,
    HostEntry,
    commit_case_manifest,
    extraction_rooted_ids,
    find_artifact_or_none,
    find_host_or_none,
    load_case_manifest,
    require_addressable_case_id,
    require_case_scoped_identifier,
)
from atoami.core.failure import is_disk_full

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Collection

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CASE_DELETE_RETRY_COUNT = 8

#: Case-level log databases preserved when a case is deleted (3.6節・3.7節).
CASE_LOG_FILENAMES = ("operations_log.sqlite", "access_log.sqlite")


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------


def _case_dir(base_dir: Path, case_id: str) -> Path:
    require_addressable_case_id(case_id)
    return base_dir / case_id


def _case_manifest_path(base_dir: Path, case_id: str) -> Path:
    return _case_dir(base_dir, case_id) / "case.yaml"


# ---------------------------------------------------------------------------
# Operation log helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------


def print_json(payload: object) -> None:
    """Write one JSON document to stdout in the shape every CLI response uses.

    Non-ASCII is kept verbatim so Japanese hostnames and paths stay readable, and the
    indent keeps a preview reviewable in a terminal.
    """
    print(json.dumps(payload, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# Error helpers
# ---------------------------------------------------------------------------


def format_error_text(exc: BaseException) -> str:
    """Render a failure the way both the operator and the operation log receive it.

    An exception note carries what happened *beside* the failure -- a cleanup that
    could not finish while another error was already on its way out (15.4節) -- and
    only the traceback formatter ever shows one. A controlled CLI exit prints no
    traceback, so a note left unrendered here is a note nobody sees and nothing
    records.

    The primary message stays first and unchanged, because that is the failure the
    operation is classified by: :func:`_extract_error_code` reads the code off the
    front of this text, and the notes must not be able to displace it.
    """
    return "\n".join([str(exc), *getattr(exc, "__notes__", ())])


def with_full_disk_code(text: str, exc: BaseException) -> str:
    """Return ``text`` under ``E_DISK_FULL`` when the exception chain is a full disk.

    A full disk takes precedence over the code of the stage that failed (ADR-0089
    decision 2): a stage wrapper such as ``E_HOST_VALUES_WRITE_FAILED`` that carries an
    ``ENOSPC`` cause is printed and recorded as ``E_DISK_FULL``, with the stage's own
    text kept behind the code so it stays visible.  Text already named ``E_DISK_FULL``
    (the scheduler and the run lock raise it themselves) is returned untouched.
    """
    if text.startswith("E_DISK_FULL:") or not is_disk_full(exc):
        return text
    return f"E_DISK_FULL: {text}"


def _extract_error_code(message: str) -> str | None:
    if not message.startswith("E_"):
        return None
    maybe_code = message.split(":", maxsplit=1)[0].strip()
    if not maybe_code.startswith("E_"):
        return None
    return maybe_code


# ---------------------------------------------------------------------------
# Preview and confirmation helpers
# ---------------------------------------------------------------------------


def dry_run_preview(  # noqa: PLR0913 -- one parameter per element the response contract defines
    *,
    action: str,
    case_id: str,
    impact: dict[str, object],
    host_id: str | None = None,
    artifact_id: str | None = None,
    warnings: list[str] | None = None,
    requires_confirm: bool = True,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build the response every ``--dry-run`` returns (11.2節「dry-runレスポンス要素」).

    Written once so the element list cannot drift between the commands that share it:
    each caller supplies only its own ``impact`` and identifiers. ``extra`` carries the
    keys one operation adds on its own (``audit_archive_dir`` for delete-case,
    ``volumes`` and ``path_length`` for extract) and sits ahead of ``impact``.
    """
    preview: dict[str, object] = {"mode": "dry-run", "action": action, "case_id": case_id}
    if host_id is not None:
        preview["host_id"] = host_id
    if artifact_id is not None:
        preview["artifact_id"] = artifact_id
    preview |= extra or {}
    preview["impact"] = impact
    preview["warnings"] = warnings or []
    preview["requires_confirm"] = requires_confirm
    return preview


def require_confirm(args: argparse.Namespace, *, operation: str, note: str = "") -> None:
    """Refuse an irreversible change that was not confirmed (4.4〜4.6節).

    ``--dry-run`` returns before reaching this; running without it has to be
    acknowledged, because the results being replaced cannot be recovered.
    """
    if not args.confirm:
        msg = f"E_INPUT_CONFIRM_REQUIRED: --confirm is required for actual {operation}{note}"
        raise RuntimeError(msg)


# ---------------------------------------------------------------------------
# Ad-hoc job exclusion for deleting operations
# ---------------------------------------------------------------------------


def refuse_unremovable_adhoc_jobs(  # noqa: PLR0913 -- one parameter per element the step-2 sweep needs
    case_dir: Path,
    *,
    case_id: str,
    actor_username: str,
    host_id: str | None = None,
    artifact_id: str | None = None,
    artifact_ids: Collection[str] | None = None,
    dry_run: bool = False,
) -> int:
    """Sweep the ad-hoc jobs the target leaves behind, or refuse the operation (docs/design/07-job-scheduler.md「削除する操作との排他」).

    The caller holds the case lock; this takes the job-acceptance lock only for the duration
    of the sweep and releases it before returning, so the actual removal the caller performs
    afterwards never races the acceptance lock. Active jobs and job directories that will not
    go make the operation refuse with ``E_STATE_CONFLICT_RUNNING`` naming the operation IDs;
    a dry-run is refused by the same condition without removing anything.

    ``artifact_ids`` names the artifacts that go down with the target (the extractions of a deleted image, the dumps of a
    deleted memory image): their jobs are swept, or refuse the operation, in the same way.

    The real sweep (``dry_run=False``) is called only after the command's ``--confirm``
    requirement passed: a request refused for want of confirmation must neither lose a
    finished job's results nor write a job's abandonment.

    Returns how many indicator search results go (or, on a dry run, would go) with the target.
    """
    with accept_lock(case_dir):
        result = purge_target_jobs(
            case_dir,
            case_id=case_id,
            actor_username=actor_username,
            host_id=host_id,
            artifact_id=artifact_id,
            artifact_ids=artifact_ids,
            dry_run=dry_run,
        )
    if result.active or result.undeleted:
        blocking = sorted(set(result.active + result.undeleted))
        msg = f"E_STATE_CONFLICT_RUNNING: case {case_id} has ad-hoc job(s) that cannot be removed: {', '.join(blocking)}"
        raise RuntimeError(msg)
    return len(result.searches)


def resolve_scope_refusing_adhoc_jobs[T](  # noqa: PLR0913 -- one parameter per element the step-2 sweep needs
    case_dir: Path,
    *,
    case_id: str,
    actor_username: str,
    host_id: str,
    artifact_id: str,
    resolve: Callable[[], tuple[T, Collection[str]]],
    dry_run: bool = False,
) -> tuple[T, int]:
    """Resolve what a deletion takes down and sweep its jobs in the one job-acceptance interval, or refuse the operation.

    ``resolve`` reads ``case.yaml`` again and returns the scope with the ``artifact_id``s that go down with the target. An
    accepted job may still finish and promote a ``derived_files`` while the caller was working, so a scope read earlier can
    miss it. Here the jobs of the scope are judged first and the scope is read again afterwards; the scope is returned once a
    read names the artifacts that were just judged. The second value is what :func:`refuse_unremovable_adhoc_jobs` returns. A job on an artifact of the scope that finished before the judgment has
    promoted before the read, and none can start or be accepted after it (the acceptance lock is held), so the returned scope is complete.
    """
    judged: frozenset[str] | None = None
    searches: set[str] = set()
    with accept_lock(case_dir):
        while True:
            scope, artifact_ids = resolve()
            if judged is not None and judged == frozenset(artifact_ids):
                return scope, len(searches)
            judged = frozenset(artifact_ids)
            result = purge_target_jobs(
                case_dir,
                case_id=case_id,
                actor_username=actor_username,
                host_id=host_id,
                artifact_id=artifact_id,
                artifact_ids=artifact_ids,
                dry_run=dry_run,
            )
            if result.active or result.undeleted:
                blocking = sorted(set(result.active + result.undeleted))
                msg = f"E_STATE_CONFLICT_RUNNING: case {case_id} has ad-hoc job(s) that cannot be removed: {', '.join(blocking)}"
                raise RuntimeError(msg)
            searches.update(result.searches)


def search_results_note(count: int) -> str:
    """What a confirmation says of the indicator search results that go with the target; nothing when none does."""
    return f"; {count} indicator search result(s) that read it will be deleted" if count else ""


def search_results_impact(count: int) -> dict[str, int]:
    return {"would_delete_indicator_search_count": count} if count else {}


def refuse_active_jobs_on_extracted(case_dir: Path, *, case_id: str, host: HostEntry | None) -> None:
    """Refuse ``extract`` and ``prune-extracted`` while a job reads a file of an extraction of ``host``, or of a ``derived_files`` made from one (docs/design/07-job-scheduler.md「入力を消す・置き換える操作」).

    The caller holds the case lock and calls this before it touches an entity or a definition. The job-acceptance lock is
    taken only for the check and released before returning. Whether the run would change the artifact a job reads is not
    asked: that is known only after the extraction has gone on. The dry run is refused by the same condition. A host the
    case does not have has no job to refuse for; the command reports the host itself.
    """
    if host is None or not accept_lock_path(case_dir).exists():
        # A case that never accepted a job has no lock file and must not grow one just to be asked.
        return
    extracted = extraction_rooted_ids(host)
    with accept_lock(case_dir):
        active = find_active_jobs(
            case_dir,
            host_id=host.host_id,
            include=lambda job: not job.get("skips_extraction") if is_search(job) else job.get("artifact_id") in extracted,
        )
    if active:
        msg = (
            f"E_STATE_CONFLICT_RUNNING: case {case_id} has ad-hoc job(s) reading extracted files of host {host.host_id}: {', '.join(sorted(active))}"
        )
        raise RuntimeError(msg)


def count_search_results_of(case_dir: Path, *, case_id: str, actor_username: str, host_id: str, artifact_ids: Collection[str]) -> int:
    """How many indicator search results :func:`drop_adhoc_jobs_of` would take with these artifacts."""
    if not artifact_ids or not accept_lock_path(case_dir).exists():
        return 0
    with accept_lock(case_dir):
        result = purge_target_jobs(
            case_dir, case_id=case_id, actor_username=actor_username, host_id=host_id, artifact_ids=artifact_ids, dry_run=True, extraction=True
        )
    return len(result.searches)


def drop_adhoc_jobs_of(case_dir: Path, *, case_id: str, actor_username: str, host_id: str, artifact_ids: Collection[str]) -> list[str]:
    """Delete the job directories of artifacts whose definitions an operation is about to remove, or refuse the operation.

    The sweep ``delete-artifact`` makes, for an operation that removes definitions as part of its run (``extract``). It runs
    before the removal is published, so a directory that will not go (Windows, a delayed worker's open job lock) refuses the
    operation with ``E_STATE_CONFLICT_RUNNING`` instead of leaving a result for an artifact that is gone. No job can be
    active: the operation holds the case lock, and acceptance refuses a target while it does. A case that never accepted a
    job has no lock file and must not grow one just to be asked. Returns the indicator searches whose results went with them.
    """
    if not artifact_ids or not accept_lock_path(case_dir).exists():
        return []
    with accept_lock(case_dir):
        result = purge_target_jobs(
            case_dir, case_id=case_id, actor_username=actor_username, host_id=host_id, artifact_ids=artifact_ids, extraction=True
        )
    if result.active or result.undeleted:
        blocking = sorted(set(result.active + result.undeleted))
        msg = f"E_STATE_CONFLICT_RUNNING: case {case_id} has ad-hoc job(s) that cannot be removed: {', '.join(blocking)}"
        raise RuntimeError(msg)
    return result.searches


# ---------------------------------------------------------------------------
# Manifest helpers
# ---------------------------------------------------------------------------


def _load_manifest_or_raise(cases_dir: Path, case_id: str) -> tuple[Path, CaseManifest]:
    case_dir = _case_dir(cases_dir, case_id)
    case_manifest_path = _case_manifest_path(cases_dir, case_id)
    if not case_manifest_path.exists():
        msg = f"E_INPUT_NOT_FOUND: case manifest not found: {case_manifest_path}"
        raise FileNotFoundError(msg)
    return case_dir, load_case_manifest(case_manifest_path, base_dir=Path.cwd())


def _commit_manifest(cases_dir: Path, case_id: str, apply: Callable[[CaseManifest], bool | None], *, inputs_may_be_gone: bool = False) -> bool:
    """Apply one change to case.yaml under the manifest lock (7章「ケース定義の書き込みロック」); see :func:`commit_case_manifest`."""
    return commit_case_manifest(_case_manifest_path(cases_dir, case_id), apply, base_dir=Path.cwd(), inputs_may_be_gone=inputs_may_be_gone)


# ---------------------------------------------------------------------------
# Search helpers
# ---------------------------------------------------------------------------


def _require_host(manifest: CaseManifest, host_id: str) -> HostEntry:
    """Return the host entry, or raise the CLI's documented not-found failure.

    ``core.case.find_host`` raises a ``ValueError`` worded for the manifest layer.  The
    CLI contract is a ``FileNotFoundError`` carrying ``E_INPUT_NOT_FOUND`` (11.2節), and
    every command that resolves a ``--host-id`` reports it identically, so the message
    lives here rather than being restated at each call site.
    """
    target_host = find_host_or_none(manifest, host_id)
    if target_host is None:
        msg = f"E_INPUT_NOT_FOUND: host_id not found: {host_id}"
        raise FileNotFoundError(msg)
    return target_host


def _require_artifact(manifest: CaseManifest, host_id: str, artifact_id: str) -> tuple[HostEntry, ArtifactEntry]:
    """Return the (host, artifact) pair, or raise for whichever identifier is missing.

    The two failures are reported separately -- a caller who mistyped ``--host-id``
    should not be told the artifact does not exist -- which is why this resolves both
    halves rather than delegating to ``core.case.find_artifact``.
    """
    target_host = _require_host(manifest, host_id)
    target_artifact = find_artifact_or_none(target_host, artifact_id)
    if target_artifact is None:
        msg = f"E_INPUT_NOT_FOUND: artifact_id not found: {artifact_id}"
        raise FileNotFoundError(msg)
    return target_host, target_artifact


# ---------------------------------------------------------------------------
# Audit archive helpers
# ---------------------------------------------------------------------------


def _audit_archive_case_dir(cases_dir: Path, case_id: str) -> Path:
    """Return ``<cases_dir>/_audit_archive/<case_id>``, which holds the case's generations (9章).

    Named separately because a generation is reached two ways: composed from the parts
    at deletion time, and taken as an already-decided name from a withdrawal record.
    Both have to arrive at the same directory, so both start here.
    """
    return cases_dir / AUDIT_ARCHIVE_DIR_NAME / case_id


def _audit_archive_dir(cases_dir: Path, case_id: str, timestamp: str, operation_id: str) -> Path:
    """Return ``<cases_dir>/_audit_archive/<case_id>/<timestamp>-<operation_id>`` (9章).

    The timestamp alone did not identify a generation. A case ID can be deleted and
    used again, and the two deletions are one name apart only in the second they
    happen: delete, re-create and delete again inside one UTC second -- a scripted
    pipeline does not need luck for that -- and both generations resolved to the same
    archive directory, where the second one's databases overwrote the first one's. The
    history of a case that no longer exists cannot be recovered from anywhere else, so
    it went silently.

    The deleting operation's own ID is what makes the generation unique, and it comes
    from the same UUID that already names the deletion in the log being archived.
    """
    return _audit_archive_case_dir(cases_dir, case_id) / f"{timestamp}-{operation_id}"


#: The generation name :func:`_audit_archive_dir` composes: the UTC second the deletion
#: ran in, and the ``uuid4`` hex :func:`~atoami.core.spawn.new_operation_id` gave it. Kept beside that
#: composition because it is the same decision written down twice, and the pair has to
#: be changed together.
#:
#: A withdrawal record hands a generation name back to be joined rather than rebuilt
#: (:meth:`WithdrawalRecord.archive_dir`), so this is matched against what is stored and
#: never used to re-derive it: a record naming a generation its own writer could not
#: have produced is not addressing that writer's archive. Matching it also settles the
#: name's safety without a second rule -- these characters compose one directory, and
#: none of them is whitespace, a trailing dot, or a separator.
_ARCHIVE_GENERATION_NAME = re.compile(r"\A\d{8}T\d{6}Z-[0-9a-f]{32}\Z")

#: The representation a withdrawal's own operation ID has, as its writer produces it:
#: :func:`~atoami.core.spawn.new_operation_id` is ``uuid4().hex``, and the archive generation above
#: embeds exactly that. Held separately from :func:`is_safe_operation_id`, which is
#: deliberately wider because it addresses a cancellation request file and admits the
#: readable IDs a caller may supply for one.
#:
#: The width mattered here because this ID is the last component of a directory that
#: gets removed. That validator accepts a trailing dot, and Windows resolves
#: ``.deleting-<id>.`` to the existing ``.deleting-<id>`` while ``.deleting-<id>..json``
#: and ``.deleting-<id>.json`` stay two distinct files -- so an altered record could
#: agree with itself, authorise removing another operation's tree, and file the
#: completion under an ID that names no withdrawal. Two identities for one tree, and
#: the canonical retry then recorded the same physical deletion a second time.
_WITHDRAWAL_OPERATION_ID = re.compile(r"\A[0-9a-f]{32}\Z")


def _is_withdrawal_operation_id(value: object) -> bool:
    """Whether ``value`` is spelled the way a withdrawal writes its own operation ID."""
    return isinstance(value, str) and _WITHDRAWAL_OPERATION_ID.match(value) is not None


def require_withdrawal_operation_id(operation_id: str) -> str:
    """Return ``operation_id`` once it is confirmed to name one withdrawal (4.7節).

    Established before either the record or the withdrawn directory is resolved, because
    both are composed from it and the two do not alias alike: rejecting here is what
    keeps a spelling from reaching one of them as itself and the other as some other
    operation's. It rejects rather than normalizes, for the same reason
    :func:`require_case_scoped_identifier` does -- a trimmed ID would no longer be the
    one the caller named, nor the one the record it authorises was written under.
    """
    if not _is_withdrawal_operation_id(operation_id):
        msg = f"E_INPUT_INVALID: operation_id is not the identifier of a withdrawal: {operation_id!r}"
        raise ValueError(msg)
    return operation_id


def _copy_audit_database(source: Path, destination: Path) -> None:
    """Write a consistent copy of one audit database into the archive (4.7節).

    SQLite's own backup is what makes the copy whole. The logs run in WAL mode, and
    copying the main database file is not the same as copying the database: entries
    that are committed but still in the ``-wal`` sidecar live only there until a
    checkpoint moves them. ``PRAGMA wal_checkpoint(TRUNCATE)`` was run first, but a
    checkpoint cannot pass a reader still holding an older snapshot -- the MCP server
    serving the case is exactly such a reader -- and it says so in the row it returns
    rather than by failing. Nothing read that row, so a partial checkpoint looked like
    a complete one and the copy silently lost every entry that had not made it across.

    The backup API reads through the same machinery the database is written by, so
    what lands in the archive is the committed state including the WAL, whoever else
    has the file open. A failure raises, and archival is a precondition of deletion, so
    the case is still there to try again.
    """
    connection = sqlite3.connect(str(source))
    try:
        archived = sqlite3.connect(str(destination))
        try:
            connection.backup(archived)
        finally:
            archived.close()
    finally:
        connection.close()


def _archive_case_logs(*, cases_dir: Path, case_id: str, timestamp: str, operation_id: str) -> Path:
    """Copy the case audit logs out of the case directory before it is deleted (4.7節).

    Each log is copied as a consistent database snapshot rather than as a file
    (:func:`_copy_audit_database`). ``access_log.sqlite`` only exists once the MCP
    server has served the case, so a missing file is normal and skipped.

    A database that cannot be copied whole fails the archival. The archive is the only
    place a deleted case's history survives, so an incomplete one must not be treated
    as established -- the deletion stops before the case is touched.

    The generation directory is created exclusively for the same reason. Copying into
    one that is already there would be writing over another generation's history, and
    there is no reading of the situation in which that is the right thing to do -- so
    it fails the archival instead, and the case is left undeleted with its logs
    intact.
    """
    case_dir = _case_dir(cases_dir, case_id)
    archive_dir = _audit_archive_dir(cases_dir, case_id, timestamp, operation_id)
    archive_dir.mkdir(parents=True)
    for filename in CASE_LOG_FILENAMES:
        source = case_dir / filename
        if not source.exists():
            continue
        try:
            _copy_audit_database(source, archive_dir / filename)
        except sqlite3.Error as exc:
            # The caller's failure boundary is OSError: an audit log that cannot be
            # copied whole has to stop the deletion the same way an unwritable
            # archive directory does, not escape it as a different kind of failure.
            msg = f"could not copy the audit database {source} into the archive: {exc}"
            raise OSError(msg) from exc
    return archive_dir


def _withdrawal_record_path(cases_dir: Path, operation_id: str) -> Path:
    """Return the file recording what one withdrawal took out of the namespace.

    It sits beside the withdrawn tree rather than inside it, because the failure it has
    to survive is the removal of that tree part-way through.
    """
    return cases_dir / f"{WITHDRAWN_DIR_PREFIX}{operation_id}.json"


#: Phase of a withdrawal that is authorised but has not happened: the archive is taken
#: and the record is down, and the case is still whole under its own name.
WITHDRAWAL_PHASE_WITHDRAWING = "withdrawing"

#: Phase of a withdrawal that has happened: the case has left its name. Written while
#: the tree is still whole under the withdrawn name, before anything is destroyed.
WITHDRAWAL_PHASE_WITHDRAWN = "withdrawn"

WITHDRAWAL_PHASES = (WITHDRAWAL_PHASE_WITHDRAWING, WITHDRAWAL_PHASE_WITHDRAWN)


@dataclass(frozen=True)
class WithdrawalRecord:
    """What one withdrawal took out of the namespace (4.7節).

    Every field is checked where the record is read rather than where it is used,
    because holding one of these is what entitles a caller to remove a directory. A
    record that was merely a JSON object got that far on the strength of its syntax:
    reading a field it did not have raised out of the CLI, and a ``case_id`` that was
    not a name would have addressed something other than a case's own archive.
    """

    case_id: str
    operation_id: str
    audit_archive_generation: str
    withdrawn_at: str
    phase: str

    @property
    def case_has_left_its_name(self) -> bool:
        """Whether the case was taken out of the namespace before the record was left.

        This is the one thing a recovery cannot learn from the filesystem once the
        withdrawn tree is gone. An absent tree looks identical whether the rename never
        happened -- the case is still whole under its own name and nothing was deleted
        -- or the rename happened and the tree was then removed, which is a completed
        deletion that may not have been recorded yet.

        Treating both as spent leftovers dropped the record of a deletion whose
        completion was never written down, which was the last durable evidence that it
        happened. So the phase is advanced at the rename boundary, while the tree is
        still whole: a failure there costs a retry, never the evidence.
        """
        return self.phase == WITHDRAWAL_PHASE_WITHDRAWN

    def archive_dir(self, cases_dir: Path) -> Path:
        """Return the archive generation holding the withdrawn case's history.

        Resolved against the cases root being operated on, never against a path the
        record carries. A stored path only means what it meant from the working
        directory that wrote it: a case deleted with a relative ``--cases-dir`` and
        finished from elsewhere resolved the same string against a different root, so
        the completion was appended to an archive created there while the case's own
        archive kept saying the deletion had failed -- one deletion, two histories,
        neither complete.

        A generation is one name under this case's archive, so what a record can
        address is a directory beside the archives of the case's other generations.

        The name is joined, not rebuilt from its parts: how a generation is named is
        the deleting operation's decision (4.7節), and a reader that recomposed it
        would have to keep agreeing with that decision forever.
        """
        return _audit_archive_case_dir(cases_dir, self.case_id) / self.audit_archive_generation


def _persist_withdrawal_record(cases_dir: Path, record: WithdrawalRecord) -> WithdrawalRecord:
    """Write the record out atomically, so no reader sees a half-written phase."""
    atomic_write_json(
        _withdrawal_record_path(cases_dir, record.operation_id),
        {
            "case_id": record.case_id,
            "operation_id": record.operation_id,
            "audit_archive_generation": record.audit_archive_generation,
            "withdrawn_at": record.withdrawn_at,
            "phase": record.phase,
        },
    )
    return record


def write_withdrawal_record(*, cases_dir: Path, operation_id: str, case_id: str, archive_generation: str) -> WithdrawalRecord:
    """Record which case a withdrawal is about to take out, and where its history went.

    Written before the case leaves its name, and a completion condition of the
    withdrawal in the same way ``case_create`` is one of a creation (4.7節): what makes
    the leftover tree recoverable has to be on disk before there is a leftover tree.

    The audit archive cannot serve that purpose. Appending to it is best effort -- a
    write that fails is reported as a warning, not raised -- so a deletion could
    withdraw the case, fail to remove it, fail to record the failure, and leave a tree
    that the recovery command would then refuse as unaccounted for. The very failure
    that makes recovery necessary was the one that made it impossible.

    So the record is durable, is written first, and names the archive rather than being
    looked for in it. It names the *generation*: which of the case's archives this
    deletion wrote, not where that archive was from here.

    The phase starts at ``withdrawing`` because at this point nothing has moved.
    """
    return _persist_withdrawal_record(
        cases_dir,
        WithdrawalRecord(
            case_id=case_id,
            operation_id=operation_id,
            audit_archive_generation=archive_generation,
            withdrawn_at=utc_now_z(),
            phase=WITHDRAWAL_PHASE_WITHDRAWING,
        ),
    )


def mark_case_withdrawn(*, cases_dir: Path, record: WithdrawalRecord) -> WithdrawalRecord:
    """Advance the record to say the case has left its name (4.7節).

    Written after the rename and before the tree is taken apart -- the one moment where
    the case is out of the namespace and still whole. Failing here costs a retry: the
    tree is intact under the withdrawn name and ``purge-withdrawn`` finishes it. Not
    writing it at all costs the ability to tell a deletion that never started from one
    whose tree is already gone, and a recovery that cannot tell them apart discards the
    only evidence the second ever happened.
    """
    return _persist_withdrawal_record(cases_dir, replace(record, phase=WITHDRAWAL_PHASE_WITHDRAWN))


def _recorded_case_id(loaded: dict[str, Any]) -> str | None:
    """Return the recorded case ID, or None when it is not one the writer could store.

    Held to :func:`require_case_scoped_identifier`, the same validator every other
    ``case_id`` boundary uses, because that is what the deletion writing this record
    had already passed: an accepted identifier is the directory name it produces, so
    reading the record back through it accepts exactly the values a withdrawal can have
    written and refuses the rest.

    Being one path segment was not enough. Windows resolves a name after dropping
    surrounding whitespace and a trailing dot, so ``"IR-1 "`` opens the existing
    ``IR-1`` while still reading as a name of its own -- and this value is joined onto
    the audit archive root to decide which case's history a completion belongs to.
    ``purge-withdrawn`` takes no ``--case-id``, so the CLI's pre-dispatch check never
    sees it and this is the only place it can be established. A damaged or altered
    record would otherwise remove the withdrawn tree and record its deletion against
    another case's archive: provenance that reads as sound and names the wrong case.

    Rejecting rather than trimming is what keeps those two apart, and it is why the
    validator's own contract is to reject; a normalizing check here would hand back a
    name that no longer matched the record it came from.
    """
    try:
        return require_case_scoped_identifier(loaded.get("case_id"), "case_id")
    except (TypeError, ValueError):
        # Both mean the same thing to a reader: this is not a record to act on. The
        # message belongs to a caller validating its own input, not to a stored value
        # that has already been refused.
        return None


def _recorded_archive_generation(loaded: dict[str, Any]) -> str | None:
    """Return the recorded generation name, or None when its writer could not have made it.

    Checked against :data:`_ARCHIVE_GENERATION_NAME` rather than against a general
    single-segment rule, because a generation is not an operator-chosen identifier: it
    is composed by :func:`_audit_archive_dir` from a UTC second and an operation ID, and
    what the record is entitled to name is one of those. The stored name is still joined
    as it stands -- how a generation is named stays the deleting operation's decision --
    and this only refuses a name that decision could not have produced.
    """
    value = loaded.get("audit_archive_generation")
    if not isinstance(value, str) or not _ARCHIVE_GENERATION_NAME.match(value):
        return None
    return value


def _withdrawal_record_of_operation(loaded: dict[str, Any], operation_id: str) -> WithdrawalRecord | None:
    """Return the withdrawal a payload states for ``operation_id``, or None when it states none.

    Every field that goes on to compose a path is established here, against the
    representation the withdrawal that wrote it guarantees, and never by normalizing
    what was found. Holding a record is what entitles a caller to remove a directory,
    so a value this cannot account for makes the whole record unusable rather than
    being repaired into one that looks usable.
    """
    case_id = _recorded_case_id(loaded)
    generation = _recorded_archive_generation(loaded)
    withdrawn_at = loaded.get("withdrawn_at")
    phase = loaded.get("phase")
    if case_id is None or generation is None or not isinstance(withdrawn_at, str) or not withdrawn_at:
        return None
    if phase not in WITHDRAWAL_PHASES:
        # An unknown phase cannot be placed either side of the rename, and every
        # recovery decision turns on which side the withdrawal reached.
        return None
    if not generation.endswith(f"-{operation_id}"):
        # A generation is composed from a UTC second and the deleting operation's ID
        # (:func:`_audit_archive_dir`), so the archive a record names states which
        # operation wrote it. When that disagrees with the operation being finished,
        # the record is describing two deletions at once and cannot authorise either.
        return None
    if loaded.get("operation_id") != operation_id:
        # The file is named after the operation, so a record naming another one is not
        # a record of this withdrawal however it got there. Compared against the ID the
        # caller is finishing, which its own guard has established as a withdrawal's:
        # equality settles this only because both sides are held to one spelling, and
        # the ID the returned record carries is never the stored one.
        return None
    return WithdrawalRecord(
        case_id=case_id,
        operation_id=operation_id,
        audit_archive_generation=generation,
        withdrawn_at=withdrawn_at,
        phase=phase,
    )


def read_withdrawal_record(cases_dir: Path, operation_id: str) -> WithdrawalRecord | None:
    """Return what the withdrawal recorded, or None when there is nothing to act on.

    None is what refuses a recovery: a directory whose name has the right shape is not
    a withdrawal of ours, and neither is one whose record cannot be read as the object
    it was written as, is missing what a withdrawal has to state, or accounts for some
    other operation than the one being finished.
    """
    if not _is_withdrawal_operation_id(operation_id):
        # Before the record path is composed, because composing it is already the
        # decision this refuses: a spelling the record file keeps distinct can be the
        # same directory as another operation's tree.
        return None
    try:
        loaded = json.loads(_withdrawal_record_path(cases_dir, operation_id).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(loaded, dict):
        return None
    return _withdrawal_record_of_operation(loaded, operation_id)


def discard_withdrawal_record(cases_dir: Path, operation_id: str) -> str | None:
    """Drop the record once the withdrawal it describes has nothing left to finish.

    Returns why it could not be dropped instead of raising. This runs after the tree is
    gone and its removal is in the archive: the deletion is complete, and a file whose
    only purpose is to authorise finishing it has nothing left to authorise. Raising
    here ended a completed deletion in a traceback, which left the caller unable to
    tell from the result whether the data was gone -- and it was.

    The record left behind is finished with ``purge-withdrawn`` like any other residue
    of a deletion that stopped part-way.
    """
    try:
        _withdrawal_record_path(cases_dir, operation_id).unlink(missing_ok=True)
    except OSError as exc:
        return str(exc)
    return None


# ---------------------------------------------------------------------------
# Directory removal with retry (SQLite lock handling on Windows)
# ---------------------------------------------------------------------------


def _directory_size_bytes(target_dir: Path) -> int:
    """Total size of every file under ``target_dir``; 0 when it does not exist."""
    if not target_dir.exists():
        return 0
    return sum(item.stat().st_size for item in target_dir.rglob("*") if item.is_file())


def _remove_directory_with_retry(target_dir: Path) -> None:
    """Remove a case/host/artifact directory, retrying past SQLite locks on Windows."""
    last_attempt_index = CASE_DELETE_RETRY_COUNT - 1
    for attempt in range(CASE_DELETE_RETRY_COUNT):
        # Force cleanup of any lingering sqlite connection objects in-process.
        gc.collect()
        try:
            shutil.rmtree(target_dir)
        except PermissionError:
            if attempt == last_attempt_index:
                raise
            time.sleep(0.1)
        else:
            return
