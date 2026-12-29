# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``extract`` subcommand: expand a disk_image into derived artifacts.

This module owns the flow of one run: reading the arguments, reserving the operation, recording its start and failure, and
reporting it.

What the run *means* lives elsewhere: ``extract/request.py`` resolves the request,
``extract/reconcile.py`` keeps the manifest, the ``case.yaml`` definitions and the bytes
in agreement, ``extract/publication.py`` publishes it all-or-nothing and recovers an
interrupted publication, and ``cli/extract_report.py`` reports the result.
"""

from __future__ import annotations

import contextlib
import logging
import sys
from functools import partial
from typing import TYPE_CHECKING, cast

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
from atoami.cli.artifact_commands import drop_downstream_files
from atoami.cli.background import _aggregate_warning, begin_case_operation

# Reuse the canonical hashing from core.case: extract must produce exactly the
# values load_case_manifest recomputes, otherwise reloading fails on hash mismatch.
from atoami.config import DEFAULT_TOOLS_CONFIG_PATH
from atoami.core.case import (
    downstream_ids,
    find_artifact,
    find_host,
    find_host_or_none,
    load_case_manifest,
    preview_integrity,
    require_artifact_present,
    resolve_artifact_path,
    verify_artifact_integrity,
    verify_image_integrity,
)
from atoami.core.integrity import link_reuse_warning
from atoami.core.operation_log import append_operation_entry, record_case_operation
from atoami.core.run_lock import case_run_lock
from atoami.core.stage_clock import StageClock
from atoami.extract import reconcile
from atoami.extract.collection import check_collection
from atoami.extract.collection_source import CollectionSource
from atoami.extract.extractor import (
    W_COLLECTION_INCOMPLETE,
    W_COLLECTOR_HASH_MISMATCH,
    W_NOT_COLLECTED,
    W_TARGET_MISSING,
    ExtractError,
    build_adhoc_plan,
    build_plan,
    check_path_lengths,
    extracted_root,
)
from atoami.extract.image_source import open_image
from atoami.extract.manifest import (
    MANIFEST_FILENAME,
    CollectionLayoutRecord,
    CollectionRecord,
    ExtractManifest,
    ProfileRecord,
    load_manifest_or_none,
)
from atoami.extract.profile import load_profiles
from atoami.extract.publication import PublicationPaths, materialize_and_publish, recover_interrupted_publication
from atoami.extract.request import ExtractRequest
from atoami.extract.tree_hashes import TreeHashes
from atoami.vocabulary import ArtifactType

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Collection, Iterator
    from pathlib import Path

    from atoami.cli.background import OperationContext
    from atoami.core.case import ArtifactEntry, HostEntry, Verification
    from atoami.extract.collection import CollectionLayout
    from atoami.extract.extractor import ExtractionPlan
    from atoami.extract.image_source import ImageSource
    from atoami.extract.profile import ExtractProfile


#: Appended to the "cannot read the manifest" message, because for ``extract`` an
#: unreadable manifest is exactly what ``--force`` exists to replace.
_REBUILD_REMEDY = "; re-run with --force --confirm to rebuild the extraction"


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


# ---------------------------------------------------------------------------
# Running one extraction
# ---------------------------------------------------------------------------


def _open_source(source: ArtifactEntry, path: Path, *, covered: Collection[Path] | None, layout: CollectionLayout | None) -> ImageSource:
    """The reader of what is extracted from: a disk image, or a collection folder, read with the ``layout`` its record was checked against."""
    if source.type is not ArtifactType.COLLECTION_DIR or layout is None:
        return open_image(path, covered=covered)
    return CollectionSource(path, layout)


def _refuse_changed_layout(source: ArtifactEntry, case_dir: Path, root: Path) -> CollectionLayout | None:
    """Refuse a layout other than the one the extraction under ``root`` was made with, before anything is planned or recovered (15.13).

    An interrupted publication keeps the earlier record in a backup beside ``root``, so those are looked at too. A record
    that cannot be read says nothing here; the run itself refuses it, or rebuilds it with ``--force``.

    Returns the layout of a collection folder, for the reader to use as it is: one run does not load the definition twice.
    """
    if source.type is not ArtifactType.COLLECTION_DIR:
        return None
    layout = check_collection(require_artifact_present(source, case_dir))
    current = CollectionLayoutRecord(name=layout.name, fingerprint=layout.fingerprint)
    for directory in (root, *PublicationPaths.leftovers(root, "backup")):
        with contextlib.suppress(ExtractError):
            manifest = load_manifest_or_none(directory / MANIFEST_FILENAME)
            if manifest is not None and manifest.collection is not None and manifest.collection.layout != current:
                msg = (
                    "E_EXTRACT_LAYOUT_CHANGED: the collection layout differs from the one the extraction was made with; "
                    "delete the collection_dir with delete-artifact --confirm, add it again and extract"
                )
                raise ValueError(msg)
    return layout


def _adapt_to_collection(plan: ExtractionPlan, image: ImageSource) -> None:
    """Record the layout, and word the warnings for a folder that holds only what was collected (15.13)."""
    if not isinstance(image, CollectionSource):
        return
    layout = CollectionLayoutRecord(name=image.layout.name, fingerprint=image.layout.fingerprint)
    plan.collection = CollectionRecord(layout=layout, hostname=image.hostname)
    plan.warnings.extend(f"{W_COLLECTION_INCOMPLETE}: {name}: {reason}" for name, reason in image.incomplete)
    plan.warnings.extend(f"{W_COLLECTOR_HASH_MISMATCH}: {name} differs from the seal of the records" for name in image.broken_seal)
    for warnings in (plan.warnings, *(volume.warnings for volume in plan.volumes)):
        warnings[:] = [warning.replace(W_TARGET_MISSING, W_NOT_COLLECTED, 1) for warning in warnings]


@contextlib.contextmanager
def _timed_open_image(
    clock: StageClock, source: ArtifactEntry, image_path: Path, *, covered: Collection[Path] | None, layout: CollectionLayout | None
) -> Iterator[ImageSource]:
    """``open_image``, with the time it takes to open the reader and find the volumes counted as the ``open`` stage."""
    with contextlib.ExitStack() as stack:
        with clock.stage("open"):
            image = stack.enter_context(_open_source(source, image_path, covered=covered, layout=layout))
        yield image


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
        plan = build_adhoc_plan(
            image,
            list(request.paths),
            artifact_type=request.adhoc_artifact_type.value,
            partition_keys=partition_keys,
            patterns_by_partition=request.planned_patterns(existing_manifest),
            output_root=output_root,
            recorded_by_partition=request.recorded_outputs(existing_manifest),
        )
    else:
        plan = build_plan(
            image,
            profiles,
            host_os=host_os,
            partition_keys=partition_keys,
            profile_name=request.profile_name,
            output_root=output_root,
            adhoc_by_partition=request.recorded_adhoc_outputs(existing_manifest),
            tools_config=tools_config,
        )
    _adapt_to_collection(plan, image)
    return plan


def _verify_source(source: ArtifactEntry, case_dir: Path, host_id: str) -> tuple[Verification, Collection[Path] | None]:
    """Verify what is about to be read; an image also says which files were covered, for its reader to be checked against."""
    if source.type is ArtifactType.COLLECTION_DIR:
        return verify_artifact_integrity(source, case_dir, host_id, warn_link=True), None
    image = verify_image_integrity(source, case_dir, host_id, warn_link=True)
    return image.verification, image.files


def _warn_of_collector_hashes(plan: ExtractionPlan, image: ImageSource) -> None:
    """Compare the files about to be copied with the hashes the collector recorded (15.13); extraction goes on either way."""
    if not isinstance(image, CollectionSource):
        return
    for volume, artifact in plan.planned_artifacts():
        key = volume.volume.partition_key
        volume.warnings.extend(
            f"{W_COLLECTOR_HASH_MISMATCH}: {key} {item.source_path}"
            for item in artifact.files
            if image.hash_mismatch(key, item.source_path, item.stream)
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
    if source.type not in (ArtifactType.DISK_IMAGE, ArtifactType.COLLECTION_DIR):
        msg = f"E_INPUT_UNSUPPORTED_TYPE: extract requires a disk_image or collection_dir artifact, got {source.type}"
        raise ValueError(msg)
    request = ExtractRequest.from_namespace(args)
    profiles, _ = _load_profiles(request, args.profiles_dir)
    # A preview does not hash the whole image (ADR-0247); it says what the records allow (ADR-0249) and the real extraction verifies.
    image_path = require_artifact_present(source, case_dir)
    paths = PublicationPaths.for_operation(extracted_root(case_dir, request.host_id, request.artifact_id), "preview")
    layout = _refuse_changed_layout(source, case_dir, paths.root)
    existing_manifest = _existing_extract_manifest(paths.root, force=request.force)
    with _open_source(source, image_path, covered=None, layout=layout) as image:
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


def _drop_removed(host: HostEntry, removed: set[str], *, request: ExtractRequest, actor_username: str, dropped_searches: list[str]) -> None:
    """Delete the jobs of the definitions a publication removes, and what was derived from them, before it commits the removal."""
    downstream = downstream_ids(host, removed)
    dropped_searches.extend(
        drop_adhoc_jobs_of(
            request.case_dir, case_id=request.case_id, actor_username=actor_username, host_id=request.host_id, artifact_ids={*removed, *downstream}
        )
    )
    drop_downstream_files(downstream, case_dir=request.case_dir, case_id=request.case_id, host_id=request.host_id, removed=removed)


def _extract(  # noqa: PLR0913 -- the run, who it is logged as, and the clock and hashes its end record reports
    args: argparse.Namespace, *, operation_id: str, actor_username: str, actor_origin: str, clock: StageClock, hashes: TreeHashes
) -> int:
    case_dir = args.cases_dir / args.case_id
    manifest_path = case_dir / "case.yaml"
    before = load_case_manifest(manifest_path, base_dir=args.cases_dir, verify_hashes=False)
    layout = _refuse_changed_layout(
        find_artifact(find_host(before, args.host_id), args.artifact_id), case_dir, extracted_root(case_dir, args.host_id, args.artifact_id)
    )
    recover_interrupted_publication(
        case_dir=case_dir,
        manifest_path=manifest_path,
        cases_dir=args.cases_dir,
        host_id=args.host_id,
        source_artifact_id=args.artifact_id,
    )
    manifest = load_case_manifest(manifest_path, base_dir=args.cases_dir)

    host = find_host(manifest, args.host_id)
    source = find_artifact(host, args.artifact_id)
    if source.type not in (ArtifactType.DISK_IMAGE, ArtifactType.COLLECTION_DIR):
        msg = f"E_INPUT_UNSUPPORTED_TYPE: extract requires a disk_image or collection_dir artifact, got {source.type}"
        raise ValueError(msg)

    _require_destructive_confirm(args)

    request = ExtractRequest.from_namespace(args)
    profiles, profile_records = _load_profiles(request, args.profiles_dir)
    # Loading the manifest no longer rehashes anything, so the source image is checked
    # here, immediately before open_image reads it (ADR-0002). A dry run only checks that it exists (ADR-0247).
    verification, covered = None, None
    integrity: dict[str, str] = {}  # how the source was verified; only a real run has one to report
    if args.dry_run:
        image_path = require_artifact_present(source, case_dir)
    else:
        with clock.stage("verify"):
            verification, covered = _verify_source(source, case_dir, args.host_id)
        image_path = resolve_artifact_path(source, case_dir)
        integrity = verification.as_record()
    paths = PublicationPaths.for_operation(extracted_root(case_dir, request.host_id, request.artifact_id), operation_id)
    # Read before planning: --drop-path resolves what survives the withdrawal from the
    # patterns each volume already records, and the plan is built from that.
    existing_manifest = _existing_extract_manifest(paths.root, force=request.force)

    with _timed_open_image(clock, source, image_path, covered=covered, layout=layout) as image:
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
        link_warning = link_reuse_warning(image.members) if verification is None else verification.link_warning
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
        _warn_of_collector_hashes(plan, image)

        extract_manifest = materialize_and_publish(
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
            clock=clock,
            hashes=hashes,
            drop_removed=partial(_drop_removed, request=request, actor_username=actor_username, dropped_searches=dropped_searches),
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


__all__ = ["extract"]
