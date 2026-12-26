# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""How an artifact was verified is reported, and ``verify-artifact`` reads everything (ADR-0249)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import main
from atoami.core import file_stamp, integrity
from atoami.core.case import ArtifactEntry, Verification, load_case_manifest, verify_artifact_integrity
from atoami.core.file_stamp import utc_text
from atoami.core.integrity import integrity_table_path
from atoami.core.operation_log import OperationEntry
from atoami.mcp.operation_status import _source_integrity  # noqa: PLC2701 -- the derivation of one field from a record
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

LARGE = 4096
CASE = "C1"
HOST = "H"


@pytest.fixture(autouse=True)
def small_threshold_and_local_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_stamp, "REUSE_MIN_BYTES", LARGE)
    monkeypatch.setattr(file_stamp, "storage_of", lambda _path, _mounts=None: "ext4")


@pytest.fixture
def hashed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    names: list[str] = []
    real = integrity.sha256_of_file

    def spy(path: Path, check: Callable[[], None] | None = None) -> str:
        names.append(path.name)
        return real(path, check)

    monkeypatch.setattr(integrity, "sha256_of_file", spy)
    return names


def _write(path: Path, size: int, seed: int) -> None:
    path.write_bytes((hashlib.sha256(bytes([seed])).digest() * (size // 32 + 1))[:size])


def _case(tmp_path: Path) -> tuple[Path, Path]:
    cases_dir = tmp_path / "cases"
    evidence = tmp_path / "evidence"
    (evidence / "mem").mkdir(parents=True)
    _write(evidence / "disk.raw", LARGE * 2, 1)
    _write(evidence / "mem" / "big.mem", LARGE * 2, 2)
    _write(evidence / "mem" / "small.txt", 100, 3)
    assert main(["create-case", "--case-id", CASE, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE, "--cases-dir", str(cases_dir), "--host-id", HOST, "--os", "windows"]) == 0
    base = ["--case-id", CASE, "--cases-dir", str(cases_dir), "--host-id", HOST]
    assert main(["add-artifact", *base, "--type", "disk_image", "--path", str(evidence / "disk.raw"), "--artifact-id", "disk_image-001"]) == 0
    assert main(["add-artifact", *base, "--type", "memory_dir", "--path", str(evidence / "mem"), "--artifact-id", "memory_dir-001"]) == 0
    return cases_dir, cases_dir / CASE


def _verify(cases_dir: Path, *extra: str) -> int:
    return main(["verify-artifact", "--case-id", CASE, "--cases-dir", str(cases_dir), *extra])


def _results(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return json.loads(capsys.readouterr().out)["results"]


def _log(case_dir: Path, event: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(case_dir / "operations_log.sqlite")) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute("SELECT * FROM operation_entries WHERE event_type = ? ORDER BY id", (event,))]


# --- how an artifact was verified ------------------------------------------------------------------------------------------------


def _artifact(case_dir: Path, artifact_id: str) -> ArtifactEntry:
    return next(artifact for artifact in load_case_manifest(case_dir / "case.yaml").hosts[0].artifacts if artifact.artifact_id == artifact_id)


def test_a_first_verification_is_verified_now_and_the_next_one_reuses_it(tmp_path: Path) -> None:
    _cases_dir, case_dir = _case(tmp_path)
    artifact = _artifact(case_dir, "memory_dir-001")

    first = verify_artifact_integrity(artifact, case_dir, HOST)
    second = verify_artifact_integrity(artifact, case_dir, HOST)

    assert first.status == "verified_now"
    assert second.status == "reused"
    assert second.verified_at <= datetime.now(UTC)
    assert second.verified_at >= first.verified_at - timedelta(seconds=1)


def test_a_verification_with_nothing_to_reuse_is_verified_now_for_a_small_artifact(tmp_path: Path) -> None:
    small = tmp_path / "small.hive"
    small.write_bytes(b"x" * 100)
    artifact = ArtifactEntry(
        artifact_id="registry_hive-001",
        type=ArtifactType.REGISTRY_HIVE,
        path=small,
        sha256=hashlib.sha256(small.read_bytes()).hexdigest(),
        registered_at=datetime.now(UTC),
    )

    assert verify_artifact_integrity(artifact, tmp_path / "case", HOST).status == "verified_now"
    assert verify_artifact_integrity(artifact, tmp_path / "case", HOST).status == "verified_now"


def test_the_record_is_the_two_fields_every_surface_reports() -> None:
    moment = datetime(2026, 12, 11, 9, 0, 0, tzinfo=UTC)

    assert Verification("reused", moment).as_record() == {"integrity_status": "reused", "integrity_verified_at": utc_text(moment)}


def test_the_status_of_an_extraction_reads_the_integrity_fields_from_its_finish_record() -> None:
    details = json.dumps({"integrity_status": "reused", "integrity_verified_at": "2026-12-11T09:00:00.000000Z", "derived_artifact_ids": []})

    def entry(text: str | None) -> OperationEntry:
        return OperationEntry("artifact_extract", "success", "2026-12-11T09:30:00Z", HOST, "disk_image-001", None, None, text)

    assert _source_integrity(entry(details)) == {"integrity_status": "reused", "integrity_verified_at": "2026-12-11T09:00:00.000000Z"}
    assert _source_integrity(entry(None)) is None
    assert _source_integrity(entry(json.dumps({"integrity_status": "verified-ish", "integrity_verified_at": "x"}))) is None
    assert _source_integrity(entry("not json")) is None
    for malformed in ({"integrity_status": ["reused"]}, {"integrity_status": {"x": 1}}, {"integrity_status": "reused", "integrity_verified_at": 5}):
        assert _source_integrity(entry(json.dumps({**malformed}))) is None


# --- verify-artifact ---------------------------------------------------------------------------------------------------------------


def test_verify_artifact_reads_every_file_even_when_a_verification_still_stands(
    tmp_path: Path, hashed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    cases_dir, case_dir = _case(tmp_path)
    verify_artifact_integrity(_artifact(case_dir, "memory_dir-001"), case_dir, HOST)
    verify_artifact_integrity(_artifact(case_dir, "disk_image-001"), case_dir, HOST)
    hashed.clear()
    capsys.readouterr()

    assert _verify(cases_dir) == 0

    rows = _results(capsys)
    assert [(row["artifact_id"], row["status"]) for row in rows] == [("disk_image-001", "verified_now"), ("memory_dir-001", "verified_now")]
    assert sorted(hashed) == ["big.mem", "disk.raw", "small.txt"]
    assert all(datetime.fromisoformat(row["integrity_verified_at"]).tzinfo is not None for row in rows)
    assert all("verified_at" not in row for row in rows)


def test_verify_artifact_refreshes_the_records_a_later_verification_reuses(
    tmp_path: Path, hashed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    cases_dir, case_dir = _case(tmp_path)
    assert _verify(cases_dir) == 0
    capsys.readouterr()
    hashed.clear()

    assert verify_artifact_integrity(_artifact(case_dir, "memory_dir-001"), case_dir, HOST).status == "reused"
    assert hashed == ["small.txt"]


def test_a_changed_file_fails_the_command_and_the_others_are_still_verified(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, case_dir = _case(tmp_path)
    (tmp_path / "evidence" / "mem" / "small.txt").write_bytes(b"changed")
    capsys.readouterr()

    assert _verify(cases_dir) == 1

    rows = {row["artifact_id"]: row for row in _results(capsys)}
    assert rows["disk_image-001"]["status"] == "verified_now"
    assert rows["memory_dir-001"]["status"] == "failed"
    assert rows["memory_dir-001"]["error_code"] == "E_INPUT_HASH_MISMATCH"
    (entry,) = _log(case_dir, "case_verify")
    assert (entry["result_status"], entry["error_code"]) == ("failed", "E_INPUT_HASH_MISMATCH")
    assert json.loads(entry["details"])["results"][1]["status"] == "failed"


def test_a_scope_narrows_the_verification(tmp_path: Path, hashed: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _case_dir = _case(tmp_path)
    hashed.clear()
    capsys.readouterr()

    assert _verify(cases_dir, "--host-id", HOST, "--artifact-id", "disk_image-001") == 0

    assert [row["artifact_id"] for row in _results(capsys)] == ["disk_image-001"]
    assert hashed == ["disk.raw"]


def test_an_artifact_id_without_a_host_is_refused(tmp_path: Path) -> None:
    cases_dir, _case_dir = _case(tmp_path)

    assert _verify(cases_dir, "--artifact-id", "disk_image-001") == 1


@pytest.mark.parametrize("extra", [["--host-id", "nope"], ["--host-id", HOST, "--artifact-id", "nope"]])
def test_a_scope_that_matches_nothing_is_refused(tmp_path: Path, extra: list[str]) -> None:
    cases_dir, _case_dir = _case(tmp_path)

    assert _verify(cases_dir, *extra) == 1


def test_evidence_that_is_gone_is_a_row_and_does_not_stop_the_others(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, case_dir = _case(tmp_path)
    (tmp_path / "evidence" / "disk.raw").unlink()
    capsys.readouterr()

    assert _verify(cases_dir) == 1

    rows = {row["artifact_id"]: row for row in _results(capsys)}
    assert rows["disk_image-001"]["status"] == "failed"
    assert rows["disk_image-001"]["error_code"] == "E_INPUT_NOT_FOUND"
    assert rows["memory_dir-001"]["status"] == "verified_now"
    (entry,) = _log(case_dir, "case_verify")
    assert entry["message"].startswith(
        "1 of 2 artifact(s) verified, 1 failed, 0 not materialized; first failure: H/disk_image-001: E_INPUT_NOT_FOUND"
    )


def test_a_scoped_verification_is_not_blocked_by_missing_evidence_outside_the_scope(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _case_dir = _case(tmp_path)
    (tmp_path / "evidence" / "disk.raw").unlink()
    capsys.readouterr()

    assert _verify(cases_dir, "--host-id", HOST, "--artifact-id", "memory_dir-001") == 0

    assert [(row["artifact_id"], row["status"]) for row in _results(capsys)] == [("memory_dir-001", "verified_now")]


def test_a_forced_verification_finds_a_segment_added_after_registration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = tmp_path / "cases"
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    for number in (1, 2):
        _write(evidence / f"split.00{number}", LARGE, number)
    assert main(["create-case", "--case-id", CASE, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE, "--cases-dir", str(cases_dir), "--host-id", HOST, "--os", "windows"]) == 0
    base = ["--case-id", CASE, "--cases-dir", str(cases_dir), "--host-id", HOST]
    assert main(["add-artifact", *base, "--type", "disk_image", "--path", str(evidence / "split.001"), "--artifact-id", "disk_image-001"]) == 0
    _write(evidence / "split.003", LARGE, 3)
    capsys.readouterr()

    assert _verify(cases_dir) == 1

    (row,) = _results(capsys)
    assert row["status"] == "failed"
    assert row["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert "split.003" in row["message"]


def test_verify_artifact_leaves_a_table_for_the_large_files_only(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)

    assert _verify(cases_dir) == 0

    table = json.loads(integrity_table_path(case_dir, HOST, "memory_dir-001").read_text(encoding="utf-8"))
    assert {entry["path"]: "verified" in entry for entry in table["entries"]} == {"big.mem": True, "small.txt": False}


@pytest.mark.skipif(sys.platform == "win32", reason="directory permissions as POSIX modes")
def test_evidence_that_cannot_be_examined_is_a_row_and_does_not_stop_the_others(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads through a directory without the permission")
    cases_dir, _case_dir = _case(tmp_path)
    (tmp_path / "evidence" / "disk.raw").rename(tmp_path / "evidence" / "gone.raw")
    locked = tmp_path / "locked"
    locked.mkdir()
    (tmp_path / "evidence" / "gone.raw").rename(locked / "disk.raw")
    (tmp_path / "evidence" / "disk.raw").symlink_to(locked / "disk.raw")
    locked.chmod(0)
    try:
        capsys.readouterr()

        assert _verify(cases_dir) == 1
        rows = {row["artifact_id"]: row for row in _results(capsys)}
        assert rows["disk_image-001"]["status"] == "failed"
        assert rows["disk_image-001"]["error_code"] == "E_INPUT_UNREADABLE"
        assert rows["memory_dir-001"]["status"] == "verified_now"

        capsys.readouterr()
        assert _verify(cases_dir, "--host-id", HOST, "--artifact-id", "memory_dir-001") == 0
        assert [row["status"] for row in _results(capsys)] == ["verified_now"]
    finally:
        locked.chmod(0o700)


def image_members(artifact: ArtifactEntry) -> list[Path]:
    """What a preview's reader opens for the image: its members, asked of the reader itself."""
    from atoami.core.image_files import image_file_set  # noqa: PLC0415 -- only the preview tests ask

    return image_file_set(artifact.path)


def test_a_preview_says_reused_only_when_every_file_has_a_standing_record(tmp_path: Path) -> None:
    from atoami.core.case import preview_integrity  # noqa: PLC0415 -- only these tests ask for a preview's record

    cases_dir, case_dir = _case(tmp_path)
    artifact = _artifact(case_dir, "disk_image-001")
    table_path = integrity_table_path(case_dir, HOST, "disk_image-001")

    assert preview_integrity(artifact, case_dir, HOST, image_members(artifact)) == {
        "integrity_status": "not_verified",
        "integrity_verified_at": None,
    }
    assert not table_path.exists()

    verified = verify_artifact_integrity(artifact, case_dir, HOST)
    before = table_path.read_bytes()
    record = preview_integrity(artifact, case_dir, HOST, image_members(artifact))

    assert record["integrity_status"] == "reused"
    # The record's time is when the hash was read; the verification's is the time of the check just after it.
    assert abs(datetime.fromisoformat(str(record["integrity_verified_at"])) - verified.verified_at) < timedelta(seconds=5)
    assert table_path.read_bytes() == before  # a preview writes nothing
    table = json.loads(before)
    table["entries"][0]["verified"]["at"] = utc_text(datetime.now(UTC) - timedelta(hours=25))
    table_path.write_text(json.dumps(table), encoding="utf-8")
    assert preview_integrity(artifact, case_dir, HOST, image_members(artifact))["integrity_status"] == "not_verified"


def test_a_preview_does_not_claim_a_standing_record_for_a_member_added_since(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = tmp_path / "cases"
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    for number in (1, 2):
        _write(evidence / f"split.00{number}", LARGE, number)
    assert main(["create-case", "--case-id", CASE, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE, "--cases-dir", str(cases_dir), "--host-id", HOST, "--os", "windows"]) == 0
    base = ["--case-id", CASE, "--cases-dir", str(cases_dir), "--host-id", HOST]
    assert main(["add-artifact", *base, "--type", "disk_image", "--path", str(evidence / "split.001"), "--artifact-id", "disk_image-001"]) == 0
    case_dir = cases_dir / CASE
    verify_artifact_integrity(_artifact(case_dir, "disk_image-001"), case_dir, HOST)
    dry_run = ["extract", *base, "--artifact-id", "disk_image-001", "--profiles-dir", "config/extract_profiles", "--dry-run"]
    capsys.readouterr()
    main(dry_run)
    assert json.loads(capsys.readouterr().out)["integrity_status"] == "reused"

    _write(evidence / "split.003", LARGE, 3)
    main(dry_run)

    preview = json.loads(capsys.readouterr().out)
    assert (preview["integrity_status"], preview["integrity_verified_at"]) == ("not_verified", None)
