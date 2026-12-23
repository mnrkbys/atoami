# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What the evidence tools write, and when (docs/design/14-quality-and-ops.md「参照ログ」「失敗した参照の記録」, ANN-005)."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from atoami.mcp import access_log
from atoami.mcp.access_log import AccessLogWriteError
from atoami.mcp.server import TOOLS
from tests.mcp_evidence_harness import (
    CASE_ID,
    HOST_ID,
    access_entries,
    artifact_entry,
    evidence_case,
    extracted_case,
    requires_rg,
    with_rg,
    write_files,
)
from tests.mcp_harness import call_tool, error, ok, write_case

ARTIFACT = "file_collection-001"
READ = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT}


def _tree(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.name.startswith("access_log.sqlite")
    }


def test_the_evidence_tools_are_annotated_as_what_they_are() -> None:
    """ANN-005: not read-only (they append to the access log), but not destructive and not idempotent."""
    for spec in (spec for spec in TOOLS if spec.name in {"list_evidence_files", "read_evidence_file", "search_strings", "query_registry_adhoc"}):
        hints = spec.annotations
        assert (hints.read_only_hint, hints.idempotent_hint, hints.destructive_hint, hints.open_world_hint) == (False, False, False, False), spec.name


@requires_rg
def test_a_reference_changes_nothing_but_the_access_log(tmp_path: Path) -> None:
    context, case_dir, root = evidence_case(tmp_path, {"a.txt": "hit\n", "d/b.txt": "hit\n"})
    context = with_rg(context, tmp_path)
    before_case, before_evidence = _tree(case_dir), _tree(root)
    ok(context, "list_evidence_files", READ)
    ok(context, "read_evidence_file", {**READ, "path": "a.txt"})
    ok(context, "search_strings", {**READ, "pattern": "hit"})
    assert _tree(case_dir) == before_case
    assert _tree(root) == before_evidence
    assert len(access_entries(case_dir)) == 3
    assert not (case_dir / "operations_log.sqlite").exists()


@pytest.mark.parametrize("level", ["evidence", "all"])
def test_evidence_references_are_recorded_at_the_default_level_and_above(tmp_path: Path, level: str) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})
    context.mcp_config.mcp.access_log.level = level
    ok(context, "list_evidence_files", READ)
    assert [entry["event_type"] for entry in access_entries(case_dir)] == ["evidence_tree"]


def test_nothing_is_recorded_when_recording_is_off(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})
    context.mcp_config.mcp.access_log.level = "off"
    ok(context, "list_evidence_files", READ)
    assert not (case_dir / "access_log.sqlite").exists()


def test_a_reference_succeeds_with_a_warning_when_the_log_cannot_be_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})

    def broken(_case_dir: Path, _entry: Any) -> str:  # noqa: ANN401 -- the real signature's entry type
        message = "disk full"
        raise AccessLogWriteError(message)

    monkeypatch.setattr("atoami.mcp.server.append_access_entry", broken)
    body = ok(context, "read_evidence_file", {**READ, "path": "a.txt"})
    assert body["content"] == "x"
    assert body["warnings"] == ["W_ACCESS_LOG_WRITE_FAILED"]
    assert not (case_dir / "access_log.sqlite").exists()


def test_a_failed_reference_has_no_warning_to_carry_and_still_fails_as_it_did(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, _ = evidence_case(tmp_path, {"a.txt": "x"})
    monkeypatch.setattr(access_log, "append_access_entry", lambda *_a, **_k: (_ for _ in ()).throw(AccessLogWriteError("x")))
    assert error(context, "read_evidence_file", {**READ, "path": "nope.txt"})["error_code"] == "E_EVIDENCE_NOT_FOUND"


def test_a_pruned_derived_artifact_is_recorded_as_not_materialized(tmp_path: Path) -> None:
    """ALOG-003."""
    context, case_dir = extracted_case(tmp_path)
    artifact_id = next(
        line.split(": ")[1] for line in (case_dir / "case.yaml").read_text(encoding="utf-8").splitlines() if "artifact_id: evtx_dir" in line
    )
    shutil.rmtree(case_dir / HOST_ID / "extracted" / "disk_image-001")
    error(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id, "path": "Security.evtx"})
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"]) == ("evidence_read", "error", "not_materialized")
    assert (entry["artifact_id"], entry["relative_path"]) == (artifact_id, "Security.evtx")


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_link_out_of_the_artifact_is_recorded_under_the_path_that_was_asked_for(tmp_path: Path) -> None:
    """ALOG-004: the requested path, not where the link points."""
    outside = write_files(tmp_path / "outside", {"secret.txt": "secret"})
    context, case_dir, root = evidence_case(tmp_path, {"ok.txt": "ok"})
    try:
        (root / "escape").symlink_to(outside / "secret.txt")
    except OSError:
        pytest.skip("symlinks are not permitted here")
    write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(ARTIFACT, "file_collection", root)]}],
    )
    assert error(context, "read_evidence_file", {**READ, "path": "escape"})["error_code"] == "E_EVIDENCE_PATH_INVALID"
    entry = access_entries(case_dir)[-1]
    assert (entry["result_status"], entry["failure_phase"], entry["relative_path"], entry["sha256"]) == ("denied", "input_invalid", "escape", None)
    assert "secret" not in str(entry)


def test_an_over_long_requested_path_is_cut_and_still_recorded(tmp_path: Path) -> None:
    """ALOG-009."""
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})
    error(context, "read_evidence_file", {**READ, "path": "d/" + "x" * 5000})
    entry = access_entries(case_dir)[-1]
    assert (entry["failure_phase"], len(entry["relative_path"].encode())) == ("target_not_found", 1024)


def test_control_characters_in_a_requested_value_are_escaped_in_the_log(tmp_path: Path) -> None:
    """ALOG-010: for the path and for both identifiers the caller supplied."""
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})
    error(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": "DC01\nforged", "artifact_id": "a\x07b", "path": "line\nbreak\x00"})
    entry = access_entries(case_dir)[-1]
    assert "\n" not in entry["requested_host_id"]
    assert entry["requested_host_id"] == "DC01\\x0aforged"
    assert entry["requested_artifact_id"] == "a\\x07b"
    assert entry["relative_path"] == "line\\x0abreak\\x00"


def test_only_the_named_arguments_reach_the_log(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})
    ok(context, "read_evidence_file", {**READ, "path": "a.txt", "encoding": "hex", "offset": 0, "length": 1})
    assert access_entries(case_dir)[-1]["args"] == '{"offset":0,"length":1,"encoding":"hex"}'
    ok(context, "list_evidence_files", {**READ, "glob": "*.txt"})
    assert access_entries(case_dir)[-1]["args"] == '{"glob":"*.txt"}'


def test_a_call_to_a_case_that_does_not_exist_is_not_recorded_anywhere(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})
    result = call_tool(context, "read_evidence_file", {**READ, "case_id": "missing", "path": "a.txt"})
    assert result.is_error
    assert not (tmp_path / "cases" / "missing").exists()
    assert access_entries(case_dir) == []
