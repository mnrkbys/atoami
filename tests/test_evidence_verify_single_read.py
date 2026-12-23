# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Without an integrity table, verifying the files a call uses reads each byte of the artifact once (``verify_files``).

The whole artifact is hashed to compare with the recorded hash; the same walk gives each file's hash, so a file the call uses is not read a
second time (a 4 GB memory image was read twice per job, and the second read is where a short host failed).
"""

from __future__ import annotations

import hashlib
import os
from collections import Counter
from typing import TYPE_CHECKING

import pytest

from atoami.core import case, integrity
from atoami.mcp import evidence_target
from atoami.mcp.errors import ToolFailure
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, evidence_case, write_files
from tests.mcp_harness import make_context, write_case

if TYPE_CHECKING:
    from pathlib import Path

FILES = {"image.raw": b"I" * 5000, "sub/other.bin": b"O" * 3000, "sub/third.bin": b"T" * 10}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    reads: Counter[str] = Counter()
    real = integrity.sha256_of_file

    def counted(path: Path, check: object = None) -> str:
        reads[path.name] += 1
        return real(path, check)  # type: ignore[arg-type]

    monkeypatch.setattr(integrity, "sha256_of_file", counted)
    monkeypatch.setattr(evidence_target, "sha256_of_file", counted)
    monkeypatch.setattr(case, "sha256_of_file", counted)  # a file artifact is hashed in core.case
    return reads


def _target(tmp_path: Path, *, linked: bool = False) -> evidence_target.EvidenceTarget:
    if linked:
        real = write_files(tmp_path / "real" / "mem01", FILES)
        link = tmp_path / "evidence" / "mem01"
        link.parent.mkdir(parents=True)
        link.symlink_to(real, target_is_directory=True)
        cases = tmp_path / "cases"
        write_case(
            cases,
            CASE_ID,
            hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("memory_dir-001", "memory_dir", link)]}],
        )
        context = make_context(cases)
        return evidence_target.open_target(context, case_id=CASE_ID, host_id=HOST_ID, artifact_id="memory_dir-001")
    context, _, _ = evidence_case(tmp_path, FILES, artifact_type="memory_dir", artifact_id="memory_dir-001")
    return evidence_target.open_target(context, case_id=CASE_ID, host_id=HOST_ID, artifact_id="memory_dir-001")


@pytest.mark.parametrize("linked", [False, True], ids=["plain", "root-through-a-symlink"])
def test_each_file_is_read_once_when_there_is_no_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: bool) -> None:
    target = _target(tmp_path, linked=linked)
    files = [target.root / "image.raw", target.root / "sub" / "other.bin"]
    reads = _count_reads(monkeypatch)

    measured = evidence_target.verify_files(target, files)

    assert measured == {files[0]: _sha(FILES["image.raw"]), files[1]: _sha(FILES["sub/other.bin"])}
    assert reads == Counter({"image.raw": 1, "other.bin": 1, "third.bin": 1})  # the whole artifact once, nothing again


def test_a_link_added_inside_the_artifact_is_a_mismatch_not_a_wrong_hash(tmp_path: Path) -> None:
    target = _target(tmp_path)
    (target.root / "alias.raw").symlink_to(target.root / "image.raw")

    with pytest.raises(ToolFailure) as caught:  # the link is a new name: the artifact is no longer what was recorded
        evidence_target.verify_files(target, [target.root / "alias.raw"])

    assert caught.value.error_object.error_code == "E_INPUT_HASH_MISMATCH"


def test_a_changed_artifact_is_a_mismatch_with_both_hashes(tmp_path: Path) -> None:
    target = _target(tmp_path)
    (target.root / "sub" / "third.bin").write_bytes(b"changed")

    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [target.root / "image.raw"])

    error = caught.value.error_object
    assert error.error_code == "E_INPUT_HASH_MISMATCH"
    assert error.details["expected_sha256"] == target.expected_sha256
    assert error.details["actual_sha256"] != target.expected_sha256


def test_a_file_that_cannot_be_read_is_still_unreadable_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _target(tmp_path)
    real = integrity.sha256_of_file

    def refuse(path: Path, check: object = None) -> str:
        if path.name == "other.bin":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, check)  # type: ignore[arg-type]

    monkeypatch.setattr(integrity, "sha256_of_file", refuse)

    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [target.root / "image.raw"])

    assert caught.value.error_object.error_code == "E_EVIDENCE_UNREADABLE"
    assert caught.value.error_object.details["path"] == "sub/other.bin"


def test_a_file_artifact_is_its_own_hash(tmp_path: Path) -> None:
    context, _, root = evidence_case(tmp_path, {"only.bin": b"x" * 50}, artifact_id="file_collection-001")
    target = evidence_target.open_target(context, case_id=CASE_ID, host_id=HOST_ID, artifact_id="file_collection-001")

    assert evidence_target.verify_files(target, [root / "only.bin"]) == {root / "only.bin": _sha(b"x" * 50)}


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_single_file_artifact_reached_through_a_link_is_read_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The artifact is one file registered by a link; the path ``resolve_inside`` gives is the real file, which is the artifact itself."""
    real = tmp_path / "real" / "SYSTEM"
    real.parent.mkdir()
    real.write_bytes(b"hive" * 1000)
    link = tmp_path / "evidence" / "SYSTEM"
    link.parent.mkdir()
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    cases = tmp_path / "cases"
    write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("registry_hive-001", "registry_hive", link)]}],
    )
    target = evidence_target.open_target(make_context(cases), case_id=CASE_ID, host_id=HOST_ID, artifact_id="registry_hive-001")
    file = evidence_target.resolve_inside(target, [])
    reads = _count_reads(monkeypatch)

    measured = evidence_target.verify_files(target, [file])

    assert measured == {file: _sha(b"hive" * 1000)}
    assert sum(reads.values()) == 1
