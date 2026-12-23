# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``list_evidence_files`` (docs/mcp/06-evidence-access.md「list_evidence_files」, 14.8 EVID and access-log observations)."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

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
from tests.mcp_harness import call_tool, error, make_context, ok, write_case

FILES: dict[str, bytes | str] = {
    "Temp/update.ps1": "$c = New-Object Net.WebClient\n",
    "Temp/notes_ja.txt": "日本語のメモ\r\n".encode("cp932"),
    "logs/app.log": b"\xff\xfe" + "line one\r\n".encode("utf-16le"),
    "bin/tool.exe": b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff",
    "empty.txt": b"",
}


def _list(context: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return ok(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001", **arguments})


def _error(context: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return error(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001", **arguments})


def test_the_direct_children_of_an_artifact_are_listed_with_what_the_server_can_say_of_each(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, FILES)
    body = _list(context)
    assert body["content_trust"] == "untrusted_evidence"
    assert [item["path"] for item in body["items"]] == ["Temp", "bin", "empty.txt", "logs"]
    by_path = {item["path"]: item for item in body["items"]}
    assert by_path["Temp"]["is_dir"] is True
    assert (by_path["Temp"]["size"], by_path["Temp"]["content_kind"]) == (None, None)
    assert all("sha256" not in item for item in body["items"])
    assert (by_path["empty.txt"]["size"], by_path["empty.txt"]["content_kind"], by_path["empty.txt"]["charset"]) == (0, "text", "utf-8")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", by_path["empty.txt"]["copy_modified_at"])
    assert "origin" not in by_path["empty.txt"]
    assert body["extraction"] is None
    assert body["filesystem_metadata"] is None
    assert body["page"] == {"limit": 20, "next_cursor": None}


def test_a_files_size_and_encoding_are_reported(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, FILES)
    items = {item["path"]: item for item in _list(context, path="Temp")["items"]}
    script = items["Temp/update.ps1"]
    assert (script["is_dir"], script["size"], script["content_kind"], script["charset"]) == (False, 30, "text", "utf-8")
    assert "sha256" not in script
    assert items["Temp/notes_ja.txt"]["charset"] == "cp932"
    assert {item["path"]: item["charset"] for item in _list(context, path="logs")["items"]} == {"logs/app.log": "utf-16le"}
    assert {item["path"]: item["content_kind"] for item in _list(context, path="bin")["items"]} == {"bin/tool.exe": "binary"}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_is_listed_without_being_opened(tmp_path: Path) -> None:
    """Opening a FIFO that has no writer blocks forever, so a listing must describe it from metadata alone (F-0057)."""
    context, _, root = evidence_case(tmp_path, FILES)
    os.mkfifo(root / "pipe")
    result: list[dict[str, Any]] = []
    worker = threading.Thread(target=lambda: result.append(_list(context)), daemon=True)
    worker.start()
    worker.join(timeout=20)
    blocked = worker.is_alive()
    if blocked:  # let a listing that opened the FIFO finish, so the test process is not left with a stuck thread
        os.close(os.open(root / "pipe", os.O_RDWR | os.O_NONBLOCK))
        worker.join(timeout=5)
    assert not blocked, "the listing blocked on the FIFO"
    by_path = {item["path"]: item for item in result[0]["items"]}
    assert (by_path["pipe"]["is_dir"], by_path["pipe"]["size"], by_path["pipe"]["content_kind"], by_path["pipe"]["charset"]) == (
        False,
        None,
        None,
        None,
    )
    assert by_path["empty.txt"]["content_kind"] == "text"  # the regular files around it are still classified


def test_a_file_can_be_named_directly_and_is_the_only_item(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, FILES)
    body = _list(context, path="Temp/update.ps1")
    assert [item["path"] for item in body["items"]] == ["Temp/update.ps1"]


def test_a_glob_matches_below_the_start_and_may_recurse(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, FILES)
    assert [item["path"] for item in _list(context, glob="**/*.ps1")["items"]] == ["Temp/update.ps1"]
    assert [item["path"] for item in _list(context, path="Temp", glob="*.txt")["items"]] == ["Temp/notes_ja.txt"]


def test_a_listing_is_paged_by_path_and_never_repeats_or_skips(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {f"f{index:02d}.txt": f"{index}" for index in range(7)})
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        body = _list(context, limit=3, **({"cursor": cursor} if cursor else {}))
        seen += [item["path"] for item in body["items"]]
        pages += 1
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break
    assert seen == [f"f{index:02d}.txt" for index in range(7)]
    assert pages == 3


def test_a_cursor_does_not_cross_to_another_query(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {f"f{index:02d}.txt": "x" for index in range(5)})
    cursor = _list(context, limit=2)["page"]["next_cursor"]
    body = _error(context, limit=2, cursor=cursor, glob="*.txt")
    assert body["error_code"] == "E_QUERY_CURSOR_INVALID"
    assert body["details"] == {"reason": "arguments_differ", "mismatched_arguments": ["glob"]}


@pytest.mark.parametrize("path", ["/etc", "C:/x", "../x", "a\\b"])
def test_a_path_that_breaks_the_convention_is_refused(tmp_path: Path, path: str) -> None:
    context, _, _ = evidence_case(tmp_path, FILES)
    assert _error(context, path=path)["error_code"] == "E_EVIDENCE_PATH_INVALID"
    assert _error(context, glob=path)["details"]["field"] == "glob"


def test_a_missing_path_is_not_found_and_an_unknown_artifact_is_an_input_error(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, FILES)
    assert _error(context, path="nope")["error_code"] == "E_EVIDENCE_NOT_FOUND"
    assert _error(context, artifact_id="nope")["error_code"] == "E_INPUT_NOT_FOUND"
    assert _error(context, host_id="nope")["error_code"] == "E_INPUT_NOT_FOUND"


@requires_rg
def test_a_listing_does_not_verify_the_artifact_because_it_returns_no_content(tmp_path: Path) -> None:
    """ADR-0002: a metadata operation is not an integrity check; the operations that return bytes are."""
    context, _, root = evidence_case(tmp_path, FILES)
    context = with_rg(context, tmp_path)
    (root / "Temp" / "update.ps1").write_text("tampered", encoding="utf-8")
    assert next(item["path"] for item in _list(context, path="Temp")["items"]) == "Temp/notes_ja.txt"
    for tool, arguments in (("read_evidence_file", {"path": "Temp/update.ps1"}), ("search_strings", {"pattern": "xyz"})):
        body = error(context, tool, {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001", **arguments})
        assert body["error_code"] == "E_INPUT_HASH_MISMATCH"
        assert body["details"]["actual_sha256"] != body["details"]["expected_sha256"]


def test_a_listing_hashes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, _ = evidence_case(tmp_path, FILES)

    def forbidden(*_args: object, **_kwargs: object) -> str:
        message = "a listing hashed something"
        raise AssertionError(message)

    monkeypatch.setattr("atoami.mcp.evidence_target._sha256_for_path", forbidden)
    monkeypatch.setattr("atoami.mcp.evidence_target.sha256_of_file", forbidden)
    monkeypatch.setattr("atoami.core.case.sha256_of_file", forbidden)
    monkeypatch.setattr("atoami.core.integrity.sha256_of_file", forbidden)
    assert len(_list(context)["items"]) == 4
    assert len(_list(context, glob="**/*.ps1")["items"]) == 1


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_link_that_leaves_the_artifact_is_not_listed(tmp_path: Path) -> None:
    outside = write_files(tmp_path / "outside", {"secret.txt": "secret"})
    context, case_dir, root = evidence_case(tmp_path, {"ok.txt": "ok"})
    try:
        (root / "escape").symlink_to(outside / "secret.txt")
        (root / "escape_dir").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    # The artifact's hash covers the links the case recorded; re-register so the listing, not the hash check, is under test.
    write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[
            {"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("file_collection-001", "file_collection", root)]}
        ],
    )
    assert [item["path"] for item in _list(context)["items"]] == ["ok.txt"]


def test_an_odd_length_utf16_file_makes_the_listing_warn(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"cut.log": b"\xff\xfe" + "partial".encode("utf-16le") + b"\x41", "fine.txt": "x"})
    body = _list(context)
    assert body["warnings"] == ["W_EVIDENCE_ODD_LENGTH_TAIL"]
    assert _list(context, glob="fine.txt")["warnings"] == []


def test_a_pruned_derived_artifact_says_to_extract_it_again(tmp_path: Path) -> None:
    context, case_dir = extracted_case(tmp_path)
    import shutil  # noqa: PLC0415

    manifest = (case_dir / "case.yaml").read_text(encoding="utf-8")
    artifact_id = re.search(r"artifact_id: (evtx_dir-\d+)", manifest).group(1)  # type: ignore[union-attr]
    shutil.rmtree(case_dir / HOST_ID / "extracted" / "disk_image-001")
    body = error(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id})
    assert body["error_code"] == "E_EVIDENCE_NOT_MATERIALIZED"
    assert body["details"]["required_operation"] == "start_extraction"


def test_files_extracted_from_an_image_carry_their_origin_and_the_volumes_extraction(tmp_path: Path) -> None:
    context, case_dir = extracted_case(tmp_path)
    manifest = (case_dir / "case.yaml").read_text(encoding="utf-8")
    artifact_id = re.search(r"artifact_id: (evtx_dir-\d+)", manifest).group(1)  # type: ignore[union-attr]
    body = ok(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id})
    assert body["items"]
    assert {item["origin"] for item in body["items"]} == {"profile"}
    assert body["extraction"]["partition_key"] == "p2"
    assert body["extraction"]["adhoc_patterns"] == []


def test_adhoc_extracted_files_are_marked_adhoc_and_the_patterns_in_force_are_shown(tmp_path: Path) -> None:
    pattern = "/Windows/System32/winevt/Logs/*.evtx"
    context, case_dir = extracted_case(tmp_path, "--path", pattern)
    manifest = (case_dir / "case.yaml").read_text(encoding="utf-8")
    artifact_id = re.search(r"artifact_id: (file_collection-\d+)", manifest).group(1)  # type: ignore[union-attr]
    body = ok(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id, "glob": "**/*.evtx"})
    assert body["items"]
    assert {item["origin"] for item in body["items"]} == {"adhoc"}
    assert body["extraction"]["adhoc_patterns"] == [pattern]


def test_filesystem_metadata_is_confirmed_by_extraction_and_only_offered_otherwise(tmp_path: Path) -> None:
    context, case_dir, root = evidence_case(tmp_path, {"a.txt": "x"})
    mft_dir = write_files(tmp_path / "evidence" / "mft", {"$MFT": b"x"})
    write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[
            {
                "host_id": HOST_ID,
                "hostname": None,
                "os": "windows",
                "artifacts": [
                    artifact_entry("file_collection-001", "file_collection", root),
                    artifact_entry("ntfs_metadata_dir-001", "ntfs_metadata_dir", mft_dir),
                ],
            }
        ],
    )
    metadata = _list(context)["filesystem_metadata"]
    assert metadata == {"association": "same_host_unverified", "candidates": [{"capability": "mft_entries", "artifact_id": "ntfs_metadata_dir-001"}]}


def test_the_result_conforms_to_its_output_schema(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, FILES)
    schema = next(spec.result_model for spec in TOOLS if spec.name == "list_evidence_files").model_json_schema()
    Draft202012Validator(schema).validate(_list(context))


def test_evidence_access_can_be_switched_off_and_the_denial_is_recorded(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, FILES)
    context.mcp_config.mcp.evidence_access.enabled = False
    assert _error(context)["error_code"] == "E_EVIDENCE_ACCESS_DISABLED"
    entry = access_entries(case_dir)[-1]
    assert (entry["result_status"], entry["failure_phase"], entry["error_code"]) == ("denied", "access_denied", "E_EVIDENCE_ACCESS_DISABLED")


def test_a_listing_is_recorded_with_what_was_asked_for_and_what_was_found(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, FILES)
    _list(context, path="Temp", glob="*.ps1", limit=5)
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["requested_scope"]) == ("evidence_tree", "success", "artifact")
    assert (entry["requested_host_id"], entry["requested_artifact_id"], entry["artifact_id"], entry["relative_path"]) == (
        HOST_ID,
        "file_collection-001",
        "file_collection-001",
        "Temp",
    )
    assert entry["result_count"] == 1
    assert entry["args"] == '{"glob":"*.ps1","limit":5}'
    assert entry["actor_origin"] == "mcp_stdio"


@pytest.mark.parametrize(
    ("arguments", "status", "phase"),
    [
        ({"path": "../x"}, "denied", "input_invalid"),
        ({"path": "nope"}, "error", "target_not_found"),
        ({"artifact_id": "nope"}, "error", "target_not_found"),
    ],
)
def test_a_refused_listing_is_recorded_with_the_request_that_was_refused(tmp_path: Path, arguments: dict[str, Any], status: str, phase: str) -> None:
    context, case_dir, _ = evidence_case(tmp_path, FILES)
    _error(context, **arguments)
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"]) == ("evidence_tree", status, phase)
    assert entry["requested_artifact_id"] == arguments.get("artifact_id", "file_collection-001")
    assert entry["relative_path"] == arguments.get("path")


def test_an_integrity_failure_on_a_read_is_recorded_with_the_measured_hash_and_a_listing_is_not_one(tmp_path: Path) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    (root / "empty.txt").write_text("changed", encoding="utf-8")
    _list(context)
    assert access_entries(case_dir)[-1]["result_status"] == "success"
    body = error(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001", "path": "empty.txt"})
    entry = access_entries(case_dir)[-1]
    assert (entry["result_status"], entry["failure_phase"], entry["sha256"]) == ("denied", "integrity_failed", body["details"]["actual_sha256"])
    assert entry["artifact_id"] == "file_collection-001"


def test_nothing_is_recorded_for_a_case_that_does_not_exist(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, FILES)
    result = call_tool(context, "list_evidence_files", {"case_id": "missing", "host_id": HOST_ID, "artifact_id": "x"})
    assert result.is_error
    assert access_entries(tmp_path / "cases" / "missing") == []
    assert make_context(tmp_path / "cases")


@pytest.mark.parametrize("glob", ["**/", "a/**b", "[", "*/*/*/*"])
def test_an_odd_glob_never_fails_the_server(tmp_path: Path, glob: str) -> None:
    context, _, _ = evidence_case(tmp_path, {"d/a.txt": "x"})
    result = call_tool(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001", "glob": glob})
    if result.is_error:
        assert json.loads(result.content[0].text)["error_code"] != "E_INTERNAL"
    else:
        assert "." not in [item["path"] for item in result.structured_content["items"]]


def test_a_name_too_long_for_the_file_system_is_not_found(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"a.txt": "x"})
    assert _error(context, path="d/" + "x" * 5000)["error_code"] == "E_EVIDENCE_NOT_FOUND"
