# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Wiring between the extract stage and the run stage.

Covers the path that turns ``ArtifactEntry.metadata.partition`` into the
``_partition`` column of normalized.sqlite, and the guidance emitted when a
disk_image has not been expanded yet.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from atoami.cli import main
from atoami.config import load_runtime_config
from atoami.core.case import load_case_manifest, resolve_artifact_path
from atoami.core.resolver import has_unextracted_disk_image, resolve_case_tasks
from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.catalog import runner_accepted_artifact_types
from atoami.runners.jumplist.jlecmd import JLECmdRunner
from atoami.vocabulary import ArtifactType, HostOS
from tests.fake_tool import patch_tool_launch
from tests.installed_tools import stub_tools_config
from tests.synthetic_image import build_disk_image

if TYPE_CHECKING:
    import pytest

CASE_ID = "IR-2026-002"
HOST_ID = "windows-host-001"
PROFILES_DIR = str(Path("config/extract_profiles"))


def _prepare_extracted_case(tmp_path: Path) -> Path:
    cases_dir = tmp_path / "cases"
    image_path = tmp_path / "evidence" / "disk.raw"
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image_path.write_bytes(build_disk_image())

    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                CASE_ID,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                HOST_ID,
                "--type",
                "disk_image",
                "--path",
                str(image_path),
            ],
        )
        == 0
    )
    return cases_dir


def _extract(cases_dir: Path) -> None:
    assert (
        main(
            [
                "extract",
                "--case-id",
                CASE_ID,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                HOST_ID,
                "--artifact-id",
                "disk_image-001",
                "--profiles-dir",
                PROFILES_DIR,
            ],
        )
        == 0
    )


def test_unextracted_disk_image_is_detected(tmp_path):
    cases_dir = _prepare_extracted_case(tmp_path)
    manifest = load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir)
    assert has_unextracted_disk_image(manifest)


def test_extracted_disk_image_is_no_longer_flagged(tmp_path):
    cases_dir = _prepare_extracted_case(tmp_path)
    _extract(cases_dir)
    manifest = load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir)
    assert not has_unextracted_disk_image(manifest)


def test_run_tells_the_operator_to_extract_first(tmp_path, capsys):
    cases_dir = _prepare_extracted_case(tmp_path)
    capsys.readouterr()

    assert main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 1
    assert "E_ARTIFACT_REQUIRES_EXTRACT" in capsys.readouterr().err


def test_mixed_case_runs_but_warns_about_the_unextracted_disk_image(tmp_path):
    """A runnable artifact alongside an un-expanded disk_image must not hide it."""
    cases_dir = _prepare_extracted_case(tmp_path)

    evtx_dir = tmp_path / "evidence" / "evtx"
    evtx_dir.mkdir(parents=True, exist_ok=True)
    (evtx_dir / "Security.evtx").write_bytes(b"evtx")
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                CASE_ID,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                HOST_ID,
                "--type",
                "evtx_dir",
                "--path",
                str(evtx_dir),
            ],
        )
        == 0
    )

    # The evtx task itself fails (no external tool configured), but the run must
    # still reach the scheduler and record the case-level warning.
    main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--tools-config", str(stub_tools_config(tmp_path))])

    status = json.loads((cases_dir / CASE_ID / "status.json").read_text(encoding="utf-8"))
    assert "W_ARTIFACT_REQUIRES_EXTRACT" in status["warnings"]


def test_no_extract_warning_once_the_disk_image_is_expanded(tmp_path):
    cases_dir = _prepare_extracted_case(tmp_path)
    _extract(cases_dir)

    main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--tools-config", str(stub_tools_config(tmp_path))])

    status = json.loads((cases_dir / CASE_ID / "status.json").read_text(encoding="utf-8"))
    assert "W_ARTIFACT_REQUIRES_EXTRACT" not in status["warnings"]


def test_derived_artifact_paths_survive_a_reload(tmp_path):
    cases_dir = _prepare_extracted_case(tmp_path)
    _extract(cases_dir)

    case_dir = cases_dir / CASE_ID
    manifest = load_case_manifest(case_dir / "case.yaml", base_dir=cases_dir)
    host = manifest.hosts[0]
    evtx = next(a for a in host.artifacts if a.type == ArtifactType.EVTX_DIR)

    # Stored relative, resolved against the case directory.
    assert not evtx.path.is_absolute()
    resolved = resolve_artifact_path(evtx, case_dir)
    assert resolved.is_dir()
    assert (resolved / "Security.evtx").exists()


def test_case_yaml_keeps_relative_paths_after_reload_and_save(tmp_path):
    cases_dir = _prepare_extracted_case(tmp_path)
    _extract(cases_dir)
    # A second extract reloads and re-saves the manifest.
    _extract(cases_dir)

    data = yaml.safe_load((cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8"))
    evtx = next(a for a in data["hosts"][0]["artifacts"] if a["type"] == "evtx_dir")
    assert not Path(evtx["path"]).is_absolute()
    assert evtx["metadata"]["path_base"] == "case_root"


def test_resolver_carries_partition_into_tasks(tmp_path):
    cases_dir = _prepare_extracted_case(tmp_path)
    _extract(cases_dir)

    case_dir = cases_dir / CASE_ID
    manifest = load_case_manifest(case_dir / "case.yaml", base_dir=cases_dir)
    mapping = load_runtime_config(Path("config/config.yaml"))

    resolution = resolve_case_tasks(
        manifest, mapping, case_dir=case_dir, runner_artifact_types=runner_accepted_artifact_types(), platform=HostOS.WINDOWS
    )
    evtx_tasks = [t for t in resolution.runnable_tasks if t.artifact_type == ArtifactType.EVTX_DIR]

    assert evtx_tasks
    for task in evtx_tasks:
        assert task.artifact_path.is_absolute()
        assert task.partition is not None
        assert task.partition["index"] == 2
        assert task.partition["snapshot"] is None


def test_disk_image_extract_to_jumplist_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases_dir = _prepare_extracted_case(tmp_path)
    _extract(cases_dir)
    case_dir = cases_dir / CASE_ID
    manifest = load_case_manifest(case_dir / "case.yaml", base_dir=cases_dir)
    host = manifest.hosts[0]
    jumplist_artifact = next(artifact for artifact in host.artifacts if artifact.type == ArtifactType.JUMPLIST_DIR)
    assert jumplist_artifact.metadata["user_map"] == [
        {"username": "asmith", "folder": "asmith"},
        {"username": "jdoe", "folder": "jdoe"},
    ]

    resolution = resolve_case_tasks(
        manifest,
        load_runtime_config(Path("config/config.yaml")),
        case_dir=case_dir,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=HostOS.WINDOWS,
    )
    task = next(task for task in resolution.runnable_tasks if task.capability == "jumplist_access")
    assert task.artifact_id == jumplist_artifact.artifact_id
    assert sorted(path.parent.name for path in task.artifact_path.rglob("*Destinations-ms")) == ["asmith", "jdoe"]

    jlecmd_path = tmp_path / "JLECmd.exe"
    jlecmd_path.write_text("", encoding="utf-8")

    def fake_jlecmd(command: list[str], stdout: object) -> tuple[int, str, str]:
        assert stdout == subprocess.PIPE
        assert command[command.index("-d") + 1] == str(task.artifact_path)
        raw_dir = Path(command[command.index("--csv") + 1])
        raw_dir.mkdir(parents=True, exist_ok=True)
        header = "SourceFile,AppId,EntryNumber,TargetCreated,TargetModified,TargetAccessed\n"
        (raw_dir / "jlecmd_output_AutomaticDestinations.csv").write_text(
            header + "jdoe/1b4dd67f29cb1962.automaticDestinations-ms,1b4dd67f29cb1962,1,2026-08-24T01:00:00Z,,\n",
            encoding="utf-8-sig",
        )
        (raw_dir / "jlecmd_output_CustomDestinations.csv").write_text(
            header + "asmith/5f7b5f1e01b83767.customDestinations-ms,5f7b5f1e01b83767,,2026-08-24T02:00:00Z,,\n",
            encoding="utf-8-sig",
        )
        return 0, "", ""

    patch_tool_launch(monkeypatch, fake_jlecmd)
    context = RunContext(
        host_id=task.host_id,
        artifact_id=task.artifact_id,
        artifact_type=task.artifact_type,
        capability=task.capability,
        output_dir=case_dir / task.host_id / task.artifact_id,
        export_normalized_json=False,
        host_os=task.host_os,
        partition=task.partition,
    )

    db_path = JLECmdRunner().run(context=context, tool_path=jlecmd_path, artifact_path=task.artifact_path)

    with sqlite3.connect(db_path) as conn:
        entries = conn.execute("SELECT source_file, entry_type FROM jumplist_files ORDER BY entry_type").fetchall()
        events = conn.execute("SELECT action, timestamp FROM records ORDER BY timestamp").fetchall()
    assert entries == [
        ("jdoe/1b4dd67f29cb1962.automaticDestinations-ms", "automatic"),
        ("asmith/5f7b5f1e01b83767.customDestinations-ms", "custom"),
    ]
    assert events == [
        ("CREATE", "2026-08-24T01:00:00.000000Z"),
        ("CREATE", "2026-08-24T02:00:00.000000Z"),
    ]


def test_case_warnings_survive_the_terminal_state_recompute(tmp_path):
    """docs/design/03 3.5: warnings must not be cleared when the case ends."""
    from atoami.core.store import append_case_warnings, update_runner_status

    case_dir = tmp_path / "case"
    case_dir.mkdir()

    append_case_warnings(case_dir=case_dir, case_id=CASE_ID, warnings=["W_CASE_LEVEL"])
    state = update_runner_status(
        case_dir=case_dir,
        case_id=CASE_ID,
        target=(HOST_ID, "evtx_dir-001", "event_timeline", "SomeRunner"),
        update={"status": "completed", "warnings": ["W_RUNNER_LEVEL"]},
    )

    assert state.status == "completed"
    assert state.warnings == ["W_CASE_LEVEL", "W_RUNNER_LEVEL"]
    assert state.case_warnings == ["W_CASE_LEVEL"]


def test_runner_warnings_disappear_when_the_runner_stops_emitting_them(tmp_path):
    """A runner's warnings describe its latest execution, so a clean re-run drops them."""
    from atoami.core.store import update_runner_status

    case_dir = tmp_path / "case"
    case_dir.mkdir()
    target = (HOST_ID, "evtx_dir-001", "event_timeline", "SomeRunner")

    update_runner_status(case_dir=case_dir, case_id=CASE_ID, target=target, update={"status": "completed", "warnings": ["W_OLD"]})
    state = update_runner_status(case_dir=case_dir, case_id=CASE_ID, target=target, update={"status": "completed", "warnings": []})

    assert state.results[HOST_ID]["evtx_dir-001"]["event_timeline"]["SomeRunner"].warnings == []
    assert state.warnings == []


def test_reset_case_warnings_keeps_runner_warnings(tmp_path):
    from atoami.core.store import append_case_warnings, reset_case_warnings, update_runner_status

    case_dir = tmp_path / "case"
    case_dir.mkdir()

    update_runner_status(
        case_dir=case_dir,
        case_id=CASE_ID,
        target=(HOST_ID, "evtx_dir-001", "event_timeline", "SomeRunner"),
        update={"status": "completed", "warnings": ["W_RUNNER_LEVEL"]},
    )
    append_case_warnings(case_dir=case_dir, case_id=CASE_ID, warnings=["W_CASE_LEVEL"])

    state = reset_case_warnings(case_dir=case_dir, case_id=CASE_ID)

    assert state.case_warnings == []
    assert state.warnings == ["W_RUNNER_LEVEL"]


class _StampingRunner(BaseRunner):
    """Minimal runner used to observe how BaseRunner stamps _partition."""


def _merge(tmp_path: Path, context: RunContext, records: list[dict[str, object]]) -> list[dict[str, object]]:
    db_path = tmp_path / "normalized.sqlite"
    return _StampingRunner().merge_normalized_records(db_path, "event_timeline", records, context)


def _base_record() -> dict[str, object]:
    return {
        "_host_id": HOST_ID,
        "_artifact_id": "evtx_dir-001",
        "_source": "tests._StampingRunner",
        "action": None,
        "timestamp": "2026-08-03T00:00:00.000000Z",
        "timestamp_unix_ms": 1785715200000,
        "event_id": 4624,
        "computer": "host",
    }


def test_base_runner_stamps_partition_from_context(tmp_path):
    partition = {"index": 2, "start_sector": 34, "fs_type": "ntfs", "snapshot": None}
    context = RunContext(
        host_id=HOST_ID,
        artifact_id="evtx_dir-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path,
        partition=partition,
    )

    merged = _merge(tmp_path, context, [_base_record()])

    assert merged[0]["_partition"] == partition

    stored = sqlite3.connect(tmp_path / "normalized.sqlite").execute("SELECT _partition FROM records").fetchone()[0]
    assert json.loads(stored)["index"] == 2


def test_base_runner_omits_partition_for_directly_registered_artifacts(tmp_path):
    context = RunContext(
        host_id=HOST_ID,
        artifact_id="evtx_dir-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path,
    )

    merged = _merge(tmp_path, context, [_base_record()])

    assert merged[0]["_partition"] is None


def test_record_supplied_partition_wins_over_context(tmp_path):
    context = RunContext(
        host_id=HOST_ID,
        artifact_id="evtx_dir-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path,
        partition={"index": 2},
    )
    record = _base_record()
    record["_partition"] = {"index": 9}

    merged = _merge(tmp_path, context, [record])

    assert merged[0]["_partition"] == {"index": 9}


def test_run_refuses_a_derived_artifact_changed_after_extraction(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """ADR-0002: run は処理対象アーティファクトを消費直前に検証する。"""
    cases_dir = _prepare_extracted_case(tmp_path)
    _extract(cases_dir)

    evtx = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "evtx_dir" / "Security.evtx"
    evtx.write_bytes(b"tampered-after-extraction")
    capsys.readouterr()

    assert main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--tools-config", str(stub_tools_config(tmp_path))]) == 1
    assert "E_INPUT_HASH_MISMATCH" in capsys.readouterr().err


def test_run_accepts_artifacts_that_still_match_their_recorded_hash(tmp_path: Path) -> None:
    """検証が通常の実行を妨げないこと。タスク自体は外部ツール未設定で失敗してよい。"""
    cases_dir = _prepare_extracted_case(tmp_path)
    _extract(cases_dir)

    main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--tools-config", str(stub_tools_config(tmp_path))])

    status = json.loads((cases_dir / CASE_ID / "status.json").read_text(encoding="utf-8"))
    assert "E_INPUT_HASH_MISMATCH" not in json.dumps(status)
