# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``prune-extracted`` subcommand: drop the materialized bytes under ``extracted/``.

``extracted/`` grows with the partition count times the snapshot count and, once an
FDE volume has been unlocked, holds a plaintext copy of what the image protected. This
command implements the「メタデータは永続、実体は削除可能」split that answers both:
the bytes go, while ``extract_manifest.json`` and the ``case.yaml`` derived-artifact
definitions stay so the extraction remains verifiable and reproducible
(docs/design/15-disk-image-extraction.md 15.9節).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from atoami.cli._common import (
    _case_dir,
    _extract_error_code,
    _load_manifest_or_raise,
    _remove_directory_with_retry,
    _require_host,
    dry_run_preview,
    print_json,
    refuse_active_jobs_on_extracted,
    require_confirm,
)
from atoami.core.case import find_artifact_or_none
from atoami.core.operation_log import ACTOR_ORIGIN_CLI, current_actor_username, record_case_operation
from atoami.core.output_links import require_no_links
from atoami.core.run_lock import case_run_lock
from atoami.core.spawn import new_operation_id
from atoami.extract.extractor import extracted_root
from atoami.extract.manifest import MANIFEST_FILENAME, ExtractManifest, load_manifest_or_none
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from atoami.core.case import HostEntry


@dataclass(frozen=True)
class _PruneTarget:
    """One ``extracted/<disk_artifact_id>/`` store that still holds its bytes."""

    disk_artifact_id: str
    root: Path
    manifest: ExtractManifest

    @property
    def derived_artifact_ids(self) -> list[str]:
        return [derived.artifact_id for volume in self.manifest.volumes for derived in volume.derived_artifacts]


_SOURCE_TYPES = frozenset({ArtifactType.DISK_IMAGE, ArtifactType.COLLECTION_DIR})


def _target_disk_image_ids(host: HostEntry, artifact_id: str | None) -> list[str]:
    """Resolve ``--artifact-id`` to the disk images this run may prune (11章)."""
    if artifact_id is None:
        return [artifact.artifact_id for artifact in host.artifacts if artifact.type in _SOURCE_TYPES]
    artifact = find_artifact_or_none(host, artifact_id)
    if artifact is None:
        msg = f"E_INPUT_NOT_FOUND: artifact_id not found: {artifact_id}"
        raise FileNotFoundError(msg)
    if artifact.type not in _SOURCE_TYPES:
        msg = f"E_INPUT_UNSUPPORTED_TYPE: prune-extracted requires a disk_image or collection_dir artifact, got {artifact.type.value}"
        raise ValueError(msg)
    return [artifact.artifact_id]


def _load_target(root: Path, disk_artifact_id: str) -> _PruneTarget | None:
    """Return the store to prune, or None when there is nothing materialized left.

    An unreadable manifest is refused rather than pruned around: deleting the bytes
    without being able to record ``materialized: false`` would leave a store that
    still claims its files exist (15.6節).
    """
    manifest = load_manifest_or_none(root / MANIFEST_FILENAME)
    if manifest is None or not manifest.materialized:
        return None
    return _PruneTarget(disk_artifact_id=disk_artifact_id, root=root, manifest=manifest)


def _materialized_bytes(root: Path) -> int:
    """Bytes reclaimed by removing everything under ``root`` but the manifest.

    Snapshot generations share one inode through hardlinks (15.5節), and every link
    to a shared inode lives inside this same store, so the space is freed once no
    matter how many generations reference it. Counting each link would report a
    number several times larger than the disk actually gives back.
    """
    manifest_path = root / MANIFEST_FILENAME
    total = 0
    seen_inodes: set[tuple[int, int]] = set()
    for item in root.rglob("*"):
        if item == manifest_path or not item.is_file():
            continue
        stat_result = item.stat()
        if stat_result.st_nlink > 1:
            inode = (stat_result.st_dev, stat_result.st_ino)
            if inode in seen_inodes:
                continue
            seen_inodes.add(inode)
        total += stat_result.st_size
    return total


def _prunable_entries(root: Path) -> list[Path]:
    """Everything directly under ``root`` except the manifest, which is kept."""
    return sorted(item for item in root.iterdir() if item.name != MANIFEST_FILENAME)


def _prune_target(target: _PruneTarget) -> None:
    """Delete the bytes and record that they are gone.

    The manifest is rewritten only after the removal succeeds: a store still holding
    its files must never be described as ``materialized: false``, because a later
    ``extract`` would then treat the surviving output as absent. A partial removal is
    safe in the other direction -- the manifest keeps saying ``true`` and the next
    prune finishes the job.
    """
    try:
        for item in _prunable_entries(target.root):
            if item.is_dir():
                _remove_directory_with_retry(item)
            else:
                item.unlink()
    except OSError as exc:
        # rmtree and unlink failures carry no error code of their own, and without one
        # a destructive attempt is logged with error_code=None.
        msg = f"E_EXTRACT_IO_FAILED: pruning {target.root} failed: {exc}"
        raise RuntimeError(msg) from exc
    target.manifest.materialized = False
    target.manifest.save(target.root / MANIFEST_FILENAME)


def _dry_run_payload(args: argparse.Namespace, targets: list[_PruneTarget]) -> dict[str, object]:
    derived_artifact_ids = [artifact_id for target in targets for artifact_id in target.derived_artifact_ids]
    return dry_run_preview(
        action="prune-extracted",
        case_id=args.case_id,
        host_id=args.host_id,
        artifact_id=args.artifact_id,
        extra={"disk_image_ids": [target.disk_artifact_id for target in targets]},
        impact={
            "would_delete_bytes": sum(_materialized_bytes(target.root) for target in targets),
            "would_prune_artifact_count": len(derived_artifact_ids),
            "derived_artifact_ids": derived_artifact_ids,
        },
    )


def _record_prune_event(  # noqa: PLR0913 -- one parameter per audit-log field this event carries
    *,
    case_dir: Path,
    args: argparse.Namespace,
    operation_id: str,
    actor_username: str,
    artifact_id: str | None,
    result_status: str,
    message: str,
    details: dict[str, object] | None = None,
    error_code: str | None = None,
) -> None:
    """Append one ``artifact_extract_prune`` entry against a named disk_image.

    9章 requires an ``artifact_*`` event to carry both ``host_id`` and ``artifact_id``,
    so a host-wide invocation that fails before it resolves any disk_image has nothing
    that satisfies the contract and is left unlogged. It changed nothing, and stderr
    plus the exit code still report it.
    """
    if artifact_id is None or not case_dir.exists():
        return
    record_case_operation(
        case_dir=case_dir,
        case_id=args.case_id,
        event_type="artifact_extract_prune",
        result_status=result_status,
        actor_username=actor_username,
        actor_origin=ACTOR_ORIGIN_CLI,
        operation_id=operation_id,
        host_id=args.host_id,
        artifact_id=artifact_id,
        error_code=error_code,
        retryable=False if result_status == "failed" else None,
        message=message,
        details=details,
    )


def prune_extracted(args: argparse.Namespace) -> int:
    """Delete the materialized files under ``extracted/``, keeping every definition."""
    operation_id = new_operation_id()
    actor_username = current_actor_username()
    case_dir = _case_dir(args.cases_dir, args.case_id)
    with case_run_lock(
        case_dir=case_dir,
        case_id=args.case_id,
        operation="prune-extracted",
        operation_id=operation_id,
        actor_username=actor_username,
        write_hosts=[],
    ):
        return _prune_extracted(args, case_dir=case_dir, operation_id=operation_id, actor_username=actor_username)


def _prune_extracted(
    args: argparse.Namespace,
    *,
    case_dir: Path,
    operation_id: str,
    actor_username: str,
) -> int:
    # Narrowed to the store being pruned as the loop advances, so an I/O failure is
    # logged against the disk_image it happened on rather than against the whole host.
    current_artifact_id = args.artifact_id
    try:
        _, manifest = _load_manifest_or_raise(args.cases_dir, args.case_id)
        host = _require_host(manifest, args.host_id)
        # Before anything is listed or removed, the dry run included (docs/design/07-job-scheduler.md「入力を消す・置き換える操作」).
        refuse_active_jobs_on_extracted(case_dir, case_id=args.case_id, host=host)

        disk_image_ids = _target_disk_image_ids(host, args.artifact_id)
        targets = [
            target
            for target in (
                _load_target(extracted_root(case_dir, args.host_id, disk_artifact_id), disk_artifact_id) for disk_artifact_id in disk_image_ids
            )
            if target is not None
        ]

        if args.dry_run:
            print_json(_dry_run_payload(args, targets))
            return 0

        require_confirm(args, operation="prune")
        for target in targets:
            require_no_links(case_dir, target.root, tree=True)

        if not targets:
            for disk_artifact_id in disk_image_ids:
                _record_prune_event(
                    case_dir=case_dir,
                    args=args,
                    operation_id=operation_id,
                    actor_username=actor_username,
                    artifact_id=disk_artifact_id,
                    result_status="success",
                    message="no materialized extraction to prune",
                    details={"no_op": True},
                )
            print("no materialized extraction to prune; no changes made")
            return 0

        # case.yaml is deliberately left untouched, updated_at included: prune changes
        # no definition, and touching it would imply the case was edited (15.9節).
        total_bytes = 0
        for target in targets:
            current_artifact_id = target.disk_artifact_id
            deleted_bytes = _materialized_bytes(target.root)
            _prune_target(target)
            total_bytes += deleted_bytes
            _record_prune_event(
                case_dir=case_dir,
                args=args,
                operation_id=operation_id,
                actor_username=actor_username,
                artifact_id=target.disk_artifact_id,
                result_status="success",
                message="extracted entities pruned",
                details={"deleted_bytes": deleted_bytes, "derived_artifact_ids": target.derived_artifact_ids},
            )
    except (FileNotFoundError, RuntimeError, ValueError, TypeError) as exc:
        error_text = str(exc)
        _record_prune_event(
            case_dir=case_dir,
            args=args,
            operation_id=operation_id,
            actor_username=actor_username,
            artifact_id=current_artifact_id,
            result_status="failed",
            message=error_text,
            error_code=_extract_error_code(error_text),
        )
        raise

    print(f"pruned {len(targets)} extraction(s); freed {total_bytes} byte(s)")
    for target in targets:
        print(f"  {target.disk_artifact_id:<20} {len(target.derived_artifact_ids)} derived artifact(s) kept as definitions")
    return 0


__all__ = ["prune_extracted"]
