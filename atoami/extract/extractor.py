# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Materialize analysis inputs from a disk image into ``extracted/``.

The extract stage turns a ``disk_image`` into ordinary artifacts that existing
runners consume unchanged. See docs/design/15-disk-image-extraction.md.

This module implements the copy-type targets only. Generate-type targets
(``bodyfile`` for Linux ``file_timeline``) are not implemented yet.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import tempfile
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, TYPE_CHECKING

from atoami.config import DEFAULT_TOOLS_CONFIG_PATH
from atoami.core.case import EXTRACTED_DIR_NAME
from atoami.core.failure import is_disk_full
from atoami.core.operation_control import current_operation_canceled
from atoami.extract import unallocated
from atoami.extract.image_source import volume_size
from atoami.extract.profile import (
    DIR_PLACEHOLDER,
    RECURSIVE_GLOB,
    UNALLOCATED_STRINGS_GENERATOR,
    USERNAME_PLACEHOLDER,
    is_stream_glob,
    select_profile,
    select_unmatched_target,
    split_ads_pattern,
)
from atoami.runners.tool_exec import require_tool

if TYPE_CHECKING:
    from collections.abc import Iterator

    from atoami.extract.image_source import FileRef, ImageSource, VolumeRef
    from atoami.extract.manifest import CollectionRecord
    from atoami.extract.profile import ExtractProfile, ExtractTarget

WINDOWS_MAX_PATH = 260
_READ_CHUNK = 1024 * 1024

#: Attempts to remove the probe directory, and the pause before each retry. On Windows
#: an AV scanner or the indexer opens a file it saw appear, and the removal fails with
#: a sharing violation that clears on its own a moment later. Same shape as the retry
#: the case directory removal uses for SQLite handles.
_PROBE_REMOVE_ATTEMPTS = 5
_PROBE_REMOVE_BACKOFF_SECONDS = 0.1

W_NO_MATCHING_PROFILE = "W_EXTRACT_NO_MATCHING_PROFILE"
W_TARGET_MISSING = "W_EXTRACT_TARGET_MISSING"
W_NOT_COLLECTED = "W_EXTRACT_NOT_COLLECTED"
W_COLLECTION_INCOMPLETE = "W_EXTRACT_COLLECTION_INCOMPLETE"
W_COLLECTOR_HASH_MISMATCH = "W_EXTRACT_COLLECTOR_HASH_MISMATCH"
W_UNSUPPORTED_FS = "W_EXTRACT_UNSUPPORTED_FS"
W_PARTIAL_READ = "W_EXTRACT_PARTIAL_READ"
W_LONG_PATH = "W_EXTRACT_LONG_PATH"
W_UNSAFE_PATH = "W_EXTRACT_UNSAFE_PATH"
W_OUTPUT_COLLISION = "W_EXTRACT_OUTPUT_COLLISION"
W_EMPTY_SHORT_NAME = "W_EXTRACT_EMPTY_SHORT_NAME"
W_GENERATE_FAILED = "W_EXTRACT_GENERATE_FAILED"
E_PATH_TOO_LONG = "E_EXTRACT_PATH_TOO_LONG"
E_UNSAFE_PATH = "E_EXTRACT_UNSAFE_PATH"
E_IO_FAILED = "E_EXTRACT_IO_FAILED"
E_DISK_FULL = "E_DISK_FULL"
E_GENERATE_UNSUPPORTED = "E_EXTRACT_PROFILE_INVALID"
#: Same code, named for the second situation it reports: a profile whose targets map
#: two different sources onto one output path (docs/design/15.4「パス指定規約」).
E_DESTINATION_COLLISION = "E_EXTRACT_PROFILE_INVALID"
E_CANCELED_BY_USER = "E_CANCELED_BY_USER"

#: Where Linux keeps the home of user root, which is not below /home.
LINUX_HOME_ROOT = "/home"
ROOT_HOME = "/root"
ROOT_USER = "root"

#: The 8.3 name Windows generates: an uppercase base of at most eight characters ending in ``~<digits>`` with at least one
#: character before the ``~``, and an optional extension of one to three characters (docs/design/15.4「短い名前の形の空のファイル」).
#: Matching is case-sensitive on purpose, whatever the volume's filesystem does.
_SHORT_NAME_CHARACTERS = "A-Z0-9!#$%&'()@^_`{}~-"
_SHORT_NAME_SHAPE = re.compile(
    rf"(?=[{_SHORT_NAME_CHARACTERS}]{{1,8}}(?:\.|$))[{_SHORT_NAME_CHARACTERS}]+~[0-9]+(?:\.[{_SHORT_NAME_CHARACTERS}]{{1,3}})?"
)

#: Names Windows resolves to a device rather than a file, whatever the extension.
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{index}" for index in range(1, 10)), *(f"LPT{index}" for index in range(1, 10))},
)


class ExtractError(RuntimeError):
    """Raised when the extract stage cannot continue."""


@dataclass(slots=True)
class PlannedFile:
    """One file selected for extraction."""

    source_path: str
    relative_path: str
    size: int | None
    inode: str | None
    mft_sequence: int | None = None
    username: str | None = None
    #: The folder of ``username`` in the output that this file lives in (``alice``, or ``Users/alice`` in a ``preserve_paths`` target).
    user_folder: str | None = None
    #: Alternate data stream to read instead of the unnamed one (docs/design/15.4).
    stream: str | None = None
    #: The file is already in the output as a recorded ``origin=profile`` file, so :func:`materialize` leaves it alone (docs/design/15.4).
    reuse: bool = False


@dataclass(frozen=True, slots=True)
class RecordedOutput:
    """A file an earlier run recorded in an output directory, as the ad-hoc planner sees it.

    ``withdrawn`` marks an ``origin=adhoc`` file that this run removes before it extracts. It is
    reserved only if the run matches its source again, and then ahead of the run's other files
    (docs/design/15.4「アドホック抽出の出力名の衝突」).
    """

    relative_path: str
    source_path: str
    withdrawn: bool = False


@dataclass(frozen=True, slots=True)
class UnallocatedGeneration:
    """What generating ``unallocated_strings`` needs, fixed at planning time: the free runs to read and the pstrings to read them with."""

    segments: list[unallocated.Segment]
    pstrings: Path


@dataclass(slots=True)
class PlannedArtifact:
    """A derived artifact planned for one volume."""

    artifact_type: str
    files: list[PlannedFile] = field(default_factory=list)
    #: Set for a generate-type artifact, whose ``files`` are what the generation will write rather than files to copy.
    generation: UnallocatedGeneration | None = None

    def user_map(self) -> list[dict[str, str]]:
        """Build ``metadata.user_map`` from the per-user path expansion: a user and each folder the output keeps that user's files in."""
        pairs = sorted({(f.username, f.user_folder or f.username) for f in self.files if f.username})
        return [{"username": name, "folder": folder} for name, folder in pairs]


@dataclass(slots=True)
class PlannedVolume:
    """Extraction plan for a single volume."""

    volume: VolumeRef
    profile: ExtractProfile | None
    artifacts: list[PlannedArtifact] = field(default_factory=list)
    #: No profile matched, and ``profile`` applies through its ``unmatched_volumes`` target alone (15.4節).
    unmatched: bool = False
    warnings: list[str] = field(default_factory=list)
    #: The ``artifact_type`` of each generate-type target this run could not make (``W_EXTRACT_GENERATE_FAILED``), for the manifest (15.6).
    failed_targets: list[str] = field(default_factory=list)

    @property
    def skipped(self) -> bool:
        """Return whether this volume produces nothing."""
        return not self.artifacts


@dataclass(slots=True)
class ExtractionPlan:
    """The full plan for one disk image, before anything is written."""

    volumes: list[PlannedVolume] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: Warnings about this run rather than about what it extracts: reported with it, never recorded in the extract manifest.
    run_warnings: list[str] = field(default_factory=list)
    collection: CollectionRecord | None = None

    def planned_artifacts(self) -> list[tuple[PlannedVolume, PlannedArtifact]]:
        """Flatten the plan into (volume, artifact) pairs in enumeration order."""
        return [(volume, artifact) for volume in self.volumes for artifact in volume.artifacts]

    def total_files(self) -> int:
        """Return the number of files that would be written."""
        return sum(len(artifact.files) for _, artifact in self.planned_artifacts())


def build_plan(  # noqa: PLR0913 -- the planner takes its scope filters and its output filesystem as separate, independent inputs
    image: ImageSource,
    profiles: list[ExtractProfile],
    *,
    host_os: str | None = None,
    partition_keys: list[str] | None = None,
    profile_name: str | None = None,
    output_root: Path | None = None,
    adhoc_by_partition: dict[str, dict[str, list[RecordedOutput]]] | None = None,
    tools_config: Path = DEFAULT_TOOLS_CONFIG_PATH,
) -> ExtractionPlan:
    """Decide what would be extracted, without writing anything into ``output_root``.

    ``output_root`` is where the plan would be materialized. It is not written to;
    it only tells :func:`_destination_probe_dir` which filesystem decides whether two
    output names are one file (docs/design/15.4「パス指定規約」).

    ``adhoc_by_partition`` is the recorded ``origin=adhoc`` files of each volume by artifact
    type. A profile run keeps them, so their names are reserved before the profile's own and
    a profile file that collides with one refuses the plan.

    ``tools_config`` is the ``tools.yaml`` a generate-type target reads its tool from (``tools.pstrings``).
    """
    plan = ExtractionPlan()

    with _destination_probe_dir(output_root) as probe_dir:
        reservations = _DestinationReservations(probe_dir)
        for planned in _iter_planned_volumes(image, plan, partition_keys):
            volume_ref = planned.volume
            targets = _apply_profile(image, profiles, planned, host_os=host_os, profile_name=profile_name)
            profile = planned.profile
            if profile is None:
                continue

            for adhoc_type, adhoc_files in (adhoc_by_partition or {}).get(volume_ref.partition_key, {}).items():
                for item in adhoc_files:
                    reservations.claim_recorded_adhoc(output_key=f"{volume_ref.partition_key}/{adhoc_type}", item=item)

            for target in targets:
                if target.generate == UNALLOCATED_STRINGS_GENERATOR:
                    generated = _plan_unallocated_strings(image, planned, target, tools_config)
                    if generated is not None:
                        planned.artifacts.append(generated)
                    continue
                if target.is_generated:
                    msg = f"{E_GENERATE_UNSUPPORTED}: generate-type target {target.artifact_type!r} is not implemented yet (profile {profile.name})"
                    raise ExtractError(msg)
                artifact = _plan_target(image, volume_ref, target, planned.warnings, reservations)
                if artifact.files:
                    planned.artifacts.append(artifact)

    return plan


def _apply_profile(
    image: ImageSource, profiles: list[ExtractProfile], planned: PlannedVolume, *, host_os: str | None, profile_name: str | None
) -> list[ExtractTarget]:
    """Record on ``planned`` the profile that applies to its volume, and return the targets of it that do (docs/design/15.4「プロファイル選択」)."""
    volume_ref = planned.volume
    planned.profile = select_profile(profiles, image, volume_ref, host_os=host_os, requested_name=profile_name)
    if planned.profile is not None:
        return _without_generated(image, planned, planned.profile.targets)
    planned.warnings.append(f"{W_NO_MATCHING_PROFILE}: {volume_ref.partition_key}")
    fallback = select_unmatched_target(profiles, volume_ref, host_os=host_os)
    if fallback is None:
        return []
    profile, target = fallback
    targets = _without_generated(image, planned, [target])
    if targets:  # a fallback with nothing left to apply is not recorded as applied
        planned.profile = profile
        planned.unmatched = True
    return targets


def _without_generated(image: ImageSource, planned: PlannedVolume, targets: list[ExtractTarget]) -> list[ExtractTarget]:
    """``targets``, without the generated ones on a collection folder: they read the filesystem itself, which it does not have (15.13)."""
    if not getattr(image, "collected", False):  # duck-typed readers, as the tests use, are images
        return targets
    planned.warnings.extend(
        f"{W_NOT_COLLECTED}: {planned.volume.partition_key} {target.artifact_type.value} reads the filesystem itself"
        for target in targets
        if target.is_generated
    )
    return [target for target in targets if not target.is_generated]


def build_adhoc_plan(  # noqa: PLR0913 -- the patterns, their per-volume override, and the recorded output the names are checked against
    image: ImageSource,
    patterns: list[str],
    *,
    artifact_type: str,
    partition_keys: list[str] | None = None,
    patterns_by_partition: dict[str, list[str]] | None = None,
    output_root: Path | None = None,
    recorded_by_partition: dict[str, list[RecordedOutput]] | None = None,
) -> ExtractionPlan:
    """Plan files selected directly by CLI glob patterns without a profile.

    ``patterns_by_partition`` overrides ``patterns`` per volume, which ``--drop-path``
    needs: each volume carries its own recorded ad-hoc set, so what survives a
    withdrawal differs between them (docs/design/15.9).

    Output names are checked against the host filesystem like a profile's, but a
    collision skips the later file with a warning instead of refusing the plan
    (docs/design/15.4「アドホック抽出の出力名の衝突」). ``recorded_by_partition`` is what the
    output directory of ``artifact_type`` already holds in each volume, and ``output_root``
    is where the plan would be materialized.
    """
    plan = ExtractionPlan()
    recorded_by_partition = recorded_by_partition or {}
    # Without --partition a path is missing only if no volume has it (docs/design/15.4, ADR-0190): the patterns searched, with
    # the volumes whose ADS search was skipped as not NTFS, and the patterns some volume matched.
    searched: list[str] = []
    skipped_non_ntfs: set[str] = set()
    found: set[str] = set()

    with _destination_probe_dir(output_root) as probe_dir:
        reservations = _DestinationReservations(probe_dir)
        for planned in _iter_planned_volumes(image, plan, partition_keys):
            volume_ref = planned.volume
            volume_patterns = patterns if patterns_by_partition is None else patterns_by_partition.get(volume_ref.partition_key, [])

            candidates: list[PlannedFile] = []
            seen: set[str] = set()
            for pattern in volume_patterns:
                if pattern not in searched:
                    searched.append(pattern)
                unsupported_stream = _stream_filesystem_warning(volume_ref, pattern)
                if unsupported_stream is not None:
                    if partition_keys is None:
                        skipped_non_ntfs.add(pattern)
                    else:
                        planned.warnings.append(unsupported_stream)
                    continue
                reached: list[bool] = []
                matched, rejected = _plan_pattern(image, volume_ref, pattern, seen, flatten=False, reached=reached)
                candidates.extend(matched)
                _extend_new(planned.warnings, rejected)
                if reached:
                    found.add(pattern)
                elif partition_keys is not None:
                    planned.warnings.append(f"{W_TARGET_MISSING}: {volume_ref.partition_key} {pattern}")

            artifact = PlannedArtifact(artifact_type=artifact_type)
            artifact.files, collisions = _reserve_adhoc_destinations(
                candidates,
                recorded=recorded_by_partition.get(volume_ref.partition_key, []),
                reservations=reservations,
                output_key=f"{volume_ref.partition_key}/{artifact_type}",
            )
            planned.warnings.extend(f"{W_OUTPUT_COLLISION}: {volume_ref.partition_key} {artifact_type}: {message}" for message in collisions)
            artifact.files.sort(key=lambda item: item.relative_path)
            if artifact.files:
                planned.artifacts.append(artifact)

    if partition_keys is None:
        plan.warnings.extend(_missing_path_warnings(searched, found=found, skipped_non_ntfs=skipped_non_ntfs))
    return plan


def _missing_path_warnings(searched: list[str], *, found: set[str], skipped_non_ntfs: set[str]) -> list[str]:
    """One warning per ad-hoc path no volume reached, without a volume (docs/design/15.4)."""
    return [
        f"{W_TARGET_MISSING}: {pattern}" + (" (the stream was not searched on volumes that are not NTFS)" if pattern in skipped_non_ntfs else "")
        for pattern in searched
        if pattern not in found
    ]


def _reserve_adhoc_destinations(
    candidates: list[PlannedFile],
    *,
    recorded: list[RecordedOutput],
    reservations: _DestinationReservations,
    output_key: str,
) -> tuple[list[PlannedFile], list[str]]:
    """Reserve the output names of one volume's ad-hoc files; return the files that got theirs and why the others did not.

    The order decides which of two colliding files remains, and it is fixed so that the answer
    does not depend on how the request was split: the files already recorded here come first,
    then the files this run matches again that a withdrawal just removed, then the rest in
    ascending source path (docs/design/15.4「アドホック抽出の出力名の衝突」). A recorded file
    that collides with another recorded one is not this run's to report.
    """
    for item in recorded:
        if not item.withdrawn:
            reservations.claim(output_key=output_key, relative_path=item.relative_path, source_path=item.source_path)
    withdrawn_sources = {item.source_path for item in recorded if item.withdrawn}
    ordered = sorted(candidates, key=lambda item: (item.source_path not in withdrawn_sources, item.source_path))

    kept: list[PlannedFile] = []
    collisions: list[str] = []
    for candidate in ordered:
        holder = reservations.claim(output_key=output_key, relative_path=candidate.relative_path, source_path=candidate.source_path)
        if holder is None:
            kept.append(candidate)
        else:
            collisions.append(f"{candidate.source_path} was not extracted: its output {candidate.relative_path} is already taken by {holder}")
    return kept, collisions


def _iter_planned_volumes(image: ImageSource, plan: ExtractionPlan, partition_keys: list[str] | None) -> Iterator[PlannedVolume]:
    """Yield an in-scope volume's ``PlannedVolume``, already appended to ``plan``.

    A volume the ``--partition`` scope excludes never reaches the plan, and one without
    a readable filesystem reaches it carrying only its warning: it is recorded here and
    not yielded, so neither planner has to restate the skip.
    """
    for volume_ref in image.volumes():
        if partition_keys is not None and volume_ref.partition_key not in partition_keys:
            continue
        planned = PlannedVolume(volume=volume_ref, profile=None)
        plan.volumes.append(planned)
        if not volume_ref.has_filesystem:
            planned.warnings.append(f"{W_UNSUPPORTED_FS}: {volume_ref.partition_key} has no readable filesystem")
            continue
        yield planned


def _plan_target(
    image: ImageSource,
    volume_ref: VolumeRef,
    target: ExtractTarget,
    warnings: list[str],
    reservations: _DestinationReservations,
) -> PlannedArtifact:
    artifact = PlannedArtifact(artifact_type=target.artifact_type)
    seen: set[str] = set()
    preserve = target.preserve_paths

    # Searched first, so a file that a flattening pattern also reaches is written at its volume path.
    for pattern in target.optional_preserved_paths:
        unsupported_stream = _stream_filesystem_warning(volume_ref, pattern)
        if unsupported_stream is not None:
            warnings.append(unsupported_stream)
            continue
        planned, rejected = _plan_pattern(image, volume_ref, _files_below(pattern, preserve=True), seen, flatten=False, preserve=True)
        artifact.files.extend(planned)
        _extend_new(warnings, rejected)

    for pattern in target.paths:
        unsupported_stream = _stream_filesystem_warning(volume_ref, pattern)
        if unsupported_stream is not None:
            warnings.append(unsupported_stream)
            continue
        reached: list[bool] = []
        planned, rejected = _plan_pattern(
            image, volume_ref, _files_below(pattern, preserve=preserve), seen, flatten=not preserve, preserve=preserve, reached=reached
        )
        artifact.files.extend(planned)
        _extend_new(warnings, rejected)
        if not reached and not is_stream_glob(split_ads_pattern(pattern)[1]):
            # A globbed stream is a search, and "no such stream" is a normal answer:
            # ADS-hosted execution is absent from almost every image, so warning here
            # would fire on the healthy case and train operators to skip warnings
            # (docs/design/15.4). A literal stream names an object that should exist.
            warnings.append(f"{W_TARGET_MISSING}: {volume_ref.partition_key} {pattern}")

    # optional_paths is the same search; the only difference is that matching nothing
    # stays silent, because for these targets a version of Windows without them is
    # normal (docs/design/15.4「版によって無い対象」). Unreadability
    # (a stream on a non-NTFS volume) is still warned about, like paths.
    for pattern in target.optional_paths:
        unsupported_stream = _stream_filesystem_warning(volume_ref, pattern)
        if unsupported_stream is not None:
            warnings.append(unsupported_stream)
            continue
        planned, rejected = _plan_pattern(image, volume_ref, _files_below(pattern, preserve=preserve), seen, flatten=not preserve, preserve=preserve)
        artifact.files.extend(planned)
        _extend_new(warnings, rejected)

    planned_user, user_warnings = _plan_user_paths(image, volume_ref, target, seen)
    artifact.files.extend(planned_user)
    _extend_new(warnings, user_warnings)

    for pattern in target.per_user_trees:
        planned, rejected = _plan_tree(image, volume_ref, pattern, seen)
        artifact.files.extend(planned)
        _extend_new(warnings, rejected)

    artifact.files.sort(key=lambda f: f.relative_path)
    _reserve_destinations(artifact, reservations=reservations, volume_ref=volume_ref)
    return artifact


def _generate_failed(planned: PlannedVolume, artifact_type: str, reason: str) -> None:
    """Skip a generate-type target with ``W_EXTRACT_GENERATE_FAILED``, and remember it in the manifest's ``failed_targets[]`` (15.4)."""
    planned.warnings.append(f"{W_GENERATE_FAILED}: {planned.volume.partition_key} {artifact_type}: {reason}")
    if artifact_type not in planned.failed_targets:
        planned.failed_targets.append(artifact_type)


def _plan_unallocated_strings(image: ImageSource, planned: PlannedVolume, target: ExtractTarget, tools_config: Path) -> PlannedArtifact | None:
    """Plan ``generate: unallocated_strings`` for one volume: its free runs and the tool, or None with the reason recorded (docs/design/15.4「未確保領域の文字列」)."""
    volume_ref = planned.volume
    if volume_ref.fs_type != "ntfs":
        planned.warnings.append(
            f"{W_TARGET_MISSING}: {volume_ref.partition_key} {target.artifact_type.value} requires NTFS, got {volume_ref.fs_type or 'unknown'}"
        )
        return None
    try:
        ranges = image.free_cluster_ranges(volume_ref)
    except (RuntimeError, OSError, ValueError) as exc:
        _generate_failed(planned, target.artifact_type.value, str(exc))
        return None
    if not ranges:
        return None
    try:
        pstrings = unallocated.resolve_pstrings(tools_config)
        require_tool(pstrings, unallocated.TOOL_NAME)
    except (OSError, ValueError, TypeError) as exc:
        _generate_failed(planned, target.artifact_type.value, str(exc))
        return None
    try:
        # The segments are cut at the end of the volume.
        segments = unallocated.segments_of(ranges, volume_size(volume_ref))
    except RuntimeError as exc:
        _generate_failed(planned, target.artifact_type.value, str(exc))
        return None
    return PlannedArtifact(
        artifact_type=target.artifact_type.value,
        files=[
            PlannedFile(source_path="/", relative_path=name, size=None, inode=None) for name in (*unallocated.TSV_NAMES, unallocated.SEGMENTS_NAME)
        ],
        generation=UnallocatedGeneration(segments=segments, pstrings=pstrings),
    )


def _files_below(pattern: str, *, preserve: bool) -> str:
    """A pattern as it is searched: in a ``preserve_paths`` target a final ``**`` stands for every file below, not for the directories.

    A glob that ends in the recursive component matches the directories it walks, so the files are asked for by one more component.
    """
    return f"{pattern}/*" if preserve and pattern.rsplit("/", 1)[-1] == RECURSIVE_GLOB else pattern


def _plan_user_paths(image: ImageSource, volume_ref: VolumeRef, target: ExtractTarget, seen: set[str]) -> tuple[list[PlannedFile], list[str]]:
    """Plan the per-user entries of a target: each user's files, flattened below ``<username>/``.

    Only a ``per_user_paths`` entry that matches nothing is warned about, not an ``optional_per_user_paths`` one.

    A ``preserve_paths`` target keeps the volume-relative path instead (``Users/<username>/...``).
    """
    planned: list[PlannedFile] = []
    warnings: list[str] = []
    patterns = [(pattern, True) for pattern in target.per_user_paths] + [(pattern, False) for pattern in target.optional_per_user_paths]
    for pattern, required in patterns:
        matched = False
        for username, entry_pattern, home in _expand_user_patterns(image, volume_ref, pattern):
            for entry in image.iter_files(volume_ref, _files_below(entry_pattern, preserve=target.preserve_paths)):
                if entry.is_dir:
                    continue
                # A file an earlier pattern took is not missing.
                matched = True
                if entry.path in seen:
                    continue
                if _is_empty_short_name_file(image, volume_ref, entry):
                    _extend_new(warnings, [f"{W_EMPTY_SHORT_NAME}: {volume_ref.partition_key} {entry.path}"])
                    continue
                seen.add(entry.path)
                relative_path = entry.path.lstrip("/") if target.preserve_paths else f"{username}/{_basename(entry.path)}"
                unsafe = _unsafe_output_path(relative_path)
                if unsafe is not None:
                    warnings.append(f"{W_UNSAFE_PATH}: {volume_ref.partition_key} {entry.path}: {unsafe}")
                    continue
                planned.append(
                    PlannedFile(
                        source_path=entry.path,
                        relative_path=relative_path,
                        size=entry.size,
                        inode=entry.inode,
                        mft_sequence=entry.mft_sequence,
                        username=username,
                        user_folder=home.strip("/") if target.preserve_paths else username,
                    ),
                )
        if required and not matched:
            warnings.append(f"{W_TARGET_MISSING}: {volume_ref.partition_key} {pattern}")
    return planned, warnings


def _plan_tree(image: ImageSource, volume_ref: VolumeRef, pattern: str, seen: set[str]) -> tuple[list[PlannedFile], list[str]]:
    """Plan every file below each user's directory named by one ``per_user_trees`` entry.

    The output keeps the path from the user's home (``<username>/AppData/Local/...``), so the tree is the one a collection
    kit would have gathered. A user without the directory contributes nothing and is not warned about: not using the
    program is the normal case (docs/design/15.4「木の複製」).
    """
    planned: list[PlannedFile] = []
    rejected: list[str] = []
    for username, tree, user_home in _expand_user_patterns(image, volume_ref, pattern):
        escaped = tree.translate({ord("*"): "[*]", ord("?"): "[?]", ord("["): "[[]"})
        if not any(entry.is_dir for entry in image.iter_files(volume_ref, escaped)):
            continue
        # Filesystems differ in whether a listed path starts with "/", so both sides are compared without it.
        home = f"{user_home.lstrip('/')}/"
        for entry in image.iter_tree(volume_ref, tree):
            if entry.path in seen:
                continue
            if _is_empty_short_name_file(image, volume_ref, entry):
                _extend_new(rejected, [f"{W_EMPTY_SHORT_NAME}: {volume_ref.partition_key} {entry.path}"])
                continue
            seen.add(entry.path)
            below = entry.path.lstrip("/")
            relative_path = f"{username}/{below.removeprefix(home)}"
            unsafe = _unsafe_output_path(relative_path)
            if unsafe is not None:
                rejected.append(f"{W_UNSAFE_PATH}: {volume_ref.partition_key} {entry.path}: {unsafe}")
                continue
            planned.append(
                PlannedFile(
                    source_path=entry.path,
                    relative_path=relative_path,
                    size=entry.size,
                    inode=entry.inode,
                    mft_sequence=entry.mft_sequence,
                    username=username,
                    user_folder=username,
                ),
            )
    return planned, rejected


def _unrecorded_holder_message(probe_path: Path, exc: BaseException) -> str:
    """Render the refusal for a probe that was created but could not be written."""
    return f"{E_IO_FAILED}: reserved the output name {probe_path.name!r} but could not record the source holding it: {exc}"


class _DestinationReservations:
    """Which planned output names are one file, as decided by a real filesystem.

    Two names are the same destination exactly when the filesystem that will hold
    them resolves them to one object, and that rule is not reproducible from the
    strings. Windows drops trailing periods and spaces while resolving a name, so
    ``same.dat`` and ``same.dat.`` are one file; it compares the rest with the
    volume's ordinal case mapping, which is narrower than Python's ``casefold()``,
    so ``straße.txt`` and ``strasse.txt`` are two. Approximating either rule fails
    in a direction that matters: too loose loses evidence to a silent overwrite,
    too tight refuses a profile whose output would have been written correctly.

    So the host answers instead. Each planned name is created exclusively under a
    throwaway directory laid out like ``extracted/`` itself, and the create failing
    with ``FileExistsError`` *is* the answer: the host resolved this name onto one an
    earlier claim already made. Names it keeps apart each get their own file.

    Nothing is derived from the name, and nothing is derived from file numbering
    either. A filesystem that reports no usable ``st_ino`` answers this question just
    as well, because the answer is the exclusive create itself rather than anything
    read back about the object it made. Each probe file holds the source that claimed
    it, so a collision can still name both sides.

    A host that cannot be consulted at all does not get a fallback. Comparing the
    names to each other is what let a silent overwrite through in the first place, so
    a probe that fails refuses the plan (docs/design/15.4「パス指定規約」).
    """

    def __init__(self, probe_dir: Path) -> None:
        self._probe_dir = probe_dir
        #: ``(output key, source)`` of each recorded ad-hoc file reserved ahead of a profile's own, to name it in a refusal.
        self._adhoc_holders: set[tuple[str, str]] = set()

    def claim_recorded_adhoc(self, *, output_key: str, item: RecordedOutput) -> None:
        """Reserve the name of a recorded ad-hoc file before the plan's own files, remembering that it is ad-hoc."""
        self.claim(output_key=output_key, relative_path=item.relative_path, source_path=item.source_path)
        self._adhoc_holders.add((output_key, item.source_path))

    def is_recorded_adhoc(self, *, output_key: str, source_path: str) -> bool:
        """Whether ``source_path`` was reserved by :meth:`claim_recorded_adhoc` in this output directory."""
        return (output_key, source_path) in self._adhoc_holders

    def claim(self, *, output_key: str, relative_path: str, source_path: str) -> str | None:
        """Reserve one destination; return the source already holding it, or None."""
        probe_path = self._probe_dir / output_key / relative_path
        try:
            probe_path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(probe_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = self._holder_of(probe_path)
            return None if holder == source_path else holder
        except OSError as exc:
            msg = f"{E_IO_FAILED}: could not check the output name {relative_path!r} against {self._probe_dir}: {exc}"
            raise ExtractError(msg) from exc
        self._record_holder(descriptor, probe_path=probe_path, source_path=source_path)
        return None

    def _record_holder(self, descriptor: int, *, probe_path: Path, source_path: str) -> None:
        """Write the claiming source into the probe file that was just created.

        Takes the raw descriptor rather than the path: the name is the thing under
        question here, so reopening by it would ask the host a second question instead
        of writing to the file the first one already answered with.

        The descriptor is closed exactly once whatever happens -- ``os.fdopen`` takes
        ownership of it when it succeeds, and the bare close covers the case where it
        never got that far. A failure here means the reservation cannot say who holds
        the name, which is the same "the host could not be asked" the caller refuses on
        (docs/design/15.4「パス指定規約」).
        """
        try:
            handle = os.fdopen(descriptor, "wb")
        except OSError as exc:
            os.close(descriptor)
            raise ExtractError(_unrecorded_holder_message(probe_path, exc)) from exc
        try:
            with handle:
                handle.write(source_path.encode("utf-8"))
        except (OSError, UnicodeError) as exc:
            raise ExtractError(_unrecorded_holder_message(probe_path, exc)) from exc

    def _holder_of(self, probe_path: Path) -> str:
        """Return the source whose claim this name resolved onto.

        Read back rather than looked up by file id: the point of the probe is to work
        on a filesystem whose identifiers cannot be relied on, and the file's own
        contents are readable wherever it could be created.
        """
        try:
            holder = probe_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            msg = f"{E_IO_FAILED}: {probe_path.name!r} is already planned, but the source holding it could not be read back: {exc}"
            raise ExtractError(msg) from exc
        if not holder:
            msg = f"{E_IO_FAILED}: {probe_path.name!r} is already planned, but the source holding it was not recorded"
            raise ExtractError(msg)
        return holder


@contextmanager
def _destination_probe_dir(output_root: Path | None) -> Iterator[Path]:
    """Yield a throwaway directory on the filesystem the plan would be written to.

    Placed inside the nearest existing ancestor of the output root so the probe runs
    on the volume that will hold ``extracted/``: name equivalence is a property of
    that filesystem, and a probe on another one answers about the wrong host. The
    system temporary directory is the last resort, for a planner called with no
    output root at all -- a preview, or a caller that only wants the file list.
    """
    parent = _nearest_existing_dir(output_root)
    try:
        probe_dir = Path(tempfile.mkdtemp(prefix=".extract-plan-", dir=parent))
    except OSError as exc:
        # The first of the probe's own I/O failures, and the same refusal as the rest:
        # without a probe directory no output name can be checked at all.
        msg = f"{E_IO_FAILED}: could not create a directory under {parent} to check output names against: {exc}"
        raise ExtractError(msg) from exc
    try:
        yield probe_dir
    except BaseException as exc:
        # A cleanup failure must not take the place of the failure that ended the plan.
        # The operation log and the CLI read the error code off the front of that
        # exception (14.2節), so replacing it here would relabel the whole operation as
        # an I/O failure. The leftover is attached to it instead.
        cleanup = _remove_probe_dir(probe_dir)
        if cleanup is not None:
            exc.add_note(cleanup)
        raise
    cleanup = _remove_probe_dir(probe_dir)
    if cleanup is not None:
        raise ExtractError(cleanup)


def _remove_probe_dir(probe_dir: Path) -> str | None:
    """Remove the probe directory; return why it is still there, or None once gone.

    The plan must leave nothing on the output side (docs/design/15.4「パス指定規約」),
    and each probe file holds the source path that reserved the name -- evidence-derived
    text written outside the case directory. Discarding the removal error let both
    accumulate under a successful ``--dry-run``, so the post-condition is now checked
    rather than assumed.
    """
    failure: str | None = None
    for attempt in range(_PROBE_REMOVE_ATTEMPTS):
        if failure is not None:
            time.sleep(_PROBE_REMOVE_BACKOFF_SECONDS * attempt)
        try:
            shutil.rmtree(probe_dir)
        except OSError as exc:
            if not probe_dir.exists():
                # Gone regardless: another process removed it, or the error came from a
                # child that had already vanished. The post-condition is what is asked.
                return None
            failure = f"{E_IO_FAILED}: could not remove the directory {probe_dir} used to check output names: {exc}"
        else:
            return None
    return failure


def _nearest_existing_dir(candidate: Path | None) -> Path | None:
    """Return ``candidate`` or its closest existing ancestor; None when there is none."""
    if candidate is None:
        return None
    for path in (candidate, *candidate.parents):
        if path.is_dir():
            return path
    return None


def _reserve_destinations(artifact: PlannedArtifact, *, reservations: _DestinationReservations, volume_ref: VolumeRef) -> None:
    """Refuse a plan in which two different sources write to one output path.

    Profile targets flatten to a base name, so paths that are distinct in the image --
    ``/Windows/A/same.dat`` and ``/Windows/B/same.dat`` -- can name one file in
    ``extracted/``. Materialization opens each destination with ``wb``, so the later
    source would replace the earlier one while both plan entries survive: one evidence
    object lost, and a manifest attributing the surviving bytes and hash to two
    different ``source_path`` values. False provenance is worse than a failed
    extraction, and the alternatives -- renaming, numbering, hashing -- change the
    mapping between output name and source path without the operator asking, so the
    plan is rejected instead (docs/design/15.4「パス指定規約」).

    The reservation unit is the output directory, which is what a name can collide
    inside: ``artifact_output_dir()`` puts every artifact of one type on one volume
    into one directory, whichever target planned it.
    """
    output_key = f"{volume_ref.partition_key}/{artifact.artifact_type}"
    for planned_file in artifact.files:
        taken = reservations.claim(output_key=output_key, relative_path=planned_file.relative_path, source_path=planned_file.source_path)
        if taken is not None:
            msg = (
                f"{E_DESTINATION_COLLISION}: {volume_ref.partition_key} {artifact.artifact_type}: "
                f"{taken} and {planned_file.source_path} both extract to {planned_file.relative_path}"
            )
            if reservations.is_recorded_adhoc(output_key=output_key, source_path=taken):
                msg += f"; {taken} was extracted ad hoc, withdraw it with `extract --drop-path <pattern> --confirm` (`extract --list-adhoc` shows the patterns)"
            raise ExtractError(msg)


def _iter_matches(image: ImageSource, volume_ref: VolumeRef, base_pattern: str, *, keep_dir: bool) -> Iterator[tuple[str | None, FileRef]]:
    """Yield ``(directory name, entry)`` for what ``base_pattern`` matches.

    ``{dir}`` is a profile-only placeholder. It matches one directory level and the name of the directory the volume
    really holds there stays in the output, so it is read from the directories the part of the pattern before it
    matches, not from a position in the pattern: ``**`` before it can consume any number of levels
    (docs/design/15.4「パス指定規約」). The name is None for a pattern without the placeholder.
    """
    if not keep_dir or DIR_PLACEHOLDER not in base_pattern:
        for entry in image.iter_files(volume_ref, base_pattern):
            yield None, entry
        return
    prefix, _, suffix = base_pattern.partition(DIR_PLACEHOLDER)
    directories = sorted({entry.path.rstrip("/") for entry in image.iter_files(volume_ref, f"{prefix}*") if entry.is_dir})
    for directory in directories:
        escaped = directory.translate({ord("*"): "[*]", ord("?"): "[?]", ord("["): "[[]"})
        for entry in image.iter_files(volume_ref, f"{escaped}{suffix}"):
            yield _basename(directory), entry


def _plan_pattern(  # noqa: PLR0913 -- the search and the two naming switches the profile targets and --path differ in
    image: ImageSource,
    volume_ref: VolumeRef,
    pattern: str,
    seen: set[str],
    *,
    flatten: bool,
    preserve: bool = False,
    reached: list[bool] | None = None,
) -> tuple[list[PlannedFile], list[str]]:
    """Plan the files one glob pattern matches, resolving an ADS suffix if present.

    ``reached`` gets ``True`` when the pattern selected a source at all, including one an earlier pattern already took
    (``seen``), so a caller can tell an overlapping pattern from a missing one.

    ``preserve`` is a ``preserve_paths`` target: the output is the volume-relative path, and a ``{dir}`` in the pattern is still
    expanded (it only stops adding the directory name, which the path already holds).

    Shared by the profile targets and by ad-hoc ``--path``: the selection is the same
    search, and only the output naming differs (see :func:`_stream_output_name`).

    Returns the planned files and the warnings for matches that were dropped, so a
    caller can tell "the pattern matched nothing" from "everything it matched was
    unusable as an output name" instead of reporting both as a missing target.
    """
    base_pattern, stream_pattern = split_ads_pattern(pattern)
    globbed = is_stream_glob(stream_pattern)
    planned: list[PlannedFile] = []
    rejected: list[str] = []

    for dir_name, entry in _iter_matches(image, volume_ref, base_pattern, keep_dir=flatten or preserve):
        if entry.is_dir:
            continue
        for stream in _resolve_streams(image, volume_ref, entry.path, stream_pattern):
            # The stream name is what distinguishes $UsnJrnl:$J from $UsnJrnl, so it is
            # part of the identity used for de-duplication and for the output name.
            key = entry.path if stream is None else f"{entry.path}:{stream}"
            if reached is not None:
                reached.append(True)
            if key in seen:
                continue
            if stream is None and _is_empty_short_name_file(image, volume_ref, entry):
                rejected.append(f"{W_EMPTY_SHORT_NAME}: {volume_ref.partition_key} {key}")
                continue
            seen.add(key)
            relative_path = _stream_output_name(entry.path, stream, globbed=globbed, flatten=flatten)
            if dir_name is not None and not preserve:
                relative_path = f"{dir_name}/{relative_path}"
            unsafe = _unsafe_output_path(relative_path)
            if unsafe is not None:
                rejected.append(f"{W_UNSAFE_PATH}: {volume_ref.partition_key} {key}: {unsafe}")
                continue
            planned.append(
                PlannedFile(
                    source_path=key,
                    relative_path=relative_path,
                    # The stream's own size is only known once it is read.
                    size=entry.size if stream is None else None,
                    inode=entry.inode,
                    mft_sequence=entry.mft_sequence,
                    stream=stream,
                ),
            )
    return planned, rejected


def _stream_output_name(path: str, stream: str | None, *, globbed: bool, flatten: bool) -> str:
    """Return the ``extracted/`` file name for one matched source (docs/design/15.4).

    A profile target flattens to the base name, and under it a literal stream is
    written under the stream name alone, so ``$UsnJrnl:$J`` lands as ``$J`` and matches
    the alias table's primary name. A globbed stream keeps the base file name in front,
    because one pattern can pull the same stream name off several base files, and
    because for an ADS artifact the carrier file is itself part of the finding.

    Ad-hoc output keeps the whole source path instead -- there is no alias table to
    match and no profile saying which directory a bare name belongs in -- so the name
    is already unique and the stream is simply suffixed onto it, globbed or not.
    """
    base = _basename(path) if flatten else path.lstrip("/")
    if stream is None:
        return base
    if flatten and not globbed:
        return stream
    return f"{base}__{stream}"


def _unsafe_output_path(relative_path: str) -> str | None:
    r"""Return why ``relative_path`` cannot name a file under an output directory.

    The name is built from names read out of the image, which is evidence rather than
    input we control: a directory literally called ``..``, or a name carrying a drive
    letter, is something a damaged or hostile filesystem can contain. Joining such a
    name onto the output directory resolves it and writes outside the artifact, so the
    file is dropped while planning instead (docs/design/15.4).

    The Windows-only rules stay Windows-only: elsewhere ``aux`` and ``C:`` are ordinary
    file names, and refusing them would discard evidence that writes correctly. Which
    characters separate components is part of that: a backslash divides a path on
    Windows, while on POSIX it is an ordinary filename character, so splitting on it
    there would reject ``a\..\b`` -- one file the host writes safely under the output
    root -- as traversal.
    """
    if not relative_path:
        return "empty output name"

    on_windows = platform.system() == "Windows"
    separated = relative_path.replace("\\", "/") if on_windows else relative_path
    for component in separated.split("/"):
        if not component:
            return f"empty component in output name {relative_path!r}"
        if component in {".", ".."}:
            return f"traversal component {component!r} in output name {relative_path!r}"
        if on_windows and ":" in component:
            return f"drive or stream separator in output name {relative_path!r}"
        if on_windows and component.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
            return f"reserved device name {component!r} in output name {relative_path!r}"
    return None


def _resolve_within(output_dir: Path, relative_path: str) -> Path:
    """Return the destination path, refusing one that leaves ``output_dir``.

    Planning already drops the names that could escape, so reaching here means that
    guard did not hold -- a caller building ``relative_path`` some other way, or a
    symlinked output tree. Writing outside the case is not something to warn about and
    continue past, so the extraction stops (docs/design/15.11).
    """
    destination = output_dir / relative_path
    try:
        destination.resolve().relative_to(output_dir.resolve())
    except ValueError:
        msg = f"{E_UNSAFE_PATH}: {relative_path!r} resolves outside {output_dir}"
        raise ExtractError(msg) from None
    return destination


def _resolve_streams(
    image: ImageSource,
    volume_ref: VolumeRef,
    path: str,
    stream_pattern: str | None,
) -> list[str | None]:
    """Return the streams of ``path`` selected by a pattern, as ``PlannedFile.stream`` values.

    ``[None]`` means the unnamed stream, i.e. the file itself. A literal stream yields
    at most one name and an absent one yields nothing, which is what makes the caller
    report it as missing.
    """
    if stream_pattern is None:
        return [None]
    if not is_stream_glob(stream_pattern):
        return [stream_pattern] if image.exists(volume_ref, path, stream=stream_pattern) else []
    return [*sorted(image.iter_streams(volume_ref, path, stream_pattern))]


def _stream_filesystem_warning(volume_ref: VolumeRef, pattern: str) -> str | None:
    """Return why this pattern's alternate data stream cannot be read here, or None.

    NTFS is required, so require it rather than denying a list of known non-NTFS
    filesystems: FAT, exFAT, ReFS and unrecognized volumes would otherwise pass the
    check and then match nothing, dropping the files with a warning that does not say
    why. The target is skipped rather than failing the run, because one volume's
    problem must not fail the whole extraction (docs/design/15.11).
    """
    _, stream = split_ads_pattern(pattern)
    if stream is None or volume_ref.fs_type == "ntfs":
        return None
    return f"{W_TARGET_MISSING}: {volume_ref.partition_key} {pattern} requires NTFS, got {volume_ref.fs_type or 'unknown'}"


def _expand_user_patterns(image: ImageSource, volume_ref: VolumeRef, pattern: str) -> list[tuple[str, str, str]]:
    """Replace ``{username}`` with each user directory found on the volume: ``(username, pattern, the user's home)``.

    Under ``/home`` the home of user ``root`` is ``/root``, outside ``/home``, so it is expanded as well when the volume has it
    (docs/design/15.4「パス指定規約」).
    """
    if USERNAME_PLACEHOLDER not in pattern:
        return []
    prefix, _, suffix = pattern.partition(USERNAME_PLACEHOLDER)
    user_root = prefix.rstrip("/")
    if not user_root:
        return []

    expanded: list[tuple[str, str, str]] = []
    for entry in image.iter_files(volume_ref, f"{user_root}/*"):
        if not entry.is_dir:
            continue
        username = _basename(entry.path)
        expanded.append((username, f"{user_root}/{username}{suffix}", f"{user_root}/{username}"))
    if user_root == LINUX_HOME_ROOT and any(entry.is_dir for entry in image.iter_files(volume_ref, ROOT_HOME)):
        expanded.append((ROOT_USER, f"{ROOT_HOME}{suffix}", ROOT_HOME))
    expanded.sort()
    return expanded


def _extend_new(warnings: list[str], new: list[str]) -> None:
    """Add the warnings not already there: overlapping patterns reach a skipped file again and report it again."""
    warnings.extend(warning for warning in new if warning not in warnings)


def _is_empty_short_name_file(image: ImageSource, volume_ref: VolumeRef, entry: FileRef) -> bool:
    """Return whether ``entry`` is an empty file whose name has the shape of a generated short name.

    Such a file is not extracted (docs/design/15.4「短い名前の形の空のファイル」, ADR-0155). The cheap tests come first, so
    the streams of a file are only read when its name has the shape and its unnamed stream is 0 bytes. A 0-byte named
    stream does not count as data.

    The skipped file is not entered in ``seen``: a second pattern that reaches it finds it empty again, so that pattern
    is not reported as a missing target (the callers keep one warning per file with :func:`_extend_new`).
    """
    if entry.size != 0 or _SHORT_NAME_SHAPE.fullmatch(_basename(entry.path)) is None:
        return False
    if volume_ref.fs_type != "ntfs":
        return True  # only NTFS has named streams
    # strict: "could not list the streams" must not read as "has none". A file whose streams cannot be listed or read is
    # not known to be empty, so it is extracted and the copy reports any read failure for that file alone.
    try:
        for stream in image.iter_streams(volume_ref, entry.path, "*", strict=True):
            with image.open_file(volume_ref, entry.path, stream=stream) as handle:
                if handle.read(1):
                    return False
    except Exception:  # noqa: BLE001 -- any failure to look means emptiness was not established
        return False
    return True


def _basename(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1]


def extracted_root(case_dir: Path, host_id: str, disk_artifact_id: str) -> Path:
    """Return ``<case_dir>/<host_id>/extracted/<disk_artifact_id>``."""
    return case_dir / host_id / EXTRACTED_DIR_NAME / disk_artifact_id


def artifact_output_dir(root: Path, volume_ref: VolumeRef, artifact_type: str) -> Path:
    """Return the directory a derived artifact is materialized into."""
    return root / volume_ref.partition_key / artifact_type


def check_path_lengths(plan: ExtractionPlan, root: Path, *, enforce: bool = True) -> tuple[int, list[str]]:
    """Return the longest projected path length and any path-length warnings.

    On Windows a projected path over ``MAX_PATH`` is only tolerated when the OS
    long-path support is enabled; otherwise extraction is refused so the operator
    can move the case directory or shorten identifiers before writing anything.
    See docs/design/15.5.
    """
    longest = 0
    for volume, artifact in plan.planned_artifacts():
        base = artifact_output_dir(root, volume.volume, artifact.artifact_type)
        for planned_file in artifact.files:
            longest = max(longest, len(str(base / planned_file.relative_path)))

    if longest <= WINDOWS_MAX_PATH or platform.system() != "Windows":
        return longest, []

    if long_paths_enabled():
        return longest, [f"{W_LONG_PATH}: longest projected path is {longest} characters"]

    if not enforce:
        # --dry-run previews rather than refuses (docs/design/11-entrypoints.md), but it
        # still has to say so: this is the case where the real extraction is rejected.
        return longest, [
            (
                f"{W_LONG_PATH}: longest projected path is {longest} characters (limit {WINDOWS_MAX_PATH}) "
                "and LongPathsEnabled is not set; extraction without --dry-run will be refused"
            ),
        ]

    msg = (
        f"{E_PATH_TOO_LONG}: longest projected path is {longest} characters (limit {WINDOWS_MAX_PATH}) "
        "and LongPathsEnabled is not set; use a shallower cases directory or shorter case_id/host_id"
    )
    raise ExtractError(msg)


def long_paths_enabled() -> bool:
    """Return whether Windows long path support is enabled in the registry."""
    if platform.system() != "Windows":
        return True
    try:
        import winreg  # noqa: PLC0415 -- Windows-only import
    except ImportError:  # pragma: no cover -- non-Windows interpreters
        return True
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:  # type: ignore[attr-defined,unused-ignore]
            value, _ = winreg.QueryValueEx(key, "LongPathsEnabled")  # type: ignore[attr-defined,unused-ignore]
    except OSError:
        return False
    return bool(value)


def materialize(
    image: ImageSource,
    plan: ExtractionPlan,
    root: Path,
) -> dict[tuple[str, str], list[PlannedFile]]:
    """Copy every planned file into ``extracted/`` and return what was written.

    The returned mapping is keyed by ``(partition_key, artifact_type)``. Files
    that could not be read are dropped from the result and reported through the
    owning volume's warnings, so a single unreadable file does not abort the run.
    """
    written: dict[tuple[str, str], list[PlannedFile]] = {}

    for volume in plan.volumes:
        for artifact in volume.artifacts:
            output_dir = artifact_output_dir(root, volume.volume, artifact.artifact_type)
            output_dir.mkdir(parents=True, exist_ok=True)
            if artifact.generation is not None:
                kept = _generate_unallocated(image, volume, artifact, output_dir, root)
            else:
                kept = _copy_planned_files(image, volume, artifact, output_dir)

            artifact.files = kept
            if kept:
                written[volume.volume.partition_key, artifact.artifact_type] = kept
            else:
                # Nothing was readable: leave neither an empty output directory to
                # publish nor a planned artifact for the manifest to register.
                _remove_empty_tree(output_dir)

        volume.artifacts = [artifact for artifact in volume.artifacts if artifact.files]

    return written


def _generate_unallocated(image: ImageSource, volume: PlannedVolume, artifact: PlannedArtifact, output_dir: Path, root: Path) -> list[PlannedFile]:
    """Generate the ``unallocated_strings`` files; on a failure skip the target with ``W_EXTRACT_GENERATE_FAILED`` and return no files.

    A cancellation is not a failure of the target: it stops the extraction (docs/design/15.5「キャンセル時の公開境界」).
    A full destination is not either: it aborts the extraction as ``E_DISK_FULL``
    (docs/design/15.5「抽出先の書込失敗」).
    """
    generation = artifact.generation
    if generation is None:  # pragma: no cover -- the caller checked
        return []
    try:
        unallocated.generate(
            image,
            volume.volume,
            generation.segments,
            pstrings=generation.pstrings,
            output_dir=output_dir,
            temp_dir=root / f"{unallocated.TEMP_DIR_NAME}-{volume.volume.partition_key}",
        )
    except Exception as exc:  # each way the tool, image or TSV check fails skips the target unless the chain says canceled or full
        raise_if_canceled()
        if is_disk_full(exc):
            msg = f"{E_DISK_FULL}: could not generate {artifact.artifact_type}: {exc}"
            raise ExtractError(msg) from exc
        shutil.rmtree(output_dir, ignore_errors=True)
        _generate_failed(volume, artifact.artifact_type, str(exc))
        return []
    for planned_file in artifact.files:
        planned_file.size = (output_dir / planned_file.relative_path).stat().st_size
    return artifact.files


class _DestinationWriteError(Exception):
    """The staged copy could not be written; the source itself was readable.

    Kept apart from ``ExtractError`` so the caller can tell "the host holding
    ``extracted/`` refused the bytes" from "this file could not be read"
    (docs/design/15.5「抽出先の書込失敗」).
    """


def _close_staged_copy(target: IO[bytes]) -> None:
    """Close the staged copy; buffered bytes flush here, so the disk can refuse the last of the file now.

    A close that fails is the same destination-write failure the write loop reports
    (docs/design/15.5「抽出先の書込失敗」).
    """
    try:
        target.close()
    except OSError as exc:
        raise _DestinationWriteError(exc) from exc


def _copy_planned_files(image: ImageSource, volume: PlannedVolume, artifact: PlannedArtifact, output_dir: Path) -> list[PlannedFile]:
    """Copy the planned files of a copy-type artifact; files that cannot be read are dropped and reported through the volume's warnings.

    A destination-write failure is not a partial read: it aborts the whole
    extraction (docs/design/15.5「抽出先の書込失敗」).
    """
    kept: list[PlannedFile] = []

    for planned_file in artifact.files:
        raise_if_canceled()
        if planned_file.reuse:
            kept.append(planned_file)
            continue
        destination = _resolve_within(output_dir, planned_file.relative_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        expected_size = planned_file.size
        try:
            size = _copy_file(image, volume.volume, planned_file, destination)
        except _DestinationWriteError as exc:
            code = E_DISK_FULL if is_disk_full(exc) else E_IO_FAILED
            msg = f"{code}: could not write the extracted file {planned_file.source_path}: {exc}"
            raise ExtractError(msg) from exc
        except ExtractError:
            # Cancellations and deliberate aborts ride on ExtractError, which is a
            # RuntimeError: without this arm they would be relabeled as partial reads.
            raise
        except (RuntimeError, OSError) as exc:
            volume.warnings.append(f"{W_PARTIAL_READ}: {planned_file.source_path}: {exc}")
            destination.unlink(missing_ok=True)
            continue
        if expected_size is not None and size != expected_size:
            # A clean EOF short of the advertised length is still a partial read,
            # and the only place it is visible is here: overwriting the planned
            # size with what was copied would publish and hash a truncated file
            # as though that were the whole of it (docs/design/15.5).
            volume.warnings.append(f"{W_PARTIAL_READ}: {planned_file.source_path}: expected {expected_size} bytes, read {size}")
            destination.unlink(missing_ok=True)
            continue
        # Only a stream planned without a length reaches this as new information.
        planned_file.size = size
        kept.append(planned_file)
    return kept


def _remove_empty_tree(output_dir: Path) -> None:
    """Remove an artifact output directory, and its partition directory if now empty.

    Bounded to those two levels: everything above them is the extraction root, which
    the caller owns and publishes even when no volume produced a single file.
    """
    for candidate in (output_dir, output_dir.parent):
        try:
            candidate.rmdir()
        except OSError:
            return


def _copy_file(image: ImageSource, volume_ref: VolumeRef, planned_file: PlannedFile, destination: Path) -> int:
    """Copy one file: a source-read failure propagates as it is, a destination-write failure raises ``_DestinationWriteError``.

    Opening the staged file and closing it belong to the destination: buffered bytes
    flush at close, so the disk can reject the last of the file there even when every
    write call in the loop returned. A close that fails decides the file over a
    source-read failure still unwinding; the refused bytes are missing from the staged
    evidence whatever read the source could not finish (docs/design/15.5「抽出先の書込失敗」).
    """
    base_path = planned_file.source_path
    if planned_file.stream is not None:
        base_path = base_path.rsplit(":", 1)[0]

    total = 0
    with image.open_file(volume_ref, base_path, stream=planned_file.stream) as source:
        try:
            # The name may be a link to a published file (carried forward into staging); opening it for writing would
            # change that file before the run publishes, so the name is removed first.
            destination.unlink(missing_ok=True)
            target = destination.open("wb")
        except OSError as exc:
            raise _DestinationWriteError(exc) from exc
        closed = False
        try:
            while True:
                raise_if_canceled()
                try:
                    chunk = source.read(_READ_CHUNK)
                except ExtractError:
                    # Cancellation and deliberate aborts ride on ExtractError, which is a
                    # RuntimeError: they keep their own verdict and are not source failures.
                    raise
                except (RuntimeError, OSError):
                    # The failures the caller accepts as partial reads are exactly the ones
                    # that may meet the destination here, and the destination wins.
                    _close_staged_copy(target)
                    raise
                if not chunk:
                    break
                try:
                    target.write(chunk)
                except OSError as exc:
                    raise _DestinationWriteError(exc) from exc
                total += len(chunk)
            _close_staged_copy(target)
            closed = True
        finally:
            # An unwinding cancellation or abort keeps its verdict on its way out; the
            # staged file only gets a best-effort close here.
            if not closed:
                with suppress(OSError):
                    target.close()
    return total


def raise_if_canceled() -> None:
    """Abort the extraction when the running operation was canceled.

    Shared by the copy loop and by the command that publishes its output, so both
    report the same error for the same request (docs/design/07-job-scheduler.md).
    """
    if current_operation_canceled():
        msg = f"{E_CANCELED_BY_USER}: extraction canceled by user"
        raise ExtractError(msg)


# Hashing intentionally lives in core.case: the extract stage must produce exactly
# the values load_case_manifest recomputes, otherwise re-loading a case would fail
# with E_INPUT_HASH_MISMATCH.
