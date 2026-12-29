# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``extract_manifest.json`` model and I/O.

The manifest is kept even after ``prune-extracted`` removes the materialized
bytes, so that "what was extracted from where, and what was its hash" survives
permanently and a re-extraction can be verified. See docs/design/15.6 and 15.9.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from atoami.atomic_io import atomic_write_json
from atoami.extract.extractor import ExtractError
from atoami.extract.image_source import VolumeRef

if TYPE_CHECKING:
    from pathlib import Path

MANIFEST_FILENAME = "extract_manifest.json"
MANIFEST_SCHEMA_VERSION = "1.0"


ORIGIN_PROFILE = "profile"
ORIGIN_ADHOC = "adhoc"


class ExtractedFile(BaseModel):
    """One materialized file inside a derived artifact."""

    model_config = ConfigDict(extra="forbid")

    relative_path: str
    source_path: str
    size: int
    sha256: str
    inode: str | None = None
    #: The sequence number of the MFT record ``inode`` names (NTFS only). Absent from a manifest written before it was recorded.
    mft_sequence: int | None = None
    link_target: str | None = None
    #: ``profile`` or ``adhoc``. Carried per file because both modes write into the
    #: same ``<partition_key>/<artifact_type>/`` directory and therefore share one
    #: derived artifact (docs/design/15.4, 15.6).
    origin: str = ORIGIN_PROFILE


class DerivedArtifactRecord(BaseModel):
    """A derived artifact produced from one volume.

    Exactly one record exists per ``(partition_key, type)``, matching the single
    ``case.yaml`` entry it registers; file provenance lives in ``files[].origin``.
    """

    model_config = ConfigDict(extra="forbid")

    artifact_id: str
    type: str
    relative_path: str
    sha256: str
    files: list[ExtractedFile] = []
    user_map: list[dict[str, str]] = []

    def files_from(self, origin: str) -> list[ExtractedFile]:
        """Return the files this record holds for one origin."""
        return [item for item in self.files if item.origin == origin]


class VolumeRecord(BaseModel):
    """A processed volume and everything derived from it."""

    model_config = ConfigDict(extra="forbid")

    volume: VolumeRef
    #: The profile the last profile extraction of this volume applied, and its sha256 (docs/design/15.6, 15.10, ADR-0229). An
    #: empty sha256 is a profile extraction that applied none; ``None`` is not knowing, which matches nothing: a manifest written
    #: before the field existed, a volume only ad-hoc runs have reached, or one holding the results of two profiles.
    profile_name: str | None = None
    profile_sha256: str | None = None
    #: Ad-hoc ``--path`` patterns still standing for this volume. Recorded per volume
    #: because ``--partition`` scopes both the request and its withdrawal, so two
    #: volumes of one image can carry different ad-hoc sets (docs/design/15.6, 15.9).
    adhoc_patterns: list[str] = []
    #: The ``artifact_type`` of each generate-type target the last profile extraction could not make (docs/design/15.4「未確保領域の文字列」, 15.6).
    #: A volume with any is not a no-op the next time (15.10). Absent from a manifest written before it existed, which reads as empty.
    failed_targets: list[str] = []
    derived_artifacts: list[DerivedArtifactRecord] = []
    warnings: list[str] = []


class ToolRecord(BaseModel):
    """Identifies the backend that performed the extraction."""

    model_config = ConfigDict(extra="forbid")

    name: str
    version: str


class ProfileRecord(BaseModel):
    """Identifies the applied profile set."""

    model_config = ConfigDict(extra="forbid")

    name: str
    sha256: str


class CollectionLayoutRecord(BaseModel):
    """The collection layout an extraction read a folder with (docs/design/15.13)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    fingerprint: str


class CollectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layout: CollectionLayoutRecord
    hostname: str | None = None


class ExtractManifest(BaseModel):
    """Root object persisted as ``extracted/<disk_artifact_id>/extract_manifest.json``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = MANIFEST_SCHEMA_VERSION
    case_id: str
    host_id: str
    source_artifact_id: str
    source_sha256: str
    extracted_at: datetime
    tool: ToolRecord
    profiles: list[ProfileRecord] = []
    volumes: list[VolumeRecord] = []
    materialized: bool = True
    warnings: list[str] = []
    collection: CollectionRecord | None = None

    def save(self, manifest_path: Path) -> None:
        """Write the manifest atomically."""
        atomic_write_json(manifest_path, self.model_dump(mode="json"))


def load_manifest(manifest_path: Path) -> ExtractManifest:
    """Read a manifest from disk."""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return ExtractManifest.model_validate(data)


def load_manifest_or_none(manifest_path: Path, *, remedy: str = "") -> ExtractManifest | None:
    """Read the manifest of one ``extracted/`` store, or None when it has none.

    An absent manifest means nothing has been extracted here yet. An unreadable one is
    refused rather than treated the same way: every caller would otherwise act as if the
    extraction it describes did not exist -- rebuilding over it, or deleting its bytes
    while leaving a record that still claims they are present (15.6節). ``remedy`` names
    the way out, which differs per command.
    """
    if not manifest_path.is_file():
        return None
    try:
        return load_manifest(manifest_path)
    except (OSError, ValueError, TypeError) as exc:
        error = f"E_EXTRACT_IO_FAILED: cannot read {manifest_path} ({exc}){remedy}"
        raise ExtractError(error) from exc
