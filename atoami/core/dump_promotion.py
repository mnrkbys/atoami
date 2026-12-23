# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Promoting the output of a dump job into a ``derived_files`` artifact (docs/mcp/06-evidence-access.md「昇格」, ADR-0092).

The job wrote its files under ``adhoc/<operation_id>/files/``. Promotion measures them, then -- under the manifest lock
alone, never ``run.lock`` -- reads ``case.yaml`` again, numbers the artifact, moves the files and the dump manifest into
``<host>/dumped/<input_id>/`` (the input is a ``memory_dir``, ``derived_files`` or ``file_collection``), writes the integrity table and appends one definition. The lock is held for renames and
one small write only: hashing happens before it and the deletion of a crashed promotion's leftovers after it.

A promotion that dies between moving the files and writing ``case.yaml`` leaves entries under ``dumped/<input_id>/``
no definition names. The next promotion over the same input moves them into its own ``.orphan-<operation_id>/``
inside the lock and deletes them outside it; it never touches another job's ``.orphan-`` directory while that job still
holds its job lock.
"""

from __future__ import annotations

import contextlib
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from atoami.core.adhoc_jobs import job_lock_held
from atoami.core.case import (
    DUMPED_DIRNAME,
    PATH_BASE_CASE_ROOT,
    ArtifactEntry,
    SequenceAssignment,
    assign_artifact_id,
    find_artifact,
    find_host,
    load_case_manifest,
    save_case_manifest,
)
from atoami.core.integrity import TreeEntry, delete_integrity_table, record_integrity_table, scan_tree, tree_sha256
from atoami.core.manifest_lock import manifest_lock
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from atoami.core.case import CaseManifest, HostEntry

ORPHAN_PREFIX = ".orphan-"

#: The types a derivation job reads from and a promotion registers under ``dumped/<input_id>/``.
INPUT_TYPES = frozenset({ArtifactType.MEMORY_DIR, ArtifactType.DERIVED_FILES, ArtifactType.FILE_COLLECTION})

#: The failure of a promotion whose source is no longer what the job read; the delete/replace exclusion keeps it from happening.
E_STATE_CONFLICT_RUNNING = "E_STATE_CONFLICT_RUNNING"


@dataclass(frozen=True, slots=True)
class MeasuredOutput:
    """What the job's files hash and add up to, measured before the lock."""

    entries: list[TreeEntry]
    sha256: str
    file_count: int
    total_bytes: int
    #: Each file's count of all-zero 4096-byte pages by relative path, counted in the read that hashed it (the dump manifest's ``zero_pages``).
    zero_pages: dict[str, int]


@dataclass(frozen=True, slots=True)
class Promotion:
    """A registered ``derived_files``: its id, how it was numbered (13.1節「監査記録」), and what it holds."""

    artifact_id: str
    assignment: SequenceAssignment
    file_count: int
    total_bytes: int


def dumped_dir(case_dir: Path, host_id: str, input_id: str) -> Path:
    """Where the artifacts derived from one input live: ``<host>/dumped/<input_id>``."""
    return case_dir / host_id / DUMPED_DIRNAME / input_id


def measure_output(files_dir: Path) -> MeasuredOutput:
    """Hash every file of the job's output, count its zero pages and fold the entries into the artifact hash; reads each byte once, outside any lock."""
    zero_pages: dict[str, int] = {}
    entries = scan_tree(files_dir, zero_pages=zero_pages)
    return MeasuredOutput(
        entries=entries,
        sha256=tree_sha256(entries),
        file_count=sum(1 for entry in entries if entry.kind == "file"),
        total_bytes=sum(entry.size or 0 for entry in entries if entry.kind == "file"),
        zero_pages=zero_pages,
    )


def promote_dump(  # noqa: PLR0913 -- the job's identity, what it read, and what it wrote are separate facts
    case_dir: Path,
    *,
    host_id: str,
    input_id: str,
    operation_id: str,
    source_sha256: str,
    tool: str,
    args: Mapping[str, object],
    basis: Sequence[Mapping[str, object]],
    files_dir: Path,
    manifest_file: Path,
    measured: MeasuredOutput,
    path: str | None = None,
    any_input_type: bool = False,
    input_ref: Mapping[str, object] | None = None,
) -> Promotion:
    """Register the job's output as the next ``derived_files`` of ``input_id`` (06章「昇格」手順2-6, and the deletion after it)."""
    case_manifest_path = case_dir / "case.yaml"
    own_orphans = dumped_dir(case_dir, host_id, input_id) / f"{ORPHAN_PREFIX}{operation_id}"
    # Before anything is moved or deleted: a link in the way would send the renames and the clean-up outside the case.
    _require_inside_case(case_dir, dumped_dir(case_dir, host_id, input_id), own_orphans, files_dir, manifest_file)
    try:
        with manifest_lock(case_dir):
            promotion = _promote_in_lock(
                case_dir,
                case_manifest_path=case_manifest_path,
                host_id=host_id,
                input_id=input_id,
                operation_id=operation_id,
                source_sha256=source_sha256,
                tool=tool,
                args=args,
                basis=basis,
                files_dir=files_dir,
                manifest_file=manifest_file,
                measured=measured,
                own_orphans=own_orphans,
                path=path,
                any_input_type=any_input_type,
                input_ref=input_ref,
            )
    finally:
        # Outside the lock: a crashed promotion's output can hold many files, and nothing waits for their deletion.
        shutil.rmtree(own_orphans, ignore_errors=True)
    return promotion


def _require_inside_case(case_dir: Path, *paths: Path) -> None:
    """Refuse a promotion whose paths resolve outside the case, a circular link included (docs/design/04-case-artifact-management.md 4.8節)."""
    root = case_dir.resolve()
    for path in paths:
        try:
            path.resolve().relative_to(root)
            # Python 3.13 resolves a circular link to itself; asking the filesystem about it is what reports the loop.
            with contextlib.suppress(FileNotFoundError):
                path.stat()
        except (ValueError, OSError, RuntimeError) as exc:  # RuntimeError: Python 3.12's resolve() on a circular link
            msg = f"E_CASE_SCHEMA_INVALID: {path} resolves outside the case {case_dir}"
            raise ValueError(msg) from exc


def _promote_in_lock(  # noqa: PLR0913 -- same facts as promote_dump, plus where this promotion puts what it clears out
    case_dir: Path,
    *,
    case_manifest_path: Path,
    host_id: str,
    input_id: str,
    operation_id: str,
    source_sha256: str,
    tool: str,
    args: Mapping[str, object],
    basis: Sequence[Mapping[str, object]],
    files_dir: Path,
    manifest_file: Path,
    measured: MeasuredOutput,
    own_orphans: Path,
    path: str | None,
    any_input_type: bool,
    input_ref: Mapping[str, object] | None,
) -> Promotion:
    fresh = load_case_manifest(case_manifest_path, base_dir=case_dir.parent)
    host = _require_unchanged_source(fresh, host_id, input_id, source_sha256, any_type=any_input_type)
    _clear_orphans(case_dir, host, host_id=host_id, input_id=input_id, operation_id=operation_id, own_orphans=own_orphans)

    assignment = assign_artifact_id(host, ArtifactType.DERIVED_FILES)
    artifact_id = assignment.assigned_id
    target_dir = dumped_dir(case_dir, host_id, input_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    artifact_dir, manifest_target = target_dir / artifact_id, target_dir / f"{artifact_id}.json"
    moved: list[Path] = []
    try:
        files_dir.rename(artifact_dir)
        moved.append(artifact_dir)
        manifest_file.rename(manifest_target)
        moved.append(manifest_target)
        record_integrity_table(case_dir, host_id, artifact_id, measured.sha256, measured.entries)
        host.artifacts.append(
            ArtifactEntry(
                artifact_id=artifact_id,
                type=ArtifactType.DERIVED_FILES,
                path=Path(host_id) / DUMPED_DIRNAME / input_id / artifact_id,
                sha256=measured.sha256,
                registered_at=datetime.now(UTC),
                metadata={
                    "path_base": PATH_BASE_CASE_ROOT,
                    "derived_from": {
                        "artifact_id": input_id,
                        "operation_id": operation_id,
                        "tool": tool,
                        # Only a job that read one file of its input has the key (06章「登録される定義」).
                        **({"path": path} if path is not None else {}),
                        # Only a job whose input was an ``input_ref`` has them: the reference and the value's SHA-256 and length (ADR-0201).
                        **(dict(input_ref) if input_ref is not None else {}),
                        "args": dict(args),
                        # Only a request that named a basis has the key (docs/mcp/06-evidence-access.md「昇格」).
                        **({"basis": [dict(entry) for entry in basis]} if basis else {}),
                    },
                },
            ),
        )
        host.artifacts.sort(key=lambda item: item.artifact_id)
        fresh.updated_at = datetime.now(UTC)
        save_case_manifest(fresh, case_manifest_path)
    except BaseException:
        _undo_move(case_dir, host_id=host_id, artifact_id=artifact_id, moved=moved, own_orphans=own_orphans)
        raise
    return Promotion(artifact_id, assignment, measured.file_count, measured.total_bytes)


def _require_unchanged_source(fresh: CaseManifest, host_id: str, input_id: str, source_sha256: str, *, any_type: bool = False) -> HostEntry:
    """Step 3: the host and the input are still there and still the bytes the job read.

    ``any_type`` is for a job whose input is a value from the request: the artifact only says where the value came from, so its type is not limited.
    """
    try:
        host = find_host(fresh, host_id)
        source = find_artifact(host, input_id)
    except (FileNotFoundError, ValueError) as exc:
        msg = f"{E_STATE_CONFLICT_RUNNING}: the input {input_id!r} of host {host_id!r} is gone from case.yaml"
        raise RuntimeError(msg) from exc
    if (not any_type and source.type not in INPUT_TYPES) or source.sha256 != source_sha256:
        msg = f"{E_STATE_CONFLICT_RUNNING}: the input {input_id!r} is no longer the one the job read"
        raise RuntimeError(msg)
    return host


def _clear_orphans(  # noqa: PLR0913 -- where to look, what is registered, and where to put what is not
    case_dir: Path, host: HostEntry, *, host_id: str, input_id: str, operation_id: str, own_orphans: Path
) -> None:
    """Step 4: move out of the way what ``dumped/<input_id>/`` holds that no definition names.

    Such an entry is what a promotion that died after step 5 left; nobody else can be promoting here, because the lock is
    ours. An ``.orphan-<X>/`` is another promotion's own clean-up area: it is taken over only once ``X`` holds no job lock
    any more, which is how a job that died before deleting it is told from one still deleting.
    """
    base = dumped_dir(case_dir, host_id, input_id)
    if not base.is_dir():
        return
    registered = {artifact.artifact_id for artifact in host.artifacts if artifact.type is ArtifactType.DERIVED_FILES}
    for child in sorted(base.iterdir()):
        name = child.name
        if name.startswith(ORPHAN_PREFIX):
            other = name.removeprefix(ORPHAN_PREFIX)
            if other == operation_id or job_lock_held(case_dir, other):
                continue
            _move_into(child, own_orphans)
            continue
        artifact_id = name.removesuffix(".json")
        if artifact_id in registered:
            continue
        _move_into(child, own_orphans)
        delete_integrity_table(case_dir, host_id, artifact_id)


def _move_into(path: Path, directory: Path) -> None:
    """Rename ``path`` into ``directory``; a name already taken there (an orphan of the same id) gets a numeric suffix."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / path.name
    suffix = 0
    while target.exists():
        suffix += 1
        target = directory / f"{path.name}.{suffix}"
    path.rename(target)


def _undo_move(case_dir: Path, *, host_id: str, artifact_id: str, moved: list[Path], own_orphans: Path) -> None:
    """A promotion that failed after moving files: put them with this promotion's leftovers, so the next numbering can reuse the id."""
    for path in moved:
        with contextlib.suppress(OSError):
            _move_into(path, own_orphans)
    with contextlib.suppress(OSError):
        delete_integrity_table(case_dir, host_id, artifact_id)
