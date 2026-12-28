# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``extract`` subcommand: expand a disk_image into derived artifacts.

This module owns the flow of one run and the publication mechanics that make it
all-or-nothing: a run materializes into a staging directory beside the published one,
then swaps them through a backup that a later run can recover from
(docs/design/15-disk-image-extraction.md「キャンセル時の公開境界」).

What the run *means* lives elsewhere: ``extract/request.py`` resolves the request,
``extract/reconcile.py`` keeps the manifest, the ``case.yaml`` definitions and the bytes
in agreement, and ``cli/extract_report.py`` reports the result.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sys
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

from atoami.atomic_io import replace_with_retry
from atoami.cli import extract_report
from atoami.cli._common import (
    _extract_error_code,
    count_search_results_of,
    drop_adhoc_jobs_of,
    format_error_text,
    print_json,
    refuse_active_jobs_on_extracted,
    search_results_impact,
)
from atoami.cli.artifact_commands import downstream_ids, drop_downstream_files
from atoami.cli.background import _aggregate_warning, begin_case_operation

# Reuse the canonical hashing from core.case: extract must produce exactly the
# values load_case_manifest recomputes, otherwise reloading fails on hash mismatch.
from atoami.config import DEFAULT_TOOLS_CONFIG_PATH
from atoami.core.case import (
    adopt_derived_artifacts,
    commit_case_manifest,
    extraction_source_id,
    find_artifact,
    find_host,
    find_host_or_none,
    load_case_manifest,
    preview_integrity,
    register_derived_artifact,
    require_artifact_present,
    resolve_artifact_path,
    verify_image_integrity,
)
from atoami.core.file_stamp import carried_stamp, stamp_of
from atoami.core.integrity import link_reuse_warning, load_trusted_table, record_integrity_table, sha256_of_file
from atoami.core.operation_log import append_operation_entry, record_case_operation
from atoami.core.run_lock import case_run_lock
from atoami.core.stage_clock import StageClock
from atoami.extract import reconcile
from atoami.extract.extractor import (
    ExtractError,
    artifact_output_dir,
    build_adhoc_plan,
    build_plan,
    check_path_lengths,
    extracted_root,
    materialize,
    raise_if_canceled,
)
from atoami.extract.image_source import open_image
from atoami.extract.manifest import (
    MANIFEST_FILENAME,
    ORIGIN_PROFILE,
    DerivedArtifactRecord,
    ExtractedFile,
    ExtractManifest,
    ProfileRecord,
    ToolRecord,
    VolumeRecord,
    load_manifest,
    load_manifest_or_none,
)
from atoami.extract.profile import load_profiles
from atoami.extract.request import ExtractRequest
from atoami.extract.tree_hashes import TreeHashes
from atoami.vocabulary import ArtifactType

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Collection, Iterator
    from pathlib import Path

    from atoami.cli.background import OperationContext
    from atoami.core.case import CaseManifest, HostEntry
    from atoami.core.integrity import TreeEntry
    from atoami.extract.extractor import ExtractionPlan
    from atoami.extract.image_source import ImageSource
    from atoami.extract.profile import ExtractProfile

_STAGING_SUFFIX = "staging"
_BACKUP_SUFFIX = "backup"

#: Appended to the "cannot read the manifest" message, because for ``extract`` an
#: unreadable manifest is exactly what ``--force`` exists to replace.
_REBUILD_REMEDY = "; re-run with --force --confirm to rebuild the extraction"


def _dissect_version() -> str:
    from importlib.metadata import PackageNotFoundError, version  # noqa: PLC0415

    try:
        return version("dissect.target")
    except PackageNotFoundError:  # pragma: no cover -- dissect is a hard dependency
        return "unknown"


@dataclass(frozen=True, slots=True)
class _PublicationPaths:
    """The published extraction directory and the two siblings a run publishes through.

    Both siblings are named after the published root, so
    :func:`_recover_interrupted_publication` can find what a crashed run left behind
    knowing only the root -- which is why the naming lives here rather than at the two
    places that would otherwise spell it out.
    """

    root: Path
    staging: Path
    backup: Path

    @classmethod
    def for_operation(cls, root: Path, operation_id: str) -> _PublicationPaths:
        return cls(
            root=root,
            staging=root.with_name(f".{root.name}.{operation_id}.{_STAGING_SUFFIX}"),
            backup=root.with_name(f".{root.name}.{operation_id}.{_BACKUP_SUFFIX}"),
        )

    @staticmethod
    def leftovers(root: Path, suffix: str) -> list[Path]:
        """Directories of that kind left beside ``root`` by an earlier operation."""
        return sorted(root.parent.glob(f".{root.name}.*.{suffix}"))


def _existing_extract_manifest(root: Path, *, force: bool) -> ExtractManifest | None:
    """Load the published manifest, or None when there is nothing usable to merge with.

    An unreadable manifest is what ``--force`` exists to replace, so it rebuilds over
    it. Without ``--force`` it is refused with a code, because merging into a manifest
    that cannot be read would silently drop the extraction it describes.
    """
    try:
        return load_manifest_or_none(root / MANIFEST_FILENAME, remedy=_REBUILD_REMEDY)
    except ExtractError:
        if force:
            return None
        raise


def _write_manifest(  # noqa: PLR0913 -- keyword-only assembly of the manifest context
    *,
    plan: ExtractionPlan,
    request: ExtractRequest,
    paths: _PublicationPaths,
    host: HostEntry,
    source_sha256: str,
    profile_records: list[ProfileRecord],
    existing_manifest: ExtractManifest | None,
    hashes: TreeHashes,
) -> ExtractManifest:
    """Record what this run produced, merged into what the previous run left."""
    case_dir = request.case_dir
    volume_records: list[VolumeRecord] = []
    previous_patterns = reconcile.adhoc_patterns_by_partition(existing_manifest)
    previous_records = {record.volume.partition_key: record for record in (existing_manifest.volumes if existing_manifest else [])}
    previous_failed = {key: record.failed_targets for key, record in previous_records.items()}

    for volume in plan.volumes:
        derived: list[DerivedArtifactRecord] = []
        for artifact in volume.artifacts:
            artifact_type = ArtifactType(artifact.artifact_type)
            materialized_output = artifact_output_dir(paths.staging, volume.volume, artifact.artifact_type)
            published_output = artifact_output_dir(paths.root, volume.volume, artifact.artifact_type)
            tree_hash = hashes.tree_sha256(materialized_output)
            relative_path = published_output.relative_to(case_dir).as_posix()
            user_map = artifact.user_map()

            entry = register_derived_artifact(
                host,
                artifact_type=artifact_type,
                relative_path=relative_path,
                sha256=tree_hash,
                source_artifact_id=request.artifact_id,
                partition_key=volume.volume.partition_key,
                partition=volume.volume.partition_metadata(),
                user_map=user_map,
            )
            derived.append(
                DerivedArtifactRecord(
                    artifact_id=entry.artifact_id,
                    type=artifact.artifact_type,
                    relative_path=relative_path,
                    sha256=tree_hash,
                    files=[
                        ExtractedFile(
                            relative_path=f.relative_path,
                            source_path=f.source_path,
                            size=f.size or 0,
                            sha256="",
                            inode=f.inode,
                            mft_sequence=f.mft_sequence,
                            origin=request.current_origin,
                        )
                        for f in artifact.files
                    ],
                    user_map=user_map,
                ),
            )

        profile_name, profile_sha256 = reconcile.volume_profile_record(
            volume, previous_records.get(volume.volume.partition_key), adhoc=request.is_adhoc
        )
        volume_records.append(
            VolumeRecord(
                volume=volume.volume,
                profile_name=profile_name,
                profile_sha256=profile_sha256,
                # Recorded on every volume the run selected, including ones whose
                # filesystem could not be read: the request was made there, and a volume
                # that dropped it would never settle into a no-op (15.10節).
                adhoc_patterns=request.recorded_patterns(previous_patterns.get(volume.volume.partition_key, [])),
                # Only a profile extraction makes generate-type targets, so an ad-hoc run leaves what the last one could not make as it was (15.6節).
                failed_targets=previous_failed.get(volume.volume.partition_key, []) if request.is_adhoc else sorted(volume.failed_targets),
                derived_artifacts=derived,
                warnings=volume.warnings,
            ),
        )

    previous_profiles = [] if existing_manifest is None else existing_manifest.profiles
    return ExtractManifest(
        case_id=request.case_id,
        host_id=request.host_id,
        source_artifact_id=request.artifact_id,
        source_sha256=source_sha256,
        extracted_at=datetime.now(UTC),
        tool=ToolRecord(name="dissect.target", version=_dissect_version()),
        # Each run rewrites only the request it owns and carries the other one forward,
        # so a --path run does not erase which profiles were applied.
        profiles=previous_profiles if request.is_adhoc else profile_records,
        volumes=reconcile.merge_volume_records(
            existing_manifest,
            volume_records,
            withdrawn_origin=request.withdrawn_origin,
            materialized_root=paths.staging,
            published_root=paths.root,
            case_dir=case_dir,
            hashes=hashes,
        ),
        warnings=reconcile.plan_warnings(plan),
    )


# ---------------------------------------------------------------------------
# Publishing one run all-or-nothing
# ---------------------------------------------------------------------------


def _is_direct_file_of(source: Path, root: Path) -> bool:
    """Whether ``source`` is a file of the tree under ``root`` itself: no symlink at the end or in a directory on the way, and no other name."""
    try:
        # One link only: a name that is already a hard link to a file kept elsewhere would make staging, and so the next publication, an alias of it.
        return not source.is_symlink() and source.resolve() == root.resolve() / source.relative_to(root) and source.stat().st_nlink == 1
    except (OSError, ValueError, RuntimeError):
        return False


def _carry_forward(source: Path, destination: Path, *, root: Path) -> bool:
    """Put a published file into staging under its own name, linking it where the filesystem can instead of copying its bytes.

    A run that adds one file otherwise copies every byte already extracted, which for a case holding a page file is most of its
    time (docs/design/15-disk-image-extraction.md「性能」). The link shares the inode with the published file, so nothing may
    write through a staged name: ``extractor._copy_file`` removes the name before it opens it for writing, and the publish
    and the failure cleanup only rename and remove names. Only a file of the published tree itself is linked
    (:func:`_is_direct_file_of`): a symlink, or a file reached through a linked directory, is copied through as before, since a link
    would stage the symlink itself or make the published file an alias of one outside the tree. Where linking is refused
    (another device, a filesystem without links) the file is copied too. Returns whether it was linked.
    """
    destination.unlink(missing_ok=True)
    if _is_direct_file_of(source, root):
        try:
            os.link(source, destination)
        except OSError:
            pass
        else:
            return True
    shutil.copy2(source, destination)
    return False


@contextlib.contextmanager
def _timed_open_image(clock: StageClock, image_path: Path, *, covered: Collection[Path] | None) -> Iterator[ImageSource]:
    """``open_image``, with the time it takes to open the reader and find the volumes counted as the ``open`` stage."""
    with contextlib.ExitStack() as stack:
        with clock.stage("open"):
            image = stack.enter_context(open_image(image_path, covered=covered))
        yield image


def _forget_links_of_written_files(plan: ExtractionPlan, root: Path, hashes: TreeHashes) -> None:
    """Drop the link mark of every staged name the run wrote again: it holds a new file, even where the file system gave it the old inode number.

    A planned file that was kept (``reuse``) was not written, so its staged name is still the link and keeps its mark.
    """
    for volume, artifact in plan.planned_artifacts():
        published_base = artifact_output_dir(root, volume.volume, artifact.artifact_type)
        for planned in artifact.files:
            if not planned.reuse:
                hashes.forget_link(published_base, PurePosixPath(planned.relative_path).as_posix())


def _prepare_staging(  # noqa: PLR0913 -- the staging tree, what it is seeded from, and where the carried hashes go
    paths: _PublicationPaths,
    existing: ExtractManifest | None,
    *,
    withdrawn_origin: str | None,
    selected_keys: set[str],
    case_dir: Path,
    host_id: str,
    hashes: TreeHashes,
) -> None:
    """Seed the staging tree with everything this run will not regenerate.

    What is left behind is exactly what ``reconcile.merge_derived_records`` drops from
    the manifest: the files of the origin this run restates, inside the ``--partition``
    scope. Everything else is carried forward -- volumes outside the scope, the other
    origin's files, and, when the run only adds (``--path`` without ``--drop-adhoc``),
    the previous ad-hoc files too. Copying the whole published tree instead would
    duplicate every byte the run is about to overwrite.
    """
    if paths.staging.exists():
        shutil.rmtree(paths.staging)
    paths.staging.mkdir(parents=True)
    if existing is None or not paths.root.exists():
        return

    for volume in existing.volumes:
        in_scope = volume.volume.partition_key in selected_keys
        for derived in volume.derived_artifacts:
            source_base = case_dir / derived.relative_path
            target_base = paths.staging / source_base.relative_to(paths.root)
            survivors = [item for item in derived.files if item.origin != withdrawn_origin] if in_scope else derived.files
            # A recorded whole-file hash that still stands for the published file is carried with it (ADR-0255). The check is the strict one,
            # on the published file before it is linked; the link then moves its ``ctime``, which :func:`carried_stamp` takes.
            table = load_trusted_table(case_dir, host_id, derived.artifact_id, derived.sha256, frozenset({"tree"}))
            lookup = table.reuse() if table is not None else None
            offered: dict[str, TreeEntry] = {}
            for extracted in survivors:
                source = source_base / extracted.relative_path
                if not source.is_file():
                    continue
                destination = target_base / extracted.relative_path
                destination.parent.mkdir(parents=True, exist_ok=True)
                key = PurePosixPath(extracted.relative_path).as_posix()
                standing = lookup(key, source) if lookup is not None else None
                if _carry_forward(source, destination, root=paths.root):
                    hashes.mark_linked(source_base, key, destination)
                    if standing is not None and standing.verified is not None:
                        carried = carried_stamp(standing.verified, destination)
                        if carried is not None:
                            offered[key] = replace(standing, verified=carried)
            hashes.trust(target_base, offered)


def _keep_failed_generated(plan: ExtractionPlan, existing: ExtractManifest | None, *, paths: _PublicationPaths, case_dir: Path) -> None:
    """Put back into staging the files of a generate-type artifact this run could not make, from the one an earlier run published.

    The record is kept whole by the merge; this keeps the bytes with it, after checking them against the hashes recorded. Nothing is
    copied when ``prune-extracted`` removed them (only the record stays then), and nothing when there was no earlier artifact (docs/design/15.4「未確保領域の文字列」).
    """
    if existing is None:
        return
    failed = {volume.volume.partition_key: set(volume.failed_targets) for volume in plan.volumes if volume.failed_targets}
    for volume in existing.volumes:
        for derived in volume.derived_artifacts:
            if derived.type not in failed.get(volume.volume.partition_key, set()):
                continue
            source_base = case_dir / derived.relative_path
            target_base = paths.staging / source_base.relative_to(paths.root)
            for extracted in derived.files:
                source = source_base / extracted.relative_path
                if source.is_file():
                    # What is kept is the evidence of an earlier run, so a copy that is no longer what was recorded is refused (15.9節).
                    if sha256_of_file(source) != extracted.sha256:
                        error = f"E_EXTRACT_HASH_MISMATCH: {source} differs from the recorded manifest"
                        raise ExtractError(error)
                    destination = target_base / extracted.relative_path
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    _carry_forward(source, destination, root=paths.root)


def _reuse_profile_files(plan: ExtractionPlan, existing: ExtractManifest | None, *, staging: Path) -> None:
    """Mark the planned files that a recorded ``origin=profile`` file already provides, when its bytes are in staging.

    An ad-hoc run counts such a file as extracted and leaves its record unchanged (15.4節). The bytes are
    copied again only when ``prune-extracted`` removed them, and then they are checked against the recorded hash.
    """
    recorded = {
        (volume.volume.partition_key, derived.type, item.relative_path, item.source_path)
        for volume in (existing.volumes if existing is not None else [])
        for derived in volume.derived_artifacts
        for item in derived.files_from(ORIGIN_PROFILE)
    }
    for volume, artifact in plan.planned_artifacts():
        output_dir = artifact_output_dir(staging, volume.volume, artifact.artifact_type)
        for planned in artifact.files:
            key = (volume.volume.partition_key, artifact.artifact_type, planned.relative_path, planned.source_path)
            planned.reuse = key in recorded and (output_dir / planned.relative_path).is_file()


def _commit_extraction_definitions(
    manifest_path: Path, *, cases_dir: Path, host_id: str, source_artifact_id: str, apply: Callable[[HostEntry], None]
) -> None:
    """Apply ``apply`` to the host of ``case.yaml`` read again under the manifest lock, and drop the ``derived_files`` below what it removed.

    The chain goes with its root: a ``derived_files`` made from a definition that leaves ``case.yaml`` is a copy of a file that is no
    longer in the case, so its definition leaves in the same commit. Their files, results and jobs were deleted before the
    publication (:func:`_materialize_and_publish`), so a rebuild after an interrupted publication needs only the definitions dropped.
    """

    def commit(fresh: CaseManifest) -> None:
        fresh_host = find_host(fresh, host_id)

        def owned() -> set[str]:
            return {artifact.artifact_id for artifact in fresh_host.artifacts if extraction_source_id(artifact) == source_artifact_id}

        before = owned()
        apply(fresh_host)
        downstream = set(downstream_ids(fresh_host, before - owned()))
        fresh_host.artifacts = [artifact for artifact in fresh_host.artifacts if artifact.artifact_id not in downstream]

    commit_case_manifest(manifest_path, commit, base_dir=cases_dir)


def _publish_staging(paths: _PublicationPaths, *, host: HostEntry, source_artifact_id: str, manifest_path: Path) -> None:
    """Swap the staging tree in for the published one, and commit the definitions derived from the source image.

    Only those definitions are applied, to a case.yaml read again under the manifest lock: the extraction runs for
    minutes, and a memory dump promoted meanwhile must survive it (docs/design/15-disk-image-extraction.md 15.7節). The
    ``derived_files`` below a definition this run removes leave ``case.yaml`` in the same commit.
    """
    derived = [artifact for artifact in host.artifacts if extraction_source_id(artifact) == source_artifact_id]
    moved_old_root = False
    try:
        if paths.backup.exists():
            shutil.rmtree(paths.backup)
        if paths.root.exists():
            replace_with_retry(paths.root, paths.backup)
            moved_old_root = True
        replace_with_retry(paths.staging, paths.root)
        _commit_extraction_definitions(
            manifest_path,
            cases_dir=manifest_path.parent.parent,
            host_id=host.host_id,
            source_artifact_id=source_artifact_id,
            apply=lambda fresh_host: adopt_derived_artifacts(fresh_host, source_artifact_id, derived),
        )
        if paths.backup.exists():
            shutil.rmtree(paths.backup)
    except BaseException as exc:
        # Unwind only what was actually moved. Until the rename above succeeds, root
        # still holds the previous published extraction and there is no backup to
        # restore from, so removing it here would destroy it outright -- the order
        # docs/design/15「旧結果を削除してから新結果を置く順序は禁止する」forbids.
        if moved_old_root:
            _restore_publication_backup(paths.backup, paths.root)
        if isinstance(exc, OSError):
            # rmtree and rename failures carry no error code of their own, and without
            # one a destructive publish attempt is logged with error_code=None.
            error = f"E_EXTRACT_IO_FAILED: publishing the extraction failed: {exc}"
            raise ExtractError(error) from exc
        raise


def _restamped(root: Path, entries: list[TreeEntry], hashes: TreeHashes) -> list[TreeEntry]:
    """``entries`` with each recorded verification checked against the file as published.

    A file that was linked into staging had the name it had in the old tree removed by the publication, which moved its ``ctime``; its
    stamp is taken afresh on the terms of :func:`carried_stamp` (ADR-0255). Any other file was not touched by the publication and keeps
    its record only when the stamp is exactly the recorded one.
    """
    result: list[TreeEntry] = []
    for entry in entries:
        if entry.verified is None:
            result.append(entry)
        elif hashes.was_linked(root, entry.path, root / entry.path):
            result.append(replace(entry, verified=carried_stamp(entry.verified, root / entry.path)))
        else:
            result.append(entry if stamp_of(root / entry.path) == entry.verified.stamp else replace(entry, verified=None))
    return result


def _write_integrity_tables(host: HostEntry, request: ExtractRequest, measured: dict[str, list[TreeEntry]], hashes: TreeHashes) -> None:
    """Write each published derived artifact's integrity table, where the walk agrees with what ``case.yaml`` recorded (ADR-0041)."""
    for artifact in host.artifacts:
        entries = measured.get(artifact.artifact_id)
        if entries is not None:
            # The stamps were taken in staging. Publishing removed the old names of the carried files and moved their ``ctime`` again,
            # so each one is taken afresh from the published file, on the terms of :func:`carried_stamp` (ADR-0255).
            record_integrity_table(
                request.case_dir,
                request.host_id,
                artifact.artifact_id,
                artifact.sha256,
                _restamped(request.case_dir / artifact.path, entries, hashes),
            )


def _restore_publication_backup(backup_root: Path, root: Path) -> None:
    """Put the previous extraction back after a failed publication.

    Failures here are suppressed so they cannot mask the exception that triggered the
    rollback; the leftover backup directory is what the next ``extract`` recovers from
    (docs/design/15「キャンセル時の公開境界」).
    """
    with contextlib.suppress(OSError):
        shutil.rmtree(root, ignore_errors=True)
        if backup_root.exists():
            replace_with_retry(backup_root, root)


def _recover_interrupted_publication(  # noqa: C901 -- explicit branches represent the documented crash states
    *,
    case_dir: Path,
    manifest_path: Path,
    cases_dir: Path,
    host_id: str,
    source_artifact_id: str,
) -> None:
    """Finish or undo what a crashed publication left beside the published root."""
    root = extracted_root(case_dir, host_id, source_artifact_id)
    if not root.parent.exists():
        return

    for staging_root in _PublicationPaths.leftovers(root, _STAGING_SUFFIX):
        shutil.rmtree(staging_root)
    backups = _PublicationPaths.leftovers(root, _BACKUP_SUFFIX)
    if len(backups) > 1:
        error = f"E_EXTRACT_IO_FAILED: multiple publication backups found for {source_artifact_id}"
        raise ExtractError(error)
    backup_root = backups[0] if backups else None
    if backup_root is not None and not root.exists():
        replace_with_retry(backup_root, root)
        backup_root = None
    if not root.exists():
        return

    recovery_case = load_case_manifest(manifest_path, base_dir=cases_dir, verify_hashes=False)
    host = find_host(recovery_case, host_id)
    source = find_artifact(host, source_artifact_id)
    try:
        extract_manifest = load_manifest(root / MANIFEST_FILENAME)
    except (FileNotFoundError, ValueError, TypeError):
        if backup_root is None:
            return
        shutil.rmtree(root)
        replace_with_retry(backup_root, root)
        return

    definitions_match = reconcile.manifest_definitions_match(extract_manifest, host)
    if backup_root is None and definitions_match:
        return

    try:
        reconcile.validate_recovery_manifest(
            extract_manifest,
            root=root,
            case_dir=case_dir,
            case_id=recovery_case.case_id,
            host_id=host_id,
            source=source,
        )
        if not definitions_match:
            _commit_extraction_definitions(
                manifest_path,
                cases_dir=cases_dir,
                host_id=host_id,
                source_artifact_id=source_artifact_id,
                apply=lambda fresh_host: reconcile.rebuild_manifest_definitions(extract_manifest, fresh_host),
            )
    except BaseException:
        if backup_root is not None:
            shutil.rmtree(root, ignore_errors=True)
            replace_with_retry(backup_root, root)
        raise
    if backup_root is not None:
        shutil.rmtree(backup_root)


# ---------------------------------------------------------------------------
# Running one extraction
# ---------------------------------------------------------------------------


def _load_profiles(request: ExtractRequest, profiles_dir: Path) -> tuple[list[ExtractProfile], list[ProfileRecord]]:
    """Load the profile set an ad-hoc run does not use, and the records naming it."""
    profiles = [] if request.is_adhoc else load_profiles(profiles_dir)
    return profiles, [ProfileRecord(name=profile.name, sha256=profile.sha256 or "") for profile in profiles]


def _tools_config_of(args: argparse.Namespace) -> Path:
    """The ``tools.yaml`` the run reads ``tools.pstrings`` from (the global ``--tools-config``); a request built without one uses the default."""
    return getattr(args, "tools_config", DEFAULT_TOOLS_CONFIG_PATH)


def _build_requested_plan(  # noqa: PLR0913 -- one parameter per input the two planners need between them
    image: ImageSource,
    request: ExtractRequest,
    *,
    profiles: list[ExtractProfile],
    host_os: str,
    existing_manifest: ExtractManifest | None,
    output_root: Path,
    tools_config: Path,
) -> ExtractionPlan:
    partition_keys = list(request.partition_keys) if request.partition_keys else None
    if request.is_adhoc:
        # --drop-adhoc plans an empty pattern set: it still enumerates the volumes, so
        # the merge and the publication run over exactly the scope a --path run would,
        # and every ad-hoc record inside it is left behind rather than carried forward.
        # --drop-path instead plans what survives the withdrawal, per volume.
        return build_adhoc_plan(
            image,
            list(request.paths),
            artifact_type=request.adhoc_artifact_type.value,
            partition_keys=partition_keys,
            patterns_by_partition=request.planned_patterns(existing_manifest),
            output_root=output_root,
            recorded_by_partition=request.recorded_outputs(existing_manifest),
        )
    return build_plan(
        image,
        profiles,
        host_os=host_os,
        partition_keys=partition_keys,
        profile_name=request.profile_name,
        output_root=output_root,
        adhoc_by_partition=request.recorded_adhoc_outputs(existing_manifest),
        tools_config=tools_config,
    )


def _require_destructive_confirm(args: argparse.Namespace) -> None:
    """Gate the two flags that destroy already-published output on ``--confirm`` (11章).

    The confirmation is tied to the flags rather than to the command because a plain
    ``extract`` only adds to ``extracted/``.
    """
    if args.dry_run or args.confirm:
        return
    if args.force:
        msg = "E_INPUT_CONFIRM_REQUIRED: --force rewrites extracted/ and requires --confirm"
        raise ValueError(msg)
    if args.drop_adhoc or args.drop_path:
        flag = "--drop-adhoc" if args.drop_adhoc else "--drop-path"
        msg = f"E_INPUT_CONFIRM_REQUIRED: {flag} deletes ad-hoc extracted files and requires --confirm"
        raise ValueError(msg)


def extract(args: argparse.Namespace) -> int:
    """Extract artifact files from a registered disk_image, recording the audit entry."""
    if args.list_adhoc:
        return extract_report.list_adhoc_patterns(args)
    if args.background and args.dry_run:
        msg = "E_INPUT_INVALID_ARGUMENT: --background cannot be combined with --dry-run"
        raise ValueError(msg)
    operation = begin_case_operation(args)
    if operation is None:
        return 0

    operation_id = operation.operation_id
    actor_username = operation.actor_username
    case_dir = args.cases_dir / args.case_id
    locked = False
    clock = StageClock()
    hashes = TreeHashes()
    try:
        with case_run_lock(
            case_dir=case_dir,
            case_id=args.case_id,
            operation="extract",
            operation_id=operation_id,
            actor_username=actor_username,
            adopt_reservation=operation.adopt_reservation,
            # Extraction writes the extracted/ store and never a normalized store (docs/design/07 「書き込みスコープ」).
            write_hosts=[],
        ):
            locked = True
            # Before anything is read for the run and before any entity or definition is touched, the dry run included:
            # a job reading an extracted file stops the run, whether or not the run would have changed that file
            # (docs/design/07-job-scheduler.md「入力を消す・置き換える操作」).
            refuse_active_jobs_on_extracted(
                case_dir,
                case_id=args.case_id,
                host=find_host_or_none(load_case_manifest(case_dir / "case.yaml", base_dir=args.cases_dir), args.host_id),
            )
            if not args.dry_run:
                # The start record is written under the lock and before any work, so that an operation which
                # holds the lock but never started cannot read as started (docs/design/09-result-store.md「enum規約」).
                # A dry run changes nothing and ends with no record, so it has no start to record either.
                start_warning = append_operation_entry(
                    case_dir=case_dir,
                    case_id=args.case_id,
                    event_type="artifact_extract_start",
                    result_status="success",
                    actor_username=actor_username,
                    actor_origin=operation.actor_origin,
                    operation_id=operation_id,
                    host_id=args.host_id,
                    artifact_id=args.artifact_id,
                    message="extraction started",
                )
                if start_warning is not None:
                    # Reporting that the record is missing is best-effort too: a status file that cannot be
                    # updated must not turn a lost start record into a failed extraction.
                    _aggregate_warning(case_dir=case_dir, case_id=args.case_id, warning=start_warning)
            try:
                return _extract(
                    args, operation_id=operation_id, actor_username=actor_username, actor_origin=operation.actor_origin, clock=clock, hashes=hashes
                )
            except _EXTRACT_FAILURES as exc:
                # Recorded while the lock is still held: a reader that sees the lock gone must find the end record
                # already there (docs/design/09-result-store.md「enum規約」).
                _record_extract_failure(args, operation, exc, clock, hashes)
                raise
    except _EXTRACT_FAILURES as exc:
        if not locked:
            # Taking the lock failed (it is held by someone else, or the reservation is gone): nothing ran.
            _record_extract_failure(args, operation, exc, clock, hashes)
        raise


#: OSError is in the tuple because publication is built on rmtree/rename/copy: an I/O failure there must still
#: leave an operation-log entry saying a destructive publish was attempted, rather than escaping as a bare traceback.
_EXTRACT_FAILURES = (ExtractError, OSError, RuntimeError, ValueError, TypeError)


def _record_extract_failure(args: argparse.Namespace, operation: OperationContext, exc: BaseException, clock: StageClock, hashes: TreeHashes) -> None:
    case_dir = args.cases_dir / args.case_id
    if not case_dir.exists():
        return
    # Notes included: a probe directory the planner could not remove is reported alongside the failure that ended
    # the plan, not instead of it (docs/design/15-disk-image-extraction.md 15.4「パス指定規約」).
    error_text = format_error_text(exc)
    record_case_operation(
        case_dir=case_dir,
        case_id=args.case_id,
        event_type="artifact_extract",
        result_status="failed",
        actor_username=operation.actor_username,
        actor_origin=operation.actor_origin,
        operation_id=operation.operation_id,
        host_id=args.host_id,
        artifact_id=args.artifact_id,
        error_code=_extract_error_code(error_text),
        retryable=False,
        message=error_text,
        details={"stages": clock.as_details(), **({"reused_hashes": reused} if (reused := hashes.reuse_summary()) is not None else {})},
    )


def preview_extraction(args: argparse.Namespace) -> dict[str, object]:
    """Build the ``--dry-run`` preview without taking the case lock or recording anything (the MCP server's dry run).

    The CLI's ``--dry-run`` runs inside the lock like every other command; a preview that answers a tool call must
    not, because it changes nothing a concurrent operation could be hurt by and would otherwise be refused whenever
    one runs. The planner still makes a throwaway ``.extract-plan-*`` directory beside ``extracted/`` to check output
    names against, and removes it before returning. An interrupted publication is not recovered here: that is a
    write, and the preview describes what is published now.
    """
    case_dir = args.cases_dir / args.case_id
    manifest = load_case_manifest(case_dir / "case.yaml", base_dir=args.cases_dir)
    host = find_host(manifest, args.host_id)
    source = find_artifact(host, args.artifact_id)
    if source.type != ArtifactType.DISK_IMAGE:
        msg = f"E_INPUT_UNSUPPORTED_TYPE: extract requires a disk_image artifact, got {source.type}"
        raise ValueError(msg)
    request = ExtractRequest.from_namespace(args)
    profiles, _ = _load_profiles(request, args.profiles_dir)
    # A preview does not hash the whole image (ADR-0247); it says what the records allow (ADR-0249) and the real extraction verifies.
    image_path = require_artifact_present(source, case_dir)
    paths = _PublicationPaths.for_operation(extracted_root(case_dir, request.host_id, request.artifact_id), "preview")
    existing_manifest = _existing_extract_manifest(paths.root, force=request.force)
    with open_image(image_path) as image:
        plan = _build_requested_plan(
            image,
            request,
            profiles=profiles,
            host_os=host.os.value,
            existing_manifest=existing_manifest,
            output_root=paths.staging,
            tools_config=_tools_config_of(args),
        )
        request.validate_dropped_patterns(existing_manifest, {volume.volume.partition_key for volume in plan.volumes})
        longest_path, path_warnings = check_path_lengths(plan, paths.staging, enforce=False)
        plan.warnings.extend(path_warnings)
        return extract_report.dry_run_payload(
            plan,
            host,
            request,
            longest_path=longest_path,
            existing_manifest=existing_manifest,
            integrity=preview_integrity(source, case_dir, args.host_id, image.members),
        )


def _extract(  # noqa: PLR0913 -- the run, who it is logged as, and the clock and hashes its end record reports
    args: argparse.Namespace, *, operation_id: str, actor_username: str, actor_origin: str, clock: StageClock, hashes: TreeHashes
) -> int:
    case_dir = args.cases_dir / args.case_id
    manifest_path = case_dir / "case.yaml"
    _recover_interrupted_publication(
        case_dir=case_dir,
        manifest_path=manifest_path,
        cases_dir=args.cases_dir,
        host_id=args.host_id,
        source_artifact_id=args.artifact_id,
    )
    manifest = load_case_manifest(manifest_path, base_dir=args.cases_dir)

    host = find_host(manifest, args.host_id)
    source = find_artifact(host, args.artifact_id)
    if source.type != ArtifactType.DISK_IMAGE:
        msg = f"E_INPUT_UNSUPPORTED_TYPE: extract requires a disk_image artifact, got {source.type}"
        raise ValueError(msg)

    _require_destructive_confirm(args)

    request = ExtractRequest.from_namespace(args)
    profiles, profile_records = _load_profiles(request, args.profiles_dir)
    # Loading the manifest no longer rehashes anything, so the source image is checked
    # here, immediately before open_image reads it (ADR-0002). A dry run only checks that it exists (ADR-0247).
    verified = None
    integrity: dict[str, str] = {}  # how the source was verified; only a real run has one to report
    if args.dry_run:
        image_path = require_artifact_present(source, case_dir)
    else:
        with clock.stage("verify"):
            verified = verify_image_integrity(source, case_dir, args.host_id, warn_link=True)
        image_path = resolve_artifact_path(source, case_dir)
        integrity = verified.verification.as_record()
    paths = _PublicationPaths.for_operation(extracted_root(case_dir, request.host_id, request.artifact_id), operation_id)
    # Read before planning: --drop-path resolves what survives the withdrawal from the
    # patterns each volume already records, and the plan is built from that.
    existing_manifest = _existing_extract_manifest(paths.root, force=request.force)

    with _timed_open_image(clock, image_path, covered=None if verified is None else verified.files) as image:
        with clock.stage("plan"):
            plan = _build_requested_plan(
                image,
                request,
                profiles=profiles,
                host_os=host.os.value,
                existing_manifest=existing_manifest,
                # The tree this run would write: planning consults the filesystem holding
                # it to decide which output names are one file (docs/design/15.4).
                output_root=paths.staging,
                tools_config=_tools_config_of(args),
            )
        if not request.is_adhoc:
            profile_records = reconcile.applied_profile_records(plan)
        selected_keys = {volume.volume.partition_key for volume in plan.volumes}
        request.validate_dropped_patterns(existing_manifest, selected_keys)
        # Staging regardless of execution form: cancellation reaches a foreground
        # extraction just as it does a worker, so both must publish all-or-nothing
        # (docs/design/15-disk-image-extraction.md).
        #
        # Path length is measured against staging rather than the final root:
        # materialization writes there first and that directory name is ~40 characters
        # longer, so measuring the published path would pass a plan that cannot
        # actually be written.
        longest_path, path_warnings = check_path_lengths(plan, paths.staging, enforce=not args.dry_run)
        plan.warnings.extend(path_warnings)
        link_warning = link_reuse_warning(image.members) if verified is None else verified.verification.link_warning
        if link_warning is not None:
            plan.run_warnings.append(link_warning)
            print(f"WARNING: {link_warning}", file=sys.stderr)

        if args.dry_run:
            preview = extract_report.dry_run_payload(
                plan,
                host,
                request,
                longest_path=longest_path,
                existing_manifest=existing_manifest,
                integrity=preview_integrity(source, case_dir, args.host_id, image.members),
            )
            impact = cast("dict[str, object]", preview["impact"])
            if dropped := cast("list[str]", impact.get("would_drop_artifact_ids") or []):
                searches = count_search_results_of(
                    case_dir,
                    case_id=request.case_id,
                    actor_username=actor_username,
                    host_id=request.host_id,
                    artifact_ids={*dropped, *downstream_ids(host, set(dropped))},
                )
                impact.update(search_results_impact(searches))
            print_json(preview)
            return 0

        if reconcile.is_noop(
            existing_manifest,
            request=request,
            source_sha256=source.sha256,
            plan=plan,
        ):
            return extract_report.report_noop(
                request,
                plan=plan,
                operation_id=operation_id,
                actor_username=actor_username,
                actor_origin=actor_origin,
                integrity=integrity,
                stages=clock.as_details(),
                hashes_reused=hashes.reuse_summary(),
            )

        dropped_searches: list[str] = []
        extract_manifest = _materialize_and_publish(
            image,
            plan=plan,
            request=request,
            paths=paths,
            host=host,
            source_sha256=source.sha256,
            profile_records=profile_records,
            existing_manifest=existing_manifest,
            selected_keys=selected_keys,
            case_manifest_path=manifest_path,
            actor_username=actor_username,
            clock=clock,
            hashes=hashes,
            dropped_searches=dropped_searches,
        )

    # A withdrawal that regenerates nothing has no extraction to report; one that does
    # (`--drop-adhoc --path`, or `--drop-path` with surviving patterns) reports the
    # extraction and carries the withdrawal alongside it.
    if request.withdraws_adhoc and plan.total_files() == 0:
        return extract_report.report_withdrawal(
            request,
            plan=plan,
            existing_manifest=existing_manifest,
            selected_keys=selected_keys,
            operation_id=operation_id,
            actor_username=actor_username,
            actor_origin=actor_origin,
            integrity=integrity,
            stages=clock.as_details(),
            hashes_reused=hashes.reuse_summary(),
            dropped_searches=len(dropped_searches),
        )

    return extract_report.report_extraction(
        request,
        plan=plan,
        extract_manifest=extract_manifest,
        existing_manifest=existing_manifest,
        selected_keys=selected_keys,
        operation_id=operation_id,
        actor_username=actor_username,
        actor_origin=actor_origin,
        integrity=integrity,
        stages=clock.as_details(),
        hashes_reused=hashes.reuse_summary(),
        dropped_searches=len(dropped_searches),
    )


def _materialize_and_publish(  # noqa: PLR0913 -- the run, both manifests, and the trees it publishes between
    image: ImageSource,
    *,
    plan: ExtractionPlan,
    request: ExtractRequest,
    paths: _PublicationPaths,
    host: HostEntry,
    source_sha256: str,
    profile_records: list[ProfileRecord],
    existing_manifest: ExtractManifest | None,
    selected_keys: set[str],
    case_manifest_path: Path,
    actor_username: str,
    clock: StageClock,
    hashes: TreeHashes,
    dropped_searches: list[str],
) -> ExtractManifest:
    """Write the plan into staging and publish it, or leave the previous run in place.

    Everything between the two is bookkeeping that has to succeed before anything is
    published: a manifest whose hashes disagree with the recorded extraction must abort
    while the previous output is still the published one.
    """
    defined_before = {artifact.artifact_id for artifact in host.artifacts if extraction_source_id(artifact) == request.artifact_id}
    with clock.stage("prepare_staging"):
        _prepare_staging(
            paths,
            existing_manifest,
            withdrawn_origin=request.withdrawn_origin,
            selected_keys=selected_keys,
            case_dir=request.case_dir,
            host_id=request.host_id,
            hashes=hashes,
        )
    try:
        if request.is_adhoc:
            _reuse_profile_files(plan, existing_manifest, staging=paths.staging)
        with clock.stage("materialize"):
            materialize(image, plan, paths.staging)
        _forget_links_of_written_files(plan, paths.root, hashes)
        raise_if_canceled()
        with clock.stage("keep_failed_generated"):
            _keep_failed_generated(plan, existing_manifest, paths=paths, case_dir=request.case_dir)
        with clock.stage("write_manifest"):
            extract_manifest = _write_manifest(
                plan=plan,
                request=request,
                paths=paths,
                host=host,
                source_sha256=source_sha256,
                profile_records=profile_records,
                existing_manifest=existing_manifest,
                hashes=hashes,
            )
        reconcile.reconcile_definitions(extract_manifest, host)
        with clock.stage("record_file_state"):
            measured = reconcile.record_file_state(
                extract_manifest,
                materialized_root=paths.staging,
                published_root=paths.root,
                case_dir=request.case_dir,
                hashes=hashes,
            )
        reconcile.verify_reextraction_hashes(existing_manifest, extract_manifest, adhoc=request.is_adhoc, plan=plan)
        extract_manifest.save(paths.staging / MANIFEST_FILENAME)
        # A definition this run removes (left out of the profile, every ad-hoc pattern withdrawn) takes its jobs with it, as
        # ``delete-artifact`` does -- swept before the removal is published, and refusing the run when a directory will not go,
        # so a result never outlives the artifact it describes. It comes after every check of the staged run, because a run
        # refused there keeps its definitions and so keeps their jobs. A definition that stays keeps its jobs
        # (docs/design/07-job-scheduler.md「入力を消す・置き換える操作」).
        # The same goes for the ``derived_files`` made (further down) from such a definition: a copy of a file that is gone from the
        # case, and the chain goes with its root. Their definitions leave ``case.yaml`` with the publication below. As in
        # ``delete-artifact`` (4.6節) the files go before that commit, while the ids are still registered, so a promotion cannot
        # reuse one; a commit that fails then leaves definitions whose files are gone, which ``delete-artifact`` removes.
        removed = defined_before - {derived.artifact_id for volume in extract_manifest.volumes for derived in volume.derived_artifacts}
        downstream = downstream_ids(host, removed)
        dropped_searches += drop_adhoc_jobs_of(
            request.case_dir, case_id=request.case_id, actor_username=actor_username, host_id=request.host_id, artifact_ids={*removed, *downstream}
        )
        drop_downstream_files(downstream, case_dir=request.case_dir, case_id=request.case_id, host_id=request.host_id, removed=removed)
        with clock.stage("publish"):
            _publish_staging(paths, host=host, source_artifact_id=request.artifact_id, manifest_path=case_manifest_path)
    except BaseException:
        shutil.rmtree(paths.staging, ignore_errors=True)
        raise
    with clock.stage("integrity_tables"):
        _write_integrity_tables(host, request, measured, hashes)
    return extract_manifest


__all__ = ["extract"]
