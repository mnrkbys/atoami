# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101

from __future__ import annotations

from pathlib import Path

import pytest

from atoami.config import CapabilityMappingConfig, load_runtime_config
from atoami.core.case import canonicalize_case_request
from atoami.core.resolver import (
    has_supported_artifact_in_mapping,
    resolve_case_tasks,
)
from atoami.core.scheduler import get_required_tools_for_runners
from atoami.runners.catalog import runner_accepted_artifact_types
from atoami.vocabulary import ArtifactType, HostOS

EXPECTED_EXPANDED_TASK_COUNT = 2
EXPECTED_NTFS_TASK_COUNT = 3


def _default_test_mapping() -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "event_timeline": {
                    "artifact_types": ["evtx_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.evtx.hayabusa.HayabusaRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
                "prefetch_execution": {
                    "artifact_types": ["prefetch_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )


def test_resolver_resolves_evtx_windows_to_hayabusa(tmp_path: Path) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-001",
            "name": "IR-RES-001",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    resolved = resolve_case_tasks(
        manifest, _default_test_mapping(), case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )
    assert len(resolved.runnable_tasks) == 1
    assert len(resolved.skipped_tasks) == 0

    task = resolved.runnable_tasks[0]
    assert task.host_id == "host-1"
    assert task.artifact_id == "evtx-001"
    assert task.artifact_type == ArtifactType.EVTX_DIR
    assert task.capability == "event_timeline"
    assert task.runner_name == "atoami.runners.evtx.hayabusa.HayabusaRunner"


def test_resolver_marks_non_windows_evtx_as_skipped(tmp_path: Path) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-002",
            "name": "IR-RES-002",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "linux",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": "evtx_dir",
                            "path": str(evtx_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    resolved = resolve_case_tasks(
        manifest, _default_test_mapping(), case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )
    assert len(resolved.runnable_tasks) == 0
    assert len(resolved.skipped_tasks) == 1

    skipped = resolved.skipped_tasks[0]
    assert skipped.host_id == "host-1"
    assert skipped.artifact_id == "evtx-001"
    assert skipped.capability == "event_timeline"
    assert skipped.runner_name == "atoami.runners.evtx.hayabusa.HayabusaRunner"
    assert skipped.error_code == "E_NO_ENABLED_RUNNER"
    assert skipped.error == "no_enabled_runner"


def test_resolver_resolves_the_prefetch_runner_on_windows(tmp_path: Path) -> None:
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-003",
            "name": "IR-RES-003",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "pf-001",
                            "type": "prefetch_dir",
                            "path": str(prefetch_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    resolved = resolve_case_tasks(
        manifest, _default_test_mapping(), case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )
    assert has_supported_artifact_in_mapping(manifest, _default_test_mapping())
    assert len(resolved.runnable_tasks) == 1
    assert len(resolved.skipped_tasks) == 0

    task = resolved.runnable_tasks[0]
    assert task.host_id == "host-1"
    assert task.artifact_id == "pf-001"
    assert task.artifact_type == ArtifactType.PREFETCH_DIR
    assert task.capability == "prefetch_execution"
    assert task.runner_name == "atoami.runners.prefetch.scca.SccaPrefetchRunner"


def test_resolver_marks_non_windows_prefetch_as_skipped(tmp_path: Path) -> None:
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-004",
            "name": "IR-RES-004",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "linux",
                    "artifacts": [
                        {
                            "artifact_id": "pf-001",
                            "type": "prefetch_dir",
                            "path": str(prefetch_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    resolved = resolve_case_tasks(
        manifest, _default_test_mapping(), case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )
    assert has_supported_artifact_in_mapping(manifest, _default_test_mapping())
    assert len(resolved.runnable_tasks) == 0
    assert len(resolved.skipped_tasks) == 1

    skipped = resolved.skipped_tasks[0]
    assert skipped.host_id == "host-1"
    assert skipped.artifact_id == "pf-001"
    assert skipped.capability == "prefetch_execution"
    assert skipped.runner_name == "atoami.runners.prefetch.scca.SccaPrefetchRunner"
    assert skipped.error_code == "E_NO_ENABLED_RUNNER"
    assert skipped.error == "no_enabled_runner"


def test_resolver_expands_multiple_capabilities_for_single_artifact(tmp_path: Path) -> None:
    """One ntfs_metadata_dir feeds every NTFS capability (config/config.yaml)."""
    ntfs_dir = tmp_path / "ntfs"
    ntfs_dir.mkdir()
    (ntfs_dir / "$MFT").write_text("", encoding="utf-8")
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-005",
            "name": "IR-RES-005",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "ntfs-001",
                            "type": "ntfs_metadata_dir",
                            "path": str(ntfs_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    mapping = CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "mft_entries": {
                    "artifact_types": ["ntfs_metadata_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.disk.mftecmd.MFTECmdRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
                "file_timeline": {
                    "artifact_types": ["ntfs_metadata_dir", "bodyfile"],
                    "runners": [
                        {
                            "class": "atoami.runners.disk.mftecmd.MFTECmdRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
                "usn_journal": {
                    "artifact_types": ["ntfs_metadata_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.disk.usn_journal.UsnJournalRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )

    resolved = resolve_case_tasks(
        manifest, mapping, case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )

    assert len(resolved.skipped_tasks) == 0
    assert len(resolved.runnable_tasks) == EXPECTED_NTFS_TASK_COUNT
    capabilities = {task.capability for task in resolved.runnable_tasks}
    assert capabilities == {"mft_entries", "file_timeline", "usn_journal"}


def test_resolver_expands_multiple_runners_for_single_capability(tmp_path: Path) -> None:
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-006",
            "name": "IR-RES-006",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "pf-001",
                            "type": "prefetch_dir",
                            "path": str(prefetch_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    mapping = CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "prefetch_execution": {
                    "artifact_types": ["prefetch_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                        {
                            "class": "atoami.runners.prefetch.scca.SccaPrefetchCompatRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )

    resolved = resolve_case_tasks(
        manifest, mapping, case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )

    assert len(resolved.skipped_tasks) == 0
    assert len(resolved.runnable_tasks) == EXPECTED_EXPANDED_TASK_COUNT
    runner_names = {task.runner_name for task in resolved.runnable_tasks}
    assert runner_names == {
        "atoami.runners.prefetch.scca.SccaPrefetchRunner",
        "atoami.runners.prefetch.scca.SccaPrefetchCompatRunner",
    }


def test_resolver_skips_capability_when_all_matching_runners_disabled(tmp_path: Path) -> None:
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-007",
            "name": "IR-RES-007",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "pf-001",
                            "type": "prefetch_dir",
                            "path": str(prefetch_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    mapping = CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "prefetch_execution": {
                    "artifact_types": ["prefetch_dir"],
                    "runners": [
                        {
                            "class": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
                            "os": ["windows"],
                            "enabled": False,
                        },
                    ],
                },
            },
        },
    )

    resolved = resolve_case_tasks(
        manifest, mapping, case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )

    assert len(resolved.runnable_tasks) == 0
    assert len(resolved.skipped_tasks) == 1
    skipped = resolved.skipped_tasks[0]
    assert skipped.capability == "prefetch_execution"
    assert skipped.runner_name == "atoami.runners.prefetch.scca.SccaPrefetchRunner"
    assert skipped.error_code == "E_NO_ENABLED_RUNNER"


def test_has_supported_artifact_in_mapping_uses_supplied_mapping(tmp_path: Path) -> None:
    memory_dir = tmp_path / "memory"
    memory_dir.mkdir()
    (memory_dir / "memory.raw").write_bytes(b"dummy")
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-008",
            "name": "IR-RES-008",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "mem-001",
                            "type": "memory_dir",
                            "path": str(memory_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    mapping = CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "vol_windows_processes": {
                    "artifact_types": ["memory_dir"],
                    "runners": [
                        {
                            "class": "runners.memory.VolatilityRunner",
                            "os": ["windows"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )

    assert has_supported_artifact_in_mapping(manifest, _default_test_mapping()) is False
    assert has_supported_artifact_in_mapping(manifest, mapping) is True


# ---------------------------------------------------------------------------
# Selecting runners by artifact type as well as by OS (F-0029)
# ---------------------------------------------------------------------------


def _file_timeline_mapping() -> CapabilityMappingConfig:
    """The capability whose artifact_types are a union across operating systems.

    MFTECmdRunner reads ``ntfs_metadata_dir`` on Windows, BodyfileTimelineRunner reads
    ``bodyfile`` on Linux, and ``artifact_types`` lists both (config/config.yaml).
    """
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "file_timeline": {
                    "artifact_types": ["ntfs_metadata_dir", "bodyfile"],
                    "runners": [
                        {"class": "atoami.runners.disk.mftecmd.MFTECmdRunner", "os": ["windows"], "enabled": True},
                        {
                            "class": "atoami.runners.disk.bodyfile_timeline.BodyfileTimelineRunner",
                            "os": ["linux"],
                            "enabled": True,
                        },
                    ],
                },
            },
        },
    )


def _single_artifact_manifest(tmp_path: Path, *, host_os: str, artifact_type: str) -> object:
    if artifact_type == "bodyfile":
        artifact_path = tmp_path / "timeline.body"
        artifact_path.write_text("0|/etc|2|drwxr-xr-x|0|0|4096|0|0|0|0\n", encoding="utf-8")
    else:
        artifact_path = tmp_path / "ntfs"
        artifact_path.mkdir(exist_ok=True)
        (artifact_path / "$MFT").write_text("", encoding="utf-8")
    return canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-029",
            "name": "IR-RES-029",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": host_os,
                    "artifacts": [{"artifact_id": "art-001", "type": artifact_type, "path": str(artifact_path)}],
                },
            ],
        },
        creation_operation_id="op-create",
    )


@pytest.mark.parametrize(
    ("host_os", "artifact_type", "expected_runner"),
    [
        ("windows", "ntfs_metadata_dir", "atoami.runners.disk.mftecmd.MFTECmdRunner"),
        ("linux", "bodyfile", "atoami.runners.disk.bodyfile_timeline.BodyfileTimelineRunner"),
        ("windows", "bodyfile", None),
        ("linux", "ntfs_metadata_dir", None),
    ],
    ids=["windows-ntfs", "linux-bodyfile", "windows-bodyfile", "linux-ntfs"],
)
def test_resolver_pairs_a_host_only_with_runners_that_read_its_artifact(
    tmp_path: Path,
    host_os: str,
    artifact_type: str,
    expected_runner: str | None,
) -> None:
    """Selecting on OS alone paired each host with the other OS's runner.

    Both mismatched combinations produced a task that could only fail with
    ``E_INPUT_UNSUPPORTED_TYPE`` the moment the runner started. They are now the
    resolver's ``E_NO_ENABLED_RUNNER`` skip, which is what the case actually is: no
    runner on this host's OS reads this artifact.
    """
    manifest = _single_artifact_manifest(tmp_path, host_os=host_os, artifact_type=artifact_type)

    resolved = resolve_case_tasks(
        manifest, _file_timeline_mapping(), case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )

    if expected_runner is None:
        assert resolved.runnable_tasks == []
        assert [(task.capability, task.error_code) for task in resolved.skipped_tasks] == [("file_timeline", "E_NO_ENABLED_RUNNER")]
        return
    assert resolved.skipped_tasks == []
    assert [task.runner_name for task in resolved.runnable_tasks] == [expected_runner]


def test_resolver_keeps_a_runner_the_registry_does_not_know(tmp_path: Path) -> None:
    """An unregistered ``class:`` has no accepted types, and must not be filtered out.

    It is a configuration error the Scheduler reports as
    ``E_CONFIG_RUNNER_NOT_IMPLEMENTED`` (design ch.6). Dropping it here instead would
    end the run with no task at all and nothing naming the misspelled class.
    """
    manifest = _single_artifact_manifest(tmp_path, host_os="windows", artifact_type="ntfs_metadata_dir")
    mapping = CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "mft_entries": {
                    "artifact_types": ["ntfs_metadata_dir"],
                    "runners": [{"class": "atoami.runners.disk.mftecmd.MFTECmdTypoRunner", "os": ["windows"], "enabled": True}],
                },
            },
        },
    )

    resolved = resolve_case_tasks(
        manifest, mapping, case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )

    assert [task.runner_name for task in resolved.runnable_tasks] == ["atoami.runners.disk.mftecmd.MFTECmdTypoRunner"]


_HAYABUSA = "atoami.runners.evtx.hayabusa.HayabusaRunner"
_EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"


def _evtx_manifest(tmp_path: Path) -> object:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(exist_ok=True)
    return canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RES-RUNON",
            "name": "IR-RES-RUNON",
            "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}]}],
        },
        creation_operation_id="op-create",
    )


def _evtx_mapping(*runners: dict[str, object]) -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate({"capabilities": {"event_timeline": {"artifact_types": ["evtx_dir"], "runners": list(runners)}}})


@pytest.mark.parametrize(
    ("run_on", "platform", "selected"),
    [
        (["windows"], HostOS.WINDOWS, True),
        (["windows"], HostOS.LINUX, False),
        (["windows", "linux"], HostOS.LINUX, True),
        # A platform no run_on value names (e.g. macOS) is admitted by no list.
        (["windows", "linux"], None, False),
        # Omitting run_on means any platform, including one no value names.
        (None, HostOS.LINUX, True),
        (None, None, True),
    ],
)
def test_resolver_selects_a_runner_only_on_the_platforms_its_run_on_names(
    tmp_path: Path,
    run_on: list[str] | None,
    platform: HostOS | None,
    *,
    selected: bool,
) -> None:
    """6章「実行環境による絞り込み」: run_on is matched against the platform, not the host OS."""
    entry: dict[str, object] = {"class": _HAYABUSA, "os": ["windows"], "enabled": True}
    if run_on is not None:
        entry["run_on"] = run_on

    resolved = resolve_case_tasks(
        _evtx_manifest(tmp_path), _evtx_mapping(entry), case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=platform
    )

    assert [task.runner_name for task in resolved.runnable_tasks] == ([_HAYABUSA] if selected else [])
    assert bool(resolved.skipped_tasks) is not selected


def test_resolver_skips_as_no_runner_for_platform_when_run_on_alone_excludes_every_runner(tmp_path: Path) -> None:
    """6章: the configuration is correct, so the skip must not read as E_NO_ENABLED_RUNNER.

    The skip names the first runner run_on excluded: the one that would have run.
    """
    mapping = _evtx_mapping(
        {"class": _EVTX_DUMP, "os": ["windows"], "enabled": False},
        {"class": _HAYABUSA, "os": ["windows"], "run_on": ["windows"], "enabled": True},
    )

    resolved = resolve_case_tasks(
        _evtx_manifest(tmp_path), mapping, case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.LINUX
    )

    assert resolved.runnable_tasks == []
    assert [(task.capability, task.runner_name, task.error_code, task.error) for task in resolved.skipped_tasks] == [
        ("event_timeline", _HAYABUSA, "E_NO_RUNNER_FOR_PLATFORM", "no_runner_for_platform"),
    ]


def test_resolver_reports_no_enabled_runner_before_the_platform(tmp_path: Path) -> None:
    """6章: a runner that is disabled, or wrong for the host OS, is a configuration matter first.

    Only runners that would otherwise run make the skip a platform one.
    """
    mapping = _evtx_mapping(
        {"class": _HAYABUSA, "os": ["windows"], "run_on": ["windows"], "enabled": False},
        {"class": _EVTX_DUMP, "os": ["linux"], "run_on": ["windows"], "enabled": True},
    )

    resolved = resolve_case_tasks(
        _evtx_manifest(tmp_path), mapping, case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.LINUX
    )

    assert [task.error_code for task in resolved.skipped_tasks] == ["E_NO_ENABLED_RUNNER"]


def test_resolver_records_nothing_for_a_runner_run_on_excludes_while_another_runs(tmp_path: Path) -> None:
    """6章: like enabled: false, a partly excluded capability runs what remains and skips nothing."""
    mapping = _evtx_mapping(
        {"class": _HAYABUSA, "os": ["windows"], "run_on": ["windows"], "enabled": True},
        {"class": _EVTX_DUMP, "os": ["windows"], "enabled": True},
    )

    resolved = resolve_case_tasks(
        _evtx_manifest(tmp_path), mapping, case_dir=tmp_path, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.LINUX
    )

    assert [task.runner_name for task in resolved.runnable_tasks] == [_EVTX_DUMP]
    assert resolved.skipped_tasks == []


_LOGFILE_EVENTS = "atoami.runners.disk.ntfs_logfile.runners.LogFileEventsRunner"


@pytest.mark.parametrize("platform", [HostOS.WINDOWS, HostOS.LINUX])
def test_the_bundled_config_runs_logfile_events_on_every_platform_without_a_tool(tmp_path: Path, platform: HostOS) -> None:
    """5章「実行環境による選択」: LogFileEventsRunner reads $LogFile in-process, so it runs everywhere and asks for no tool."""
    manifest = _single_artifact_manifest(tmp_path, host_os="windows", artifact_type="ntfs_metadata_dir")

    resolved = resolve_case_tasks(
        manifest,
        load_runtime_config(Path("config/config.yaml")),
        case_dir=tmp_path,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=platform,
    )

    runnable = {task.runner_name for task in resolved.runnable_tasks}
    skipped = [(task.capability, task.runner_name, task.error_code) for task in resolved.skipped_tasks]
    assert _LOGFILE_EVENTS in runnable
    assert skipped == []
    assert not get_required_tools_for_runners({_LOGFILE_EVENTS})
