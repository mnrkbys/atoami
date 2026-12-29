# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What ``extract`` reports: the dry-run preview, the audit entries, and stdout.

Kept apart from the extraction flow so that the two contracts it has to satisfy stay
reviewable in one place: the dry-run response elements of docs/design/11-entrypoints.md
11.2節, and the ``artifact_extract`` audit fields of 9章.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.cli._common import dry_run_preview
from atoami.core.case import register_derived_artifact
from atoami.core.operation_log import record_case_operation
from atoami.extract.extractor import WINDOWS_MAX_PATH, extracted_root, long_paths_enabled
from atoami.extract.manifest import MANIFEST_FILENAME, load_manifest_or_none
from atoami.extract.reconcile import adhoc_patterns_by_partition, adhoc_withdrawal, plan_warnings
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from atoami.core.case import HostEntry
    from atoami.extract.extractor import ExtractionPlan
    from atoami.extract.manifest import ExtractManifest
    from atoami.extract.request import ExtractRequest


def _record_extract_event(  # noqa: PLR0913 -- the run, who to log it as, and what happened
    request: ExtractRequest,
    *,
    operation_id: str,
    actor_username: str,
    actor_origin: str,
    message: str,
    details: dict[str, Any],
    integrity: dict[str, str],
    stages: dict[str, float],
    hashes_reused: dict[str, object] | None,
) -> None:
    """Append one successful ``artifact_extract`` entry against the source disk_image, with how its source was verified (ADR-0249).

    ``stages`` is the seconds each stage of the run took (docs/design/09-result-store.md).
    """
    record_case_operation(
        case_dir=request.case_dir,
        case_id=request.case_id,
        event_type="artifact_extract",
        result_status="success",
        actor_username=actor_username,
        actor_origin=actor_origin,
        operation_id=operation_id,
        host_id=request.host_id,
        artifact_id=request.artifact_id,
        message=message,
        details={**details, **integrity, "stages": stages, **({"reused_hashes": hashes_reused} if hashes_reused is not None else {})},
    )


def _collection_fields(plan: ExtractionPlan) -> dict[str, str | None]:
    """The computer a collection's records name, so that a folder of the wrong host is noticed (docs/design/15.13)."""
    return {} if plan.collection is None else {"hostname": plan.collection.hostname}


def dry_run_payload(  # noqa: PLR0913 -- the plan, host and request it describes, and how the source was verified
    plan: ExtractionPlan,
    host: HostEntry,
    request: ExtractRequest,
    *,
    longest_path: int,
    existing_manifest: ExtractManifest | None,
    integrity: dict[str, str | None],
) -> dict[str, Any]:
    """Build the ``--dry-run`` response for one extraction (11.2節); ``integrity`` says how the source image was verified (ADR-0249)."""
    volumes: list[dict[str, Any]] = []
    impact: list[dict[str, Any]] = []
    warnings: list[str] = [*plan.warnings, *plan.run_warnings]

    # Auto-numbering is previewed without mutating the manifest, so track claimed ids locally.
    preview_host = host.model_copy(deep=True)
    # Read from the manifest rather than from the plan: the plan holds what this run
    # would extract, while the preview has to show what is recorded now -- which is what
    # a --drop-path value must match (15.9節).
    recorded_patterns = adhoc_patterns_by_partition(existing_manifest)

    for volume in plan.volumes:
        volumes.append(
            {
                "partition_key": volume.volume.partition_key,
                "adhoc_patterns": recorded_patterns.get(volume.volume.partition_key, []),
                "index": volume.volume.index,
                "fs_type": volume.volume.fs_type,
                "label": volume.volume.label,
                "start_sector": volume.volume.start_sector,
                "mount_hint": volume.volume.mount_hint,
                "snapshot": None if volume.volume.snapshot is None else volume.volume.snapshot.model_dump(mode="json"),
                "encrypted": volume.volume.encrypted,
                "unlocked": volume.volume.unlocked,
                "profile": None if volume.profile is None else volume.profile.name,
                "skipped": volume.skipped,
            },
        )
        warnings.extend(volume.warnings)
        for artifact in volume.artifacts:
            # Previewed through the same call the real run makes, so re-extraction
            # reports the id it will actually reuse rather than a fresh max+1 that
            # will never be assigned (docs/design/11-entrypoints.md).
            entry = register_derived_artifact(
                preview_host,
                artifact_type=ArtifactType(artifact.artifact_type),
                relative_path="preview",
                sha256="",
                source_artifact_id=request.artifact_id,
                partition_key=volume.volume.partition_key,
                partition=volume.volume.partition_metadata(),
            )
            item = {
                "artifact_id": entry.artifact_id,
                "type": artifact.artifact_type,
                "partition_key": volume.volume.partition_key,
                "file_count": len(artifact.files),
            }
            if artifact.generation is not None:
                # The free clusters themselves; what is read past each run to finish a string is left out (15.4節).
                item["unallocated_bytes"] = sum(segment.owned_length for segment in artifact.generation.segments)
            impact.append(item)

    impact_payload: dict[str, Any] = {
        "would_create_count": len(impact),
        "artifacts": impact,
        "file_count": plan.total_files(),
    }
    if request.paths:
        impact_payload["matched_paths"] = [planned.source_path for _, artifact in plan.planned_artifacts() for planned in artifact.files]
    if request.withdraws_adhoc:
        selected_keys = {volume.volume.partition_key for volume in plan.volumes}
        withdrawn_files, dropped_artifact_ids = adhoc_withdrawal(existing_manifest, selected_keys, plan)
        impact_payload["would_drop_file_count"] = withdrawn_files
        impact_payload["would_drop_artifact_ids"] = dropped_artifact_ids
    return dry_run_preview(
        action="extract",
        case_id=request.case_id,
        host_id=request.host_id,
        artifact_id=request.artifact_id,
        extra={
            **integrity,
            **_collection_fields(plan),
            "volumes": volumes,
            "path_length": {
                "longest": longest_path,
                "exceeds_max_path": longest_path > WINDOWS_MAX_PATH,
                "long_paths_enabled": long_paths_enabled(),
            },
        },
        impact=impact_payload,
        warnings=warnings,
        # 11章: 既存の extracted/ を壊すのは --force と --drop-adhoc だけなので、
        # それ以外は確認を求めない
        requires_confirm=bool(request.force or request.withdraws_adhoc),
    )


def report_noop(  # noqa: PLR0913 -- the run, who to log it as, and how its source was verified
    request: ExtractRequest,
    *,
    plan: ExtractionPlan,
    operation_id: str,
    actor_username: str,
    actor_origin: str,
    integrity: dict[str, str],
    stages: dict[str, float],
    hashes_reused: dict[str, object] | None,
) -> int:
    """Log and report an extraction that already matches the recorded manifest (4.3節)."""
    _record_extract_event(
        request,
        operation_id=operation_id,
        actor_username=actor_username,
        actor_origin=actor_origin,
        message="extraction is already up to date",
        details={"no_op": True, "warnings": [*plan_warnings(plan), *plan.run_warnings]},
        integrity=integrity,
        stages=stages,
        hashes_reused=hashes_reused,
    )
    print("extraction is already up to date; no changes made")
    return 0


def _dropped_search_details(count: int) -> dict[str, int]:
    return {"deleted_indicator_search_count": count} if count else {}


def _print_dropped_searches(count: int) -> None:
    if count:
        print(f"deleted {count} indicator search result(s) that read a removed artifact")


def report_withdrawal(  # noqa: PLR0913 -- the run, what it withdrew from, and who to log it as
    request: ExtractRequest,
    *,
    plan: ExtractionPlan,
    existing_manifest: ExtractManifest | None,
    selected_keys: set[str],
    operation_id: str,
    actor_username: str,
    actor_origin: str,
    integrity: dict[str, str],
    stages: dict[str, float],
    hashes_reused: dict[str, object] | None,
    dropped_searches: int,
) -> int:
    """Log and report a run that produced nothing and removed records (15.9節).

    ``existing_manifest`` is the pre-run state: the merge copies the records it carries
    forward rather than mutating it, so it still describes what was withdrawn even
    though the new manifest is already published.
    """
    withdrawn_file_count, dropped_artifact_ids = adhoc_withdrawal(existing_manifest, selected_keys, plan)
    _record_extract_event(
        request,
        operation_id=operation_id,
        actor_username=actor_username,
        actor_origin=actor_origin,
        message="ad-hoc extraction records withdrawn",
        details={
            "withdrawn_file_count": withdrawn_file_count,
            "dropped_artifact_ids": dropped_artifact_ids,
            "warnings": [*plan_warnings(plan), *plan.run_warnings],
            **_dropped_search_details(dropped_searches),
        },
        integrity=integrity,
        stages=stages,
        hashes_reused=hashes_reused,
    )
    print(f"withdrew {withdrawn_file_count} ad-hoc file record(s); {len(dropped_artifact_ids)} derived artifact(s) dropped")
    for artifact_id in dropped_artifact_ids:
        print(f"  {artifact_id}")
    _print_dropped_searches(dropped_searches)
    return 0


def report_extraction(  # noqa: PLR0913 -- the run, both manifests it spans, and who to log it as
    request: ExtractRequest,
    *,
    plan: ExtractionPlan,
    extract_manifest: ExtractManifest,
    existing_manifest: ExtractManifest | None,
    selected_keys: set[str],
    operation_id: str,
    actor_username: str,
    actor_origin: str,
    integrity: dict[str, str],
    stages: dict[str, float],
    hashes_reused: dict[str, object] | None,
    dropped_searches: int,
) -> int:
    """Log and report a run that published new output."""
    # Counted from this run's own scope: the manifest also carries the volumes and the
    # other origin's files that were merely carried forward, and reporting those as
    # "extracted" would overstate what a --partition or --path run actually did.
    produced = [
        (volume_record, derived)
        for volume_record in extract_manifest.volumes
        if volume_record.volume.partition_key in selected_keys
        for derived in volume_record.derived_artifacts
        if derived.files_from(request.current_origin)
    ]
    skipped = sum(1 for volume in plan.volumes if volume.skipped)
    details: dict[str, Any] = {
        "created_count": len(produced),
        "skipped_volume_count": skipped,
        "derived_artifact_ids": [derived.artifact_id for _, derived in produced],
        "warnings": [*plan_warnings(plan), *plan.run_warnings],
        **_collection_fields(plan),
        **_dropped_search_details(dropped_searches),
    }
    withdrawn_file_count = 0
    if request.withdraws_adhoc:
        # A withdrawing run that also extracts reports the extraction below; the records
        # it removed first would otherwise go unrecorded (15.9節).
        withdrawn_file_count = adhoc_withdrawal(existing_manifest, selected_keys, plan)[0]
        details["withdrawn_file_count"] = withdrawn_file_count
    _record_extract_event(
        request,
        operation_id=operation_id,
        actor_username=actor_username,
        actor_origin=actor_origin,
        message="derived artifacts extracted",
        details=details,
        integrity=integrity,
        stages=stages,
        hashes_reused=hashes_reused,
    )
    print(f"extracted {len(produced)} derived artifact(s) from {len(plan.volumes)} volume(s); {skipped} volume(s) skipped")
    if withdrawn_file_count:
        print(f"withdrew {withdrawn_file_count} ad-hoc file record(s)")
    for volume_record, derived in produced:
        print(f"  {volume_record.volume.partition_key}  {derived.artifact_id:<20} {len(derived.files)} file(s)")
    _print_dropped_searches(dropped_searches)
    return 0


def list_adhoc_patterns(args: argparse.Namespace) -> int:
    """Print the recorded ad-hoc patterns of one disk_image and exit (11章).

    Answers "what can I pass to --drop-path" without opening the image, which a case on
    a 256 GB image or behind an FDE key would otherwise make expensive. That is also why
    it runs outside ``case_run_lock``: reading the published manifest changes nothing and
    must not wait for an extraction in progress.
    """
    _refuse_list_adhoc_combinations(args)
    root: Path = extracted_root(args.cases_dir / args.case_id, args.host_id, args.artifact_id)
    extract_manifest = load_manifest_or_none(root / MANIFEST_FILENAME)
    if extract_manifest is None:
        print("no extraction recorded; nothing to list")
        return 0
    selected = set(args.partition) if args.partition else None
    rows = [
        (volume.volume.partition_key, pattern)
        for volume in extract_manifest.volumes
        if selected is None or volume.volume.partition_key in selected
        for pattern in sorted(volume.adhoc_patterns)
    ]
    for partition_key, pattern in rows:
        print(f"{partition_key}\t{pattern}")
    if not rows:
        print("no ad-hoc patterns recorded")
    return 0


def _refuse_list_adhoc_combinations(args: argparse.Namespace) -> None:
    """``--list-adhoc`` reports the record; it extracts nothing and previews nothing."""
    conflicting = [
        name
        for name, value in (
            ("--profile", args.profile),
            ("--path", args.path),
            ("--drop-adhoc", args.drop_adhoc),
            ("--drop-path", args.drop_path),
            ("--as-artifact-type", args.as_artifact_type),
            ("--force", args.force),
            ("--dry-run", args.dry_run),
            ("--background", args.background),
        )
        if value
    ]
    if conflicting:
        msg = f"E_INPUT_INVALID_ARGUMENT: --list-adhoc cannot be combined with {', '.join(conflicting)}"
        raise ValueError(msg)


__all__ = ["dry_run_payload", "list_adhoc_patterns", "report_extraction", "report_noop", "report_withdrawal"]
