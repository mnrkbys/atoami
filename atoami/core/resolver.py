# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Capability resolver for case run tasks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atoami.core.case import CaseManifest, extraction_source_id, resolve_artifact_path
from atoami.vocabulary import ArtifactType, HostOS

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from atoami.config import CapabilityConfig, CapabilityMappingConfig


@dataclass(slots=True)
class ResolvedRunTask:
    """A runnable unit resolved from case manifest."""

    host_id: str
    artifact_id: str
    artifact_type: ArtifactType
    artifact_path: Path
    capability: str
    runner_name: str
    # Volume provenance carried from ArtifactEntry.metadata.partition for
    # artifacts derived from a disk_image; None for directly registered ones.
    partition: dict[str, Any] | None = None
    # OS of the owning host, which is also what this runner was matched on.
    host_os: str | None = None
    # Paging-file table path -> file name, carried from ArtifactEntry.metadata.swap_files (memory_dir).
    swap_files: dict[str, str] | None = None


@dataclass(slots=True)
class SkippedRunTask:
    """A non-runnable unit with explicit skip reason."""

    host_id: str
    artifact_id: str
    capability: str
    runner_name: str
    error_code: str
    error: str


@dataclass(slots=True)
class ResolutionResult:
    """Resolved runnable and skipped tasks."""

    runnable_tasks: list[ResolvedRunTask]
    skipped_tasks: list[SkippedRunTask]


def _matching_capabilities(
    artifact_type: ArtifactType,
    mapping: CapabilityMappingConfig,
) -> list[tuple[str, CapabilityConfig]]:
    return [
        (capability_name, capability)
        for capability_name, capability in mapping.capabilities.items()
        if artifact_type.value in capability.artifact_types
    ]


def _fallback_runner_name(capability: CapabilityConfig) -> str:
    if capability.runners:
        return capability.runners[0].class_name
    return "unresolved_runner"


def has_supported_artifact_in_mapping(
    case_manifest: CaseManifest,
    mapping: CapabilityMappingConfig,
) -> bool:
    """Return whether manifest contains artifacts supported by supplied mapping."""
    return any(bool(_matching_capabilities(artifact.type, mapping)) for host in case_manifest.hosts for artifact in host.artifacts)


def has_unextracted_disk_image(case_manifest: CaseManifest) -> bool:
    """Return whether a disk_image is registered without any derived artifacts.

    ``disk_image`` is not listed in any capability's ``artifact_types``; it is a
    container that the extract stage expands into ordinary artifacts. A disk image
    with nothing derived from it therefore yields no tasks, and the operator needs
    to be told to run ``extract`` rather than shown a runner/config error.
    """
    for host in case_manifest.hosts:
        disk_ids = {a.artifact_id for a in host.artifacts if a.type in (ArtifactType.DISK_IMAGE, ArtifactType.COLLECTION_DIR)}
        if not disk_ids:
            continue
        derived_sources = {extraction_source_id(artifact) for artifact in host.artifacts}
        if disk_ids - derived_sources:
            return True
    return False


def _runner_accepts(
    runner_name: str,
    artifact_type: ArtifactType,
    runner_artifact_types: Mapping[str, frozenset[ArtifactType]],
) -> bool:
    """Whether this runner reads this artifact type at all.

    A runner absent from the mapping is not rejected here. An unregistered ``class:``
    value is a configuration error the Scheduler reports as
    ``E_CONFIG_RUNNER_NOT_IMPLEMENTED`` (docs/design/06-capability-resolver.md); silently
    filtering it out instead would end the run with no task and nothing to explain the
    missing result.
    """
    accepted = runner_artifact_types.get(runner_name)
    return accepted is None or artifact_type in accepted


def resolve_case_tasks(  # noqa: PLR0913 -- the manifest, the configuration and the data about runners are separate inputs
    case_manifest: CaseManifest,
    mapping: CapabilityMappingConfig,
    *,
    case_dir: Path,
    runner_artifact_types: Mapping[str, frozenset[ArtifactType]],
    platform: HostOS | None,
    runner_input_refusal: Callable[[str, Path, Mapping[str, str] | None], str | None] | None = None,
) -> ResolutionResult:
    """Resolve run tasks from case manifest by artifact/capability/runner mapping.

    ``case_dir`` is required because artifacts derived from a disk_image store a
    case-root relative ``path`` (``metadata.path_base``). Without it those paths
    would reach runners unresolved and fail as missing files at execution time.

    ``runner_artifact_types`` says what each runner reads, keyed by its ``class:``
    value. A capability's ``artifact_types`` is the union across operating systems --
    ``file_timeline`` reads ``ntfs_metadata_dir`` on Windows and ``bodyfile`` on Linux
    -- so selecting on OS alone paired every host with the other OS's runner and
    produced tasks that could only fail with ``E_INPUT_UNSUPPORTED_TYPE``. The caller
    supplies the mapping as data rather than the resolver reading the runner registry,
    which chapter 6 keeps on the Scheduler's side of the boundary.

    ``platform`` is what each runner's ``run_on`` is matched against: the platform
    AtoAmi runs on (``config.current_platform()``), passed in rather than
    read here for the same reason. A capability whose matching runners are all
    excluded by ``run_on`` alone is skipped as ``E_NO_RUNNER_FOR_PLATFORM`` rather than
    ``E_NO_ENABLED_RUNNER``: the configuration is correct, the case is just being run
    on a platform none of them is for (docs/design/06-capability-resolver.md).
    """
    active_mapping = mapping
    runnable_tasks: list[ResolvedRunTask] = []
    skipped_tasks: list[SkippedRunTask] = []

    for host in case_manifest.hosts:
        for artifact in host.artifacts:
            matching = _matching_capabilities(artifact.type, active_mapping)
            if not matching:
                continue

            for capability_name, capability in matching:
                configured_runners = [
                    runner
                    for runner in capability.runners
                    if runner.enabled and host.os.value in runner.os and _runner_accepts(runner.class_name, artifact.type, runner_artifact_types)
                ]
                matched_runners = [runner for runner in configured_runners if runner.runs_on(platform)]

                if matched_runners:
                    # Derived artifacts store a case-root relative path; resolve it
                    # here so runners always receive a real filesystem path.
                    resolved_path = resolve_artifact_path(artifact, case_dir)
                    partition = artifact.metadata.get("partition")
                    swap_files = artifact.metadata.get("swap_files")
                    swap_files = {str(path): str(name) for path, name in swap_files.items()} if isinstance(swap_files, dict) else None
                    for runner in matched_runners:
                        refusal = None if runner_input_refusal is None else runner_input_refusal(runner.class_name, resolved_path, swap_files)
                        if refusal is not None:
                            # Known not to read this input: not run, so its tool is neither required nor started.
                            skipped_tasks.append(
                                SkippedRunTask(
                                    host_id=host.host_id,
                                    artifact_id=artifact.artifact_id,
                                    capability=capability_name,
                                    runner_name=runner.class_name,
                                    error_code=refusal.partition(":")[0],
                                    error=refusal,
                                ),
                            )
                            continue
                        runnable_tasks.append(
                            ResolvedRunTask(
                                host_id=host.host_id,
                                artifact_id=artifact.artifact_id,
                                artifact_type=artifact.type,
                                artifact_path=resolved_path,
                                capability=capability_name,
                                runner_name=runner.class_name,
                                partition=partition if isinstance(partition, dict) else None,
                                host_os=host.os.value,
                                swap_files=swap_files,
                            )
                        )
                    continue

                if configured_runners:
                    skipped_tasks.append(
                        SkippedRunTask(
                            host_id=host.host_id,
                            artifact_id=artifact.artifact_id,
                            capability=capability_name,
                            runner_name=configured_runners[0].class_name,
                            error_code="E_NO_RUNNER_FOR_PLATFORM",
                            error="no_runner_for_platform",
                        ),
                    )
                    continue

                skipped_tasks.append(
                    SkippedRunTask(
                        host_id=host.host_id,
                        artifact_id=artifact.artifact_id,
                        capability=capability_name,
                        runner_name=_fallback_runner_name(capability),
                        error_code="E_NO_ENABLED_RUNNER",
                        error="no_enabled_runner",
                    ),
                )

    return ResolutionResult(runnable_tasks=runnable_tasks, skipped_tasks=skipped_tasks)
