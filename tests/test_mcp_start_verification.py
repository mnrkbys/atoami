# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``start_verification``: the asynchronous form of ``verify-artifact`` (ADR-0249, docs/mcp/07-tool-catalog.md「`start_verification`」)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import background, main
from tests.mcp_harness import call_tool, make_context
from tests.subprocess_support import patch_subprocess
from tests.test_mcp_operations import CASE_ID, HOST_ID, _case, _entries, _Spawned, ok_as, status_of

if TYPE_CHECKING:
    from pathlib import Path


class _Process:
    pid = 4243

    def poll(self) -> int | None:
        return None


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> _Spawned:
    """What the launcher handed ``Popen``: the worker is never really started here."""
    seen = _Spawned()

    def popen(command: list[str], **kwargs: Any) -> _Process:  # noqa: ANN401 -- Popen's own keywords
        seen.calls.append((command, kwargs))
        return _Process()

    patch_subprocess(monkeypatch, background, "Popen", popen)
    monkeypatch.setattr(background, "_ADOPTION_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(background, "_EXIT_SETTLE_SECONDS", 0.0)
    return seen


def test_a_verification_is_accepted_and_handed_to_the_worker_as_verify_artifact(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)

    result = ok_as(cases_dir, "start_verification", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001"})

    assert set(result) == {"operation_id", "accepted_at", "warnings"}
    argv = spawned.argv()
    assert argv[0] == "verify-artifact"
    assert f"--host-id={HOST_ID}" in argv
    assert "--artifact-id=disk_image-001" in argv
    assert "--_background-worker" in argv
    assert json.loads(_entries(case_dir, "operation_accepted")[-1]["details"]) == {"operation": "verify-artifact"}
    status = status_of(cases_dir, result["operation_id"])
    assert (status["operation"], status["state"], status["scope"]) == (
        "verify-artifact",
        "accepted",
        {"host_id": HOST_ID, "artifact_id": "disk_image-001"},
    )


def test_an_artifact_without_its_host_is_refused(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _case_dir = _case(tmp_path, disk_image=True)

    result = call_tool(make_context(cases_dir), "start_verification", {"case_id": CASE_ID, "artifact_id": "disk_image-001"})

    assert result.is_error
    assert spawned.calls == []


def test_the_worker_it_starts_verifies_and_the_status_says_how(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    result = ok_as(cases_dir, "start_verification", {"case_id": CASE_ID})

    assert main(spawned.argv()) == 0

    status = status_of(cases_dir, result["operation_id"])
    assert (status["operation"], status["state"], status["error_code"]) == ("verify-artifact", "completed", None)
    assert status["integrity_status"] == "verified_now"
    assert datetime.fromisoformat(status["integrity_verified_at"]).tzinfo is not None
    (start,) = _entries(case_dir, "case_verify_start")
    (end,) = _entries(case_dir, "case_verify")
    assert (start["operation_id"], end["operation_id"], end["result_status"]) == (result["operation_id"], result["operation_id"], "success")
    assert [row["status"] for row in json.loads(end["details"])["results"]] == ["verified_now"]


def test_a_changed_image_fails_the_operation_with_the_first_failure(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    result = ok_as(cases_dir, "start_verification", {"case_id": CASE_ID})
    image = tmp_path / "evidence" / "disk.raw"
    content = bytearray(image.read_bytes())
    content[100] ^= 0xFF
    image.write_bytes(bytes(content))

    assert main(spawned.argv()) == 1

    status = status_of(cases_dir, result["operation_id"])
    assert (status["state"], status["error_code"]) == ("failed", "E_INPUT_HASH_MISMATCH")
    assert status["integrity_status"] is None
    assert status["integrity_verified_at"] is None
    assert _entries(case_dir, "case_verify")[-1]["result_status"] == "failed"


def test_a_scope_that_does_not_exist_is_refused_before_a_worker_is_started(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _case_dir = _case(tmp_path, disk_image=True)

    result: Any = call_tool(make_context(cases_dir), "start_verification", {"case_id": CASE_ID, "host_id": "NOPE"})

    assert result.is_error
    assert spawned.calls == []


def _extract_and_prune(cases_dir: Path) -> None:
    base = ["--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID]
    assert main(["extract", *base, "--artifact-id", "disk_image-001", "--profiles-dir", "config/extract_profiles"]) == 0
    assert main(["prune-extracted", *base, "--artifact-id", "disk_image-001", "--confirm"]) == 0


def test_a_completed_verification_with_pruned_artifacts_does_not_claim_everything_was_read(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _case_dir = _case(tmp_path, disk_image=True)
    _extract_and_prune(cases_dir)
    result = ok_as(cases_dir, "start_verification", {"case_id": CASE_ID})

    assert main(spawned.argv()) == 0

    status = status_of(cases_dir, result["operation_id"])
    assert status["state"] == "completed"
    assert status["integrity_status"] is None
    assert status["integrity_verified_at"] is None
    assert "1 of 8 artifact(s) verified, 0 failed, 7 not materialized" in status["message"]


def test_a_failure_names_the_artifact_in_the_message(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _case_dir = _case(tmp_path, disk_image=True)
    result = ok_as(cases_dir, "start_verification", {"case_id": CASE_ID})
    image = tmp_path / "evidence" / "disk.raw"
    content = bytearray(image.read_bytes())
    content[100] ^= 0xFF
    image.write_bytes(bytes(content))

    assert main(spawned.argv()) == 1

    message = status_of(cases_dir, result["operation_id"])["message"]
    assert f"first failure: {HOST_ID}/disk_image-001: E_INPUT_HASH_MISMATCH" in message


def test_a_definition_that_cannot_be_read_ends_the_operation_with_the_reason(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    result = ok_as(cases_dir, "start_verification", {"case_id": CASE_ID})
    manifest = case_dir / "case.yaml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("type: disk_image", "type: not_a_type"), encoding="utf-8")

    assert main(spawned.argv()) == 1

    status = status_of(cases_dir, result["operation_id"])
    assert status["state"] == "failed"
    assert status["error_code"] is not None
    assert status["error_code"] != "E_OPERATION_RECORD_INCOMPLETE"


def test_a_definition_that_is_not_a_mapping_ends_the_operation_with_its_schema_error(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    result = ok_as(cases_dir, "start_verification", {"case_id": CASE_ID})
    (case_dir / "case.yaml").write_text("- not\n- a mapping\n", encoding="utf-8")

    assert main(spawned.argv()) == 1

    status = status_of(cases_dir, result["operation_id"])
    assert (status["state"], status["error_code"]) == ("failed", "E_CASE_SCHEMA_INVALID")
