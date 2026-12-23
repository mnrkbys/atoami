# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MDP-014: ``derived_files`` is a derived, reference-only type (docs/design/03-data-model.md 3.1.10, 04 4.8)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from atoami.cli import main
from atoami.config import CapabilityMappingConfig
from atoami.core.case import ArtifactEntry, canonicalize_case_request, load_case_manifest, save_case_manifest
from atoami.core.resolver import resolve_case_tasks
from atoami.runners.catalog import runner_accepted_artifact_types
from atoami.vocabulary import ArtifactType, HostOS
from tests.test_manifest_lock import CASE_ID, HOST_ID, _base, _evidence_dir, _manifest_path, _prepared_case_with_evtx

if TYPE_CHECKING:
    from pathlib import Path

MAPPING = CapabilityMappingConfig.model_validate(
    {
        "capabilities": {
            "event_timeline": {
                "artifact_types": ["evtx_dir"],
                "runners": [{"class": "atoami.runners.evtx.hayabusa.HayabusaRunner", "os": ["windows"], "enabled": True}],
            },
        },
    },
)


def test_add_artifact_refuses_the_type(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepared_case_with_evtx(tmp_path)
    dump = _evidence_dir(tmp_path, "dump")

    for extra in ([], ["--artifact-id", "derived_files-001"]):
        argv = ["add-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--type", "derived_files", "--path", str(dump), *extra]
        assert main(argv) == 1
        assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err

    manifest = load_case_manifest(_manifest_path(cases_dir), base_dir=cases_dir)
    assert [artifact.artifact_id for artifact in manifest.hosts[0].artifacts] == ["evtx_dir-001"]


def test_the_type_list_does_not_offer_it(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["add-artifact", "--type", "list"]) == 0
    assert "derived_files" not in capsys.readouterr().out.splitlines()


def test_a_case_request_cannot_carry_it(tmp_path: Path) -> None:
    dump = tmp_path / "dump"
    dump.mkdir()
    request = {
        "schema_version": "1.0",
        "case_id": "IR-DUMP-1",
        "name": "IR-DUMP-1",
        "hosts": [{"host_id": "h", "os": "windows", "artifacts": [{"artifact_id": "derived_files-001", "type": "derived_files", "path": str(dump)}]}],
    }
    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        canonicalize_case_request(request, creation_operation_id="op")


def test_a_registered_dump_makes_no_task_and_no_skipped_task(tmp_path: Path) -> None:
    """It matches no capability: no runnable task, and no ``E_NO_ENABLED_RUNNER`` (06章「Runnerを持たないArtifactTypeの扱い」)."""
    cases_dir, _ = _prepared_case_with_evtx(tmp_path)
    path = _manifest_path(cases_dir)
    dumped = cases_dir / CASE_ID / HOST_ID / "dumped" / "memory_dir-001" / "derived_files-001"
    dumped.mkdir(parents=True)
    manifest = load_case_manifest(path, base_dir=cases_dir)
    manifest.hosts[0].artifacts.append(
        ArtifactEntry(
            artifact_id="derived_files-001",
            type=ArtifactType.DERIVED_FILES,
            path=dumped.relative_to(cases_dir / CASE_ID),
            sha256="0" * 64,
            registered_at=datetime.now(UTC),
            metadata={"path_base": "case_root", "derived_from": {"artifact_id": "memory_dir-001", "operation_id": "op", "tool": "p", "args": {}}},
        ),
    )
    save_case_manifest(manifest, path)

    reloaded = load_case_manifest(path, base_dir=cases_dir)
    resolved = resolve_case_tasks(
        reloaded, MAPPING, case_dir=cases_dir / CASE_ID, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )

    assert [task.artifact_id for task in resolved.runnable_tasks] == ["evtx_dir-001"]
    assert resolved.skipped_tasks == []
