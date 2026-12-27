# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Artifact-level CLI command handlers."""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.cli._common import (
    _case_dir,
    _commit_manifest,
    _extract_error_code,
    _load_manifest_or_raise,
    _remove_directory_with_retry,
    _require_artifact,
    _require_host,
    dry_run_preview,
    print_json,
    require_confirm,
    resolve_scope_refusing_adhoc_jobs,
    search_results_impact,
    search_results_note,
)
from atoami.core.case import (
    PATH_BASE_CASE_ROOT,
    ImageMeasure,
    _resolve_input_path,
    _sha256_for_path,
    assign_artifact_id,
    canonicalize_case_request,
    derived_source_id,
    measure_image,
    require_path_within,
    resolve_artifact_path,
)
from atoami.core.dump_promotion import dumped_dir
from atoami.core.failure import is_disk_full
from atoami.core.integrity import (
    artifact_files,
    delete_integrity_table,
    link_reuse_warning,
    path_exists,
    read_checked,
    record_integrity_table,
    scan_tree,
)
from atoami.core.operation_log import ACTOR_ORIGIN_CLI, current_actor_username, record_case_operation
from atoami.core.run_lock import case_run_lock
from atoami.core.spawn import new_operation_id
from atoami.core.store import remove_artifact_status
from atoami.extract.extractor import extracted_root
from atoami.extract.manifest import MANIFEST_FILENAME, ExtractManifest
from atoami.extract.manifest import load_manifest as load_extract_manifest
from atoami.vocabulary import ArtifactType

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Collection

    from atoami.core.case import ArtifactEntry, CaseManifest, HostEntry


def _validate_add_artifact_args(args: argparse.Namespace) -> None:
    missing_flags: list[str] = []
    if not args.case_id:
        missing_flags.append("--case-id")
    if not args.host_id:
        missing_flags.append("--host-id")
    if args.path is None:
        missing_flags.append("--path")
    if missing_flags:
        msg = f"E_INPUT_INVALID: add-artifact requires {', '.join(missing_flags)} when --type is not 'list'"
        raise ValueError(msg)


#: The ``metadata`` keys a user sets; the others are written by the tool (docs/design/03-data-model.md「metadata予約キー」).
_USER_METADATA_KEYS = frozenset({"user_map", "swap_files"})


def _parse_metadata_arg(text: str | None) -> dict[str, Any]:
    """Parse ``--metadata`` into the user-set keys it carries; their shapes are checked by ``canonicalize_case_request()``."""
    if text is None:
        return {}
    try:
        metadata = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"E_INPUT_INVALID: --metadata is not valid JSON: {exc}"
        raise ValueError(msg) from exc
    if not isinstance(metadata, dict) or not set(metadata) <= _USER_METADATA_KEYS:
        msg = f"E_INPUT_INVALID: --metadata must be a JSON object with only {', '.join(sorted(_USER_METADATA_KEYS))}"
        raise ValueError(msg)
    return metadata


def _resolve_artifact_type(type_text: str) -> ArtifactType:
    """Parse ``--type`` with the same error contract as ``canonicalize_case_request()``."""
    try:
        return ArtifactType(type_text)
    except ValueError as exc:
        msg = f"E_CASE_SCHEMA_INVALID: unsupported artifact type: {type_text}"
        raise ValueError(msg) from exc


def _find_conflicting_or_duplicate_artifact(target_host: HostEntry, new_artifact: ArtifactEntry) -> ArtifactEntry | None:
    """Check new_artifact against target_host's existing artifacts.

    Raises on duplicate artifact_id or on a hash mismatch for the same path.
    Returns the matching existing entry if the artifact is already registered
    (same path and sha256; caller should no-op), otherwise None.
    """
    for existing in target_host.artifacts:
        if existing.artifact_id == new_artifact.artifact_id:
            msg = f"E_CASE_SCHEMA_INVALID: duplicate artifact_id: {new_artifact.artifact_id}"
            raise ValueError(msg)
        if existing.path == new_artifact.path and existing.sha256 == new_artifact.sha256:
            return existing
        if existing.path == new_artifact.path and existing.sha256 != new_artifact.sha256:
            msg = f"E_INPUT_HASH_MISMATCH: path changed during registration: {new_artifact.path}"
            raise ValueError(msg)
    return None


def _register_artifact(fresh: CaseManifest, host_id: str, new_artifact: ArtifactEntry, result_dir: Path) -> bool:
    """Add ``new_artifact`` to the manifest read under the manifest lock; False when it is already registered (no-op).

    The checks run on that manifest rather than the copy read at the start, which another writer may have changed since.
    """
    fresh_host = _require_host(fresh, host_id)
    if _find_conflicting_or_duplicate_artifact(fresh_host, new_artifact) is not None:
        return False
    if result_dir.exists():
        msg = f"E_STATE_RESULT_DIR_EXISTS: result directory already exists for {new_artifact.artifact_id}: {result_dir}"
        raise ValueError(msg)
    fresh_host.artifacts.append(new_artifact)
    fresh_host.artifacts.sort(key=lambda item: item.artifact_id)
    return True


def _link_warning(path: Path, image: ImageMeasure | None) -> str | None:
    """The warning for an input just registered (or about to be) that a link keeps from being reused (ADR-0259)."""
    return link_reuse_warning(image.files if image is not None else artifact_files(path))


def _warn_of_link(warning: str | None) -> None:
    if warning is not None:
        print(f"WARNING: {warning}", file=sys.stderr)


def add_artifact(args: argparse.Namespace) -> int:
    """Handle 'atoami add-artifact'."""
    if args.type.lower() == "list":
        for artifact_type in sorted(
            artifact.value for artifact in ArtifactType if artifact not in {ArtifactType.DERIVED_FILES, ArtifactType.UNALLOCATED_STRINGS}
        ):
            print(artifact_type)
        return 0

    _validate_add_artifact_args(args)
    user_metadata = _parse_metadata_arg(args.metadata)

    operation_id = new_operation_id()
    actor_username = current_actor_username()
    case_dir = _case_dir(args.cases_dir, args.case_id)
    try:
        with case_run_lock(
            case_dir=case_dir,
            case_id=args.case_id,
            operation="add-artifact",
            operation_id=operation_id,
            actor_username=actor_username,
            write_hosts=[],
        ):
            case_dir, manifest = _load_manifest_or_raise(args.cases_dir, args.case_id)

            target_host = _require_host(manifest, args.host_id)

            # canonicalize_case_request() below only sees the artifact being added, so its
            # own auto-numbering would restart at <type>-001. The host-wide sequence
            # (design 13.1: host_id ごとの type 別連番) has to be resolved here instead.
            if args.artifact_id:
                resolved_artifact_id, assignment = args.artifact_id, None
            else:
                assignment = assign_artifact_id(target_host, _resolve_artifact_type(args.type))
                resolved_artifact_id = assignment.assigned_id
            request_artifact: dict[str, Any] = {
                "type": args.type,
                "path": str(args.path),
                "artifact_id": resolved_artifact_id,
                "metadata": user_metadata,
            }

            measurements: dict[Path, ImageMeasure] = {}
            artifact_manifest = canonicalize_case_request(
                {
                    "schema_version": manifest.schema_version,
                    "case_id": manifest.case_id,
                    "name": manifest.name,
                    "description": manifest.description,
                    "hosts": [
                        {
                            "host_id": target_host.host_id,
                            "os": target_host.os.value,
                            "artifacts": [request_artifact],
                        },
                    ],
                },
                creation_operation_id=manifest.creation_operation_id,
                base_dir=Path.cwd(),
                measurements=measurements,
            )
            new_artifact = artifact_manifest.hosts[0].artifacts[0]

            # 4.3節-6: 残存した結果ディレクトリは _meta.json の完了判定で旧結果を引き継がせる
            result_dir = case_dir / args.host_id / new_artifact.artifact_id

            if not _commit_manifest(
                args.cases_dir,
                args.case_id,
                lambda fresh: _register_artifact(fresh, args.host_id, new_artifact, result_dir),
            ):
                record_case_operation(
                    case_dir=case_dir,
                    case_id=args.case_id,
                    event_type="artifact_add",
                    result_status="success",
                    actor_username=actor_username,
                    actor_origin=ACTOR_ORIGIN_CLI,
                    operation_id=operation_id,
                    host_id=args.host_id,
                    artifact_id=new_artifact.artifact_id,
                    message="artifact already registered; no-op",
                    details={"applied": False},
                )
                return 0
            resolved_new_path = _resolve_input_path(new_artifact.path, Path.cwd())
            measured = measurements.get(resolved_new_path)
            _record_integrity_table(case_dir, args.host_id, new_artifact, resolved_new_path, measured)
            _warn_of_link(_link_warning(resolved_new_path, measured))
            details: dict[str, object] = {"applied": True}
            if assignment is not None:
                # 13.1節「監査記録」: 自動採番値・衝突回数・最終決定値を残す
                details["artifact_id_assignment"] = {
                    "candidate": assignment.candidate_id,
                    "collision_count": assignment.collision_count,
                    "assigned": assignment.assigned_id,
                }
            record_case_operation(
                case_dir=case_dir,
                case_id=args.case_id,
                event_type="artifact_add",
                result_status="success",
                actor_username=actor_username,
                actor_origin=ACTOR_ORIGIN_CLI,
                operation_id=operation_id,
                host_id=args.host_id,
                artifact_id=new_artifact.artifact_id,
                message="artifact added",
                details=details,
            )
    except (FileNotFoundError, RuntimeError, ValueError, TypeError) as exc:
        if case_dir.exists():
            error_text = str(exc)
            artifact_id_for_log = args.artifact_id or "unresolved"
            record_case_operation(
                case_dir=case_dir,
                case_id=args.case_id,
                event_type="artifact_add",
                result_status="failed",
                actor_username=actor_username,
                actor_origin=ACTOR_ORIGIN_CLI,
                operation_id=operation_id,
                host_id=args.host_id,
                artifact_id=artifact_id_for_log,
                error_code=_extract_error_code(error_text),
                retryable=False,
                message=error_text,
            )
        raise
    return 0


def _record_integrity_table(case_dir: Path, host_id: str, artifact: ArtifactEntry, path: Path, image: ImageMeasure | None = None) -> None:
    """Give a directory artifact, or an image of several files, its table at registration, when it agrees with the hash just recorded (ADR-0041, ADR-0248).

    An image's table is written from the measurement the registration already made, so the image is not read again; it is what names a
    file that has changed or gone missing before the first extraction has verified anything.
    """
    if image is not None:
        if not image.is_single_file:
            record_integrity_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, image.entries, fold="image")
        return
    if not path.is_dir():
        return
    try:
        entries = scan_tree(path)
    except (OSError, ValueError) as exc:
        # The registration is already committed; a table that cannot be built only means reads hash the whole artifact.
        # (ValueError: E_INPUT_UNREADABLE for a path that stopped being readable since the hash was taken.)
        if is_disk_full(exc):
            # A full disk is the outcome 11.1節「容量不足の表示」already tells the investigator about; the
            # traceback would only bury that answer (docs/design/11-entrypoints.md).
            logger.warning("could not build the integrity table of %s/%s: %s", host_id, artifact.artifact_id, exc)
        else:
            logger.warning("could not build the integrity table of %s/%s", host_id, artifact.artifact_id, exc_info=True)
        return
    record_integrity_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, entries)


def _downstream_of(host: HostEntry, artifact_id: str) -> list[ArtifactEntry]:
    """Return the artifacts derived from ``artifact_id``, and from those in turn, along ``metadata.derived_from`` (4.8節).

    A disk image has its extractions; a memory_dir, a derived_files and a directly registered file_collection have the
    derived_files that jobs wrote from them, each of which may have more. The order is that of the host's artifacts.
    """
    reached = {artifact_id}
    pending = [artifact_id]
    while pending:
        source = pending.pop()
        for artifact in host.artifacts:
            if artifact.artifact_id not in reached and derived_source_id(artifact) == source:
                reached.add(artifact.artifact_id)
                pending.append(artifact.artifact_id)
    reached.discard(artifact_id)
    return [artifact for artifact in host.artifacts if artifact.artifact_id in reached]


def downstream_ids(host: HostEntry, artifact_ids: Collection[str]) -> list[str]:
    """The ``artifact_id``s derived from any of ``artifact_ids`` (and from those in turn), not counting ``artifact_ids`` themselves."""
    reached: dict[str, None] = {}
    for artifact_id in artifact_ids:
        reached.update(dict.fromkeys(derived.artifact_id for derived in _downstream_of(host, artifact_id)))
    return [artifact_id for artifact_id in reached if artifact_id not in artifact_ids]


def drop_downstream_files(downstream: Collection[str], *, case_dir: Path, case_id: str, host_id: str, removed: Collection[str]) -> None:
    """Delete what the ``derived_files`` downstream of artifacts that ``extract`` removed are made of, as ``delete-artifact`` does.

    ``removed`` are the extraction's definitions that go, ``downstream`` the ``derived_files`` made (further down) from them. Each
    artifact's ``dumped/<artifact_id>/`` holds what was derived from it, so it goes for every artifact that goes; the downstream
    ones also lose their results, status and integrity table (``extract`` does the same for ``removed`` itself). Run before the
    manifest commit that drops their definitions, in the order of ``delete-artifact`` (docs/design/07-job-scheduler.md「入力を消す・置き換える操作」).
    """
    for artifact_id in (*removed, *downstream):
        directory = require_path_within(case_dir, dumped_dir(case_dir, host_id, artifact_id), label=f"dumped directory of {artifact_id}")
        if directory.exists():
            _remove_directory_with_retry(directory)
    for artifact_id in downstream:
        _drop_result_dir(case_dir, host_id, artifact_id)
        remove_artifact_status(case_dir=case_dir, case_id=case_id, host_id=host_id, artifact_id=artifact_id)
        delete_integrity_table(case_dir, host_id, artifact_id)


def _drop_result_dir(case_dir: Path, host_id: str, artifact_id: str) -> None:
    """Delete one artifact's analysis results, if any were produced.

    Results are removed whenever the input they describe goes away or changes, because
    ``_meta.json`` treats a surviving directory as a completed run and would carry the
    stale results into the next ``run`` (4.4節・4.6節).
    """
    result_dir = require_path_within(case_dir, case_dir / host_id / artifact_id, label=f"result directory for {host_id}/{artifact_id}")
    if result_dir.exists():
        _remove_directory_with_retry(result_dir)


@dataclass(frozen=True)
class _ExtractEntry:
    """One derived artifact's record inside its source image's ``extract_manifest.json``."""

    artifact_id: str
    case_dir: Path
    manifest_path: Path
    manifest: ExtractManifest
    output_dir: Path
    count: int


def _locate_extract_entry(case_dir: Path, host_id: str, artifact: ArtifactEntry) -> _ExtractEntry | None:
    """Find the manifest record describing ``artifact``, or None when it has none.

    Artifacts registered by hand carry no ``derived_from``, and a derived artifact whose
    source image no longer has a readable manifest has nothing left to keep in sync.
    """
    source_artifact_id = derived_source_id(artifact)
    if source_artifact_id is None:
        return None
    manifest_path = extracted_root(case_dir, host_id, source_artifact_id) / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None
    extract_manifest = load_extract_manifest(manifest_path)
    count = sum(1 for volume in extract_manifest.volumes for derived in volume.derived_artifacts if derived.artifact_id == artifact.artifact_id)
    if count == 0:
        return None
    return _ExtractEntry(
        artifact_id=artifact.artifact_id,
        case_dir=case_dir,
        manifest_path=manifest_path,
        manifest=extract_manifest,
        output_dir=resolve_artifact_path(artifact, case_dir),
        count=count,
    )


def _withdraw_extract_entry(entry: _ExtractEntry) -> None:
    """Delete the extracted files and drop the manifest record that described them (15.9節).

    The ``case.yaml`` definition, the manifest entry and the bytes are kept in sync, so
    that no unreferenced files survive and no entry names an ``artifact_id`` the case no
    longer has. The manifest is rewritten only after the removal succeeds: a failed
    removal must leave a record that still claims its files exist, never the reverse.
    """
    if entry.output_dir.is_dir():
        _remove_directory_with_retry(entry.output_dir)
    for volume in entry.manifest.volumes:
        volume.derived_artifacts = [derived for derived in volume.derived_artifacts if derived.artifact_id != entry.artifact_id]
    if not entry.manifest.materialized:
        # Dropping records can only complete the remaining set, so a manifest left
        # incomplete by a partial re-extraction may now be whole. Keeping it false would
        # refuse `run` on artifacts whose files are all present.
        entry.manifest.materialized = all(
            (entry.case_dir / derived.relative_path / item.relative_path).is_file()
            for volume in entry.manifest.volumes
            for derived in volume.derived_artifacts
            for item in derived.files
        )
    entry.manifest.save(entry.manifest_path)


def _dump_files_of(case_dir: Path, artifact: ArtifactEntry) -> tuple[Path, Path] | None:
    """A dump the job registered: its entity and the dump manifest beside it, which is not part of it (4.8節); ``None`` otherwise.

    A derived_files that was replaced no longer says it was dumped (no ``path_base``, no ``derived_from``): it is an ordinary
    external artifact whose input is the investigator's, and nothing of it is the case's to delete.
    """
    if (
        artifact.type is not ArtifactType.DERIVED_FILES
        or artifact.metadata.get("path_base") != PATH_BASE_CASE_ROOT
        or derived_source_id(artifact) is None
    ):
        return None
    entity = require_path_within(case_dir, resolve_artifact_path(artifact, case_dir), label=f"dump {artifact.artifact_id}")
    return entity, entity.with_name(f"{artifact.artifact_id}.json")


def _refuse_input_inside_removal(new_path: Path, removed: list[Path]) -> None:
    """Refuse a replacement whose new input overlaps what the replacement deletes, the dry-run included.

    The input was validated and hashed already; deleting the directory that holds it (or that it holds) would leave a
    definition naming files that are gone.
    """
    candidate = new_path.resolve()
    for path in removed:
        resolved = path.resolve()
        if candidate == resolved or resolved in candidate.parents or candidate in resolved.parents:
            msg = f"E_INPUT_INVALID: --path {new_path} overlaps {path}, which this replacement deletes; give an input outside it"
            raise ValueError(msg)


def _drop_dump_files(entity: Path, manifest: Path) -> None:
    if entity.is_dir():
        _remove_directory_with_retry(entity)
    manifest.unlink(missing_ok=True)


def _clear_derivation_metadata(artifact: ArtifactEntry) -> None:
    """Stop a replaced artifact claiming to have been extracted from an image (15.9節).

    差し替え後の実体は抽出元イメージ由来ではない。派生の印を残すと、次回の extract が
    「今回生成しなかった派生定義」と判定して当該定義を削除する。4.3節の user_map は派生で
    なくても意味を持つ手動補正可能な値なので残す。
    """
    for key in ("path_base", "derived_from", "partition"):
        artifact.metadata.pop(key, None)


#: The types that have no record of their own to withdraw, only what is derived from them (4.8節).
_SOURCE_TYPES = frozenset({ArtifactType.DISK_IMAGE, ArtifactType.MEMORY_DIR})


@dataclass(frozen=True, slots=True)
class _RemovalScope:
    """What a delete or replace takes down besides the artifact entry itself.

    A source (a disk_image, a memory_dir) has the artifacts derived from it; a derivative has its own record in its
    source's manifest or, for a derived_files, its own files. Every caller branches on the same resolved scope instead of
    re-deriving it.  Resolved before anything is removed,
    because :func:`_locate_extract_entry` reads the artifact's current path, which a
    replacement is about to overwrite.
    """

    host: HostEntry
    artifact: ArtifactEntry
    #: Artifacts derived from this one, and from those in turn: a disk_image's extractions, the derived_files written from a
    #: memory_dir, a derived_files or a file_collection, and theirs (4.8節).
    derived: tuple[ArtifactEntry, ...]
    #: This artifact's own record in its source image's manifest, when it has one (15.9節).
    extract_entry: _ExtractEntry | None
    #: A derived_files's entity and dump manifest, resolved while its path is still the one it was registered under.
    dump_files: tuple[Path, Path] | None = None

    @classmethod
    def resolve(cls, *, case_dir: Path, host: HostEntry, artifact: ArtifactEntry) -> _RemovalScope:
        """Collect what depends on ``artifact``, without removing any of it."""
        derived = tuple(_downstream_of(host, artifact.artifact_id))
        if artifact.type in _SOURCE_TYPES:
            return cls(host=host, artifact=artifact, derived=derived, extract_entry=None)
        return cls(
            host=host,
            artifact=artifact,
            derived=derived,
            extract_entry=_locate_extract_entry(case_dir, host.host_id, artifact),
            dump_files=_dump_files_of(case_dir, artifact),
        )

    def removal_paths(self, case_dir: Path) -> list[Path]:
        """Where a delete or replace of the artifact deletes files from: its results, its derivatives' files, a dump's own files.

        What a replacement's new input must not overlap, since the input is read and hashed before the deletion and would go with it.
        """
        host_dir = case_dir / self.host.host_id
        paths = [host_dir / self.artifact.artifact_id, *(host_dir / derived.artifact_id for derived in self.derived)]
        paths.extend(self._dumped_dirs(case_dir))
        if self.artifact.type is ArtifactType.DISK_IMAGE and self.derived:
            paths.append(extracted_root(case_dir, self.host.host_id, self.artifact.artifact_id))
        if self.extract_entry is not None:
            paths.append(self.extract_entry.output_dir)
        if self.dump_files is not None:
            paths.extend(self.dump_files)
        return paths

    @property
    def clears_derivation(self) -> bool:
        """Whether a replacement stops the artifact claiming to be derived: an extraction's record, or a dump's own files."""
        return self.extract_entry is not None or self.dump_files is not None

    @property
    def derived_artifact_ids(self) -> list[str]:
        """The ``artifact_id``s that become irreproducible once the source image is gone."""
        return [derived.artifact_id for derived in self.derived]

    def impact(self, count_key: str) -> dict[str, object]:
        """dry-run ``impact``: the counter, the dependents, the record about to be withdrawn.

        delete and replace differ only in which counter 11.2節 assigns them.
        """
        impact: dict[str, object] = {count_key: 1, "irreproducible_artifact_ids": self.derived_artifact_ids}
        if self.extract_entry is not None:
            # 11章: 抽出記録が消えることは case.yaml 定義の変更からは読み取れないため明示する
            impact["would_drop_extract_entry_count"] = self.extract_entry.count
        return impact

    def details(self) -> dict[str, object] | None:
        """Audit-log ``details``: what became irreproducible, what was withdrawn."""
        details: dict[str, object] = {}
        if self.derived:
            details["irreproducible_artifact_ids"] = self.derived_artifact_ids
        if self.extract_entry is not None:
            details["dropped_extract_entry_count"] = self.extract_entry.count
        return details or None

    def drop_definitions(self, fresh_host: HostEntry) -> None:
        """Remove the derived definitions from ``fresh_host``, the host as read again under the manifest lock."""
        gone = set(self.derived_artifact_ids)
        fresh_host.artifacts = [artifact for artifact in fresh_host.artifacts if artifact.artifact_id not in gone]

    def _dumped_dirs(self, case_dir: Path) -> list[Path]:
        """The directories holding what each removed artifact was the input of: ``dumped/<artifact_id>/`` (4.8節).

        One per artifact the removal takes down, the target included, whatever its type. A directory is whole, leftovers of a
        promotion that died included: nothing under it outlives its input.
        """
        return [
            require_path_within(
                case_dir, dumped_dir(case_dir, self.host.host_id, artifact.artifact_id), label=f"dumped directory of {artifact.artifact_id}"
            )
            for artifact in (self.artifact, *self.derived)
        ]

    def _drop_derived_files(self, case_dir: Path) -> None:
        """Delete what the artifact's derivatives are made of: ``extracted/`` of a disk image and every ``dumped/<artifact_id>/``."""
        directories = self._dumped_dirs(case_dir)
        if self.artifact.type is ArtifactType.DISK_IMAGE and self.derived:
            directories.append(extracted_root(case_dir, self.host.host_id, self.artifact.artifact_id))
        for directory in directories:
            if directory.exists():
                _remove_directory_with_retry(directory)

    def cascade(self, *, case_dir: Path, case_id: str) -> None:
        """Drop everything collected here, ahead of the case.yaml write that commits it.

        ``extracted/`` holds analysis input derived from the image, so it goes with the
        image (15.9節), and the derived definitions go too because they can no longer be
        re-extracted once the source image is gone (4.8節).
        """
        self._drop_derived_files(case_dir)
        for derived in self.derived:
            _drop_result_dir(case_dir, self.host.host_id, derived.artifact_id)
            remove_artifact_status(case_dir=case_dir, case_id=case_id, host_id=self.host.host_id, artifact_id=derived.artifact_id)
            delete_integrity_table(case_dir, self.host.host_id, derived.artifact_id)
        if self.extract_entry is not None:
            _withdraw_extract_entry(self.extract_entry)
        if self.dump_files is not None:
            _drop_dump_files(*self.dump_files)


def _resolve_scope_refusing_jobs(args: argparse.Namespace, *, case_dir: Path, actor_username: str, dry_run: bool) -> tuple[_RemovalScope, int]:
    """The scope of a delete or replace, read in the same job-acceptance interval as the sweep of its jobs (7章「削除する操作との排他」)."""

    def resolve() -> tuple[_RemovalScope, list[str]]:
        _, manifest = _load_manifest_or_raise(args.cases_dir, args.case_id)
        host, artifact = _require_artifact(manifest, args.host_id, args.artifact_id)
        scope = _RemovalScope.resolve(case_dir=case_dir, host=host, artifact=artifact)
        return scope, scope.derived_artifact_ids

    return resolve_scope_refusing_adhoc_jobs(
        case_dir,
        case_id=args.case_id,
        actor_username=actor_username,
        host_id=args.host_id,
        artifact_id=args.artifact_id,
        resolve=resolve,
        dry_run=dry_run,
    )


def delete_artifact(args: argparse.Namespace) -> int:
    """Handle 'atoami delete-artifact'."""
    operation_id = new_operation_id()
    actor_username = current_actor_username()
    case_dir = _case_dir(args.cases_dir, args.case_id)
    with case_run_lock(
        case_dir=case_dir,
        case_id=args.case_id,
        operation="delete-artifact",
        operation_id=operation_id,
        actor_username=actor_username,
        write_hosts=[args.host_id],
    ):
        _, manifest = _load_manifest_or_raise(args.cases_dir, args.case_id)

        _require_artifact(manifest, args.host_id, args.artifact_id)

        # 7章「削除する操作との排他」step 2: an active job refuses the request before the preview,
        # but nothing of a job is removed or abandoned until the confirmation requirement is passed.
        if args.dry_run:
            scope, searches = _resolve_scope_refusing_jobs(args, case_dir=case_dir, actor_username=actor_username, dry_run=True)
            preview = dry_run_preview(
                action="delete-artifact",
                case_id=args.case_id,
                host_id=args.host_id,
                artifact_id=args.artifact_id,
                impact={**scope.impact("would_delete_count"), **search_results_impact(searches)},
            )
            print_json(preview)
            return 0

        if not args.confirm:
            _, searches = _resolve_scope_refusing_jobs(args, case_dir=case_dir, actor_username=actor_username, dry_run=True)
            require_confirm(args, operation="deletion", note=search_results_note(searches))

        scope, _ = _resolve_scope_refusing_jobs(args, case_dir=case_dir, actor_username=actor_username, dry_run=False)

        # 4.6節: 解析結果の実削除が成功してから case.yaml を書き換える。定義だけ消して
        # 結果が残ると、同じ artifact_id の再登録時に旧結果が引き継がれる。
        _drop_result_dir(case_dir, args.host_id, args.artifact_id)
        remove_artifact_status(case_dir=case_dir, case_id=args.case_id, host_id=args.host_id, artifact_id=args.artifact_id)
        scope.cascade(case_dir=case_dir, case_id=args.case_id)

        def remove_artifact(fresh: CaseManifest) -> None:
            fresh_host, fresh_artifact = _require_artifact(fresh, args.host_id, args.artifact_id)
            scope.drop_definitions(fresh_host)
            fresh_host.artifacts.remove(fresh_artifact)

        _commit_manifest(args.cases_dir, args.case_id, remove_artifact)
        delete_integrity_table(case_dir, args.host_id, args.artifact_id)

        record_case_operation(
            case_dir=case_dir,
            case_id=args.case_id,
            event_type="artifact_delete",
            result_status="success",
            actor_username=actor_username,
            actor_origin=ACTOR_ORIGIN_CLI,
            operation_id=operation_id,
            host_id=args.host_id,
            artifact_id=args.artifact_id,
            message="artifact deleted",
            details=scope.details(),
        )
        return 0


def _validate_replace_artifact_args(args: argparse.Namespace) -> None:
    if not args.case_id:
        msg = "E_INPUT_INVALID: --case-id is required"
        raise ValueError(msg)
    if not args.host_id:
        msg = "E_INPUT_INVALID: --host-id is required"
        raise ValueError(msg)
    if not args.artifact_id:
        msg = "E_INPUT_INVALID: --artifact-id is required"
        raise ValueError(msg)
    if not args.path:
        msg = "E_INPUT_INVALID: --path is required"
        raise ValueError(msg)


def _validate_replace_artifact_path_type(target_artifact: ArtifactEntry, path: Path) -> None:
    """Validate that the new input's structure (file vs directory) matches the existing artifact type."""
    is_file_type = target_artifact.type in {
        ArtifactType.DISK_IMAGE,
        ArtifactType.BODYFILE,
        ArtifactType.REGISTRY_HIVE,
    }
    if is_file_type and not read_checked(path, path.is_file):
        msg = f"E_INPUT_TYPE_MISMATCH: artifact type {target_artifact.type.value} requires a file, but path is not a file"
        raise ValueError(msg)
    if not is_file_type and not read_checked(path, path.is_dir):
        msg = f"E_INPUT_TYPE_MISMATCH: artifact type {target_artifact.type.value} requires a directory, but path is not a directory"
        raise ValueError(msg)


def replace_artifact(args: argparse.Namespace) -> int:
    """Handle 'atoami replace-artifact'."""
    operation_id = new_operation_id()
    actor_username = current_actor_username()

    _validate_replace_artifact_args(args)

    case_dir = _case_dir(args.cases_dir, args.case_id)
    with case_run_lock(
        case_dir=case_dir,
        case_id=args.case_id,
        operation="replace-artifact",
        operation_id=operation_id,
        actor_username=actor_username,
        write_hosts=[args.host_id],
    ):
        _, manifest = _load_manifest_or_raise(args.cases_dir, args.case_id)

        target_host, target_artifact = _require_artifact(manifest, args.host_id, args.artifact_id)

        # Check if new path exists
        if not path_exists(Path(args.path)):
            msg = f"E_INPUT_NOT_FOUND: new artifact path does not exist: {args.path}"
            raise FileNotFoundError(msg)

        _validate_replace_artifact_path_type(target_artifact, Path(args.path))

        # Compute sha256 of new input; an image's files are what it depends on, not only the path it is named by
        new_path = Path(args.path)
        new_image = measure_image(new_path) if target_artifact.type is ArtifactType.DISK_IMAGE else None
        incoming_sha256 = new_image.sha256 if new_image is not None else _sha256_for_path(new_path)

        scope = _RemovalScope.resolve(case_dir=case_dir, host=target_host, artifact=target_artifact)
        for member in new_image.files if new_image is not None else [new_path]:
            _refuse_input_inside_removal(member, scope.removal_paths(case_dir))

        # The jobs of the replaced artifact answer for the old input, not the new one: same step-2
        # refusal as delete-artifact, and the same rule that nothing goes before confirmation.
        if args.dry_run:
            scope, searches = _resolve_scope_refusing_jobs(args, case_dir=case_dir, actor_username=actor_username, dry_run=True)
            preview = dry_run_preview(
                action="replace-artifact",
                case_id=args.case_id,
                host_id=args.host_id,
                artifact_id=args.artifact_id,
                extra={"old_path": str(target_artifact.path), "new_path": str(args.path)},
                impact={**scope.impact("would_update_count"), **search_results_impact(searches)},
                warnings=[link_warning] if (link_warning := _link_warning(new_path, new_image)) else None,
            )
            print_json(preview)
            return 0

        if not args.confirm:
            _, searches = _resolve_scope_refusing_jobs(args, case_dir=case_dir, actor_username=actor_username, dry_run=True)
            require_confirm(args, operation="replacement", note=search_results_note(searches))

        scope, _ = _resolve_scope_refusing_jobs(args, case_dir=case_dir, actor_username=actor_username, dry_run=False)

        # Update artifact entry with new path and sha256
        target_artifact.path = new_path
        target_artifact.sha256 = incoming_sha256

        # 4.4節: 旧結果は差し替え前の別ファイルに対する結果であり、新しい定義とは対応しない。
        # 残すと _meta.json の完了判定で再解析がスキップされるため実削除する。
        _drop_result_dir(case_dir, args.host_id, args.artifact_id)
        scope.cascade(case_dir=case_dir, case_id=args.case_id)
        if scope.clears_derivation:
            _clear_derivation_metadata(target_artifact)

        # Remove stale status entries for the replaced artifact
        remove_artifact_status(
            case_dir=case_dir,
            case_id=args.case_id,
            host_id=args.host_id,
            artifact_id=args.artifact_id,
        )

        # 4.4節-3: 旧結果と派生定義を落としきってから定義をコミットする。逆順にすると、
        # 削除に失敗したときに「新しい定義 + 旧結果」という最も危険な状態が残る。
        def retarget(fresh: CaseManifest) -> None:
            fresh_host, fresh_artifact = _require_artifact(fresh, args.host_id, args.artifact_id)
            scope.drop_definitions(fresh_host)
            fresh_artifact.path = new_path
            fresh_artifact.sha256 = incoming_sha256
            if scope.clears_derivation:
                _clear_derivation_metadata(fresh_artifact)

        _commit_manifest(args.cases_dir, args.case_id, retarget)
        delete_integrity_table(case_dir, args.host_id, args.artifact_id)
        _record_integrity_table(case_dir, args.host_id, target_artifact, new_path, new_image)
        _warn_of_link(_link_warning(new_path, new_image))

        # Log the replacement event
        record_case_operation(
            case_dir=case_dir,
            case_id=args.case_id,
            event_type="artifact_replace",
            result_status="success",
            actor_username=actor_username,
            actor_origin=ACTOR_ORIGIN_CLI,
            operation_id=operation_id,
            host_id=args.host_id,
            artifact_id=args.artifact_id,
            message="artifact replaced; old results deleted; run to re-analyze",
            details=scope.details(),
        )

        return 0
