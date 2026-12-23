# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""CRV-008 / CRV-009: deleting and replacing the input of a chain of ``derived_files`` (docs/design/04 4.8節).

The chain is built by hand in ``case.yaml`` and on disk, since no job derives from a file yet:
``memory_dir-001`` -> ``derived_files-001`` -> ``-003`` -> ``-004``, ``memory_dir-001`` -> ``-002`` (written by real jobs),
and the directly registered ``file_collection-001`` -> ``-005``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from atoami.cli import main
from atoami.cli.artifact_commands import _RemovalScope
from atoami.core.adhoc_jobs import accept_lock, job_dir, update_job
from atoami.core.case import (
    PATH_BASE_CASE_ROOT,
    ArtifactEntry,
    HostEntry,
    _sha256_for_directory,
    find_host,
    load_case_manifest,
    save_case_manifest,
)
from atoami.core.dump_promotion import measure_output, promote_dump
from atoami.core.integrity import integrity_table_path, record_integrity_table, scan_tree
from atoami.vocabulary import ArtifactType
from tests.test_adhoc_worker import ARTIFACT_ID, HOST_ID
from tests.test_derived_files_removal import _argv, _delete_events, _two_dumps
from tests.test_dump_worker import _dumps
from tests.test_file_job_exclusion import _file_job

COLLECTION_ID = "file_collection-001"


def _register(case_dir: Path, *, artifact_id: str, input_id: str) -> None:
    """Write ``dumped/<input_id>/<artifact_id>/`` with one file, its manifest and integrity table, and its definition."""
    entity = case_dir / HOST_ID / "dumped" / input_id / artifact_id
    entity.mkdir(parents=True)
    (entity / "carve.0.4.bin").write_bytes(b"MZ\x90\x00")
    (entity.parent / f"{artifact_id}.json").write_text("{}", encoding="utf-8")
    entries = scan_tree(entity)
    sha256 = _sha256_for_directory(entity)
    record_integrity_table(case_dir, HOST_ID, artifact_id, sha256, entries)
    manifest_path = case_dir / "case.yaml"
    manifest = load_case_manifest(manifest_path, base_dir=case_dir.parent)
    find_host(manifest, HOST_ID).artifacts.append(
        ArtifactEntry(
            artifact_id=artifact_id,
            type=ArtifactType.DERIVED_FILES,
            path=Path(HOST_ID) / "dumped" / input_id / artifact_id,
            sha256=sha256,
            registered_at=datetime.now(UTC),
            metadata={
                "path_base": PATH_BASE_CASE_ROOT,
                "derived_from": {"artifact_id": input_id, "operation_id": f"op-{artifact_id}", "tool": "carve.range", "args": {}},
            },
        )
    )
    find_host(manifest, HOST_ID).artifacts.sort(key=lambda item: item.artifact_id)
    save_case_manifest(manifest, manifest_path)


def _collection(tmp_path: Path, case_dir: Path) -> Path:
    root = tmp_path / "collected"
    root.mkdir()
    (root / "a.bin").write_bytes(b"MZ0123456789")
    manifest_path = case_dir / "case.yaml"
    manifest = load_case_manifest(manifest_path, base_dir=case_dir.parent)
    find_host(manifest, HOST_ID).artifacts.append(
        ArtifactEntry(
            artifact_id=COLLECTION_ID,
            type=ArtifactType.FILE_COLLECTION,
            path=root,
            sha256=_sha256_for_directory(root),
            registered_at=datetime.now(UTC),
        )
    )
    save_case_manifest(manifest, manifest_path)
    return root


def _chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    case_dir = _two_dumps(tmp_path, monkeypatch)
    _register(case_dir, artifact_id="derived_files-003", input_id="derived_files-001")
    _register(case_dir, artifact_id="derived_files-004", input_id="derived_files-003")
    _collection(tmp_path, case_dir)
    _register(case_dir, artifact_id="derived_files-005", input_id=COLLECTION_ID)
    assert _dumps(case_dir) == [f"derived_files-00{number}" for number in (1, 2, 3, 4, 5)]
    return case_dir


def _alive(case_dir: Path) -> list[str]:
    """The `derived_files` of `case.yaml` that keep all four places: entity, manifest, integrity table (and the definition)."""
    places = list((case_dir / HOST_ID / "dumped").glob("*/"))
    return [
        artifact_id
        for artifact_id in _dumps(case_dir)
        if integrity_table_path(case_dir, HOST_ID, artifact_id).exists()
        and any((place / artifact_id).is_dir() and (place / f"{artifact_id}.json").is_file() for place in places)
    ]


def _leftovers(case_dir: Path) -> list[str]:
    """Names under ``dumped/`` of the host: the inputs that still have a directory."""
    root = case_dir / HOST_ID / "dumped"
    return sorted(path.name for path in root.iterdir()) if root.is_dir() else []


def test_deleting_the_middle_of_a_chain_removes_what_it_was_the_input_of(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _chain(tmp_path, monkeypatch)

    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id="derived_files-003")) == 0

    assert _dumps(case_dir) == ["derived_files-001", "derived_files-002", "derived_files-005"]
    assert _alive(case_dir) == ["derived_files-001", "derived_files-002", "derived_files-005"]
    for gone in ("derived_files-003", "derived_files-004"):
        assert not integrity_table_path(case_dir, HOST_ID, gone).exists()
    assert not (case_dir / HOST_ID / "dumped" / "derived_files-003").exists()
    assert (case_dir / HOST_ID / "dumped" / "derived_files-001").is_dir()
    assert _leftovers(case_dir) == ["derived_files-001", COLLECTION_ID, ARTIFACT_ID]
    ((_, artifact, details),) = _delete_events(case_dir)
    assert artifact == "derived_files-003"
    assert details == {"irreproducible_artifact_ids": ["derived_files-004"]}


def test_replacing_an_artifact_in_a_chain_removes_everything_downstream_and_its_own_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _chain(tmp_path, monkeypatch)
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "x.bin").write_bytes(b"new")

    assert main(_argv("replace-artifact", tmp_path, "--path", str(replacement), "--confirm", artifact_id="derived_files-001")) == 0

    assert _dumps(case_dir) == ["derived_files-001", "derived_files-002", "derived_files-005"]
    assert not (case_dir / HOST_ID / "dumped" / ARTIFACT_ID / "derived_files-001").exists()
    assert not (case_dir / HOST_ID / "dumped" / "derived_files-001").exists()
    assert not (case_dir / HOST_ID / "dumped" / "derived_files-003").exists()
    for gone in ("derived_files-003", "derived_files-004"):
        assert not integrity_table_path(case_dir, HOST_ID, gone).exists()
    assert _delete_events(case_dir) == []


def test_deleting_the_memory_dir_removes_every_derived_files_below_it_but_not_the_collections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_dir = _chain(tmp_path, monkeypatch)

    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id=ARTIFACT_ID)) == 0

    assert _dumps(case_dir) == ["derived_files-005"]
    assert _leftovers(case_dir) == [COLLECTION_ID]
    ((_, artifact, details),) = _delete_events(case_dir)
    assert artifact == ARTIFACT_ID
    assert details == {"irreproducible_artifact_ids": ["derived_files-001", "derived_files-002", "derived_files-003", "derived_files-004"]}


@pytest.mark.parametrize("command", ["delete-artifact", "replace-artifact"])
def test_a_file_collection_takes_its_derived_files_with_it_and_the_dry_run_lists_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    case_dir = _chain(tmp_path, monkeypatch)
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "x.bin").write_bytes(b"new")
    extra = ["--path", str(replacement)] if command == "replace-artifact" else []
    before = (case_dir / "case.yaml").read_bytes()
    capsys.readouterr()

    assert main(_argv(command, tmp_path, "--dry-run", *extra, artifact_id=COLLECTION_ID)) == 0

    assert json.loads(capsys.readouterr().out)["impact"]["irreproducible_artifact_ids"] == ["derived_files-005"]
    assert (case_dir / "case.yaml").read_bytes() == before
    assert (case_dir / HOST_ID / "dumped" / COLLECTION_ID / "derived_files-005").is_dir()

    assert main(_argv(command, tmp_path, "--confirm", *extra, artifact_id=COLLECTION_ID)) == 0

    assert _dumps(case_dir) == ["derived_files-001", "derived_files-002", "derived_files-003", "derived_files-004"]
    assert _leftovers(case_dir) == ["derived_files-001", "derived_files-003", ARTIFACT_ID]
    assert not integrity_table_path(case_dir, HOST_ID, "derived_files-005").exists()


@pytest.mark.parametrize("target", ["derived_files-001", ARTIFACT_ID])
def test_an_active_job_downstream_refuses_the_removal_and_a_finished_one_goes_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    case_dir = _chain(tmp_path, monkeypatch)
    _file_job(case_dir, "op-active", "derived_files-004", host_id=HOST_ID, finished=False, path="carve.0.4.bin")
    _file_job(case_dir, "op-done", "derived_files-003", host_id=HOST_ID, finished=True, path="carve.0.4.bin")
    before = (case_dir / "case.yaml").read_bytes()

    for flags in (["--dry-run"], ["--confirm"]):
        assert main(_argv("delete-artifact", tmp_path, *flags, artifact_id=target)) == 1
    assert (case_dir / "case.yaml").read_bytes() == before
    assert _alive(case_dir) == _dumps(case_dir)
    assert job_dir(case_dir, "op-done").exists()
    assert job_dir(case_dir, "op-active").exists()

    with accept_lock(case_dir):
        now = datetime.now(UTC)
        update_job(case_dir, "op-active", started_at=now, finished_at=now, result_count=0, truncated=False)
    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id=target)) == 0
    assert not job_dir(case_dir, "op-done").exists()


def _promote(case_dir: Path, *, input_id: str, source_sha256: str, operation_id: str) -> str:
    """Promote a one-file output of ``operation_id`` as a derivation of ``input_id``."""
    job_directory = job_dir(case_dir, operation_id)
    files = job_directory / "files"
    files.mkdir(parents=True)
    (files / "carve.0.2.bin").write_bytes(b"MZ")
    manifest_file = job_directory / "dump_manifest.json"
    manifest_file.write_text("{}", encoding="utf-8")
    promotion = promote_dump(
        case_dir,
        host_id=HOST_ID,
        input_id=input_id,
        operation_id=operation_id,
        source_sha256=source_sha256,
        tool="carve.range",
        args={},
        basis=[],
        files_dir=files,
        manifest_file=manifest_file,
        measured=measure_output(files),
    )
    return promotion.artifact_id


def _input_sha256(case_dir: Path, artifact_id: str) -> str:
    host = find_host(load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent), HOST_ID)
    return next(artifact.sha256 for artifact in host.artifacts if artifact.artifact_id == artifact_id)


@pytest.mark.parametrize("input_id", ["derived_files-001", COLLECTION_ID])
def test_a_promotion_registers_under_the_input_whatever_its_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, input_id: str) -> None:
    """CRV-005: ``dumped/<input_id>/<artifact_id>/``, and the definition names the input in ``derived_from``."""
    case_dir = _chain(tmp_path, monkeypatch)
    (job_dir(case_dir, "op-new")).mkdir(parents=True)

    artifact_id = _promote(case_dir, input_id=input_id, source_sha256=_input_sha256(case_dir, input_id), operation_id="op-new")

    assert artifact_id == "derived_files-006"
    assert (case_dir / HOST_ID / "dumped" / input_id / artifact_id / "carve.0.2.bin").is_file()
    assert (case_dir / HOST_ID / "dumped" / input_id / f"{artifact_id}.json").is_file()
    assert integrity_table_path(case_dir, HOST_ID, artifact_id).exists()
    host = find_host(load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent), HOST_ID)
    entry = next(artifact for artifact in host.artifacts if artifact.artifact_id == artifact_id)
    assert entry.path == Path(HOST_ID) / "dumped" / input_id / artifact_id
    assert entry.metadata["derived_from"]["artifact_id"] == input_id


def test_a_promotion_whose_input_changed_or_went_registers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Step 3 for an input of every type: a different ``sha256``, or no such artifact."""
    case_dir = _chain(tmp_path, monkeypatch)
    before = (case_dir / "case.yaml").read_bytes()

    for operation_id, input_id, sha256 in (("op-a", "derived_files-001", "0" * 64), ("op-b", "file_collection-009", "0" * 64)):
        job_dir(case_dir, operation_id).mkdir(parents=True)
        with pytest.raises(RuntimeError, match="E_STATE_CONFLICT_RUNNING"):
            _promote(case_dir, input_id=input_id, source_sha256=sha256, operation_id=operation_id)

    assert (case_dir / "case.yaml").read_bytes() == before
    assert not (case_dir / HOST_ID / "dumped" / "derived_files-001" / "derived_files-006").exists()


@pytest.mark.parametrize("command", ["delete-artifact", "replace-artifact"])
def test_a_promotion_that_lands_while_the_scope_is_being_resolved_goes_down_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """A job that finishes between the read of ``case.yaml`` and the sweep of its jobs adds a child the first read missed."""
    case_dir = _chain(tmp_path, monkeypatch)
    target = "derived_files-003"
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "x.bin").write_bytes(b"new")
    extra = ["--path", str(replacement)] if command == "replace-artifact" else []
    real_resolve = _RemovalScope.resolve.__func__  # type: ignore[attr-defined]
    resolves: list[str] = []

    def resolve_then_promote(cls: type[_RemovalScope], *, case_dir: Path, host: HostEntry, artifact: ArtifactEntry) -> _RemovalScope:
        scope = real_resolve(cls, case_dir=case_dir, host=host, artifact=artifact)
        resolves.append("read")
        if len(resolves) == 1:
            job_dir(case_dir, "op-late").mkdir(parents=True)
            _promote(case_dir, input_id=target, source_sha256=_input_sha256(case_dir, target), operation_id="op-late")
        return scope

    monkeypatch.setattr(_RemovalScope, "resolve", classmethod(resolve_then_promote))

    assert main(_argv(command, tmp_path, "--confirm", *extra, artifact_id=target)) == 0

    assert "derived_files-006" not in _dumps(case_dir)
    assert "derived_files-004" not in _dumps(case_dir)
    assert not integrity_table_path(case_dir, HOST_ID, "derived_files-006").exists()
    assert not (case_dir / HOST_ID / "dumped" / target).exists()
    assert _alive(case_dir) == ["derived_files-001", "derived_files-002", "derived_files-005"]
