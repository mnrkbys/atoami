# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Extraction profiles: declarative description of what to pull out of a volume.

See docs/design/15-disk-image-extraction.md section 15.4. Profiles live in
``config/extract_profiles/*.yaml`` so that the Windows/Linux difference is a data
difference rather than a code difference.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError, model_validator

from atoami.vocabulary import ArtifactType, HostOS, load_yaml

if TYPE_CHECKING:
    from atoami.extract.image_source import ImageSource, VolumeRef

DEFAULT_PROFILES_DIR = Path("config/extract_profiles")
USERNAME_PLACEHOLDER = "{username}"
#: One directory level of a ``paths`` entry whose name the output keeps (docs/design/15.4).
DIR_PLACEHOLDER = "{dir}"
#: The recursive glob component. A ``preserve_paths`` target searches a final one for files (docs/design/15.4).
RECURSIVE_GLOB = "**"
SUPPORTED_PROFILE_MAJOR = 1
UNNAMED_STREAM_SUFFIX = "::$DATA"
GLOB_CHARACTERS = "*?["


def split_ads_pattern(pattern: str) -> tuple[str, str | None]:
    """Split ``<path>:<stream>`` into the base path and the stream pattern.

    ``$UsnJrnl:$J`` and ``$Secure:$SDS`` hold their data in a named stream, so they
    cannot be reached without this notation (docs/design/15.4). A leading drive-letter
    colon never occurs here because profile paths are volume-rooted.
    """
    base, separator, stream = pattern.rpartition(":")
    if not separator:
        return (pattern, None)
    if pattern.endswith(UNNAMED_STREAM_SUFFIX):
        msg = f"E_EXTRACT_PROFILE_INVALID: explicit unnamed stream {pattern!r} is redundant; drop the '{UNNAMED_STREAM_SUFFIX}' suffix"
        raise ExtractProfileError(msg)
    if not stream:
        msg = f"E_EXTRACT_PROFILE_INVALID: empty alternate data stream name in {pattern!r}"
        raise ExtractProfileError(msg)
    return (base, stream)


def is_stream_glob(stream: str | None) -> bool:
    """Return whether a stream pattern searches for streams instead of naming one.

    A literal stream requests one named object, so it is warned about when absent and
    is written out under the stream name alone. A globbed stream can match several
    streams across several base files, which changes both of those rules
    (docs/design/15-disk-image-extraction.md, the ADS subsection of 15.4).
    """
    return stream is not None and any(character in stream for character in GLOB_CHARACTERS)


#: The ``generate`` value that makes ``unallocated_strings`` (docs/design/15.4「未確保領域の文字列」).
UNALLOCATED_STRINGS_GENERATOR = "unallocated_strings"


class ExtractProfileError(ValueError):
    """Raised when a profile file is missing or does not satisfy the schema."""


class ExtractTarget(BaseModel):
    """One artifact type to materialize from a volume.

    A target is either copy-type (``paths`` / ``optional_paths`` / ``per_user_paths`` /
    ``optional_per_user_paths`` / ``per_user_trees``) or generate-type (``generate``); specifying both is rejected.
    """

    model_config = ConfigDict(extra="forbid")

    artifact_type: ArtifactType
    paths: list[str] = []
    #: Copy-type patterns whose absence is normal for the Windows version or role, so a
    #: miss records no ``W_EXTRACT_TARGET_MISSING`` (docs/design/15.4「版によって無い対象」).
    optional_paths: list[str] = []
    #: ``optional_paths`` whose files are written at their volume-relative path while the rest of the target stays
    #: flattened (docs/design/15.4「サービス用アカウントのハイブ」).
    optional_preserved_paths: list[str] = []
    per_user_paths: list[str] = []
    #: ``per_user_paths`` whose absence is normal for a user, so a miss records no ``W_EXTRACT_TARGET_MISSING``.
    optional_per_user_paths: list[str] = []
    #: Directories copied whole, below ``<username>/`` with their path from the user's home (docs/design/15.4「木の複製」).
    per_user_trees: list[str] = []
    #: Keep the volume-relative path of every ``paths`` / ``optional_paths`` / ``per_user_paths`` / ``optional_per_user_paths`` file instead of flattening it
    #: (docs/design/15.4, ADR-0120).
    preserve_paths: StrictBool = False
    generate: str | None = None
    #: Also apply this target to an NTFS volume no profile matched; ``unallocated_strings`` only (docs/design/15.4, ADR-0226).
    unmatched_volumes: StrictBool = False
    options: dict[str, str] = {}

    @property
    def is_generated(self) -> bool:
        """Return whether this target synthesizes a new file instead of copying."""
        return self.generate is not None

    @model_validator(mode="after")
    def _check_type(self) -> ExtractTarget:
        if self.artifact_type in (ArtifactType.DERIVED_FILES, ArtifactType.COLLECTION_DIR):
            # Only the dump job registers derived_files (docs/design/03-data-model.md 3.1.10), and only add-artifact a collection_dir (15.13).
            msg = f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} cannot be extracted from a disk image"
            raise ValueError(msg)
        # The generate target and the type it makes go together (docs/design/15.4「未確保領域の文字列」).
        if (self.generate == UNALLOCATED_STRINGS_GENERATOR) != (self.artifact_type is ArtifactType.UNALLOCATED_STRINGS):
            msg = f"E_EXTRACT_PROFILE_INVALID: {UNALLOCATED_STRINGS_GENERATOR!r} is the generate target of {ArtifactType.UNALLOCATED_STRINGS.value} and of nothing else"
            raise ValueError(msg)
        if self.unmatched_volumes and self.generate != UNALLOCATED_STRINGS_GENERATOR:
            msg = f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} sets unmatched_volumes, which is for generate: {UNALLOCATED_STRINGS_GENERATOR}"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _check_exclusive(self) -> ExtractTarget:
        has_copy = bool(
            self.paths
            or self.optional_paths
            or self.optional_preserved_paths
            or self.per_user_paths
            or self.optional_per_user_paths
            or self.per_user_trees
        )
        if has_copy and self.is_generated:
            msg = f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} sets both copy paths and generate"
            raise ValueError(msg)
        if not has_copy and not self.is_generated:
            msg = f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} has neither copy paths nor generate"
            raise ValueError(msg)
        self._check_preserve_paths()
        # Reject a malformed stream name while loading, not halfway through an extract.
        for pattern in [*self.paths, *self.optional_paths, *self.optional_preserved_paths]:
            split_ads_pattern(pattern)
            self._check_dir_placeholder(pattern)
        for pattern in [*self.per_user_paths, *self.optional_per_user_paths]:
            if DIR_PLACEHOLDER in pattern:
                msg = (
                    f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} puts {DIR_PLACEHOLDER} in a per-user list ({pattern!r}); it is for paths"
                )
                raise ValueError(msg)
        for pattern in self.per_user_trees:
            self._check_tree(pattern)
        return self

    def _check_preserve_paths(self) -> None:
        """``preserve_paths`` is for copy targets (docs/design/15.4)."""
        if self.preserve_paths and self.is_generated:
            msg = f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} sets preserve_paths on a generate target"
            raise ValueError(msg)

    def _check_tree(self, pattern: str) -> None:
        """A tree names one directory below one user's home: a single ``{username}`` and no glob, ``{dir}`` or stream."""
        problem = None
        if pattern.count(USERNAME_PLACEHOLDER) != 1:
            problem = f"must contain {USERNAME_PLACEHOLDER} exactly once"
        elif DIR_PLACEHOLDER in pattern:
            problem = f"cannot use {DIR_PLACEHOLDER}"
        elif any(character in pattern for character in GLOB_CHARACTERS):
            problem = "cannot contain a glob"
        elif not pattern.startswith("/") or pattern.rstrip("/").endswith(USERNAME_PLACEHOLDER):
            problem = "must be an absolute path to a directory below the user's directory"
        if problem is not None:
            msg = f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} per_user_trees entry {pattern!r} {problem}"
            raise ValueError(msg)

    def _check_dir_placeholder(self, pattern: str) -> None:
        if pattern.count(DIR_PLACEHOLDER) > 1:
            msg = f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} has more than one {DIR_PLACEHOLDER} in {pattern!r}"
            raise ValueError(msg)
        if DIR_PLACEHOLDER in pattern and DIR_PLACEHOLDER not in pattern.split("/"):
            msg = f"E_EXTRACT_PROFILE_INVALID: target {self.artifact_type} must make {DIR_PLACEHOLDER} a whole path component in {pattern!r}"
            raise ValueError(msg)


class ProfileDetect(BaseModel):
    """Rule deciding whether a profile applies to a volume."""

    model_config = ConfigDict(extra="forbid")

    require_paths: list[str] = []


class ExtractProfile(BaseModel):
    """A named set of extraction targets for one operating system."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str
    name: str
    os: HostOS
    detect: ProfileDetect = ProfileDetect()
    targets: list[ExtractTarget]

    source_path: Path | None = None
    sha256: str | None = None

    @model_validator(mode="after")
    def _check_schema_version(self) -> ExtractProfile:
        parts = self.schema_version.split(".")
        expected_parts = 2
        if len(parts) != expected_parts or not all(part.isdigit() for part in parts):
            msg = f"E_EXTRACT_PROFILE_INVALID: schema_version must be '<major>.<minor>', got {self.schema_version!r}"
            raise ValueError(msg)
        if int(parts[0]) != SUPPORTED_PROFILE_MAJOR:
            msg = f"E_EXTRACT_PROFILE_INVALID: unsupported profile schema_version {self.schema_version}"
            raise ValueError(msg)
        return self

    def unmatched_volumes_target(self) -> ExtractTarget | None:
        """The target this profile also applies to volumes no profile matched, if it has one."""
        return next((target for target in self.targets if target.unmatched_volumes), None)

    def matches(self, image: ImageSource, volume_ref: VolumeRef) -> bool:
        """Return whether every ``detect.require_paths`` entry exists on the volume."""
        if not volume_ref.has_filesystem:
            return False
        if not self.detect.require_paths:
            return False
        return all(image.exists(volume_ref, required) for required in self.detect.require_paths)


def load_profile(path: Path) -> ExtractProfile:
    """Load and validate a single profile YAML file."""
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        msg = f"E_EXTRACT_PROFILE_INVALID: cannot read profile {path}: {exc}"
        raise ExtractProfileError(msg) from exc

    try:
        data = load_yaml(raw_bytes.decode("utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        msg = f"E_EXTRACT_PROFILE_INVALID: cannot parse profile {path}: {exc}"
        raise ExtractProfileError(msg) from exc

    if not isinstance(data, dict):
        msg = f"E_EXTRACT_PROFILE_INVALID: profile {path} must contain a mapping"
        raise ExtractProfileError(msg)

    try:
        profile = ExtractProfile.model_validate(data)
    except ValidationError as exc:
        msg = f"E_EXTRACT_PROFILE_INVALID: profile {path} failed validation: {exc}"
        raise ExtractProfileError(msg) from exc

    profile.source_path = path
    profile.sha256 = hashlib.sha256(raw_bytes).hexdigest()
    return profile


def load_profiles(profiles_dir: Path) -> list[ExtractProfile]:
    """Load every profile in a directory, sorted by file name for determinism."""
    if not profiles_dir.is_dir():
        msg = f"E_EXTRACT_PROFILE_INVALID: profiles directory not found: {profiles_dir}"
        raise ExtractProfileError(msg)
    return [load_profile(path) for path in sorted(profiles_dir.glob("*.yaml"))]


def select_profile(
    profiles: list[ExtractProfile],
    image: ImageSource,
    volume_ref: VolumeRef,
    *,
    host_os: str | None = None,
    requested_name: str | None = None,
) -> ExtractProfile | None:
    """Pick the profile that applies to a volume.

    When ``requested_name`` is given the choice is forced; the profile is still
    only returned if the volume has a readable filesystem.
    """
    if requested_name is not None:
        for profile in profiles:
            if profile.name == requested_name:
                return profile if volume_ref.has_filesystem else None
        msg = f"E_EXTRACT_PROFILE_INVALID: no profile named {requested_name!r}"
        raise ExtractProfileError(msg)

    candidates = [p for p in profiles if host_os is None or p.os == host_os]
    for profile in candidates:
        if profile.matches(image, volume_ref):
            return profile
    return None


def select_unmatched_target(
    profiles: list[ExtractProfile], volume_ref: VolumeRef, *, host_os: str | None
) -> tuple[ExtractProfile, ExtractTarget] | None:
    """Pick what applies to a volume no profile matched: on NTFS, the ``unmatched_volumes`` target of the first profile of the host's OS that has one."""
    if volume_ref.fs_type != "ntfs":
        return None
    for profile in profiles:
        if host_os is not None and profile.os != host_os:
            continue
        target = profile.unmatched_volumes_target()
        if target is not None:
            return profile, target
    return None
