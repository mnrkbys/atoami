# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MDP-013: deleting and replacing a ``derived_files``, its source ``memory_dir``, and the host (docs/design/04 4.8節)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import main
from atoami.core.adhoc_jobs import accept_lock, create_job, job_dir, update_job
from atoami.core.integrity import integrity_table_path
from atoami.core.operation_log import operation_log_path
from tests.test_adhoc_worker import ARTIFACT_ID, CASE_ID, HOST_ID, PLUGIN, _run
from tests.test_dump_worker import _accept, _case, _dumped, _dumps, _fake_dump_vol, _manifest

if TYPE_CHECKING:
    from pathlib import Path


def _two_dumps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    for operation_id in ("op-1", "op-2"):
        _accept(case_dir, operation_id)
        assert _run(case_dir, operation_id, tmp_path, vol).error_code is None
    assert _dumps(case_dir) == ["derived_files-001", "derived_files-002"]
    return case_dir


def _argv(command: str, tmp_path: Path, *extra: str, artifact_id: str) -> list[str]:
    return [command, "--case-id", CASE_ID, "--cases-dir", str(tmp_path), "--host-id", HOST_ID, "--artifact-id", artifact_id, *extra]


def _present(case_dir: Path, artifact_id: str) -> dict[str, bool]:
    """Which of a dump's four places still exist: entity, manifest, integrity table, definition."""
    return {
        "entity": (_dumped(case_dir) / artifact_id).exists(),
        "manifest": (_dumped(case_dir) / f"{artifact_id}.json").exists(),
        "table": integrity_table_path(case_dir, HOST_ID, artifact_id).exists(),
        "definition": artifact_id in _dumps(case_dir),
    }


def _delete_events(case_dir: Path) -> list[tuple[str, str | None, dict[str, Any] | None]]:
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        rows = conn.execute("SELECT event_type, artifact_id, details FROM operation_entries WHERE event_type = 'artifact_delete'").fetchall()
    return [(event, artifact, json.loads(details) if details else None) for event, artifact, details in rows]


def test_deleting_a_dump_removes_its_four_places_and_keeps_the_other(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _two_dumps(tmp_path, monkeypatch)

    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id="derived_files-001")) == 0

    assert _present(case_dir, "derived_files-001") == {"entity": False, "manifest": False, "table": False, "definition": False}
    assert all(_present(case_dir, "derived_files-002").values())
    assert ARTIFACT_ID in [artifact.artifact_id for artifact in _manifest(case_dir).hosts[0].artifacts]


def test_replacing_a_dump_makes_it_an_ordinary_external_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _two_dumps(tmp_path, monkeypatch)
    replacement = tmp_path / "evidence" / "outside-dump"
    replacement.mkdir(parents=True)
    (replacement / "x.bin").write_bytes(b"xx")

    assert main(_argv("replace-artifact", tmp_path, "--path", str(replacement), "--confirm", artifact_id="derived_files-001")) == 0

    assert not (_dumped(case_dir) / "derived_files-001").exists()
    assert not (_dumped(case_dir) / "derived_files-001.json").exists()
    entry = next(artifact for artifact in _manifest(case_dir).hosts[0].artifacts if artifact.artifact_id == "derived_files-001")
    assert entry.path == replacement
    assert "path_base" not in entry.metadata
    assert "derived_from" not in entry.metadata
    assert all(_present(case_dir, "derived_files-002").values())


def test_the_dry_run_over_the_source_lists_the_dumps_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    case_dir = _two_dumps(tmp_path, monkeypatch)
    capsys.readouterr()
    before = (case_dir / "case.yaml").read_bytes()

    assert main(_argv("delete-artifact", tmp_path, "--dry-run", artifact_id=ARTIFACT_ID)) == 0

    preview = json.loads(capsys.readouterr().out)
    assert preview["impact"]["irreproducible_artifact_ids"] == ["derived_files-001", "derived_files-002"]
    assert "would_drop_extract_entry_count" not in preview["impact"]
    assert (case_dir / "case.yaml").read_bytes() == before
    assert all(_present(case_dir, "derived_files-001").values())


def test_deleting_the_source_removes_every_dump_and_records_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _two_dumps(tmp_path, monkeypatch)
    # What a promotion that died left, and an orphan area: nothing under dumped/<memory_dir_id>/ outlives the memory image.
    (_dumped(case_dir) / "derived_files-009").mkdir()
    (_dumped(case_dir) / ".orphan-op-gone").mkdir()

    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id=ARTIFACT_ID)) == 0

    assert _dumps(case_dir) == []
    for artifact_id in ("derived_files-001", "derived_files-002"):
        assert not integrity_table_path(case_dir, HOST_ID, artifact_id).exists()
    assert not _dumped(case_dir).exists()
    ((event, artifact, details),) = _delete_events(case_dir)
    assert (event, artifact) == ("artifact_delete", ARTIFACT_ID)
    assert details == {"irreproducible_artifact_ids": ["derived_files-001", "derived_files-002"]}


def test_replacing_the_source_removes_every_dump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _two_dumps(tmp_path, monkeypatch)
    replacement = tmp_path / "evidence" / "memory_dir-new"
    replacement.mkdir(parents=True)
    (replacement / "mem.raw").write_bytes(b"NEW IMAGE")

    assert main(_argv("replace-artifact", tmp_path, "--path", str(replacement), "--confirm", artifact_id=ARTIFACT_ID)) == 0

    assert _dumps(case_dir) == []
    assert not _dumped(case_dir).exists()
    assert not integrity_table_path(case_dir, HOST_ID, "derived_files-001").exists()
    assert _manifest(case_dir).hosts[0].artifacts[0].path == replacement


def test_deleting_the_host_removes_its_dumps_and_their_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _two_dumps(tmp_path, monkeypatch)

    assert main(["delete-host", "--case-id", CASE_ID, "--cases-dir", str(tmp_path), "--host-id", HOST_ID, "--confirm"]) == 0

    assert not (case_dir / HOST_ID).exists()
    assert not integrity_table_path(case_dir, HOST_ID, "derived_files-001").exists()
    assert _manifest(case_dir).hosts == []


@pytest.mark.parametrize("where", ["outside", "inside"])
def test_a_replaced_dump_is_an_ordinary_external_artifact_for_later_deletes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    """Review R1: once replaced it no longer says it was dumped, so deleting or replacing it again never touches its input."""
    case_dir = _two_dumps(tmp_path, monkeypatch)
    base = tmp_path / "evidence" if where == "outside" else case_dir
    first, second = base / "manual-evidence", base / "manual-evidence-2"
    for directory in (first, second):
        directory.mkdir(parents=True)
        (directory / "x.bin").write_bytes(b"x")

    assert main(_argv("replace-artifact", tmp_path, "--path", str(first), "--confirm", artifact_id="derived_files-001")) == 0
    assert main(_argv("replace-artifact", tmp_path, "--path", str(second), "--confirm", artifact_id="derived_files-001")) == 0
    assert first.is_dir()
    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id="derived_files-001")) == 0

    assert (first / "x.bin").is_file()
    assert (second / "x.bin").is_file()
    assert _dumps(case_dir) == ["derived_files-002"]
    assert all(_present(case_dir, "derived_files-002").values())


def test_a_replacement_input_that_the_replacement_would_delete_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review R2: the dump's own entity, a dump under the source, and the dry-run -- nothing is deleted, case.yaml is kept."""
    case_dir = _two_dumps(tmp_path, monkeypatch)
    before = (case_dir / "case.yaml").read_bytes()
    own = _dumped(case_dir) / "derived_files-001"
    other_dump = _dumped(case_dir) / "derived_files-002"

    for artifact_id, path, extra in (
        ("derived_files-001", own, ["--confirm"]),
        ("derived_files-001", own, ["--dry-run"]),
        (ARTIFACT_ID, other_dump, ["--confirm"]),
        (ARTIFACT_ID, other_dump, ["--dry-run"]),
        (ARTIFACT_ID, _dumped(case_dir), ["--confirm"]),
    ):
        assert main(_argv("replace-artifact", tmp_path, "--path", str(path), *extra, artifact_id=artifact_id)) == 1

    assert (case_dir / "case.yaml").read_bytes() == before
    assert (own / "a.bin").is_file()
    assert (other_dump / "a.bin").is_file()
    assert all(_present(case_dir, "derived_files-001").values())
    assert all(_present(case_dir, "derived_files-002").values())


def test_a_job_that_a_dump_cites_as_its_basis_is_kept_until_the_dump_is_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AJC-011: delete-adhoc-job refuses the cited job and names the dump; once the dump is deleted the job can go."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, {"files": {"a.bin": 5}})
    with accept_lock(case_dir):
        create_job(case_dir, operation_id="op-seen", host_id=HOST_ID, artifact_id=ARTIFACT_ID, operation="adhoc_analysis", tool=PLUGIN, args={})
        update_job(case_dir, "op-seen", started_at=datetime.now(UTC), finished_at=datetime.now(UTC))
    _accept(case_dir, "op-dump", basis=[{"operation_id": "op-seen", "row": 0}])
    assert _run(case_dir, "op-dump", tmp_path, vol).error_code is None
    assert _dumps(case_dir) == ["derived_files-001"]
    delete_job = ["delete-adhoc-job", "--case-id", CASE_ID, "--cases-dir", str(tmp_path), "--operation-id", "op-seen", "--confirm"]

    assert main(delete_job) == 1
    error = capsys.readouterr().err
    assert "E_STATE_CONFLICT_RUNNING" in error
    assert "referenced_by: derived_files-001" in error
    assert job_dir(case_dir, "op-seen").exists()

    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id="derived_files-001")) == 0
    assert main(delete_job) == 0
    assert not job_dir(case_dir, "op-seen").exists()
