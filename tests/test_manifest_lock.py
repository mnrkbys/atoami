# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MLK-001..004: every writer of ``case.yaml`` reads it again under the manifest lock (docs/design/14 MLK, ADR-0092)."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.atomic_io import read_text_with_retry
from atoami.cli import main
from atoami.core import case as case_module
from atoami.core import manifest_lock as manifest_lock_module
from atoami.core import run_lock as run_lock_module
from atoami.core.case import ArtifactEntry, commit_case_manifest, load_case_manifest, save_case_manifest
from atoami.vocabulary import ArtifactType
from tests.synthetic_image import build_disk_image
from tests.test_extract_command import CASE_ID, HOST_ID, _extract_argv, _prepare_case

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

INJECTED_ID = "file_collection-099"


def _manifest_path(cases_dir: Path) -> Path:
    return cases_dir / CASE_ID / "case.yaml"


def _artifact_ids(cases_dir: Path) -> list[str]:
    manifest = load_case_manifest(_manifest_path(cases_dir), base_dir=cases_dir)
    return [artifact.artifact_id for host in manifest.hosts for artifact in host.artifacts]


def _write_other_writers_change(cases_dir: Path) -> None:
    """What the promotion of a dump does to case.yaml: append one artifact, without ``run.lock``."""
    path = _manifest_path(cases_dir)
    injected = cases_dir.parent / "injected"
    injected.mkdir(exist_ok=True)
    manifest = load_case_manifest(path, base_dir=cases_dir)
    host = next(host for host in manifest.hosts if host.host_id == HOST_ID)
    host.artifacts.append(
        ArtifactEntry(
            artifact_id=INJECTED_ID,
            type=ArtifactType.FILE_COLLECTION,
            path=injected,
            sha256="0" * 64,
            registered_at=datetime.now(UTC),
            metadata={},
        ),
    )
    save_case_manifest(manifest, path)


def _remove_artifact(cases_dir: Path, artifact_id: str) -> None:
    path = _manifest_path(cases_dir)
    manifest = load_case_manifest(path, base_dir=cases_dir)
    manifest.hosts[0].artifacts = [artifact for artifact in manifest.hosts[0].artifacts if artifact.artifact_id != artifact_id]
    save_case_manifest(manifest, path)


def _act_just_before_the_lock(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    """Run ``action`` once in the window between a writer's first read of case.yaml and its taking the manifest lock."""
    real = manifest_lock_module.manifest_lock
    acted: list[bool] = []

    @contextmanager
    def lock_after_action(case_dir: Path) -> Iterator[None]:
        if not acted:
            acted.append(True)
            action()
        with real(case_dir):
            yield

    monkeypatch.setattr(case_module, "manifest_lock", lock_after_action)


def _evidence_dir(tmp_path: Path, name: str) -> Path:
    path = tmp_path / "evidence" / name
    path.mkdir(parents=True)
    (path / "Security.evtx").write_bytes(name.encode())
    return path


def _prepared_case_with_evtx(tmp_path: Path) -> tuple[Path, Path]:
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
    evtx = _evidence_dir(tmp_path, "evtx-a")
    argv = ["add-artifact", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--type", "evtx_dir"]
    assert main([*argv, "--path", str(evtx)]) == 0
    return cases_dir, evtx


def _base(cases_dir: Path) -> list[str]:
    return ["--case-id", CASE_ID, "--cases-dir", str(cases_dir)]


class TestAReadAgainManifestKeepsAnotherWritersChange:
    """MLK-001: the change made between the first read and the lock is still there afterwards."""

    def test_add_artifact(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        second = _evidence_dir(tmp_path, "evtx-b")
        _act_just_before_the_lock(monkeypatch, lambda: _write_other_writers_change(cases_dir))

        argv = ["add-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--type", "evtx_dir", "--path", str(second)]
        assert main(argv) == 0

        assert INJECTED_ID in _artifact_ids(cases_dir)
        assert "evtx_dir-002" in _artifact_ids(cases_dir)

    def test_delete_artifact(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        _act_just_before_the_lock(monkeypatch, lambda: _write_other_writers_change(cases_dir))

        assert main(["delete-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--artifact-id", "evtx_dir-001", "--confirm"]) == 0

        assert _artifact_ids(cases_dir) == [INJECTED_ID]

    def test_replace_artifact(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        replacement = _evidence_dir(tmp_path, "evtx-c")
        _act_just_before_the_lock(monkeypatch, lambda: _write_other_writers_change(cases_dir))

        argv = ["replace-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--artifact-id", "evtx_dir-001", "--path", str(replacement), "--confirm"]
        assert main(argv) == 0

        manifest = load_case_manifest(_manifest_path(cases_dir), base_dir=cases_dir)
        by_id = {artifact.artifact_id: artifact for artifact in manifest.hosts[0].artifacts}
        assert INJECTED_ID in by_id
        assert by_id["evtx_dir-001"].path == replacement

    def test_add_host(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        _act_just_before_the_lock(monkeypatch, lambda: _write_other_writers_change(cases_dir))

        assert main(["add-host", *_base(cases_dir), "--host-id", "host-2", "--os", "windows"]) == 0

        manifest = load_case_manifest(_manifest_path(cases_dir), base_dir=cases_dir)
        assert [host.host_id for host in manifest.hosts] == ["host-2", HOST_ID]
        assert INJECTED_ID in _artifact_ids(cases_dir)

    def test_delete_host(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        assert main(["add-host", *_base(cases_dir), "--host-id", "host-2", "--os", "windows"]) == 0
        _act_just_before_the_lock(monkeypatch, lambda: _write_other_writers_change(cases_dir))

        assert main(["delete-host", *_base(cases_dir), "--host-id", "host-2", "--confirm"]) == 0

        manifest = load_case_manifest(_manifest_path(cases_dir), base_dir=cases_dir)
        assert [host.host_id for host in manifest.hosts] == [HOST_ID]
        assert INJECTED_ID in _artifact_ids(cases_dir)

    def test_extract_publication(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
        _act_just_before_the_lock(monkeypatch, lambda: _write_other_writers_change(cases_dir))

        assert main(_extract_argv(cases_dir)) == 0

        ids = _artifact_ids(cases_dir)
        assert INJECTED_ID in ids
        assert any(artifact_id.startswith("registry_dir-") for artifact_id in ids)


class TestAChangeTheReadAgainManifestCannotTake:
    """MLK-002: it fails with the operation's own error and leaves case.yaml as the other writer left it."""

    def test_delete_artifact_whose_target_is_gone(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        _act_just_before_the_lock(monkeypatch, lambda: _remove_artifact(cases_dir, "evtx_dir-001"))
        before_the_attempt = _manifest_path(cases_dir).read_bytes()

        with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
            main(["delete-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--artifact-id", "evtx_dir-001", "--confirm"])

        assert _artifact_ids(cases_dir) == []
        assert _manifest_path(cases_dir).read_bytes() != before_the_attempt  # the injected removal, nothing of ours

    def test_add_artifact_whose_id_was_taken(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        second = _evidence_dir(tmp_path, "evtx-b")
        _act_just_before_the_lock(monkeypatch, lambda: _write_other_writers_change(cases_dir))

        argv = ["add-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--type", "file_collection", "--artifact-id", INJECTED_ID]
        assert main([*argv, "--path", str(second)]) == 1

        assert "E_CASE_SCHEMA_INVALID: duplicate artifact_id" in capsys.readouterr().err

        assert _artifact_ids(cases_dir).count(INJECTED_ID) == 1


def test_readers_always_see_a_whole_case_yaml(tmp_path: Path) -> None:
    """MLK-003: a reader that takes no lock sees the file before or after a replacement, never half of one."""
    cases_dir, _ = _prepared_case_with_evtx(tmp_path)
    path = _manifest_path(cases_dir)
    stop = threading.Event()
    failures: list[BaseException] = []

    def keep_reading() -> None:
        while not stop.is_set():
            try:
                load_case_manifest(path, base_dir=cases_dir)
            except BaseException as exc:  # noqa: BLE001 -- every failure is what the test is looking for
                failures.append(exc)
                return

    reader = threading.Thread(target=keep_reading)
    reader.start()
    try:
        for _ in range(60):
            commit_case_manifest(path, lambda _fresh: None, base_dir=cases_dir)
    finally:
        stop.set()
        reader.join(timeout=30)

    assert failures == []


class TestLockOrder:
    """MLK-004: ``run.lock`` first, the manifest lock second and only around the final write."""

    def test_no_path_takes_run_lock_inside_the_manifest_lock(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        depth = 0
        real = manifest_lock_module.manifest_lock
        real_create = run_lock_module._create_lock_file  # noqa: SLF001 -- the one place every acquisition of run.lock goes through

        @contextmanager
        def counting(case_dir: Path) -> Iterator[None]:
            nonlocal depth
            with real(case_dir):
                depth += 1
                try:
                    yield
                finally:
                    depth -= 1

        def guarded(*args: object, **kwargs: object) -> None:
            assert depth == 0, "run.lock was taken while the manifest lock was held"
            real_create(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(case_module, "manifest_lock", counting)
        monkeypatch.setattr(run_lock_module, "_create_lock_file", guarded)

        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        second = _evidence_dir(tmp_path, "evtx-b")
        assert main(["add-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--type", "evtx_dir", "--path", str(second)]) == 0
        assert main(["delete-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--artifact-id", "evtx_dir-002", "--confirm"]) == 0
        assert main(["add-host", *_base(cases_dir), "--host-id", "host-2", "--os", "windows"]) == 0
        assert main(["delete-host", *_base(cases_dir), "--host-id", "host-2", "--confirm"]) == 0

    def test_a_writer_without_run_lock_and_one_with_it_both_finish(self, tmp_path: Path) -> None:
        cases_dir, _ = _prepared_case_with_evtx(tmp_path)
        case_dir = cases_dir / CASE_ID
        path = _manifest_path(cases_dir)
        errors: list[BaseException] = []

        def promote_like() -> None:
            try:
                for _ in range(20):
                    commit_case_manifest(path, lambda _fresh: None, base_dir=cases_dir)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        writer = threading.Thread(target=promote_like)
        with run_lock_module.case_run_lock(
            case_dir=case_dir, case_id=CASE_ID, operation="add-artifact", operation_id="op-1", actor_username="tester", write_hosts=[]
        ):
            writer.start()
            for _ in range(20):
                commit_case_manifest(path, lambda _fresh: None, base_dir=cases_dir)
            writer.join(timeout=60)

        assert not writer.is_alive()
        assert errors == []


class TestAnInputUnderTheDeletedHost:
    """The input of a deleted host may live under the host directory, which delete-host removes before it commits (4.5節)."""

    def _case_with_input_under(self, tmp_path: Path, relative: str) -> tuple[Path, Path]:
        cases_dir = tmp_path / "cases"
        assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
        assert main(["add-host", *_base(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
        evidence = cases_dir / CASE_ID / relative
        evidence.mkdir(parents=True)
        (evidence / "Security.evtx").write_bytes(b"evtx")
        argv = ["add-artifact", *_base(cases_dir), "--host-id", HOST_ID, "--type", "evtx_dir", "--path", str(evidence)]
        assert main(argv) == 0
        return cases_dir, evidence

    def test_delete_host(self, tmp_path: Path) -> None:
        cases_dir, evidence = self._case_with_input_under(tmp_path, f"{HOST_ID}/evidence")

        assert main(["delete-host", *_base(cases_dir), "--host-id", HOST_ID, "--confirm"]) == 0

        assert not evidence.exists()
        assert load_case_manifest(_manifest_path(cases_dir), base_dir=cases_dir).hosts == []


def test_a_read_refused_while_the_file_is_replaced_is_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows refuses the open while another process renames a new file over this one."""
    path = tmp_path / "case.yaml"
    path.write_text("x", encoding="utf-8")
    refusals = [PermissionError(13, "Permission denied")] * 2
    real = Path.read_text

    def refused_twice(self: Path, *args: Any, **kwargs: Any) -> str:  # noqa: ANN401 -- the signature of read_text
        if refusals:
            raise refusals.pop()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refused_twice)

    assert read_text_with_retry(path) == "x"
