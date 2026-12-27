# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The memory paths (ad-hoc jobs, evidence reads, string search) do not read a large file again while a verification still covers it (ADR-0249).

The reuse is per file: a directory artifact's listing and its table's fold are checked as before, and these paths write the table only to refresh a record
after a whole read that matched (ADR-0253; tests/test_verification_refresh.py).
"""

from __future__ import annotations

import hashlib
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from atoami.core import case, file_stamp, integrity
from atoami.core.case import ArtifactEntry, verify_artifact_integrity
from atoami.core.file_stamp import utc_text
from atoami.core.integrity import integrity_table_path, scan_tree, tree_sha256
from atoami.mcp import evidence_target
from atoami.mcp.errors import ToolFailure
from atoami.vocabulary import ArtifactType
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a reusable verification exists only on Linux")

LARGE = 4096
FILES = {"image.mem": b"I" * (LARGE * 2), "pagefile.sys": b"P" * (LARGE * 2), "notes.txt": b"n" * 50}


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

    monkeypatch.setattr(integrity, "sha256_of_file", spy)
    monkeypatch.setattr(evidence_target, "sha256_of_file", spy)
    monkeypatch.setattr(case, "sha256_of_file", spy)  # a stand-alone file's whole hash runs through the name core.case imported
    return counted


def _verified_case(tmp_path: Path) -> tuple[evidence_target.EvidenceTarget, Path, Path]:
    """A memory_dir case whose table was written by a verification (as ``run`` or ``verify-artifact`` leaves it)."""
    context, case_dir, root = evidence_case(tmp_path, FILES, artifact_type="memory_dir", artifact_id="memory_dir-001")
    entries = scan_tree(root)
    artifact = ArtifactEntry(
        artifact_id="memory_dir-001", type=ArtifactType.MEMORY_DIR, path=root, sha256=tree_sha256(entries), registered_at=datetime.now(UTC)
    )
    verify_artifact_integrity(artifact, case_dir, HOST_ID)
    target = evidence_target.open_target(context, case_id=CASE_ID, host_id=HOST_ID, artifact_id="memory_dir-001")
    return target, case_dir, root


def test_a_job_reads_a_large_file_that_a_verification_covers_without_hashing_it(tmp_path: Path, reads: Counter[str]) -> None:
    target, _case_dir, root = _verified_case(tmp_path)
    reads.clear()

    measured = evidence_target.verify_files(target, [root / "image.mem", root / "notes.txt"])

    assert measured == {
        root / "image.mem": hashlib.sha256(FILES["image.mem"]).hexdigest(),
        root / "notes.txt": hashlib.sha256(FILES["notes.txt"]).hexdigest(),
    }
    assert reads == Counter({"notes.txt": 1})  # the small file is read; the large one is not


def test_a_reuse_does_not_write_the_table(tmp_path: Path) -> None:
    target, case_dir, root = _verified_case(tmp_path)
    before = integrity_table_path(case_dir, HOST_ID, "memory_dir-001").read_bytes()

    evidence_target.verify_files(target, [root / "image.mem"])

    assert integrity_table_path(case_dir, HOST_ID, "memory_dir-001").read_bytes() == before


def test_a_rewritten_large_file_is_a_mismatch_that_names_it(tmp_path: Path) -> None:
    target, _case_dir, root = _verified_case(tmp_path)
    before = (root / "image.mem").stat()
    (root / "image.mem").write_bytes(b"X" * (LARGE * 2))
    import os  # noqa: PLC0415 -- only this test restores a time

    os.utime(root / "image.mem", ns=(before.st_atime_ns, before.st_mtime_ns))

    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [root / "image.mem"])

    assert caught.value.error_object.error_code == "E_INPUT_HASH_MISMATCH"
    assert caught.value.error_object.details["path"] == "image.mem"


def test_after_24_hours_the_job_reads_the_file_again(tmp_path: Path, reads: Counter[str]) -> None:
    import json  # noqa: PLC0415 -- only this test edits the table

    target, case_dir, root = _verified_case(tmp_path)
    path = integrity_table_path(case_dir, HOST_ID, "memory_dir-001")
    table = json.loads(path.read_text(encoding="utf-8"))
    for entry in table["entries"]:
        if "verified" in entry:
            entry["verified"]["at"] = utc_text(datetime.now(UTC) - timedelta(hours=25))
    path.write_text(json.dumps(table), encoding="utf-8")
    reads.clear()

    evidence_target.verify_files(target, [root / "image.mem"])

    assert reads == Counter({"image.mem": 1})


def test_a_file_added_to_the_directory_sends_the_job_back_to_the_whole_artifact(tmp_path: Path, reads: Counter[str]) -> None:
    target, _case_dir, root = _verified_case(tmp_path)
    (root / "added.txt").write_text("new")
    reads.clear()

    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [root / "image.mem"])

    assert caught.value.error_object.error_code == "E_INPUT_HASH_MISMATCH"
    assert reads["image.mem"] == 1  # the table no longer lists the directory, so the whole artifact is hashed, as before


# --- a stand-alone file, and the caller's deadline --------------------------------------------------------------------------


def _single_file_case(tmp_path: Path) -> tuple[evidence_target.EvidenceTarget, Path]:
    """A registry_hive artifact that is one large file, verified the way ``run`` or ``verify-artifact`` leaves it (a ``fold: file`` table)."""
    from tests.mcp_evidence_harness import artifact_entry  # noqa: PLC0415 -- only this helper builds a file artifact
    from tests.mcp_harness import make_context, write_case  # noqa: PLC0415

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
    target = evidence_target.open_target(make_context(cases), case_id=CASE_ID, host_id=HOST_ID, artifact_id="registry_hive-001")
    return target, hive


def test_a_stand_alone_file_that_a_verification_covers_is_not_hashed_by_a_job(tmp_path: Path, reads: Counter[str]) -> None:
    target, hive = _single_file_case(tmp_path)
    reads.clear()

    measured = evidence_target.verify_files(target, [hive])

    assert measured == {hive: hashlib.sha256(hive.read_bytes()).hexdigest()}
    assert reads == Counter()


def test_a_rewritten_stand_alone_file_is_read_and_is_a_mismatch(tmp_path: Path, reads: Counter[str]) -> None:
    import os  # noqa: PLC0415 -- only this test restores a time

    target, hive = _single_file_case(tmp_path)
    before = hive.stat()
    hive.write_bytes(b"X" * (LARGE * 2))
    os.utime(hive, ns=(before.st_atime_ns, before.st_mtime_ns))
    reads.clear()

    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [hive])

    assert caught.value.error_object.error_code == "E_INPUT_HASH_MISMATCH"
    assert reads["SYSTEM"] >= 1  # the spy sees a read of the stand-alone file, so its absence in the reuse test means something


def test_the_callers_deadline_is_checked_for_a_file_that_is_not_read(tmp_path: Path) -> None:
    target, _case_dir, root = _verified_case(tmp_path)
    calls: list[int] = []

    evidence_target.verify_files(target, [root / "image.mem"], check=lambda: calls.append(1))

    assert calls  # the large file was not read, and the deadline was still asked about


def test_a_deadline_that_has_passed_stops_a_reuse_as_it_stops_a_read(tmp_path: Path) -> None:
    target, _case_dir, root = _verified_case(tmp_path)

    def expired() -> None:
        message = "the deadline has passed"
        raise TimeoutError(message)

    with pytest.raises((TimeoutError, ToolFailure)):
        evidence_target.verify_files(target, [root / "image.mem"], check=expired)


def test_the_callers_deadline_is_checked_for_a_stand_alone_file_that_is_not_read(tmp_path: Path) -> None:
    target, hive = _single_file_case(tmp_path)
    calls: list[int] = []

    evidence_target.verify_files(target, [hive], check=lambda: calls.append(1))

    assert calls


def test_the_search_verifier_keeps_the_pages_deadline_for_a_stand_alone_file_that_is_not_read(tmp_path: Path) -> None:
    from atoami.mcp.search_strings import FileVerifier  # noqa: PLC0415, PLC2701 -- the verifier is the thing under test

    class _Expired(Exception):  # noqa: N818 -- stands for the search's own expiry, which is not an OSError either
        pass

    class _Budget:
        def __init__(self) -> None:
            self.expired = False

        def check(self) -> None:
            if self.expired:
                raise _Expired

    target, hive = _single_file_case(tmp_path)
    budget = _Budget()
    verifier = FileVerifier(target, budget)  # type: ignore[arg-type]
    assert verifier.check(hive, "") == hashlib.sha256(hive.read_bytes()).hexdigest()

    budget.expired = True

    with pytest.raises(_Expired):
        verifier.check(hive, "")
