# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, PLR0913
"""EVU-001..008: unreadable evidence over MCP is ``E_EVIDENCE_UNREADABLE`` (docs/mcp/06-evidence-access.md, docs/design/14 14.33, ADR-0115).

A file or directory is made unreadable by taking its permissions away, or, where permissions do not bind (root, Windows), by
failing the reads the server makes (``deny``, shared with the CLI tests).
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import integrity
from atoami.mcp import evidence_target
from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from tests.mcp_evidence_harness import (
    HIVE_BYTES,
    access_entries,
    artifact_entry,
    evidence_case,
    give_table,
    install_fake_recmd,
    requires_rg,
    with_rg,
    with_tools,
    write_files,
)
from tests.mcp_harness import call_tool, error, make_context, ok, write_case
from tests.scandir_faults import fault_entries, raise_eio
from tests.test_adhoc_worker import _accept, _fake_vol, _memory_case, _row, _run

if TYPE_CHECKING:
    from collections.abc import Callable

CASE_ID = "IR-EV"
HOST_ID = "DC01"
ARTIFACT = "file_collection-001"
FILES = {"a.txt": "alpha\n", "b.txt": "bravo\n", "sub/c.txt": "charlie\n"}

Deny = "Callable[[Path], Callable[[], None]]"


def _read(path: str, **extra: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "path": path, **extra}


def _unreadable(context: Any, tool: str, arguments: dict[str, Any], *, path: str, tmp_path: Path) -> dict[str, Any]:  # noqa: ANN401
    """Call ``tool`` expecting ``E_EVIDENCE_UNREADABLE`` for ``path``, and check what the answer may and may not say."""
    body = error(context, tool, arguments)
    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"
    assert body["details"]["artifact_id"] == ARTIFACT
    assert body["details"]["path"] == path
    assert body["details"]["reason"]
    # The analysis host's own paths are not for the client.
    assert str(tmp_path) not in str(body)
    return body


# --- EVU-001 / EVU-002 / EVU-003 / EVU-008: reading a file --------------------------------------------------------------


@pytest.mark.parametrize("with_table", [True, False], ids=["table", "no-table"])
def test_reading_a_file_that_cannot_be_read_is_unreadable_with_its_relative_path_and_reason(
    tmp_path: Path,
    deny: Deny,
    with_table: bool,  # noqa: FBT001
) -> None:
    """EVU-001."""
    context, case_dir, root = evidence_case(tmp_path, FILES)
    if with_table:
        give_table(case_dir, root)
    deny(root / "b.txt")

    body = _unreadable(context, "read_evidence_file", _read("b.txt"), path="b.txt", tmp_path=tmp_path)

    assert "Permission denied" in body["details"]["reason"]


@pytest.mark.parametrize("with_table", [True, False], ids=["table", "no-table"])
def test_a_path_under_a_directory_that_cannot_be_listed_is_unreadable_naming_that_directory(
    tmp_path: Path,
    deny: Deny,
    with_table: bool,  # noqa: FBT001
) -> None:
    """EVU-002: not "not found": whether the file is there cannot be told."""
    context, case_dir, root = evidence_case(tmp_path, FILES)
    if with_table:
        give_table(case_dir, root)
    deny(root / "sub")

    body = _unreadable(context, "read_evidence_file", _read("sub/c.txt"), path="sub", tmp_path=tmp_path)

    assert body["error_code"] != "E_EVIDENCE_NOT_FOUND"


def test_a_readable_file_is_read_when_the_table_is_trusted_and_only_another_file_is_unreadable(tmp_path: Path, deny: Deny) -> None:
    """EVU-003: only the file read is verified (ADR-0041), so an unrelated unreadable file does not matter."""
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    deny(root / "b.txt")

    result = ok(context, "read_evidence_file", _read("a.txt"))

    assert result["content"] == "alpha\n"


def test_a_readable_file_is_refused_when_the_whole_artifact_must_be_verified_and_a_file_cannot_be_read(tmp_path: Path, deny: Deny) -> None:
    """EVU-008, no table: the whole artifact is hashed, and evidence that cannot be verified is not returned."""
    context, _case_dir, root = evidence_case(tmp_path, FILES)
    deny(root / "b.txt")

    _unreadable(context, "read_evidence_file", _read("a.txt"), path="b.txt", tmp_path=tmp_path)


def test_a_readable_file_is_refused_when_a_directory_that_cannot_be_listed_makes_the_listing_differ_from_the_table(
    tmp_path: Path, deny: Deny
) -> None:
    """EVU-008, a table that no longer matches: the check falls back to the whole artifact and meets the directory."""
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    deny(root / "sub")

    _unreadable(context, "read_evidence_file", _read("a.txt"), path="sub", tmp_path=tmp_path)


# --- EVU-004: listing and searching -------------------------------------------------------------------------------------


def test_a_listing_with_an_unreadable_file_on_its_page_is_unreadable_not_a_partial_listing(tmp_path: Path, deny: Deny) -> None:
    context, _case_dir, root = evidence_case(tmp_path, FILES)
    deny(root / "b.txt")

    _unreadable(
        context,
        "list_evidence_files",
        {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT},
        path="b.txt",
        tmp_path=tmp_path,
    )


def test_a_listing_of_a_directory_that_cannot_be_listed_is_unreadable(tmp_path: Path, deny: Deny) -> None:
    context, _case_dir, root = evidence_case(tmp_path, FILES)
    deny(root / "sub")

    _unreadable(
        context,
        "list_evidence_files",
        {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "path": "sub"},
        path="sub",
        tmp_path=tmp_path,
    )


def test_a_recursive_listing_does_not_pass_over_a_directory_it_cannot_list(tmp_path: Path, deny: Deny) -> None:
    """``glob`` leaves such a directory out without saying so; the listing must not."""
    context, _case_dir, root = evidence_case(tmp_path, FILES)
    deny(root / "sub")

    _unreadable(
        context,
        "list_evidence_files",
        {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "glob": "**/*.txt"},
        path="sub",
        tmp_path=tmp_path,
    )


@pytest.mark.parametrize("named", [True, False], ids=["artifact_id", "whole-host"])
@pytest.mark.parametrize("what", ["file", "directory"])
@requires_rg
def test_a_search_that_meets_unreadable_evidence_returns_no_matches_at_all(tmp_path: Path, deny: Deny, named: bool, what: str) -> None:  # noqa: FBT001
    context, _case_dir, root = evidence_case(tmp_path, FILES)
    context = with_rg(context, tmp_path)
    target = root / ("b.txt" if what == "file" else "sub")
    deny(target)
    arguments: dict[str, Any] = {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "a", "regex": True}
    if named:
        arguments["artifact_id"] = ARTIFACT

    body = error(context, "search_strings", arguments)

    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"
    assert body["details"]["artifact_id"] == ARTIFACT
    assert body["details"]["path"] == target.name
    assert str(tmp_path) not in str(body)


@requires_rg
def test_a_search_with_a_trusted_table_names_a_file_the_scan_cannot_read(tmp_path: Path, deny: Deny) -> None:
    """A file the table covers but the scan cannot read is named, as when there is no table."""
    context, case_dir, root = evidence_case(tmp_path, FILES)
    context = with_rg(context, tmp_path)
    give_table(case_dir, root)
    deny(root / "b.txt")

    body = error(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": "bravo"})

    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"
    assert body["details"]["path"] == "b.txt"


# --- EVU-005: ad-hoc queries --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["registry_hive", "registry_dir"])
def test_an_adhoc_registry_query_over_an_unreadable_hive_is_unreadable(tmp_path: Path, deny: Deny, kind: str) -> None:
    root = tmp_path / "evidence" / "reg"
    root.mkdir(parents=True)
    (root / "SOFTWARE").write_bytes(HIVE_BYTES)
    registered = root / "SOFTWARE" if kind == "registry_hive" else root
    cases = tmp_path / "cases"
    write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("registry-001", kind, registered)]}],
    )
    context = with_tools(make_context(cases), install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: ROOT\\Run"]}}))
    deny(root / "SOFTWARE")
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "registry-001", "mode": "key", "query": "Run"}
    if kind == "registry_dir":
        arguments["path"] = ""

    body = error(context, "query_registry_adhoc", arguments)

    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"
    assert body["details"]["artifact_id"] == "registry-001"
    # A registry_hive is one file, so what cannot be read is the artifact itself: ".".
    assert body["details"]["path"] == ("." if kind == "registry_hive" else "SOFTWARE")
    assert str(tmp_path) not in str(body)


def test_an_adhoc_volatility_job_whose_image_cannot_be_read_fails_with_that_error_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deny: Deny
) -> None:
    """The job's ``error_code`` is the answer a client reads from its result; the tool is never started."""
    case_dir, root = _memory_case(tmp_path)
    pidfile = tmp_path / "pid"
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(pidfile), "rows": [_row(0)]})
    _accept(case_dir, "op-1")
    deny(root / "mem.raw")

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.end is AdhocJobEnd.FAILED
    assert result.error_code == "E_EVIDENCE_UNREADABLE"
    assert not pidfile.exists()


# --- EVU-006: the access log --------------------------------------------------------------------------------------------


def test_the_failure_is_recorded_in_the_access_log_as_an_error_in_the_read_phase(tmp_path: Path, deny: Deny) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    deny(root / "b.txt")
    call_tool(context, "read_evidence_file", _read("b.txt"))

    entry = access_entries(case_dir)[-1]

    assert entry["error_code"] == "E_EVIDENCE_UNREADABLE"
    assert entry["result_status"] == "error"
    assert entry["failure_phase"] == "read_failed"
    assert entry["relative_path"] == "b.txt"
    assert str(tmp_path) not in str(entry["message"])


# --- EVU-007: nothing unreadable ----------------------------------------------------------------------------------------


def test_with_nothing_unreadable_a_read_with_a_table_verifies_only_the_file_it_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    hashed: list[str] = []
    real = integrity.sha256_of_file

    def spy(path: Path, check: Callable[[], None] | None = None) -> str:
        hashed.append(Path(path).name)
        return real(path, check)

    monkeypatch.setattr(evidence_target, "sha256_of_file", spy)

    result = ok(context, "read_evidence_file", _read("a.txt"))

    assert result["content"] == "alpha\n"
    assert hashed == ["a.txt"]


@requires_rg
def test_with_nothing_unreadable_a_listing_and_a_search_are_as_before(tmp_path: Path) -> None:
    context, _case_dir, _root = evidence_case(tmp_path, FILES)
    context = with_rg(context, tmp_path)

    listing = ok(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "glob": "**/*.txt"})
    found = ok(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "charlie"})

    assert sorted(item["path"] for item in listing["items"]) == ["a.txt", "b.txt", "sub/c.txt"]
    assert [(item["path"], item["line"]) for item in found["items"]] == [("sub/c.txt", 1)]


def test_a_path_that_is_not_there_is_still_not_found_and_not_unreadable(tmp_path: Path) -> None:
    context, _case_dir, _root = evidence_case(tmp_path, FILES)

    body = error(context, "read_evidence_file", _read("absent.txt"))

    assert body["error_code"] == "E_EVIDENCE_NOT_FOUND"


def test_a_full_disk_is_not_an_unreadable_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A space failure is not a property of the evidence, so it keeps its own code."""
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)

    def no_space(path: Path, _check: object = None) -> str:
        raise OSError(errno.ENOSPC, "No space left on device", str(path))

    monkeypatch.setattr(evidence_target, "sha256_of_file", no_space)

    body = error(context, "read_evidence_file", _read("a.txt"))

    assert body["error_code"] != "E_EVIDENCE_UNREADABLE"


# --- review rework: a trusted table needs a complete inventory, no read outside the artifact, metadata, glob reach ---------


def _case_with_an_empty_directory(tmp_path: Path) -> tuple[Any, Path, Path]:
    """A collection whose table lists an empty directory ``empty`` beside the files."""
    root = write_files(tmp_path / "evidence" / ARTIFACT, FILES)
    (root / "empty").mkdir()
    cases = tmp_path / "cases"
    case_dir = write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(ARTIFACT, "file_collection", root)]}],
    )
    give_table(case_dir, root)
    return make_context(cases), case_dir, root


def test_an_empty_directory_that_can_no_longer_be_listed_does_not_leave_the_table_trusted(tmp_path: Path, deny: Deny) -> None:
    """Nothing in it can be seen, so the inventory looks unchanged; what may have been added beneath it could not be told."""
    context, _case_dir, root = _case_with_an_empty_directory(tmp_path)
    deny(root / "empty")

    _unreadable(context, "read_evidence_file", _read("a.txt"), path="empty", tmp_path=tmp_path)


def test_an_unrelated_file_that_cannot_be_read_still_leaves_the_table_trusted_when_every_directory_lists(tmp_path: Path, deny: Deny) -> None:
    """The inventory is names and kinds, which a file without read permission still has."""
    context, _case_dir, root = _case_with_an_empty_directory(tmp_path)
    deny(root / "b.txt")

    assert ok(context, "read_evidence_file", _read("a.txt"))["content"] == "alpha\n"


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need a privilege on Windows")
def test_an_adhoc_query_never_opens_a_transaction_log_that_leads_out_of_the_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path / "outside-secret.bin"
    outside.write_bytes(b"regf-outside")
    root = tmp_path / "evidence" / "reg"
    root.mkdir(parents=True)
    (root / "SYSTEM").write_bytes(HIVE_BYTES)
    (root / "SYSTEM.LOG1").symlink_to(outside)
    cases = tmp_path / "cases"
    write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("registry-001", "registry_dir", root)]}],
    )
    context = with_tools(make_context(cases), install_fake_recmd(tmp_path, {"SYSTEM": {"--sk": ["Key: ROOT\\Run"]}}))
    opened: list[str] = []
    real_open = Path.open

    def recording(self: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- mirrors Path.open
        opened.append(os.path.realpath(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", recording)

    body = error(
        context, "query_registry_adhoc", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "registry-001", "mode": "key", "query": "Run"}
    )

    assert body["error_code"] == "E_EVIDENCE_PATH_INVALID"
    assert os.path.realpath(outside) not in opened


@pytest.mark.parametrize(
    "tool", ["read_evidence_file", "list_evidence_files", pytest.param("search_strings", marks=requires_rg), "query_registry_adhoc"]
)
def test_an_artifact_whose_root_cannot_be_examined_is_unreadable_not_internal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """The first look at the evidence is part of reading it: an I/O error there names the artifact, as ``.``."""
    if tool == "query_registry_adhoc":
        root = write_files(tmp_path / "evidence" / "reg", {"SOFTWARE": HIVE_BYTES})
        artifact_id, kind = "registry-001", "registry_dir"
    else:
        root = write_files(tmp_path / "evidence" / ARTIFACT, FILES)
        artifact_id, kind = ARTIFACT, "file_collection"
    cases = tmp_path / "cases"
    write_case(
        cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(artifact_id, kind, root)]}]
    )
    context = make_context(cases)
    if tool == "search_strings":
        context = with_rg(context, tmp_path)
    if tool == "query_registry_adhoc":
        context = with_tools(context, install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: ROOT\\Run"]}}))
    real_stat = Path.stat

    def stat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:  # noqa: ANN401 -- mirrors Path.stat
        if self == root:
            raise OSError(errno.EIO, "Input/output error", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    arguments: dict[str, Any] = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id}
    arguments.update(
        {
            "read_evidence_file": {"path": "a.txt"},
            "list_evidence_files": {},
            "search_strings": {"pattern": "alpha"},
            "query_registry_adhoc": {"mode": "key", "query": "Run"},
        }[tool]
    )

    body = error(context, tool, arguments)

    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"
    # The ad-hoc query adds the tool version it asked for to every error, so only the three fields of this error are compared.
    assert {key: body["details"][key] for key in ("artifact_id", "path", "reason")} == {
        "artifact_id": artifact_id,
        "path": ".",
        "reason": "Input/output error",
    }


@pytest.mark.parametrize(
    ("glob", "reaches_sub"),
    [("a.txt", False), ("*.txt", False), ("b*", False), ("s*/*.txt", True), ("sub/*.txt", True), ("**/*.txt", True), ("sub/**", True)],
)
def test_a_glob_only_has_to_list_the_directories_it_enters(tmp_path: Path, deny: Deny, glob: str, reaches_sub: bool) -> None:  # noqa: FBT001
    """An unreadable subtree the pattern never reaches does not stop the listing; one it enters does."""
    context, _case_dir, root = evidence_case(tmp_path, FILES)
    deny(root / "sub")
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "glob": glob}

    if reaches_sub:
        _unreadable(context, "list_evidence_files", arguments, path="sub", tmp_path=tmp_path)
    else:
        listed = ok(context, "list_evidence_files", arguments)
        assert listed["items"], glob
        assert all(not item["path"].startswith("sub") for item in listed["items"])


@pytest.mark.parametrize("glob", ["sub/c.txt", "s*/c.txt", "sub/missing.txt"])
def test_a_literal_lookup_under_a_directory_that_cannot_be_listed_is_unreadable_not_an_empty_match(tmp_path: Path, deny: Deny, glob: str) -> None:
    """``Path.glob`` answers such a lookup with nothing, so the listing has to look the name up itself."""
    if deny.variant == "substitute":  # type: ignore[attr-defined]
        pytest.skip("the substitute only refuses listing, so the OS still answers the lookup; a directory without access needs real permissions")
    context, _case_dir, root = evidence_case(tmp_path, FILES)
    deny(root / "sub")

    _unreadable(
        context,
        "list_evidence_files",
        {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "glob": glob},
        path="sub",
        tmp_path=tmp_path,
    )


@pytest.mark.parametrize(
    ("glob", "expected"), [("missing.txt", []), ("sub/missing.txt", []), ("sub/c.txt", ["sub/c.txt"]), ("s*/c.txt", ["sub/c.txt"])]
)
def test_a_literal_lookup_that_can_be_made_finds_the_name_or_nothing_as_before(tmp_path: Path, glob: str, expected: list[str]) -> None:
    context, _case_dir, _root = evidence_case(tmp_path, FILES)

    listed = ok(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "glob": glob})

    assert [item["path"] for item in listed["items"]] == expected


@pytest.mark.parametrize("tool", [pytest.param("search_strings", marks=requires_rg), "read_evidence_file"])
def test_a_failure_to_look_for_links_under_a_trusted_table_is_unreadable_naming_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """The link scan that decides whether the table may be used reads each entry's status: that read is guarded too."""
    context, case_dir, root = evidence_case(tmp_path, FILES)
    context = with_rg(context, tmp_path)
    give_table(case_dir, root)
    real_lstat = Path.lstat

    def lstat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:  # noqa: ANN401 -- mirrors Path.lstat
        if self == root / "a.txt":
            raise OSError(errno.EIO, "Input/output error", str(self))
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    fault_entries(monkeypatch, {root / "a.txt": {"stat": raise_eio}})
    arguments: dict[str, Any] = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT}
    arguments.update({"search_strings": {"pattern": "alpha"}, "read_evidence_file": {"path": "b.txt"}}[tool])

    body = error(context, tool, arguments)

    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"
    assert body["details"]["path"] == "a.txt"
    assert body["details"]["reason"] == "Input/output error"
