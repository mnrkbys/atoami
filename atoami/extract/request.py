# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What one ``extract`` run asks for, and how that request composes with the record.

The request is resolved and validated once, away from ``argparse``, so that the rules of
docs/design/15-disk-image-extraction.md 15.9節 -- what a run records, what it plans, and
what it withdraws -- read as one set of methods rather than as predicates recomputed from
a namespace at every call site.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from atoami.extract.extractor import RecordedOutput
from atoami.extract.manifest import ORIGIN_ADHOC, ORIGIN_PROFILE
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from atoami.extract.manifest import ExtractManifest

#: Types ``--as-artifact-type`` refuses. ``collection_dir`` is registered by ``add-artifact`` only, after its layout is checked. ``disk_image`` would be re-detected as an
#: unextracted image and keep prompting for an extract that cannot succeed, ``bodyfile``
#: is a generate-type target rather than a copy, ``memory_dir`` cannot be assembled
#: by copying files out of a disk image (docs/design/11-entrypoints.md), and ``derived_files`` comes from a
#: memory_dir through the dump job alone (docs/design/03-data-model.md 3.1.10); ``unallocated_strings`` is a generate-type target (3.1.13).
ADHOC_FORBIDDEN_TYPES = frozenset(
    {
        ArtifactType.DISK_IMAGE,
        ArtifactType.COLLECTION_DIR,
        ArtifactType.MEMORY_DIR,
        ArtifactType.BODYFILE,
        ArtifactType.DERIVED_FILES,
        ArtifactType.UNALLOCATED_STRINGS,
    }
)


@dataclass(frozen=True, slots=True)
class ExtractRequest:
    """One extraction request: which artifact it targets and what it asks to be done.

    Built by :meth:`from_namespace`, which is where every combination the CLI refuses is
    reported; everything downstream may assume the request is well-formed.
    """

    cases_dir: Path
    case_id: str
    host_id: str
    artifact_id: str
    partition_keys: tuple[str, ...] | None
    profile_name: str | None
    paths: tuple[str, ...]
    drop_adhoc: bool
    drop_paths: tuple[str, ...]
    adhoc_artifact_type: ArtifactType
    force: bool

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> ExtractRequest:
        """Resolve the parsed flags into a request, refusing the invalid combinations.

        ``--drop-adhoc`` is kept out of the ``--profile``/``--path`` mutually exclusive
        group by the parser so that it can combine with ``--path``; the one combination
        it must still refuse is checked here (11章).
        """
        if (args.drop_adhoc or args.drop_path) and args.profile:
            flag = "--drop-adhoc" if args.drop_adhoc else "--drop-path"
            msg = f"E_INPUT_INVALID_ARGUMENT: {flag} cannot be combined with --profile"
            raise ValueError(msg)
        if args.as_artifact_type is not None and not args.path:
            msg = "E_INPUT_INVALID_ARGUMENT: --as-artifact-type requires --path"
            raise ValueError(msg)
        adhoc_artifact_type = _resolve_adhoc_type(args.as_artifact_type)
        for pattern in args.path or []:
            if not pattern.startswith("/"):
                msg = f"E_INPUT_INVALID_ARGUMENT: --path must be volume-rooted: {pattern}"
                raise ValueError(msg)

        return cls(
            cases_dir=args.cases_dir,
            case_id=args.case_id,
            host_id=args.host_id,
            artifact_id=args.artifact_id,
            partition_keys=tuple(args.partition) if args.partition else None,
            profile_name=args.profile,
            paths=tuple(args.path or []),
            drop_adhoc=args.drop_adhoc,
            drop_paths=tuple(args.drop_path or []),
            adhoc_artifact_type=adhoc_artifact_type,
            force=args.force,
        )

    @property
    def case_dir(self) -> Path:
        return self.cases_dir / self.case_id

    # -- what kind of run this is ------------------------------------------------

    @property
    def is_adhoc(self) -> bool:
        """Whether this run writes ``origin=adhoc`` records rather than profile ones.

        ``--path`` writes them and the withdrawal flags remove them; either way the run
        is about the ad-hoc side and leaves the profile side alone (15.9節).
        """
        return bool(self.paths) or self.withdraws_adhoc

    @property
    def withdraws_adhoc(self) -> bool:
        """Whether this run removes previously recorded ad-hoc files before extracting."""
        return self.drop_adhoc or bool(self.drop_paths)

    @property
    def current_origin(self) -> str:
        """The origin this run's newly extracted files are recorded under."""
        return ORIGIN_ADHOC if self.is_adhoc else ORIGIN_PROFILE

    @property
    def withdrawn_origin(self) -> str | None:
        """Which origin's previous records this run replaces, if any (15.9節).

        A profile is the declarative statement of everything it extracts, so re-applying
        one replaces its previous records -- that is how narrowing a profile drops a
        target. ``--path`` is the opposite: paths are typed during triage and add to what
        is already recorded, so a plain ad-hoc run withdraws nothing and 11章「`--force`
        なしのextractは既存データを破壊しない」holds. Replacing the ad-hoc set is spelled
        ``--drop-adhoc``, which carries the ``--confirm`` that destroying published
        output requires.
        """
        if not self.is_adhoc:
            return ORIGIN_PROFILE
        return ORIGIN_ADHOC if self.withdraws_adhoc else None

    # -- how the request composes with what is already recorded (15.9節) ---------

    def recorded_patterns(self, previous: list[str]) -> list[str]:
        """The ``adhoc_patterns[]`` this run publishes for one volume.

        ``--path`` accumulates into what that volume already records, so the field stays
        the union of every ad-hoc request still standing there. ``--drop-adhoc``
        withdraws the whole set first, leaving it empty on its own and equal to this
        run's paths when the two are combined. ``--drop-path`` removes only the patterns
        it names. A profile run carries the field through untouched.
        """
        if self.drop_adhoc:
            return sorted(self.paths)
        kept = [pattern for pattern in previous if pattern not in set(self.drop_paths)]
        if self.paths:
            return sorted(set(kept) | set(self.paths))
        return sorted(kept) if self.drop_paths else previous

    def planned_patterns(self, existing: ExtractManifest | None) -> dict[str, list[str]] | None:
        """Per-volume patterns for a ``--drop-path`` run, or None when the run is uniform.

        ``--drop-path`` withdraws every ad-hoc file and re-extracts what the surviving
        patterns still cover, so the run has to plan those patterns. Each volume carries
        its own recorded set -- ``--partition`` scopes both the request and its
        withdrawal -- so the surviving set is resolved per volume rather than once for
        the image.
        """
        if not self.drop_paths:
            return None
        dropped = set(self.drop_paths)
        return {
            volume.volume.partition_key: [pattern for pattern in volume.adhoc_patterns if pattern not in dropped] + list(self.paths)
            for volume in (existing.volumes if existing is not None else [])
        }

    def recorded_outputs(self, existing: ExtractManifest | None) -> dict[str, list[RecordedOutput]]:
        """The files each volume already records in the output directory this run writes into.

        The ad-hoc planner reserves these output names before the run's own, so a new file never
        takes the name of evidence that is already extracted (15.4節). ``origin=profile`` files
        always stay. ``origin=adhoc`` files stay unless this run withdraws them, and then they are
        only marked, because a withdrawal re-extracts what the surviving patterns still match.
        """
        artifact_type = self.adhoc_artifact_type.value
        return {
            volume.volume.partition_key: [
                RecordedOutput(item.relative_path, item.source_path, withdrawn=item.origin == ORIGIN_ADHOC and self.withdraws_adhoc)
                for derived in volume.derived_artifacts
                if derived.type == artifact_type
                for item in derived.files
            ]
            for volume in (existing.volumes if existing is not None else [])
        }

    def recorded_adhoc_outputs(self, existing: ExtractManifest | None) -> dict[str, dict[str, list[RecordedOutput]]]:
        """The ``origin=adhoc`` files each volume records, by artifact type, for a profile run to reserve first.

        A profile run never withdraws ad-hoc files (15.4節), so every one of them survives.
        """
        return {
            volume.volume.partition_key: {
                derived.type: [RecordedOutput(item.relative_path, item.source_path) for item in derived.files_from(ORIGIN_ADHOC)]
                for derived in volume.derived_artifacts
            }
            for volume in (existing.volumes if existing is not None else [])
        }

    def validate_dropped_patterns(self, existing: ExtractManifest | None, selected_keys: set[str]) -> None:
        """Refuse a ``--drop-path`` value no volume in scope records.

        A mistyped pattern would otherwise withdraw nothing and report success, which
        reads exactly like a withdrawal that worked.
        """
        recorded = {
            pattern
            for volume in (existing.volumes if existing is not None else [])
            if volume.volume.partition_key in selected_keys
            for pattern in volume.adhoc_patterns
        }
        unknown = [pattern for pattern in self.drop_paths if pattern not in recorded]
        if unknown:
            msg = f"E_INPUT_NOT_FOUND: --drop-path is not a recorded ad-hoc pattern: {', '.join(unknown)}"
            raise FileNotFoundError(msg)


def _resolve_adhoc_type(requested: str | None) -> ArtifactType:
    """Resolve ``--as-artifact-type``, refusing the types ad-hoc extraction cannot produce."""
    try:
        artifact_type = ArtifactType(requested or ArtifactType.FILE_COLLECTION)
    except ValueError as exc:
        msg = f"E_INPUT_UNSUPPORTED_TYPE: unsupported --as-artifact-type: {requested}"
        raise ValueError(msg) from exc
    if artifact_type in ADHOC_FORBIDDEN_TYPES:
        allowed = ", ".join(sorted(item.value for item in ArtifactType if item not in ADHOC_FORBIDDEN_TYPES))
        msg = f"E_INPUT_UNSUPPORTED_TYPE: --as-artifact-type does not accept {artifact_type.value}; allowed: {allowed}"
        raise ValueError(msg)
    return artifact_type


__all__ = ["ADHOC_FORBIDDEN_TYPES", "ExtractRequest"]
