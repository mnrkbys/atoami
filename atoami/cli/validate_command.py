# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Config validation CLI command handler."""

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.config import (
    load_mcp_config,
    load_runtime_config,
    recmd_map_categories,
    validate_category_tags,
)
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from atoami.config import CapabilityMappingConfig, McpConfig, RuntimeConfig


class _Report:
    """Collects one line per check so all of V1-V5 are reported in a single run.

    ``validate-config`` must not stop at the first failure: a broken config.yaml should
    still show whether mcp.yaml is valid (design ch.11 ``validate-config``仕様).
    """

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failed = False

    def ok(self, check: str, detail: str) -> None:
        self.lines.append(f"[OK]   {check}: {detail}")

    def fail(self, check: str, detail: str) -> None:
        self.lines.append(f"[FAIL] {check}: {detail}")
        self.failed = True

    def skip(self, check: str, detail: str) -> None:
        self.lines.append(f"[SKIP] {check}: {detail}")
        self.failed = True


def _load_runtime(config_path: Path | str | None, report: _Report) -> RuntimeConfig | None:
    """Load config.yaml; V1 and V5 are both enforced inside the loader.

    They share one report line because they share one failure: the loader raises on
    the first of them that is violated, and the message names the error code.
    """
    try:
        runtime_config = load_runtime_config(config_path)
    except (FileNotFoundError, TypeError, ValueError) as exc:
        report.fail("V1/V5 config.yaml", str(exc))
        return None
    report.ok("V1/V5 config.yaml", f"{config_path}")
    return runtime_config


def _load_mcp(mcp_config_path: Path | str | None, report: _Report) -> McpConfig | None:
    """Load mcp.yaml; V3 is enforced by the Capability-typed capability_tags mapping.

    V6 (the loopback-only HTTP bind) runs inside the loader, so it is reported here too
    rather than wired separately: a check the caller has to remember is a check that can
    be skipped, and this one decides whether forensic evidence is reachable off-host.
    """
    try:
        mcp_config = load_mcp_config(mcp_config_path)
    except (FileNotFoundError, TypeError, ValueError) as exc:
        report.fail("V3/V6 mcp.yaml", str(exc))
        return None
    report.ok("V3/V6 mcp.yaml", f"{mcp_config_path}")
    return mcp_config


def _check_category_tags(
    runtime_config: RuntimeConfig | None,
    mcp_config: McpConfig | None,
    report: _Report,
) -> None:
    """V2: spans both files, so it runs only when both loaded."""
    if runtime_config is None or mcp_config is None:
        report.skip("V2 registry_category_tags", "not run because a config file failed to load")
        return

    try:
        validate_category_tags(runtime_config, mcp_config)
    except ValueError as exc:
        report.fail("V2 registry_category_tags", str(exc))
        return

    category_count = len(recmd_map_categories(runtime_config))
    report.ok("V2 registry_category_tags", f"{category_count} categories match recmd.maps[].category")


def unreachable_artifact_types(capability_mapping: CapabilityMappingConfig) -> dict[str, list[str]]:
    """V4: report artifact_types no enabled runner of that capability declares.

    ``supported_artifact_types`` lives on the runner class and ``artifact_types`` in
    config.yaml; nothing else compares them, so a type listed here that no runner
    accepts produces tasks that reach the runner and fail with
    ``E_INPUT_UNSUPPORTED_TYPE`` -- every one of them, with none left to succeed.

    The union is taken across operating systems on purpose: ``file_timeline`` reads
    ``ntfs_metadata_dir`` on Windows and ``bodyfile`` on Linux, and listing both is
    correct. A host whose OS has no runner at all is the resolver's
    ``E_NO_ENABLED_RUNNER`` case, not this one. ``pending_artifact_types`` does not
    count: recognised-but-unimplemented is not acceptance (design ch.5). A capability whose runners are all disabled
    is not checked.
    """
    unreachable: dict[str, list[str]] = {}
    for capability, capability_config in capability_mapping.capabilities.items():
        if not any(runner.enabled for runner in capability_config.runners):
            # Switched off on purpose (the shipped mftscan capabilities): no task is generated, so no type is orphaned.
            continue
        accepted: set[str] = set()
        for runner in capability_config.runners:
            if not runner.enabled:
                continue
            dispatch = RUNNER_DISPATCH_TABLE.get(runner.class_name)
            if dispatch is not None:
                accepted.update(dispatch.runner_class.supported_artifact_types)
        orphaned = sorted(str(name) for name in capability_config.artifact_types if name not in accepted)
        if orphaned:
            unreachable[str(capability)] = orphaned
    return unreachable


def unusable_runners(capability_mapping: CapabilityMappingConfig) -> dict[str, list[str]]:
    """V4: report enabled runners that accept none of their capability's artifact_types.

    The complement of :func:`unreachable_artifact_types`, and it became worth checking
    when the resolver started selecting runners by artifact type as well as by OS
    (design ch.6). A runner wired to a capability it cannot read is now simply never
    selected, so nothing at run time reports it: the capability's other runners carry
    the work and the miswired one leaves no failed task behind.

    ``file_timeline`` is the shape this must not flag: its Windows runner accepts
    ``ntfs_metadata_dir`` and its Linux runner accepts ``bodyfile``, and each accepting
    only part of the union is correct.
    """
    unusable: dict[str, list[str]] = {}
    for capability, capability_config in capability_mapping.capabilities.items():
        declared = {str(name) for name in capability_config.artifact_types}
        offenders = sorted(
            runner.class_name
            for runner in capability_config.runners
            if runner.enabled
            and (dispatch := RUNNER_DISPATCH_TABLE.get(runner.class_name)) is not None
            and not declared & {artifact_type.value for artifact_type in dispatch.runner_class.supported_artifact_types}
        )
        if offenders:
            unusable[str(capability)] = offenders
    return unusable


def _check_artifact_type_reachability(runtime_config: RuntimeConfig | None, report: _Report) -> None:
    """V4: needs both config.yaml and the runner classes, so it runs here (design ch.5)."""
    if runtime_config is None:
        report.skip("V4 artifact_types", "not run because config.yaml failed to load")
        return

    unreachable = unreachable_artifact_types(runtime_config)
    if unreachable:
        detail = ", ".join(f"{capability}: {types}" for capability, types in sorted(unreachable.items()))
        report.fail(
            "V4 artifact_types",
            f"E_CONFIG_ARTIFACT_TYPE_UNREACHABLE: no enabled runner declares these artifact_types ({detail})",
        )
        return

    unusable = unusable_runners(runtime_config)
    if unusable:
        detail = ", ".join(f"{capability}: {runners}" for capability, runners in sorted(unusable.items()))
        report.fail(
            "V4 artifact_types",
            f"E_CONFIG_ARTIFACT_TYPE_UNREACHABLE: these enabled runners accept none of their capability's artifact_types ({detail})",
        )
        return

    pairs = sum(len(config.artifact_types) for config in runtime_config.capabilities.values())
    report.ok("V4 artifact_types", f"{pairs} capability/artifact_type pairs have a runner that accepts them")


def validate_config(args: argparse.Namespace) -> int:
    """Handle 'atoami validate-config'.

    Checks the category-vocabulary invariants V1-V3 and the capability assignment
    invariant V4 (design ch.5). V1 and V3 are enforced by their respective loaders; V2
    and V4 span sources a single loader cannot see, and are checked here.
    """
    report = _Report()
    runtime_config = _load_runtime(args.config, report)
    mcp_config = _load_mcp(args.mcp_config, report)
    _check_category_tags(runtime_config, mcp_config, report)
    _check_artifact_type_reachability(runtime_config, report)

    for line in report.lines:
        print(line)

    return 1 if report.failed else 0
