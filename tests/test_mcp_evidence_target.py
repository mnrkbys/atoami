# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Resolving an evidence target and a path under it (docs/mcp/06-evidence-access.md「アドレッシング規約」「対象範囲とパス閉包」)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.core.case import _sha256_for_path
from atoami.core.operation_log import append_operation_accepted, operation_log_path
from atoami.mcp import evidence_target
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_target import (
    _spelled_exactly,
    check_relative_path,
    open_target,
    require_materialized,
    resolve_inside,
    verify_integrity,
)
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case, requires_rg, with_rg
from tests.mcp_harness import error, make_context, ok, write_case, write_lock


def _artifact(
    artifact_id: str, artifact_type: str, path: Path | str, *, metadata: dict[str, Any] | None = None, sha256: str | None = None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "artifact_id": artifact_id,
        "type": artifact_type,
        "path": str(path),
        "sha256": sha256 if sha256 is not None else (_sha256_for_path(Path(path)) if Path(path).exists() else "0" * 64),
        "registered_at": "2026-01-01T00:00:00Z",
    }
    if metadata is not None:
        entry["metadata"] = metadata
    return entry


def _case(tmp_path: Path, *artifacts: dict[str, Any]) -> tuple[Any, Path]:
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[{"host_id": "DC01", "hostname": None, "os": "windows", "artifacts": list(artifacts)}])
    return make_context(cases), case_dir


def _failure(call: Any) -> ToolFailure:  # noqa: ANN401 -- any zero-argument callable
    with pytest.raises(ToolFailure) as caught:
        call()
    return caught.value


@pytest.mark.parametrize("path", ["/etc/passwd", "C:/Windows", "c:Windows", "a/../../b", "..", "a\\b", "a\x00b"])
def test_a_path_that_breaks_the_convention_is_refused(path: str) -> None:
    assert _failure(lambda: check_relative_path(path)).error_object.error_code == "E_EVIDENCE_PATH_INVALID"


@pytest.mark.parametrize("path", ["dir/file.txt:secret", "file.txt:secret:$DATA", "dir:stream/file.txt", "a/b.txt::$DATA"])
def test_on_windows_a_named_stream_is_not_a_path_of_the_artifact(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """A ``:`` in a name selects an NTFS stream the artifact hash does not cover, so it is refused where it means that (F-0059)."""
    monkeypatch.setattr("atoami.mcp.evidence_target._REFUSE_STREAM_SEPARATOR", True)  # noqa: FBT003
    assert _failure(lambda: check_relative_path(path)).error_object.error_code == "E_EVIDENCE_PATH_INVALID"
    assert _failure(lambda: check_relative_path(path, field="glob")).error_object.details["field"] == "glob"


def test_elsewhere_a_colon_is_an_ordinary_name_character(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("atoami.mcp.evidence_target._REFUSE_STREAM_SEPARATOR", False)  # noqa: FBT003
    assert check_relative_path("dir/file.txt:secret") == ["dir", "file.txt:secret"]


@pytest.mark.skipif(sys.platform == "win32", reason="a colon is not a legal file name character on Windows")
def test_a_file_whose_name_holds_a_colon_is_read_on_linux_and_refused_with_the_windows_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, _ = evidence_case(tmp_path, {"notes:2026.txt": "alpha\n"})
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001", "path": "notes:2026.txt"}
    assert ok(context, "read_evidence_file", arguments)["content"] == "alpha\n"
    monkeypatch.setattr("atoami.mcp.evidence_target._REFUSE_STREAM_SEPARATOR", True)  # noqa: FBT003
    assert error(context, "read_evidence_file", arguments)["error_code"] == "E_EVIDENCE_PATH_INVALID"


def test_a_conforming_path_is_split_into_its_segments() -> None:
    assert check_relative_path("Temp/update.ps1") == ["Temp", "update.ps1"]
    assert check_relative_path("") == []
    assert check_relative_path("./a//b/") == ["a", "b"]


def test_an_artifact_registered_by_absolute_path_outside_the_case_is_reachable(tmp_path: Path) -> None:
    evidence = tmp_path / "kape" / "evtx"
    evidence.mkdir(parents=True)
    (evidence / "a.txt").write_text("hi", encoding="utf-8")
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", evidence))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="evtx_dir-001")
    assert target.root == evidence
    assert resolve_inside(target, ["a.txt"]) == evidence / "a.txt"


def test_a_derived_artifact_is_resolved_from_the_case_root(tmp_path: Path) -> None:
    context, case_dir = _case(
        tmp_path,
        _artifact(
            "file_collection-001",
            "file_collection",
            "extracted/DC01/p2/files",
            sha256="a" * 64,
            metadata={"path_base": "case_root", "derived_from": {"artifact_id": "disk_image-001", "partition_key": "p2"}},
        ),
    )
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="file_collection-001")
    assert target.root == case_dir / "extracted/DC01/p2/files"
    assert target.is_derived


@pytest.mark.parametrize(
    ("host_id", "artifact_id", "field"),
    [("NOPE", "evtx_dir-001", "host_id"), ("DC01", "nope", "artifact_id")],
)
def test_an_unregistered_identifier_is_not_found(tmp_path: Path, host_id: str, artifact_id: str, field: str) -> None:
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", tmp_path))
    failure = _failure(lambda: open_target(context, case_id="IR-1", host_id=host_id, artifact_id=artifact_id))
    assert failure.error_object.error_code == "E_INPUT_NOT_FOUND"
    assert failure.error_object.details["field"] == field


def test_an_unregistered_artifact_names_the_extraction_that_is_running(tmp_path: Path) -> None:
    """An extraction registers its artifacts when it ends, so a client that asks for one early is told what to wait for."""
    context, case_dir = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", tmp_path))
    write_lock(case_dir, operation="extract", operation_id="op-extract")
    append_operation_accepted(case_dir=case_dir, case_id="IR-1", operation="extract", operation_id="op-extract", actor_username="u")
    failure = _failure(lambda: open_target(context, case_id="IR-1", host_id="DC01", artifact_id="file_collection-001"))
    assert failure.error_object.error_code == "E_INPUT_NOT_FOUND"
    assert failure.error_object.details == {"field": "artifact_id", "case_id": "IR-1", "host_id": "DC01", "running_operation_id": "op-extract"}
    assert "get_operation_status" in failure.error_object.message
    assert "op-extract" not in failure.error_object.message  # the id is in details, not repeated in the sentence


def test_an_extraction_not_yet_accepted_is_waited_for_without_a_status_handle(tmp_path: Path) -> None:
    """The lock is reserved before the acceptance record is written, and ``get_operation_status`` answers by that record."""
    context, case_dir = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", tmp_path))
    write_lock(case_dir, operation="extract", operation_id="op-extract")
    failure = _failure(lambda: open_target(context, case_id="IR-1", host_id="DC01", artifact_id="file_collection-001"))
    assert failure.error_object.details == {"field": "artifact_id", "case_id": "IR-1", "host_id": "DC01"}
    assert "an extract operation is running" in failure.error_object.message
    assert "get_operation_status" not in failure.error_object.message


def test_an_unreadable_operations_log_does_not_replace_the_not_found_error(tmp_path: Path) -> None:
    """The hint to wait is best effort; without a readable acceptance record the error keeps its code and falls back to plain wording."""
    context, case_dir = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", tmp_path))
    write_lock(case_dir, operation="extract", operation_id="op-extract")
    operation_log_path(case_dir).write_bytes(b"not a database" * 100)
    failure = _failure(lambda: open_target(context, case_id="IR-1", host_id="DC01", artifact_id="file_collection-001"))
    assert failure.error_object.error_code == "E_INPUT_NOT_FOUND"
    assert failure.error_object.details == {"field": "artifact_id", "case_id": "IR-1", "host_id": "DC01"}
    assert "get_operation_status" not in failure.error_object.message


@pytest.mark.parametrize("operation", ["run", "prune-extracted"])
def test_an_unregistered_artifact_does_not_name_a_run_that_registers_nothing(tmp_path: Path, operation: str) -> None:
    context, case_dir = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", tmp_path))
    write_lock(case_dir, operation=operation)
    failure = _failure(lambda: open_target(context, case_id="IR-1", host_id="DC01", artifact_id="nope"))
    assert failure.error_object.details == {"field": "artifact_id", "case_id": "IR-1", "host_id": "DC01"}
    assert "get_operation_status" not in failure.error_object.message


def test_an_unknown_case_is_not_found(tmp_path: Path) -> None:
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", tmp_path))
    assert _failure(lambda: open_target(context, case_id="nope", host_id="DC01", artifact_id="x")).error_object.error_code == "E_QUERY_CASE_NOT_FOUND"


def test_a_pruned_derived_artifact_says_to_extract_again(tmp_path: Path) -> None:
    context, _ = _case(
        tmp_path,
        _artifact(
            "registry_dir-001",
            "registry_dir",
            "extracted/DC01/p2/registry",
            sha256="a" * 64,
            metadata={"path_base": "case_root", "derived_from": {"artifact_id": "disk_image-001", "partition_key": "p2"}},
        ),
    )
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="registry_dir-001")
    body = _failure(lambda: require_materialized(target)).error_object
    assert body.error_code == "E_EVIDENCE_NOT_MATERIALIZED"
    assert body.details == {"artifact_id": "registry_dir-001", "source_artifact_id": "disk_image-001", "required_operation": "start_extraction"}


def test_a_registered_artifact_whose_files_are_gone_is_not_found_not_pruned(tmp_path: Path) -> None:
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", tmp_path / "gone"))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="evtx_dir-001")
    assert _failure(lambda: require_materialized(target)).error_object.error_code == "E_EVIDENCE_NOT_FOUND"


def test_one_missing_artifact_does_not_make_the_others_unreadable(tmp_path: Path) -> None:
    evidence = tmp_path / "ok"
    evidence.mkdir()
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", tmp_path / "gone"), _artifact("evtx_dir-002", "evtx_dir", evidence))
    assert open_target(context, case_id="IR-1", host_id="DC01", artifact_id="evtx_dir-002").root == evidence


def test_a_changed_artifact_is_refused_with_both_hashes(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "a.txt").write_text("before", encoding="utf-8")
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", evidence))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="evtx_dir-001")
    assert verify_integrity(target) == target.expected_sha256
    (evidence / "a.txt").write_text("after", encoding="utf-8")
    body = _failure(lambda: verify_integrity(target)).error_object
    assert body.error_code == "E_INPUT_HASH_MISMATCH"
    assert body.details["expected_sha256"] == target.expected_sha256
    assert body.details["actual_sha256"] != target.expected_sha256


def test_a_missing_path_is_not_found(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", evidence))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="evtx_dir-001")
    assert _failure(lambda: resolve_inside(target, ["nope.txt"])).error_object.error_code == "E_EVIDENCE_NOT_FOUND"


def test_a_missing_path_names_itself_and_no_other_artifact_when_none_holds_it(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", evidence))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="evtx_dir-001")
    details = _failure(lambda: resolve_inside(target, ["dir", "nope.txt"])).error_object.details
    assert details == {"artifact_id": "evtx_dir-001", "path": "dir/nope.txt"}


def test_a_missing_path_shows_the_other_artifacts_of_the_host_that_hold_exactly_that_path(tmp_path: Path) -> None:
    """ADR-0269: the same relative path, the same host, the registration order, and nothing is read or substituted."""
    first, second, third, empty = (tmp_path / name for name in ("a", "b", "c", "d"))
    for root in (first, second, third, empty):
        root.mkdir()
    (first / "pid.1.dmp").write_text("a", encoding="utf-8")
    (second / "pid.3.dmp").write_text("b", encoding="utf-8")  # a name that only looks like the one asked for
    (third / "pid.1.dmp").write_text("c", encoding="utf-8")
    context, _ = _case(
        tmp_path,
        _artifact("derived_files-001", "derived_files", empty),
        _artifact("derived_files-002", "derived_files", first),
        _artifact("derived_files-003", "derived_files", second),
        _artifact("derived_files-004", "derived_files", third),
    )
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="derived_files-001")
    failure = _failure(lambda: resolve_inside(target, ["pid.1.dmp"])).error_object
    assert failure.error_code == "E_EVIDENCE_NOT_FOUND"
    assert failure.details == {"artifact_id": "derived_files-001", "path": "pid.1.dmp", "found_in": ["derived_files-002", "derived_files-004"]}
    assert "details.found_in" in failure.message


def test_a_path_held_only_by_an_artifact_of_another_host_is_not_shown(tmp_path: Path) -> None:
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    (there / "x.dmp").write_text("x", encoding="utf-8")
    cases = tmp_path / "cases"
    case_dir = write_case(
        cases,
        "IR-1",
        hosts=[
            {"host_id": "DC01", "hostname": None, "os": "windows", "artifacts": [_artifact("derived_files-001", "derived_files", here)]},
            {"host_id": "WS01", "hostname": None, "os": "windows", "artifacts": [_artifact("derived_files-001", "derived_files", there)]},
        ],
    )
    assert case_dir.exists()
    target = open_target(make_context(cases), case_id="IR-1", host_id="DC01", artifact_id="derived_files-001")
    assert _failure(lambda: resolve_inside(target, ["x.dmp"])).error_object.details == {"artifact_id": "derived_files-001", "path": "x.dmp"}


def test_a_directory_with_the_same_path_counts_and_a_file_named_like_a_directory_does_not(tmp_path: Path) -> None:
    asked, holder, flat = tmp_path / "asked", tmp_path / "holder", tmp_path / "flat"
    for root in (asked, holder, flat):
        root.mkdir()
    (holder / "d").mkdir()
    (flat / "d").write_text("a file, so nothing is below it", encoding="utf-8")
    context, _ = _case(
        tmp_path,
        _artifact("a-001", "file_collection", asked),
        _artifact("a-002", "file_collection", holder),
        _artifact("a-003", "file_collection", flat),
    )
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="a-001")
    assert _failure(lambda: resolve_inside(target, ["d"])).error_object.details["found_in"] == ["a-002", "a-003"]
    assert "found_in" not in _failure(lambda: resolve_inside(target, ["d", "x"])).error_object.details


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_link_that_leaves_the_other_artifact_does_not_count_as_holding_the_path(tmp_path: Path) -> None:
    asked, other = tmp_path / "asked", tmp_path / "other"
    asked.mkdir()
    other.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        (other / "x.txt").symlink_to(outside)
    except OSError:
        pytest.skip("cannot create symlinks here")
    context, _ = _case(tmp_path, _artifact("a-001", "file_collection", asked), _artifact("a-002", "file_collection", other))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="a-001")
    assert "found_in" not in _failure(lambda: resolve_inside(target, ["x.txt"])).error_object.details


def test_a_damaged_row_of_the_manifest_never_replaces_the_error_or_becomes_a_candidate(tmp_path: Path) -> None:
    """The manifest is raw YAML read again: a row of another type or with an unusable id is skipped, not tripped over (ADR-0269)."""
    asked, holder = tmp_path / "asked", tmp_path / "holder"
    for root in (asked, holder):
        root.mkdir()
    (holder / "x.txt").write_text("x", encoding="utf-8")
    context, case_dir = _case(tmp_path, _artifact("a-001", "file_collection", asked), _artifact("a-002", "file_collection", holder))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="a-001")
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"] += [
        "not a mapping",
        {"artifact_id": ["unhashable"], "type": "file_collection", "path": str(holder)},
        {"artifact_id": 7, "type": "file_collection", "path": str(holder)},
        {"artifact_id": "../escape", "type": "file_collection", "path": str(holder)},
        {"artifact_id": "a-004", "type": "file_collection", "path": ["not", "a", "path"]},
    ]
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    assert _failure(lambda: resolve_inside(target, ["x.txt"])).error_object.details == {
        "artifact_id": "a-001",
        "path": "x.txt",
        "found_in": ["a-002"],
    }
    for broken in ({"hosts": "not a list"}, {"hosts": [{"host_id": "DC01", "artifacts": "not a list"}]}, {"hosts": [{"host_id": ["DC01"]}]}):
        (case_dir / "case.yaml").write_text(yaml.safe_dump({**manifest, **broken}), encoding="utf-8")
        assert _failure(lambda: resolve_inside(target, ["x.txt"])).error_object.details == {"artifact_id": "a-001", "path": "x.txt"}


def test_a_root_that_cannot_be_resolved_costs_only_its_own_candidacy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Python 3.12's ``Path.resolve`` raises ``RuntimeError`` for a loop of links; the other candidates and the error survive (ADR-0269)."""
    asked, loop, holder = tmp_path / "asked", tmp_path / "loop", tmp_path / "holder"
    for root in (asked, loop, holder):
        root.mkdir()
    (holder / "x.txt").write_text("x", encoding="utf-8")
    context, _ = _case(
        tmp_path,
        _artifact("a-001", "file_collection", asked),
        _artifact("a-002", "file_collection", loop),
        _artifact("a-003", "file_collection", holder),
    )
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="a-001")
    real = evidence_target._artifact_root

    def _root(entry: dict[str, Any], *args: Any, **kwargs: Any) -> Path:  # noqa: ANN401 -- the wrapped function's own signature
        if entry["artifact_id"] == "a-002":
            msg = "Symlink loop from 'loop'"
            raise RuntimeError(msg)
        return real(entry, *args, **kwargs)

    monkeypatch.setattr(evidence_target, "_artifact_root", _root)
    assert _failure(lambda: resolve_inside(target, ["x.txt"])).error_object.details["found_in"] == ["a-003"]


def test_a_case_made_again_under_the_name_since_the_target_was_opened_shows_no_candidate(tmp_path: Path) -> None:
    asked, holder = tmp_path / "asked", tmp_path / "holder"
    for root in (asked, holder):
        root.mkdir()
    (holder / "x.txt").write_text("x", encoding="utf-8")
    cases = tmp_path / "cases"
    artifacts = [_artifact("a-001", "file_collection", asked), _artifact("a-002", "file_collection", holder)]
    hosts = [{"host_id": "DC01", "hostname": None, "os": "windows", "artifacts": artifacts}]
    write_case(cases, "IR-1", creation_operation_id="first", hosts=hosts)
    target = open_target(make_context(cases), case_id="IR-1", host_id="DC01", artifact_id="a-001")
    assert _failure(lambda: resolve_inside(target, ["x.txt"])).error_object.details["found_in"] == ["a-002"]
    write_case(cases, "IR-1", creation_operation_id="second", hosts=hosts)
    assert _failure(lambda: resolve_inside(target, ["x.txt"])).error_object.details == {"artifact_id": "a-001", "path": "x.txt"}


def test_every_component_is_compared_as_the_name_of_an_entry(tmp_path: Path) -> None:
    """A file system that ignores case finds ``D/X`` for ``d/x``; the comparison does not (ADR-0269)."""
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "x.txt").write_text("x", encoding="utf-8")
    assert _spelled_exactly(tmp_path, ["d", "x.txt"])
    assert _spelled_exactly(tmp_path, ["d"])
    assert not _spelled_exactly(tmp_path, ["D", "x.txt"])
    assert not _spelled_exactly(tmp_path, ["d", "X.TXT"])
    assert not _spelled_exactly(tmp_path, ["d", "x.txt", "y"])  # a file has no entries
    assert not _spelled_exactly(tmp_path, ["nope"])


def test_the_answer_for_a_missing_path_survives_an_unusable_manifest(tmp_path: Path) -> None:
    """Looking for other holders is a courtesy of the error: if the manifest cannot be read again, the error is still the original one."""
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    context, case_dir = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", evidence))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="evtx_dir-001")
    (case_dir / "case.yaml").write_text("{ not: valid", encoding="utf-8")
    assert _failure(lambda: resolve_inside(target, ["nope.txt"])).error_object.details == {"artifact_id": "evtx_dir-001", "path": "nope.txt"}


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_link_inside_the_artifact_is_followed_and_one_leading_out_is_refused(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    (evidence / "dir").mkdir(parents=True)
    (evidence / "dir" / "real.txt").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        (evidence / "inside").symlink_to(evidence / "dir" / "real.txt")
        (evidence / "escape").symlink_to(outside)
        (evidence / "escape_dir").symlink_to(tmp_path)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    context, _ = _case(tmp_path, _artifact("evtx_dir-001", "evtx_dir", evidence))
    target = open_target(context, case_id="IR-1", host_id="DC01", artifact_id="evtx_dir-001")
    assert resolve_inside(target, ["inside"]) == evidence / "dir" / "real.txt"
    for segments in (["escape"], ["escape_dir", "outside.txt"]):
        assert _failure(lambda s=segments: resolve_inside(target, s)).error_object.error_code == "E_EVIDENCE_PATH_INVALID"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("read_evidence_file", {"artifact_id": "file_collection-001", "path": "a.txt"}),
        ("list_evidence_files", {"artifact_id": "file_collection-001"}),
        pytest.param("search_strings", {"pattern": "alpha"}, marks=requires_rg),  # host-wide: the artifacts come from the manifest
    ],
)
def test_a_manifest_naming_another_case_is_refused_by_every_evidence_tool(tmp_path: Path, tool: str, arguments: dict[str, Any]) -> None:
    """The case identity check of discovery applies to the raw manifest read of the evidence tools too (F-0054)."""
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "alpha\n"})
    context = with_rg(context, tmp_path)
    manifest = case_dir / "case.yaml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(f"case_id: {CASE_ID}", "case_id: OTHER-CASE", 1), encoding="utf-8")
    body = error(context, tool, {"case_id": CASE_ID, "host_id": HOST_ID, **arguments})
    assert body["error_code"] == "E_INTERNAL"
    assert "does not match the directory" in body["message"]
