# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A whole read that matched refreshes the per-file record the MCP paths reuse from, and nothing else does (ADR-0253)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import case, file_stamp, integrity
from atoami.core.case import ArtifactEntry, verify_artifact_integrity
from atoami.core.file_stamp import utc_text
from atoami.core.integrity import integrity_table_path, scan_tree, tree_sha256
from atoami.mcp import evidence_target, search_strings
from atoami.mcp.errors import ToolFailure
from atoami.mcp.search_strings import FileVerifier  # noqa: PLC2701 -- the verifier is the thing under test
from atoami.vocabulary import ArtifactType
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, evidence_case
from tests.mcp_harness import make_context, write_case

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a reusable verification exists only on Linux")

LARGE = 4096
FILES = {"image.mem": b"I" * (LARGE * 2), "notes.txt": b"n" * 50}


@pytest.fixture(autouse=True)
def small_threshold_and_local_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_stamp, "REUSE_MIN_BYTES", LARGE)
    monkeypatch.setattr(file_stamp, "storage_of", lambda _path, _mounts=None: "ext4")


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    counted: Counter[str] = Counter()
    real = integrity.sha256_of_file

    def spy(path: Path, check: object = None) -> str:
        counted[path.name] += 1
        return real(path, check)  # type: ignore[arg-type]

    for module in (integrity, evidence_target, case, search_strings):
        monkeypatch.setattr(module, "sha256_of_file", spy)
    return counted


def _table(case_dir: Path, artifact_id: str) -> dict[str, Any]:
    return json.loads(integrity_table_path(case_dir, HOST_ID, artifact_id).read_text(encoding="utf-8"))


def _age_every_record(case_dir: Path, artifact_id: str, hours: int = 25) -> None:
    path = integrity_table_path(case_dir, HOST_ID, artifact_id)
    table = _table(case_dir, artifact_id)
    for entry in table["entries"]:
        if "verified" in entry:
            entry["verified"]["at"] = utc_text(datetime.now(UTC) - timedelta(hours=hours))
    path.write_text(json.dumps(table), encoding="utf-8")


def _verified_at(case_dir: Path, artifact_id: str, name: str) -> str | None:
    entry = next(e for e in _table(case_dir, artifact_id)["entries"] if e["path"] == name)
    return entry.get("verified", {}).get("at")


def _directory_case(tmp_path: Path) -> tuple[evidence_target.EvidenceTarget, Path, Path]:
    context, case_dir, root = evidence_case(tmp_path, FILES, artifact_type="memory_dir", artifact_id="memory_dir-001")
    entries = scan_tree(root)
    artifact = ArtifactEntry(
        artifact_id="memory_dir-001", type=ArtifactType.MEMORY_DIR, path=root, sha256=tree_sha256(entries), registered_at=datetime.now(UTC)
    )
    verify_artifact_integrity(artifact, case_dir, HOST_ID)
    return evidence_target.open_target(context, case_id=CASE_ID, host_id=HOST_ID, artifact_id="memory_dir-001"), case_dir, root


def _single_file_case(tmp_path: Path) -> tuple[evidence_target.EvidenceTarget, Path, Path]:
    hive = tmp_path / "evidence" / "SYSTEM"
    hive.parent.mkdir(parents=True)
    hive.write_bytes(b"H" * (LARGE * 2))
    cases = tmp_path / "cases"
    case_dir = write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("registry_hive-001", "registry_hive", hive)]}],
    )
    artifact = ArtifactEntry(
        artifact_id="registry_hive-001",
        type=ArtifactType.REGISTRY_HIVE,
        path=hive,
        sha256=hashlib.sha256(hive.read_bytes()).hexdigest(),
        registered_at=datetime.now(UTC),
    )
    verify_artifact_integrity(artifact, case_dir, HOST_ID)
    return evidence_target.open_target(make_context(cases), case_id=CASE_ID, host_id=HOST_ID, artifact_id="registry_hive-001"), case_dir, hive


# --- refresh ----------------------------------------------------------------------------------------------------------------


def test_an_expired_record_is_refreshed_by_the_read_that_recomputed_it_and_the_next_read_reuses_it(tmp_path: Path, reads: Counter[str]) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    reads.clear()

    evidence_target.verify_files(target, [root / "image.mem"])
    assert reads["image.mem"] == 1
    refreshed = _verified_at(case_dir, "memory_dir-001", "image.mem")
    assert refreshed is not None
    assert datetime.fromisoformat(refreshed) > datetime.now(UTC) - timedelta(minutes=1)

    reads.clear()
    evidence_target.verify_files(target, [root / "image.mem"])
    assert reads["image.mem"] == 0  # the refreshed record is reused


def test_a_changed_attribute_that_still_matches_the_hash_is_refreshed_with_the_new_stamp(tmp_path: Path, reads: Counter[str]) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    stat = (root / "image.mem").stat()
    os.utime(root / "image.mem", ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))  # same bytes, other mtime (and ctime)
    reads.clear()

    evidence_target.verify_files(target, [root / "image.mem"])
    assert reads["image.mem"] == 1
    recorded = next(e for e in _table(case_dir, "memory_dir-001")["entries"] if e["path"] == "image.mem")["verified"]
    assert recorded["mtime_ns"] == (root / "image.mem").stat().st_mtime_ns
    reads.clear()
    evidence_target.verify_files(target, [root / "image.mem"])
    assert reads["image.mem"] == 0


def test_the_other_entries_and_the_fold_are_left_as_they_were(tmp_path: Path) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    before = _table(case_dir, "memory_dir-001")
    _age_every_record(case_dir, "memory_dir-001")

    evidence_target.verify_files(target, [root / "image.mem"])

    after = _table(case_dir, "memory_dir-001")
    assert after["artifact_sha256"] == before["artifact_sha256"]
    assert [(e["path"], e["kind"], e.get("sha256"), e.get("size")) for e in after["entries"]] == [
        (e["path"], e["kind"], e.get("sha256"), e.get("size")) for e in before["entries"]
    ]
    assert "verified" not in next(e for e in after["entries"] if e["path"] == "notes.txt")  # a small file is never given a record


def test_an_expired_stand_alone_file_is_refreshed_through_the_verify_files_path(tmp_path: Path, reads: Counter[str]) -> None:
    target, case_dir, hive = _single_file_case(tmp_path)
    _age_every_record(case_dir, "registry_hive-001")
    reads.clear()

    evidence_target.verify_files(target, [hive])
    assert reads["SYSTEM"] >= 1
    assert datetime.fromisoformat(_verified_at(case_dir, "registry_hive-001", "SYSTEM") or "") > datetime.now(UTC) - timedelta(minutes=1)
    reads.clear()
    evidence_target.verify_files(target, [hive])
    assert reads["SYSTEM"] == 0


def test_the_search_verifier_refreshes_what_it_read_whole(tmp_path: Path, reads: Counter[str]) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")

    class _Budget:
        def check(self) -> None:
            return None

    verifier = FileVerifier(target, _Budget())  # type: ignore[arg-type]
    reads.clear()
    assert verifier.check(root / "image.mem", "image.mem") == hashlib.sha256(FILES["image.mem"]).hexdigest()
    assert reads["image.mem"] == 1
    reads.clear()
    assert FileVerifier(target, _Budget()).check(root / "image.mem", "image.mem")  # type: ignore[arg-type]
    assert reads["image.mem"] == 0


# --- no refresh -------------------------------------------------------------------------------------------------------------


def test_a_mismatch_refreshes_nothing(tmp_path: Path) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    before = integrity_table_path(case_dir, HOST_ID, "memory_dir-001").read_bytes()
    (root / "image.mem").write_bytes(b"X" * (LARGE * 2))

    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [root / "image.mem"])

    assert caught.value.error_object.error_code == "E_INPUT_HASH_MISMATCH"
    assert integrity_table_path(case_dir, HOST_ID, "memory_dir-001").read_bytes() == before


def test_a_stand_alone_mismatch_refreshes_nothing(tmp_path: Path) -> None:
    target, case_dir, hive = _single_file_case(tmp_path)
    _age_every_record(case_dir, "registry_hive-001")
    before = integrity_table_path(case_dir, HOST_ID, "registry_hive-001").read_bytes()
    hive.write_bytes(b"X" * (LARGE * 2))

    with pytest.raises(ToolFailure):
        evidence_target.verify_files(target, [hive])

    assert integrity_table_path(case_dir, HOST_ID, "registry_hive-001").read_bytes() == before


def test_a_read_that_is_stopped_part_way_refreshes_nothing(tmp_path: Path) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    before = integrity_table_path(case_dir, HOST_ID, "memory_dir-001").read_bytes()

    class _Stopped(Exception):  # noqa: N818 -- stands for a caller's deadline
        pass

    calls = 0

    def stop_in_the_read() -> None:
        nonlocal calls
        calls += 1
        if calls > 2:  # past the listing, inside the file's chunks
            raise _Stopped

    with pytest.raises(_Stopped):
        evidence_target.verify_files(target, [root / "image.mem"], check=stop_in_the_read)

    assert integrity_table_path(case_dir, HOST_ID, "memory_dir-001").read_bytes() == before


def test_a_file_that_changed_under_the_read_is_not_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    before = integrity_table_path(case_dir, HOST_ID, "memory_dir-001").read_bytes()
    real = evidence_target.sha256_of_file

    def touching(path: Path, check: object = None) -> str:
        digest = real(path, check)  # type: ignore[arg-type]
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 7_000_000_000))  # the attributes move while it is read
        return digest

    monkeypatch.setattr(evidence_target, "sha256_of_file", touching)

    evidence_target.verify_files(target, [root / "image.mem"])

    assert integrity_table_path(case_dir, HOST_ID, "memory_dir-001").read_bytes() == before


def test_no_table_is_made_and_a_deleted_artifacts_table_is_not_given_back(tmp_path: Path) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    integrity_table_path(case_dir, HOST_ID, "memory_dir-001").unlink()

    evidence_target.verify_files(target, [root / "image.mem"])  # no trusted table: the whole artifact is read, as before

    assert not integrity_table_path(case_dir, HOST_ID, "memory_dir-001").exists()


def test_a_table_that_no_longer_folds_to_the_recorded_hash_is_not_refreshed(tmp_path: Path) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    path = integrity_table_path(case_dir, HOST_ID, "memory_dir-001")
    table = _table(case_dir, "memory_dir-001")
    table["artifact_sha256"] = "0" * 64
    path.write_text(json.dumps(table), encoding="utf-8")
    before = path.read_bytes()

    integrity.refresh_verification(
        case_dir,
        HOST_ID,
        "memory_dir-001",
        recorded_sha256=target.expected_sha256,
        key="image.mem",
        path=root / "image.mem",
        before=file_stamp.stamp_of(root / "image.mem"),
        actual=hashlib.sha256(FILES["image.mem"]).hexdigest(),
        still_registered=lambda: True,
    )

    assert path.read_bytes() == before


# --- a refresh is one step with the table's other mutations ---------------------------------------------------------------


def _refresh_with(case_dir: Path, target: evidence_target.EvidenceTarget, root: Path) -> bool:
    return integrity.refresh_verification(
        case_dir,
        HOST_ID,
        "memory_dir-001",
        recorded_sha256=target.expected_sha256,
        key="image.mem",
        path=root / "image.mem",
        before=file_stamp.stamp_of(root / "image.mem"),
        actual=hashlib.sha256(FILES["image.mem"]).hexdigest(),
        still_registered=lambda: evidence_target.registration_unchanged(target),
    )


def _mutating_during_a_refresh(monkeypatch: pytest.MonkeyPatch, mutate: Any) -> list[threading.Thread]:  # noqa: ANN401 -- a callable standing for one table operation
    """Start ``mutate`` in another thread right after the refresh loaded the table; it must wait for the refresh, not run inside its window."""
    real = integrity.load_trusted_table
    threads: list[threading.Thread] = []

    def loading(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards the loader's own signature
        loaded = real(*args, **kwargs)
        if not threads:
            thread = threading.Thread(target=mutate)
            thread.start()
            threads.append(thread)
            time.sleep(0.3)  # a mutation that is not serialized would finish in this time, between the load and the replace
        return loaded

    monkeypatch.setattr(integrity, "load_trusted_table", loading)
    return threads


def test_a_table_deleted_while_a_refresh_holds_it_is_not_given_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    threads = _mutating_during_a_refresh(monkeypatch, lambda: integrity.delete_integrity_table(case_dir, HOST_ID, "memory_dir-001"))

    assert _refresh_with(case_dir, target, root)
    threads[0].join(timeout=10)

    assert not integrity_table_path(case_dir, HOST_ID, "memory_dir-001").exists()


def test_an_invalidation_that_arrives_during_a_refresh_survives_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    threads = _mutating_during_a_refresh(monkeypatch, lambda: integrity.drop_verifications(case_dir, HOST_ID, "memory_dir-001"))

    assert _refresh_with(case_dir, target, root)
    threads[0].join(timeout=10)

    assert all("verified" not in entry for entry in _table(case_dir, "memory_dir-001")["entries"])


def test_a_new_registrations_table_is_not_replaced_by_the_old_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    replacement = [integrity.TreeEntry("other.bin", "file", "a" * 64, 1)]
    new_hash = integrity.tree_sha256(replacement)
    threads = _mutating_during_a_refresh(
        monkeypatch, lambda: integrity.write_integrity_table(case_dir, HOST_ID, "memory_dir-001", new_hash, replacement)
    )

    assert _refresh_with(case_dir, target, root)
    threads[0].join(timeout=10)

    assert _table(case_dir, "memory_dir-001")["artifact_sha256"] == new_hash


def test_a_refresh_does_not_recreate_a_removed_host_directory(tmp_path: Path) -> None:
    import shutil  # noqa: PLC0415 -- only this test removes a directory

    target, case_dir, root = _directory_case(tmp_path)
    shutil.rmtree(integrity_table_path(case_dir, HOST_ID, "memory_dir-001").parent)

    assert not _refresh_with(case_dir, target, root)
    assert not integrity_table_path(case_dir, HOST_ID, "memory_dir-001").parent.exists()


def test_a_refresh_does_not_recreate_a_removed_integrity_directory(tmp_path: Path) -> None:
    import shutil  # noqa: PLC0415 -- only this test removes a directory

    target, case_dir, root = _directory_case(tmp_path)
    shutil.rmtree(case_dir / "integrity")

    assert not _refresh_with(case_dir, target, root)
    assert not (case_dir / "integrity").exists()


def _lock(case_dir: Path) -> Path:
    return case_dir / "integrity" / ".tables.lock"


def test_there_is_one_lock_file_per_case_and_no_operation_unlinks_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    lock = _lock(case_dir)
    inode = lock.stat().st_ino
    unlinked: list[str] = []
    real_unlink = type(lock).unlink

    def watching(self: Path, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 -- forwards unlink's own signature
        unlinked.append(self.name)
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(type(lock), "unlink", watching)

    assert _refresh_with(case_dir, target, root)
    integrity.drop_verifications(case_dir, HOST_ID, "memory_dir-001")
    integrity.delete_integrity_table(case_dir, HOST_ID, "memory_dir-001")
    entries = scan_tree(root)
    integrity.write_integrity_table(case_dir, HOST_ID, "memory_dir-001", tree_sha256(entries), entries)  # registered again, same digest
    integrity.delete_host_integrity_tables(case_dir, HOST_ID)

    assert ".tables.lock" not in unlinked  # nothing removes a lock file while it is held (Windows cannot), or ever
    assert lock.stat().st_ino == inode  # so every process that opens it opens the same file
    assert not list((case_dir / "integrity").glob("*/*.lock"))  # and there is no lock beside a table


def test_a_host_deleted_while_a_refresh_holds_the_lock_does_not_get_its_table_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    threads = _mutating_during_a_refresh(monkeypatch, lambda: integrity.delete_host_integrity_tables(case_dir, HOST_ID))

    assert _refresh_with(case_dir, target, root)
    threads[0].join(timeout=10)

    assert not integrity_table_path(case_dir, HOST_ID, "memory_dir-001").exists()


def test_a_refresh_does_not_wait_for_the_lock_another_holds(tmp_path: Path) -> None:
    from atoami.runners import file_lock  # noqa: PLC0415 -- only this test takes the lock itself

    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    path = integrity_table_path(case_dir, HOST_ID, "memory_dir-001")
    before = path.read_bytes()

    with file_lock.exclusive(_lock(case_dir)):
        started = time.monotonic()
        assert not _refresh_with(case_dir, target, root)
        measured = evidence_target.verify_files(target, [root / "image.mem"])  # the read itself is not held up either
        assert time.monotonic() - started < 5
    assert measured[root / "image.mem"] == hashlib.sha256(FILES["image.mem"]).hexdigest()
    assert path.read_bytes() == before


def test_a_refresh_writes_nothing_when_the_artifact_is_no_longer_registered_with_that_hash(tmp_path: Path) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    path = integrity_table_path(case_dir, HOST_ID, "memory_dir-001")
    before = path.read_bytes()
    elsewhere = integrity.refresh_verification(
        case_dir,
        HOST_ID,
        "memory_dir-001",
        recorded_sha256=target.expected_sha256,
        key="image.mem",
        path=root / "image.mem",
        before=file_stamp.stamp_of(root / "image.mem"),
        actual=hashlib.sha256(FILES["image.mem"]).hexdigest(),
        still_registered=lambda: False,  # case.yaml, read again under the lock, no longer says so
    )

    assert not elsewhere
    assert path.read_bytes() == before


def test_the_registration_check_reads_case_yaml_again(tmp_path: Path) -> None:
    import yaml  # noqa: PLC0415 -- only this test edits case.yaml

    target, case_dir, _root = _directory_case(tmp_path)
    assert evidence_target.registration_unchanged(target)

    manifest = case_dir / "case.yaml"
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    document["hosts"][0]["artifacts"][0]["sha256"] = "0" * 64  # the artifact was registered again under another hash
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")
    assert not evidence_target.registration_unchanged(target)

    document["hosts"][0]["artifacts"] = []  # or deleted
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")
    assert not evidence_target.registration_unchanged(target)


def test_a_lock_file_that_is_a_link_is_not_used(tmp_path: Path) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    path = integrity_table_path(case_dir, HOST_ID, "memory_dir-001")
    lock = _lock(case_dir)
    outside = tmp_path / "outside.lock"
    lock.unlink()
    lock.symlink_to(outside)
    before = path.read_bytes()

    assert not _refresh_with(case_dir, target, root)
    integrity.write_integrity_table(case_dir, HOST_ID, "memory_dir-001", target.expected_sha256, scan_tree(root))

    assert path.read_bytes() == before
    assert not outside.exists()


def test_a_refresh_preempted_before_it_takes_the_lock_does_not_publish_into_a_case_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl  # noqa: PLC0415 -- the lock is flock; the test stands in the gap between the open and the lock
    import shutil  # noqa: PLC0415 -- only this test deletes the integrity directory

    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    path = integrity_table_path(case_dir, HOST_ID, "memory_dir-001")
    real_flock = fcntl.flock
    state: dict[str, bytes] = {}

    def preempted(descriptor: int, operation: int) -> None:
        if "new_table" not in state:
            state["new_table"] = b""
            shutil.rmtree(case_dir / "integrity")  # delete-case, then create-case and the same evidence registered again
            entries = scan_tree(root)
            integrity.write_integrity_table(case_dir, HOST_ID, "memory_dir-001", tree_sha256(entries), entries)
            state["new_table"] = path.read_bytes()
        real_flock(descriptor, operation)

    monkeypatch.setattr(fcntl, "flock", preempted)

    assert not _refresh_with(case_dir, target, root)  # the lock it got is the old case's, so nothing is held

    assert path.read_bytes() == state["new_table"]


def test_the_registration_check_is_bound_to_the_case_lifetime(tmp_path: Path) -> None:
    import yaml  # noqa: PLC0415 -- only this test edits case.yaml

    _target, case_dir, _root = _directory_case(tmp_path)
    manifest = case_dir / "case.yaml"
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    document["creation_operation_id"] = "op-1"
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")
    context_target = evidence_target.open_target(make_context(case_dir.parent), case_id=CASE_ID, host_id=HOST_ID, artifact_id="memory_dir-001")
    assert context_target.case_identity == "op-1"
    assert evidence_target.registration_unchanged(context_target)

    document["creation_operation_id"] = "op-2"  # deleted and created again under the same id, the same evidence registered again
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")

    assert not evidence_target.registration_unchanged(context_target)


def test_a_registration_that_cannot_be_read_skips_the_refresh_and_keeps_the_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    path = integrity_table_path(case_dir, HOST_ID, "memory_dir-001")
    before = path.read_bytes()

    def unreadable(*_args: object, **_kwargs: object) -> None:
        raise ToolFailure(error_code="E_INTERNAL", message="case.yaml cannot be read now")

    monkeypatch.setattr(evidence_target, "_read_mapping", unreadable)

    measured = evidence_target.verify_files(target, [root / "image.mem"])  # the evidence verification still succeeds

    assert measured[root / "image.mem"] == hashlib.sha256(FILES["image.mem"]).hexdigest()
    assert path.read_bytes() == before


def test_a_malformed_registration_shape_skips_only_the_refresh(tmp_path: Path) -> None:
    import yaml  # noqa: PLC0415 -- only this test edits case.yaml

    target, case_dir, root = _directory_case(tmp_path)
    manifest = case_dir / "case.yaml"
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    for broken in (
        {"hosts": 1},
        {"hosts": [{"host_id": HOST_ID, "artifacts": 7}]},
        {"hosts": [{"host_id": HOST_ID, "artifacts": "x"}]},
        {"hosts": "x"},
    ):
        manifest.write_text(yaml.safe_dump({**document, **broken}), encoding="utf-8")
        assert not evidence_target.registration_unchanged(target)

    measured = evidence_target.verify_files(target, [root / "image.mem"])  # the verification itself does not read the registration again

    assert measured[root / "image.mem"] == hashlib.sha256(FILES["image.mem"]).hexdigest()


def test_the_withdrawal_of_a_case_waits_for_a_refresh_that_is_writing(tmp_path: Path) -> None:
    target, case_dir, root = _directory_case(tmp_path)
    _age_every_record(case_dir, "memory_dir-001")
    withdrawn = tmp_path / "cases" / "withdrawn"
    withdrawal: list[threading.Thread] = []

    def still_registered() -> bool:
        # The recheck has passed and the refresh is about to publish; delete-case's withdrawal arrives now.
        def withdraw() -> None:
            with integrity.hold_integrity_lock(case_dir):
                case_dir.rename(withdrawn)

        thread = threading.Thread(target=withdraw)
        thread.start()
        withdrawal.append(thread)
        time.sleep(0.3)  # a withdrawal that did not wait for the lock would have renamed the directory in this time
        return True

    refreshed = integrity.refresh_verification(
        case_dir,
        HOST_ID,
        "memory_dir-001",
        recorded_sha256=target.expected_sha256,
        key="image.mem",
        path=root / "image.mem",
        before=file_stamp.stamp_of(root / "image.mem"),
        actual=hashlib.sha256(FILES["image.mem"]).hexdigest(),
        still_registered=still_registered,
    )
    withdrawal[0].join(timeout=10)

    assert refreshed  # the write reached the case's own directory
    assert withdrawn.is_dir()
    assert not case_dir.exists()
    table = json.loads((withdrawn / "integrity" / HOST_ID / "memory_dir-001.json").read_text(encoding="utf-8"))
    assert datetime.fromisoformat(next(e["verified"]["at"] for e in table["entries"] if e["path"] == "image.mem")) > datetime.now(UTC) - timedelta(
        minutes=1
    )


def test_delete_case_withdraws_the_directory_under_the_integrity_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.cli import case_commands, main  # noqa: PLC0415 -- only this test runs delete-case

    _target, case_dir, _root = _directory_case(tmp_path)
    held: list[bool] = []
    real = case_commands.hold_integrity_lock

    @contextlib.contextmanager
    def watching(directory: Path) -> Iterator[None]:
        with real(directory):
            held.append(True)
            yield

    monkeypatch.setattr(case_commands, "hold_integrity_lock", watching)

    assert main(["delete-case", "--case-id", CASE_ID, "--cases-dir", str(case_dir.parent), "--confirm"]) == 0

    assert held == [True]
    assert not case_dir.exists()
