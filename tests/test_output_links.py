# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Nothing of a case is written or removed through a link below the case directory (docs/design/14 14.107, ADR-0305).

The directory links are real junctions on Windows, where creating a symbolic link needs a privilege.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from atoami.cli import main
from atoami.core import operation_log
from atoami.core.adhoc_jobs import accept_lock, delete_job_dir, job_dir, job_lock_path, list_active_jobs
from atoami.core.case import CaseManifest, canonicalize_case_request, save_case_manifest
from atoami.core.integrity import integrity_table_path, write_integrity_table
from atoami.core.manifest_lock import manifest_lock
from atoami.core.output_links import find_link, require_no_links
from atoami.core.store import CaseStatus, status_json_path
from atoami.extract.publication import recover_interrupted_publication
from atoami.mcp import investigation_store
from tests.hayabusa_support import write_verbose
from tests.test_scheduler import HAYABUSA_ONE_RECORD, HAYABUSA_TOOL_PATHS, run_case_schedule

needs_file_links = pytest.mark.skipif(sys.platform == "win32", reason="creating a file symbolic link needs a privilege on Windows")


def _link_dir(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi  # noqa: PLC0415 -- exists on Windows only

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _move_behind_link(path: Path, outside: Path) -> None:
    """Move ``path`` to ``outside`` and leave a directory link where it was."""
    path.rename(outside)
    _link_dir(path, outside)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _case(tmp_path: Path) -> tuple[Path, CaseManifest]:
    case_dir = tmp_path / "cases" / "IR-1"
    case_dir.mkdir(parents=True)
    hosts = []
    for host in ("a", "b"):
        evtx_dir = tmp_path / f"{host}-evtx"
        evtx_dir.mkdir()
        hosts.append({"host_id": host, "os": "windows", "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}]})
    manifest = canonicalize_case_request(
        {"schema_version": "1.0", "case_id": "IR-1", "name": "IR-1", "hosts": hosts}, creation_operation_id="op-create"
    )
    save_case_manifest(manifest, case_dir / "case.yaml")
    return case_dir, manifest


@pytest.fixture(autouse=True)
def _stub_hayabusa(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = hayabusa_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", fake_run)


def _run(case_dir: Path, manifest: CaseManifest, *, force: bool = False) -> None:
    run_case_schedule(
        case_id="IR-1", case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, force=force
    )


def _task_states(case_dir: Path) -> dict[str, tuple[str, str | None]]:
    state = CaseStatus.model_validate_json(status_json_path(case_dir).read_text(encoding="utf-8"))
    return {
        host_id: (str(task.status), task.error_code)
        for host_id, artifacts in state.results.items()
        for capabilities in artifacts.values()
        for runners in capabilities.values()
        for task in runners.values()
    }


@pytest.mark.usefixtures("task_workers_run_in_this_process")
@pytest.mark.parametrize("level", ["b", "b/evtx-001", "b/evtx-001/event_timeline", "b/evtx-001/event_timeline/raw"])
def test_a_linked_output_directory_fails_its_tasks_and_leaves_the_target_alone(tmp_path: Path, level: str) -> None:
    case_dir, manifest = _case(tmp_path)
    _run(case_dir, manifest)
    outside = tmp_path / "outside"
    _move_behind_link(case_dir / level, outside)
    before = _snapshot(outside)

    with pytest.raises(RuntimeError, match="E_CASE_SCHEMA_INVALID"):
        _run(case_dir, manifest, force=True)

    assert _snapshot(outside) == before
    states = _task_states(case_dir)
    assert states["b"] == ("failed", "E_CASE_SCHEMA_INVALID")
    assert states["a"][0] == "completed"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
@pytest.mark.parametrize("target", ["inside", "dangling"])
def test_a_link_that_stays_inside_the_case_or_leads_nowhere_is_refused_too(tmp_path: Path, target: str) -> None:
    case_dir, manifest = _case(tmp_path)
    real = case_dir / "a" / "evtx-001" if target == "inside" else tmp_path / "gone"
    real.mkdir(parents=True)
    (case_dir / "b").mkdir()
    _link_dir(case_dir / "b" / "evtx-001", real)
    if target == "dangling":
        real.rmdir()

    with pytest.raises(RuntimeError, match="E_CASE_SCHEMA_INVALID"):
        _run(case_dir, manifest)

    assert _task_states(case_dir)["b"] == ("failed", "E_CASE_SCHEMA_INVALID")


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_case_directory_behind_a_link_runs(tmp_path: Path) -> None:
    case_dir, manifest = _case(tmp_path)
    _move_behind_link(case_dir, tmp_path / "elsewhere")

    _run(case_dir, manifest)

    assert {status for status, _ in _task_states(case_dir).values()} == {"completed"}


def test_a_linked_integrity_directory_gets_no_table(tmp_path: Path) -> None:
    case_dir, _ = _case(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    _link_dir(case_dir / "integrity", outside)

    write_integrity_table(case_dir, "a", "evtx-001", "0" * 64, [])

    assert not list(outside.iterdir())
    assert not integrity_table_path(case_dir, "a", "evtx-001").exists()


def test_a_directory_that_cannot_be_listed_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "h").mkdir()

    def refuse(path: str) -> None:
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr("atoami.core.output_links.os.scandir", refuse)

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        require_no_links(tmp_path, tmp_path / "h", tree=True)


def test_a_path_that_does_not_exist_is_no_link(tmp_path: Path) -> None:
    assert find_link(tmp_path, tmp_path / "h" / "artifact", tree=True) is None


@pytest.mark.parametrize(
    "argv",
    [
        ["delete-host", "--host-id", "b", "--confirm"],
        ["delete-artifact", "--host-id", "b", "--artifact-id", "evtx-001", "--confirm"],
    ],
)
def test_a_delete_through_a_link_removes_nothing(tmp_path: Path, argv: list[str]) -> None:
    case_dir, _ = _case(tmp_path)
    (case_dir / "b" / "evtx-001").mkdir(parents=True)
    (case_dir / "b" / "evtx-001" / "result").write_text("kept", encoding="utf-8")
    outside = tmp_path / "outside"
    _move_behind_link(case_dir / "b", outside)
    definition = (case_dir / "case.yaml").read_bytes()

    assert main([*argv, "--case-id", "IR-1", "--cases-dir", str(case_dir.parent)]) == 1

    assert _snapshot(outside) == {"evtx-001/result": b"kept"}
    assert (case_dir / "case.yaml").read_bytes() == definition


def test_a_linked_leftover_of_a_publication_is_not_recovered(tmp_path: Path) -> None:
    case_dir, _ = _case(tmp_path)
    extracted = case_dir / "a" / "extracted"
    backup = extracted / ".disk-001.0.backup"
    backup.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    _link_dir(backup / "files", outside)

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        recover_interrupted_publication(
            case_dir=case_dir, manifest_path=case_dir / "case.yaml", cases_dir=case_dir.parent, host_id="a", source_artifact_id="disk-001"
        )

    assert backup.is_dir()


def test_a_linked_adhoc_directory_takes_no_accept_lock(tmp_path: Path) -> None:
    case_dir, _ = _case(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    _link_dir(case_dir / "adhoc", outside)

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"), accept_lock(case_dir):
        pass

    assert not list(outside.iterdir())


@needs_file_links
def test_a_linked_manifest_lock_is_not_opened(tmp_path: Path) -> None:
    case_dir, _ = _case(tmp_path)
    (case_dir / "manifest.lock").symlink_to(tmp_path / "made-by-the-lock")

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"), manifest_lock(case_dir):
        pass

    assert not (tmp_path / "made-by-the-lock").exists()


@needs_file_links
@pytest.mark.parametrize("name", ["operations_log.sqlite", "operations_log.sqlite-wal"])
def test_a_linked_operation_log_is_a_warning_and_is_not_opened(tmp_path: Path, name: str) -> None:
    case_dir, _ = _case(tmp_path)
    (case_dir / name).symlink_to(tmp_path / "made-by-sqlite")

    warning = operation_log.append_operation_entry(
        case_dir=case_dir,
        case_id="IR-1",
        event_type="case_run_start",
        result_status="success",
        actor_username="tester",
        actor_origin="cli",
        operation_id="op-1",
    )

    assert warning is not None
    assert warning.startswith("W_OPERATION_LOG_WRITE_FAILED")
    assert not (tmp_path / "made-by-sqlite").exists()
    with pytest.raises(operation_log.OperationLogUnreadableError):
        operation_log.read_operation_entries(case_dir, "op-1")


@needs_file_links
def test_a_linked_investigation_record_is_not_created_or_opened(tmp_path: Path) -> None:
    case_dir, _ = _case(tmp_path)
    investigation_store.store_path(case_dir, "op-create").symlink_to(tmp_path / "made-by-the-record")

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        investigation_store.publish_store(case_dir, "op-create")
    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        investigation_store.open_for_read(case_dir, "op-create")

    assert not (tmp_path / "made-by-the-record").exists()


def test_a_linked_job_directory_is_not_expired_or_removed(tmp_path: Path) -> None:
    case_dir, _ = _case(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "job.json").write_text("{}", encoding="utf-8")
    (case_dir / "adhoc").mkdir()
    _link_dir(job_dir(case_dir, "op-1"), outside)

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        delete_job_dir(case_dir, case_id="IR-1", operation_id="op-1", actor_username="tester")
    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        job_lock_path(case_dir, "op-1")

    assert _snapshot(outside) == {"job.json": b"{}"}


def test_a_listing_does_not_open_a_linked_accept_lock(tmp_path: Path) -> None:
    case_dir, _ = _case(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    _link_dir(case_dir / "adhoc", outside)

    listing = list_active_jobs(case_dir)

    assert listing.failure is not None
    assert "E_CASE_SCHEMA_INVALID" in listing.failure


@needs_file_links
@pytest.mark.parametrize(
    "argv",
    [
        ["delete-host", "--host-id", "b", "--confirm"],
        ["delete-artifact", "--host-id", "b", "--artifact-id", "evtx-001", "--confirm"],
    ],
)
def test_a_linked_manifest_lock_stops_a_delete_before_it_removes_anything(tmp_path: Path, argv: list[str]) -> None:
    case_dir, _ = _case(tmp_path)
    result = case_dir / "b" / "evtx-001" / "result"
    result.parent.mkdir(parents=True)
    result.write_text("kept", encoding="utf-8")
    (case_dir / "manifest.lock").symlink_to(tmp_path / "made-by-the-lock")

    assert main([*argv, "--case-id", "IR-1", "--cases-dir", str(case_dir.parent)]) == 1

    assert result.read_text(encoding="utf-8") == "kept"
    assert not (tmp_path / "made-by-the-lock").exists()
