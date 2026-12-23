# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Keep an extraction's three records in agreement, and decide when a run is a no-op.

One extraction is described three times: by ``extract_manifest.json``, by the
``case.yaml`` derived-artifact definitions, and by the bytes under ``extracted/``. The
functions here merge a fresh run into the previous manifest, refresh what each record
claims about the other two, and verify that a repeated run reproduced what was recorded
(docs/design/15-disk-image-extraction.md 15.4・15.6・15.9・15.10節).

Nothing here touches the filesystem beyond hashing, and nothing here knows about the
CLI: the publication mechanics live in ``atoami/cli/extract_command.py``.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

# Reuse the canonical hashing from core.case: extract must produce exactly the values
# load_case_manifest recomputes, otherwise reloading fails on hash mismatch.
from atoami.core.case import (
    _sha256_for_path,
    extraction_source_id,
    register_derived_artifact,
    resolve_artifact_path,
    sha256_for_artifact,
)
from atoami.core.integrity import TreeEntry, sha256_of_file
from atoami.extract.extractor import ExtractError
from atoami.extract.manifest import ORIGIN_ADHOC, ORIGIN_PROFILE, ProfileRecord
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.core.case import ArtifactEntry, HostEntry
    from atoami.extract.extractor import ExtractionPlan, PlannedVolume
    from atoami.extract.manifest import DerivedArtifactRecord, ExtractedFile, ExtractManifest, VolumeRecord
    from atoami.extract.request import ExtractRequest
    from atoami.extract.tree_hashes import TreeHashes


# ---------------------------------------------------------------------------
# Reading what a manifest records
# ---------------------------------------------------------------------------


def adhoc_patterns_by_partition(manifest: ExtractManifest | None) -> dict[str, list[str]]:
    """The ad-hoc pattern set each volume of ``manifest`` records."""
    return {volume.volume.partition_key: volume.adhoc_patterns for volume in (manifest.volumes if manifest is not None else [])}


def plan_warnings(plan: ExtractionPlan) -> list[str]:
    """The plan's warnings and its volumes', de-duplicated in enumeration order."""
    return list(dict.fromkeys([*plan.warnings, *(warning for volume in plan.volumes for warning in volume.warnings)]))


def applied_profile_records(plan: ExtractionPlan) -> list[ProfileRecord]:
    """The profiles the plan actually matched, rather than every profile loaded."""
    applied = {volume.profile.name: volume.profile.sha256 or "" for volume in plan.volumes if volume.profile is not None}
    return [ProfileRecord(name=name, sha256=sha256) for name, sha256 in sorted(applied.items())]


def applied_profile(volume: PlannedVolume) -> tuple[str | None, str]:
    """The ``(profile_name, profile_sha256)`` a profile extraction records for a volume: ``(None, "")`` where none applies."""
    return (None, "") if volume.profile is None else (volume.profile.name, volume.profile.sha256 or "")


def volume_profile_record(volume: PlannedVolume, previous: VolumeRecord | None, *, adhoc: bool) -> tuple[str | None, str | None]:
    """What the new record of ``volume`` says about the profile behind it (docs/design/15.10).

    An ad-hoc run applies none and carries over what was known. A profile run records what it applied, except where it could
    not make a target and so keeps the result an earlier, different or unknown, profile made: the volume then holds the
    results of two profiles, and records neither.
    """
    recorded = (None, None) if previous is None else (previous.profile_name, previous.profile_sha256)
    if adhoc:
        return recorded
    applied = applied_profile(volume)
    kept = previous is not None and any(
        derived.type in volume.failed_targets and derived.files_from(ORIGIN_PROFILE) for derived in previous.derived_artifacts
    )
    return (None, None) if kept and recorded != applied else applied


def adhoc_withdrawal(existing: ExtractManifest | None, selected_keys: set[str], plan: ExtractionPlan) -> tuple[int, list[str]]:
    """Count the ad-hoc file records this run removes, and which definitions go with them.

    A withdrawing run drops every recorded ad-hoc file in scope and then re-extracts what
    the plan still covers, so the net loss is what the plan does not produce. That makes
    one formula serve all three forms: ``--drop-adhoc`` plans nothing and loses
    everything, ``--drop-adhoc --path`` keeps what it re-extracts, and ``--drop-path``
    keeps every file the surviving patterns still match (15.9節).

    A record left with no files loses its manifest entry and its ``case.yaml``
    definition; one that also holds profile files keeps both and merely gets smaller.
    """
    produced = {(volume.volume.partition_key, item.source_path) for volume, artifact in plan.planned_artifacts() for item in artifact.files}
    file_count = 0
    dropped_artifact_ids: list[str] = []
    for volume in existing.volumes if existing is not None else []:
        if volume.volume.partition_key not in selected_keys:
            continue
        for derived in volume.derived_artifacts:
            withdrawn = [item for item in derived.files_from(ORIGIN_ADHOC) if (volume.volume.partition_key, item.source_path) not in produced]
            if not withdrawn:
                continue
            file_count += len(withdrawn)
            if len(withdrawn) == len(derived.files):
                dropped_artifact_ids.append(derived.artifact_id)
    return file_count, dropped_artifact_ids


# ---------------------------------------------------------------------------
# Merging a run into the previous manifest
# ---------------------------------------------------------------------------


def merge_volume_records(  # noqa: PLR0913 -- both staging and published roots define one path mapping
    existing_manifest: ExtractManifest | None,
    current_records: list[VolumeRecord],
    *,
    withdrawn_origin: str | None,
    materialized_root: Path,
    published_root: Path,
    case_dir: Path,
    hashes: TreeHashes,
) -> list[VolumeRecord]:
    """Combine this run's volume records with the ones it did not regenerate."""
    if existing_manifest is None:
        return current_records

    # current_records covers exactly the volumes this run selected, so a key missing
    # from it is a volume outside the --partition scope.
    current_by_key = {record.volume.partition_key: record for record in current_records}
    for old_record in existing_manifest.volumes:
        current = current_by_key.get(old_record.volume.partition_key)
        if current is None:
            # Out of scope: carry the previous result through untouched. Narrowing a
            # re-run to one partition must not delete the other partitions' output.
            # Copied so the hash refresh below cannot write into existing_manifest,
            # which is still needed as the comparison baseline.
            current_by_key[old_record.volume.partition_key] = old_record.model_copy(deep=True)
            continue
        current.derived_artifacts = merge_derived_records(
            old_record.derived_artifacts,
            current.derived_artifacts,
            withdrawn_origin=withdrawn_origin,
            kept_types=frozenset(current.failed_targets),
        )

    for record in current_by_key.values():
        for derived in record.derived_artifacts:
            published_output = case_dir / derived.relative_path
            output_dir = materialized_root / published_output.relative_to(published_root)
            if output_dir.is_dir():
                derived.sha256 = hashes.tree_sha256(output_dir)
    return list(current_by_key.values())


def _file_key(item: ExtractedFile) -> tuple[str, str]:
    """What makes two records one file: the same output name written from the same source."""
    return item.relative_path, item.source_path


def merge_derived_records(
    old_records: list[DerivedArtifactRecord],
    new_records: list[DerivedArtifactRecord],
    *,
    withdrawn_origin: str | None,
    kept_types: frozenset[str] = frozenset(),
) -> list[DerivedArtifactRecord]:
    """Combine one volume's previous and freshly produced derived artifacts.

    ``kept_types`` are the generate-type targets this run could not make: the record an earlier run left is kept whole, so a
    failed regeneration does not delete the result that succeeded (docs/design/15.4「未確保領域の文字列」).

    ``withdrawn_origin`` names the origin this run restates, whose previous files are
    therefore dropped; everything else survives (docs/design/15.4, 15.9). ``None`` means
    the run only adds, which is what a plain ``--path`` does. Both origins share a single
    record per type because they share a single output directory -- and therefore a
    single ``case.yaml`` entry and ``artifact_id``.
    """
    merged: dict[str, DerivedArtifactRecord] = {}
    for old in old_records:
        if old.type in kept_types:
            merged[old.type] = old.model_copy(deep=True)
            continue
        # Copied rather than filtered in place: these records belong to the manifest
        # verify_reextraction_hashes compares against afterwards, and mutating them
        # here would make it compare the new output with itself.
        retained = [item.model_copy(deep=True) for item in old.files if item.origin != withdrawn_origin]
        if retained:
            merged[old.type] = old.model_copy(deep=True, update={"files": retained})

    for new in new_records:
        previous = merged.pop(new.type, None)
        if previous is not None:
            # register_derived_artifact reused previous.artifact_id for this type, so
            # merging here keeps one record per id instead of emitting a duplicate. A
            # file re-extracted this run replaces its previous record rather than
            # appearing twice, which an accumulating --path would otherwise produce.
            # Only the record of the same source is replaced: another source under the
            # same output name is a different file, and that name is never replaced
            # silently (docs/design/15.4「アドホック抽出の出力名の衝突」).
            produced = {_file_key(item) for item in new.files}
            # A source both origins reach stays one origin=profile record: an ad-hoc run
            # leaves it as it is, and a profile run replaces an ad-hoc record with its own
            # (docs/design/15.4「同じ元のファイルがプロファイルとアドホック抽出の両方に当たる場合」).
            shared = {_file_key(item) for item in previous.files if item.origin == ORIGIN_PROFILE} & {
                _file_key(item) for item in new.files if item.origin == ORIGIN_ADHOC
            }
            new.files = sorted(
                [item for item in previous.files if _file_key(item) not in produced or _file_key(item) in shared]
                + [item for item in new.files if _file_key(item) not in shared],
                key=lambda item: item.relative_path,
            )
            new.user_map = new.user_map or previous.user_map
        merged[new.type] = new
    return list(merged.values())


# ---------------------------------------------------------------------------
# Making the other two records agree with the manifest
# ---------------------------------------------------------------------------


def reconcile_definitions(extract_manifest: ExtractManifest, host: HostEntry) -> None:
    """Make the ``case.yaml`` definitions agree with the manifest this run just built.

    ``register_derived_artifact`` only covers what the plan produced, so two kinds of
    drift survive it. A target removed from a profile -- or withdrawn by ``--drop-adhoc``
    -- keeps an entry the extraction no longer backs. A record that merely shrank, when
    the other origin's files were withdrawn from a derived artifact they shared, keeps
    the sha256 of the directory it had before. Either one fails every later verifying
    manifest load (15.9節).
    """
    recorded = {derived.artifact_id: derived.sha256 for volume in extract_manifest.volumes for derived in volume.derived_artifacts}
    source_artifact_id = extract_manifest.source_artifact_id
    host.artifacts = [
        artifact for artifact in host.artifacts if extraction_source_id(artifact) != source_artifact_id or artifact.artifact_id in recorded
    ]
    for artifact in host.artifacts:
        if extraction_source_id(artifact) == source_artifact_id:
            artifact.sha256 = recorded[artifact.artifact_id]


def record_file_state(
    manifest: ExtractManifest, *, materialized_root: Path, published_root: Path, case_dir: Path, hashes: TreeHashes
) -> dict[str, list[TreeEntry]]:
    """Hash what staging holds, and record whether the manifest is fully materialized.

    A file carried over from the previous manifest may have no bytes left:
    ``prune-extracted`` removes them while keeping the record (15.9節), and the staging
    tree is seeded with only what was found. Its recorded sha256 is kept -- that is the
    value a later re-extraction is verified against -- and its absence leaves
    ``materialized`` false, so a re-extraction narrowed by ``--partition`` or ``--path``
    cannot claim an extraction is whole when it restored only part of it.

    Returns each derived artifact's entries (what the walk measured), which the caller
    turns into integrity tables once the definitions are published (ADR-0041).
    """
    fully_materialized = True
    measured: dict[str, list[TreeEntry]] = {}
    for volume_record in manifest.volumes:
        for derived in volume_record.derived_artifacts:
            published_output = case_dir / derived.relative_path
            base = materialized_root / published_output.relative_to(published_root)
            if not base.is_dir():
                fully_materialized = fully_materialized and not derived.files
                continue
            entries = hashes.entries(base)
            measured[derived.artifact_id] = entries
            file_hashes = {entry.path: entry.sha256 for entry in entries if entry.kind == "file" and entry.sha256 is not None}
            for extracted in derived.files:
                file_hash = file_hashes.get(PurePosixPath(extracted.relative_path).as_posix())
                if file_hash is None:
                    fully_materialized = False
                else:
                    extracted.sha256 = file_hash
    manifest.materialized = fully_materialized
    return measured


# ---------------------------------------------------------------------------
# Verifying that a repeated run reproduced what was recorded
# ---------------------------------------------------------------------------


def _origin_hashes(manifest: ExtractManifest, origin: str, partitions: set[str] | None) -> dict[tuple[str, str], tuple[tuple[str, str, str], ...]]:
    """Return this origin's per-file hashes, keyed by volume and derived artifact, of ``partitions`` (``None``: every volume).

    Only this origin's files are compared: the record's tree hash now covers both
    origins, so it moves whenever the *other* origin changes, while idempotency is
    judged per origin (docs/design/15.10).
    """
    hashes: dict[tuple[str, str], tuple[tuple[str, str, str], ...]] = {}
    for volume in manifest.volumes:
        if partitions is not None and volume.volume.partition_key not in partitions:
            continue
        for derived in volume.derived_artifacts:
            files = derived.files_from(origin)
            if not files:
                continue
            hashes[volume.volume.partition_key, derived.artifact_id] = tuple(
                sorted((item.relative_path, item.source_path, item.sha256) for item in files),
            )
    return hashes


def _verify_shared_files(existing: ExtractManifest, current: ExtractManifest, plan: ExtractionPlan) -> None:
    """Check each profile-owned file an ad-hoc run planned against its recorded hash.

    An ad-hoc run leaves a file both origins reach as a profile record. The bytes are measured
    whether they were kept or copied again after ``prune-extracted``, and a measurement that
    differs from the hash recorded before is refused (docs/design/15.9「prune-extracted」).
    """

    def hashes(manifest: ExtractManifest) -> dict[tuple[str, str, str], str]:
        return {
            (volume.volume.partition_key, item.relative_path, item.source_path): item.sha256
            for volume in manifest.volumes
            for derived in volume.derived_artifacts
            for item in derived.files_from(ORIGIN_PROFILE)
        }

    recorded = hashes(existing)
    rebuilt = hashes(current)
    for volume, artifact in plan.planned_artifacts():
        for planned in artifact.files:
            key = (volume.volume.partition_key, planned.relative_path, planned.source_path)
            if key in recorded and key in rebuilt and recorded[key] != rebuilt[key]:
                error = f"E_EXTRACT_HASH_MISMATCH: re-extracted {planned.source_path} differs from the recorded manifest"
                raise ExtractError(error)


def verify_reextraction_hashes(existing: ExtractManifest | None, current: ExtractManifest, *, adhoc: bool, plan: ExtractionPlan) -> None:
    """Refuse a re-run whose output disagrees with the manifest it should reproduce."""
    # A pruned manifest (materialized=false) is deliberately still compared: keeping
    # the recorded hashes verifiable after the bytes are gone is the reason the
    # manifest outlives them (docs/design/15.9「実体を削除しても再現性が検証可能」).
    if existing is None or existing.source_sha256 != current.source_sha256:
        return
    if adhoc:
        _verify_shared_files(existing, current, plan)
        same_request = {key: sorted(value) for key, value in adhoc_patterns_by_partition(existing).items()} == {
            key: sorted(value) for key, value in adhoc_patterns_by_partition(current).items()
        }
        if not same_request:
            return
    origin = ORIGIN_ADHOC if adhoc else ORIGIN_PROFILE
    comparable: set[str] | None = None
    if not adhoc:
        # The profile's output is held to the record only where the volume records the profile applied now (15.9節).
        known = {volume.volume.partition_key: (volume.profile_name, volume.profile_sha256) for volume in existing.volumes}
        comparable = {volume.volume.partition_key for volume in plan.volumes if known.get(volume.volume.partition_key) == applied_profile(volume)}
        if not comparable:
            return
    # Only those volumes are indexed: an index of a large manifest is large (docs/design/12).
    recorded = _origin_hashes(existing, origin, comparable)
    rebuilt = _origin_hashes(current, origin, comparable)
    # Only entries present on both sides are compared. An entry withdrawn earlier --
    # by --drop-adhoc, or by deleting the derived artifact (15.9節) -- has no recorded
    # hash to disagree with, so re-extracting it must not read as a mismatch.
    if any(recorded[key] != rebuilt[key] for key in recorded.keys() & rebuilt.keys()):
        error = f"E_EXTRACT_HASH_MISMATCH: re-extracted {origin} output differs from the recorded manifest"
        raise ExtractError(error)


# ---------------------------------------------------------------------------
# Deciding that a run would change nothing (15.10節)
# ---------------------------------------------------------------------------


def _adhoc_run_is_noop(existing: ExtractManifest, *, request: ExtractRequest, selected_keys: set[str], plan: ExtractionPlan) -> bool:
    """Whether an ad-hoc run would leave the recorded request unchanged.

    ``--drop-path`` was validated to name a recorded pattern, so it always changes the
    record. ``--drop-adhoc`` alone is a no-op when the scope holds nothing to withdraw --
    ``materialized`` is deliberately not consulted there, because withdrawing a record
    does not depend on its bytes still being present. Otherwise an accumulating ``--path``
    changes nothing once every requested pattern is already recorded on every selected
    volume, so containment is the test; ``--drop-adhoc --path`` restates the whole set and
    needs an exact match.
    """
    if request.drop_paths:
        return False
    if not request.paths:
        # Patterns can outlive their files: every match may be a profile-owned file, or have been skipped by a
        # collision. The withdrawal still has patterns to clear then (15.10節).
        recorded_patterns = adhoc_patterns_by_partition(existing)
        return adhoc_withdrawal(existing, selected_keys, plan)[0] == 0 and not any(recorded_patterns.get(key) for key in selected_keys)
    if not existing.materialized or selected_keys != {volume.volume.partition_key for volume in existing.volumes}:
        return False
    recorded = adhoc_patterns_by_partition(existing)
    if request.drop_adhoc:
        return all(sorted(recorded.get(key, [])) == sorted(request.paths) for key in selected_keys)
    return all(set(request.paths) <= set(recorded.get(key, [])) for key in selected_keys)


def is_noop(
    existing: ExtractManifest | None,
    *,
    request: ExtractRequest,
    source_sha256: str,
    plan: ExtractionPlan,
) -> bool:
    """Whether running this request would leave the recorded extraction unchanged."""
    if existing is None or existing.source_sha256 != source_sha256 or request.force:
        return False
    selected_keys = {volume.volume.partition_key for volume in plan.volumes}
    if request.is_adhoc:
        return _adhoc_run_is_noop(existing, request=request, selected_keys=selected_keys, plan=plan)
    if not existing.materialized:
        return False
    existing_keys = {volume.volume.partition_key for volume in existing.volumes}
    if selected_keys != existing_keys:
        return False
    # A target the last run could not make is tried again, without --force (15.10節).
    if any(volume.failed_targets for volume in existing.volumes if volume.volume.partition_key in selected_keys):
        return False
    has_profile = any(derived.files_from(ORIGIN_PROFILE) for volume in existing.volumes for derived in volume.derived_artifacts)
    # Volume by volume: a --partition run records a changed profile for its volumes only (15.10節, ADR-0229).
    known = {volume.volume.partition_key: (volume.profile_name, volume.profile_sha256) for volume in existing.volumes}
    same_profiles = all(known.get(volume.volume.partition_key) == applied_profile(volume) for volume in plan.volumes)
    return has_profile and same_profiles and not _records_differ(existing, plan)


def _records_differ(existing: ExtractManifest, plan: ExtractionPlan) -> bool:
    """Whether what a selected volume would get differs from the types recorded for it, where the profile records cannot show it (15.10節).

    A ``--partition`` run records a changed profile while leaving the other volumes as they were, and an ``unmatched_volumes``
    profile gives a volume its one target by itself or every target when it matches or is named by ``--profile``.
    """
    generated = ArtifactType.UNALLOCATED_STRINGS.value
    recorded = {
        volume.volume.partition_key: {derived.type for derived in volume.derived_artifacts if derived.files_from(ORIGIN_PROFILE)}
        for volume in existing.volumes
    }
    for volume in plan.volumes:
        types = recorded.get(volume.volume.partition_key, set())
        planned = {artifact.artifact_type for artifact in volume.artifacts}
        # What the plan could not make counts: an earlier record of it is kept, and without one the failure has to be recorded.
        if (generated in planned.union(volume.failed_targets)) != (generated in types):
            return True
        if volume.unmatched and types - {generated}:
            return True
        # Nothing but what the fallback leaves, and now more is to be made.
        if types <= {generated} and planned - types:
            return True
    return False


# ---------------------------------------------------------------------------
# Recovering the definitions an interrupted publication lost (15.9節)
# ---------------------------------------------------------------------------


def raise_recovery_hash_mismatch(message: str) -> None:
    """Refuse a recovery whose manifest does not describe what is on disk."""
    error = f"E_EXTRACT_HASH_MISMATCH: {message}"
    raise ExtractError(error)


def _path_within_root(root: Path, relative_path: str) -> Path:
    candidate = root / relative_path
    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        raise_recovery_hash_mismatch(f"manifest path escapes extracted root: {relative_path}")
    return candidate


def manifest_definitions_match(extract_manifest: ExtractManifest, host: HostEntry) -> bool:
    """Whether ``case.yaml`` already holds exactly the definitions the manifest describes."""
    source_artifact_id = extract_manifest.source_artifact_id
    actual = {artifact.artifact_id: artifact for artifact in host.artifacts if extraction_source_id(artifact) == source_artifact_id}
    expected_count = sum(len(volume.derived_artifacts) for volume in extract_manifest.volumes)
    if len(actual) != expected_count:
        return False
    for volume in extract_manifest.volumes:
        for derived in volume.derived_artifacts:
            artifact = actual.get(derived.artifact_id)
            if artifact is None:
                return False
            expected_metadata: dict[str, Any] = {
                "path_base": "case_root",
                "derived_from": {
                    "artifact_id": source_artifact_id,
                    "partition_key": volume.volume.partition_key,
                },
                "partition": volume.volume.partition_metadata(),
            }
            # user_map is deliberately excluded: the operator may correct it by hand
            # (docs/design/15.4), and counting that as a definition mismatch would let
            # a plain re-run -- which requires no --confirm -- revert the correction.
            actual_metadata = {key: value for key, value in artifact.metadata.items() if key != "user_map"}
            actual_definition = (artifact.type.value, artifact.path.as_posix(), artifact.sha256, actual_metadata)
            expected_definition = (derived.type, derived.relative_path, derived.sha256, expected_metadata)
            if actual_definition != expected_definition:
                return False
    return True


def validate_recovery_manifest(  # noqa: PLR0913 -- validates one manifest against its complete publication context
    extract_manifest: ExtractManifest,
    *,
    root: Path,
    case_dir: Path,
    case_id: str,
    host_id: str,
    source: ArtifactEntry,
) -> None:
    """Refuse to recover from a manifest that does not describe this source artifact."""
    expected_context = (case_id, host_id, source.artifact_id, source.sha256)
    actual_context = (
        extract_manifest.case_id,
        extract_manifest.host_id,
        extract_manifest.source_artifact_id,
        extract_manifest.source_sha256,
    )
    if actual_context != expected_context:
        raise_recovery_hash_mismatch("extract manifest does not match the current source artifact")
    if sha256_for_artifact(resolve_artifact_path(source, case_dir), source.type) != source.sha256:
        raise_recovery_hash_mismatch("source artifact changed after registration")
    if not extract_manifest.materialized:
        # prune-extracted removed the very bytes the loop below hashes (15.9節). The
        # definitions it recovers are still exactly what the manifest records, so the
        # recovery proceeds on the context check alone.
        return

    for volume in extract_manifest.volumes:
        for derived in volume.derived_artifacts:
            artifact_path = (case_dir / derived.relative_path).resolve()
            try:
                artifact_path.relative_to(root.resolve())
            except ValueError:
                raise_recovery_hash_mismatch(f"derived path escapes extracted root: {derived.relative_path}")
            if _sha256_for_path(artifact_path) != derived.sha256:
                raise_recovery_hash_mismatch(f"derived artifact hash mismatch: {derived.artifact_id}")
            for extracted_file in derived.files:
                file_path = _path_within_root(artifact_path, extracted_file.relative_path)
                if sha256_of_file(file_path) != extracted_file.sha256:
                    raise_recovery_hash_mismatch(f"extracted file hash mismatch: {extracted_file.relative_path}")


def rebuild_manifest_definitions(extract_manifest: ExtractManifest, host: HostEntry) -> None:
    """Re-register every ``case.yaml`` definition the manifest describes."""
    source_artifact_id = extract_manifest.source_artifact_id
    # Recovery restores definitions the crash lost; it is not a re-extraction, so a
    # hand-corrected user_map is carried over instead of reverted to the auto value.
    # Only --force overwrites it (docs/design/11-entrypoints.md).
    preserved_user_maps = {
        artifact.artifact_id: artifact.metadata["user_map"]
        for artifact in host.artifacts
        if extraction_source_id(artifact) == source_artifact_id and "user_map" in artifact.metadata
    }
    host.artifacts = [artifact for artifact in host.artifacts if extraction_source_id(artifact) != source_artifact_id]
    occupied_ids = {artifact.artifact_id for artifact in host.artifacts}
    for volume in extract_manifest.volumes:
        for derived in volume.derived_artifacts:
            if derived.artifact_id in occupied_ids:
                raise_recovery_hash_mismatch(f"derived artifact id conflicts with an existing definition: {derived.artifact_id}")
            register_derived_artifact(
                host,
                artifact_type=ArtifactType(derived.type),
                relative_path=derived.relative_path,
                sha256=derived.sha256,
                source_artifact_id=source_artifact_id,
                partition_key=volume.volume.partition_key,
                partition=volume.volume.partition_metadata(),
                user_map=preserved_user_maps.get(derived.artifact_id, derived.user_map),
                artifact_id=derived.artifact_id,
            )
            occupied_ids.add(derived.artifact_id)


__all__ = [
    "adhoc_patterns_by_partition",
    "adhoc_withdrawal",
    "applied_profile_records",
    "is_noop",
    "manifest_definitions_match",
    "merge_derived_records",
    "merge_volume_records",
    "plan_warnings",
    "raise_recovery_hash_mismatch",
    "rebuild_manifest_definitions",
    "reconcile_definitions",
    "record_file_state",
    "validate_recovery_manifest",
    "verify_reextraction_hashes",
]
