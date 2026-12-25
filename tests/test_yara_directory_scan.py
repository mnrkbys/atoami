# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``yara_x.scan`` over a directory of an artifact, or all of it (docs/design/14-quality-and-ops.md 14.56 YRS-008 to YRS-013, ADR-0170).

Acceptance goes through the tool's handler with the worker start replaced by a fake process; the worker runs for real
against the executable stub of ``tests/test_file_jobs.py`` in place of ``yr``, which records every run it is given.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job, result_jsonl_path
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_memory, adhoc_result
from atoami.mcp.evidence_files import LIST_EVIDENCE_FILES_TOOL
from atoami.runners.files import file_job, yara_rule_sets
from atoami.runners.memory import adhoc_worker
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, give_table, write_files
from tests.mcp_harness import make_context, write_case
from tests.test_file_jobs import ARTIFACT_ID, RULES, _fake_yr, _finish_record, _rows, _runs, _with_tools
from tests.test_mcp_adhoc_memory import _failure, _spawn_with

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

FILES: dict[str, bytes | str] = {
    "top.bin": b"top level",
    "dir/a.bin": b"in dir",
    "dir/sub/b.bin": b"in sub",
    "other/c.bin": b"elsewhere",
}


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


def _case(
    tmp_path: Path,
    yr: Path,
    files: dict[str, bytes | str] | None = None,
    *,
    empty_dirs: tuple[str, ...] = (),
    links: dict[str, str | Path] | None = None,
    table: bool = True,
) -> tuple[McpContext, Path, Path]:
    """A case whose ``file_collection`` is written, with its links, before it is registered, so that it is what it was when registered."""
    root = write_files(tmp_path / "evidence" / ARTIFACT_ID, FILES if files is None else files)
    for name in empty_dirs:
        (root / name).mkdir(parents=True, exist_ok=True)
    for name, target in (links or {}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        try:
            (root / name).symlink_to(target)
        except OSError:
            pytest.skip("this platform cannot create symbolic links here")
    entry = {"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(ARTIFACT_ID, "file_collection", root)]}
    case_dir = write_case(tmp_path / "cases", CASE_ID, hosts=[entry])
    if table:
        give_table(case_dir, root)
    context = _with_tools(make_context(tmp_path / "cases"), tmp_path, {"yara_x": str(yr)})
    return context, case_dir, root


def _accept(context: McpContext, monkeypatch: pytest.MonkeyPatch, *, path: str | None = "dir", tool: str = "yara_x.scan") -> str:
    arguments: dict[str, Any] = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": ARTIFACT_ID,
        "tool": tool,
        "args": {"rules": RULES} if tool == "yara_x.scan" else {},
    }
    if path is not None:
        arguments["path"] = path
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments).operation_id


def _run(context: McpContext, case_dir: Path, operation_id: str, **limits: Any) -> Any:  # noqa: ANN401 -- the worker's end
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=limits.get("timeout_seconds", 30.0),
        max_rows=limits.get("max_rows", 1000),
    )


def _result(context: McpContext, operation_id: str) -> dict[str, Any]:
    return adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()


def _printed(root: Path, *names: str) -> list[str]:
    """What ``yr`` prints for the files it matched: one ndjson line per file, with its absolute path."""
    return [json.dumps({"path": str(root / name), "rules": [{"identifier": "hello", "tags": [], "strings": []}]}) for name in names]


def _targets(case_dir: Path, operation_id: str) -> list[str]:
    return (job_dir(case_dir, operation_id) / "targets.txt").read_text(encoding="utf-8").splitlines()


def _scan_run(argvfile: Path) -> dict[str, Any]:
    return next(run for run in _runs(argvfile) if run["argv"][1] == "scan")


def _finish_details(case_dir: Path, operation_id: str) -> dict[str, Any]:
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        row = conn.execute(
            "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_analysis_finish'", (operation_id,)
        ).fetchone()
    return json.loads(row[0] or "{}")


# --- YRS-008: what a request may name ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "listed"),
    [
        pytest.param("dir", ["dir/a.bin", "dir/sub/b.bin"], id="directory"),
        pytest.param(None, ["dir/a.bin", "dir/sub/b.bin", "other/c.bin", "top.bin"], id="omitted"),
        pytest.param("", ["dir/a.bin", "dir/sub/b.bin", "other/c.bin", "top.bin"], id="empty-string"),
        pytest.param("dir/sub", ["dir/sub/b.bin"], id="nested-directory"),
    ],
)
def test_a_directory_or_no_path_scans_every_regular_file_below_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str | None, listed: list[str]
) -> None:
    """YRS-008: the files go to ``yr`` as a scan list, never ``--recursive``, and the rows say which file matched, by its relative path."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, root = _case(tmp_path, yr)
    plan = json.loads(Path(os.environ["FAKE_YR_PLAN"]).read_text(encoding="utf-8"))
    plan["output"] = _printed(Path(os.path.realpath(root)), listed[0], listed[-1])
    Path(os.environ["FAKE_YR_PLAN"]).write_text(json.dumps(plan), encoding="utf-8")

    operation_id = _accept(context, monkeypatch, path=path)
    end = _run(context, case_dir, operation_id)

    assert end.end is AdhocJobEnd.COMPLETED
    real = Path(os.path.realpath(root))
    assert _targets(case_dir, operation_id) == [str(real / name) for name in listed]
    argv = _scan_run(argvfile)["argv"]
    assert "--recursive" not in argv
    assert argv[-2:] == ["rules.yarc", "targets.txt"]
    assert argv[-3] == "--scan-list"
    assert [row["path"] for row in _rows(case_dir, operation_id)] == [listed[0], listed[-1]]
    assert read_job(case_dir, operation_id)["path"] == (path or "")


def test_an_empty_directory_completes_with_no_rows_and_starts_no_yr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-008: nothing to scan is no ``yr`` and no row, and the result says so."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, _root = _case(tmp_path, yr, empty_dirs=("void",))

    operation_id = _accept(context, monkeypatch, path="void")
    end = _run(context, case_dir, operation_id)

    assert end.end is AdhocJobEnd.COMPLETED
    assert _runs(argvfile) == []
    assert result_jsonl_path(case_dir, operation_id).read_text(encoding="utf-8") == ""
    result = _result(context, operation_id)
    assert (result["items"], result["result_count"], result["truncated"]) == ([], 0, False)
    assert result["input"] == {"artifact_id": ARTIFACT_ID, "path": "void", "file_count": 0, "total_bytes": 0, "sha256": None}


@pytest.mark.parametrize("path", [None, "dir"])
def test_another_tool_still_reads_one_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str | None) -> None:
    """YRS-008: only ``yara_x.scan`` takes a directory or no path; the PE tools refuse both as before."""
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, _case_dir, _root = _case(tmp_path, yr)
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _accept(context, monkeypatch, path=path, tool="yara_x.pe_header"))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "path"


# --- YRS-009: which files are listed -----------------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="NTFS holds no tab in a file name")
def test_the_files_listed_are_those_list_evidence_files_lists_without_the_links(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-009: no link is a target, inside or outside, file or directory; the targets are the regular files ``list_evidence_files`` shows below."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.bin").write_bytes(b"outside the artifact")
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    names = {"with space.bin": b"a", " leading.bin": b"b", "trailing .bin": b"c", "tab\there.bin": b"d", "日本語.bin": b"e"}
    context, case_dir, root = _case(
        tmp_path,
        yr,
        {**FILES, **{f"odd/{name}": content for name, content in names.items()}},
        links={
            "odd/link-to-file-inside": "../top.bin",
            "odd/link-to-file-outside": outside / "secret.bin",
            "odd/link-to-dir-inside": "../dir",
            "odd/link-to-dir-outside": outside,
        },
    )

    operation_id = _accept(context, monkeypatch, path="odd")
    end = _run(context, case_dir, operation_id)

    assert end.end is AdhocJobEnd.COMPLETED
    real = Path(os.path.realpath(root))
    listed = LIST_EVIDENCE_FILES_TOOL.handler(
        context, {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT_ID, "path": "odd", "glob": "**/*"}
    ).model_dump()["items"]
    # ``list_evidence_files`` names a link by what it points at (a link to ``top.bin`` is listed as ``top.bin``), so only what it lists
    # under the directory itself is a file of the directory: that is the regular files, which are the targets.
    under = [item["path"] for item in listed if not item["is_dir"] and item["path"].startswith("odd/")]
    assert _targets(case_dir, operation_id) == sorted(str(real / path) for path in under)
    assert sorted(Path(line).name for line in _targets(case_dir, operation_id)) == sorted(names)
    assert "--recursive" not in _scan_run(argvfile)["argv"]


def test_a_file_name_with_a_line_break_fails_the_job_before_yr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-009: a name that cannot be one line of the list is ``E_EVIDENCE_PATH_INVALID`` naming the file; ``yr`` is not started."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    try:
        context, case_dir, _root = _case(tmp_path, yr, {**FILES, "dir/two\nlines.bin": b"x"})
    except OSError:
        pytest.skip("this platform has no line break in a file name")

    operation_id = _accept(context, monkeypatch, path="dir")
    end = _run(context, case_dir, operation_id)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_EVIDENCE_PATH_INVALID")
    assert _finish_details(case_dir, operation_id)["path"] == "dir/two\nlines.bin"
    assert _runs(argvfile) == []
    assert not result_jsonl_path(case_dir, operation_id).exists()


# --- YRS-010: a row's path ---------------------------------------------------------------------------------------------


def test_a_rows_path_is_relative_to_the_artifact_and_names_no_server_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-010: a match in a subdirectory is ``dir/sub/b.bin``, with ``/`` between the parts."""
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, root = _case(tmp_path, yr)
    plan_path = Path(os.environ["FAKE_YR_PLAN"])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["output"] = _printed(Path(os.path.realpath(root)), "dir/sub/b.bin")
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    operation_id = _accept(context, monkeypatch, path="dir")
    _run(context, case_dir, operation_id)

    rows = _result(context, operation_id)["items"]
    assert [row["path"] for row in rows] == ["dir/sub/b.bin"]
    assert str(tmp_path) not in json.dumps(rows)


# --- YRS-011 / YRS-011a: integrity -------------------------------------------------------------------------------------


def test_a_changed_file_below_the_directory_fails_the_job_before_yr_and_one_elsewhere_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """YRS-011: with an integrity table, a file the scan would read that changed is ``E_INPUT_HASH_MISMATCH``, no ``yr``, no rows; a file outside is not read."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, root = _case(tmp_path, yr)
    elsewhere = _accept(context, monkeypatch, path="dir")
    (root / "other" / "c.bin").write_bytes(b"changed, but not below dir")

    assert _run(context, case_dir, elsewhere).end is AdhocJobEnd.COMPLETED

    changed = _accept(context, monkeypatch, path="dir")
    (root / "dir" / "sub" / "b.bin").write_bytes(b"changed below dir")
    argvfile.unlink()

    end = _run(context, case_dir, changed)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_INPUT_HASH_MISMATCH")
    assert _finish_details(case_dir, changed)["path"] == "dir/sub/b.bin"
    assert _runs(argvfile) == []
    assert not result_jsonl_path(case_dir, changed).exists()


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="a file's mode does not keep a reader out here")
def test_a_file_that_cannot_be_read_fails_the_job_naming_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-011: ``E_EVIDENCE_UNREADABLE`` with the file's ``path``; ``yr`` is not started and no row is kept."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, root = _case(tmp_path, yr)
    operation_id = _accept(context, monkeypatch, path="dir")
    (root / "dir" / "a.bin").chmod(0)
    try:
        end = _run(context, case_dir, operation_id)
    finally:
        (root / "dir" / "a.bin").chmod(0o644)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_EVIDENCE_UNREADABLE")
    assert _finish_details(case_dir, operation_id)["path"] == "dir/a.bin"
    assert _runs(argvfile) == []
    assert not result_jsonl_path(case_dir, operation_id).exists()


def test_without_an_integrity_table_the_whole_artifact_is_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-011a: nothing changed completes; a file outside the directory that changed is a mismatch of the artifact, and ``yr`` is not started."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, root = _case(tmp_path, yr, table=False)
    intact = _accept(context, monkeypatch, path="dir")
    assert _run(context, case_dir, intact).end is AdhocJobEnd.COMPLETED

    argvfile.unlink()
    changed = _accept(context, monkeypatch, path="dir")
    (root / "other" / "c.bin").write_bytes(b"changed outside dir")
    end = _run(context, case_dir, changed)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_INPUT_HASH_MISMATCH")
    assert _runs(argvfile) == []


# --- YRS-012: bounds ---------------------------------------------------------------------------------------------------


def test_the_time_limit_counts_from_the_verification_and_a_stop_is_seen_during_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-012: the check handed to the verification raises ``E_ADHOC_TIMEOUT`` past the job's time and the cancellation once a stop was asked; ``yr`` is never started."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, _root = _case(tmp_path, yr)
    stop = {"asked": False}

    def verify(_target: object, _files: object, check: Any) -> dict[Path, str]:  # noqa: ANN401 -- the deadline's check
        time.sleep(0.05)
        check()
        return {}

    monkeypatch.setattr(file_job, "verify_files", verify)
    monkeypatch.setattr(adhoc_worker, "current_operation_canceled", lambda: stop["asked"])

    slow = _accept(context, monkeypatch, path="dir")
    timed_out = _run(context, case_dir, slow, timeout_seconds=0.01)
    stop["asked"] = True
    canceled = _accept(context, monkeypatch, path="dir")
    stopped = _run(context, case_dir, canceled)

    assert (timed_out.end, timed_out.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert (stopped.end, stopped.error_code) == (AdhocJobEnd.FAILED, "E_CANCELED_BY_USER")
    assert _runs(argvfile) == []


def test_more_matches_than_max_rows_complete_truncated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-012: the rows stop at ``max_rows`` and the job completes with ``truncated: true``."""
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, root = _case(tmp_path, yr)
    plan_path = Path(os.environ["FAKE_YR_PLAN"])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["output"] = _printed(Path(os.path.realpath(root)), "dir/a.bin", "dir/sub/b.bin")
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    operation_id = _accept(context, monkeypatch, path="dir")
    end = _run(context, case_dir, operation_id, max_rows=1)

    assert end.end is AdhocJobEnd.COMPLETED
    result = _result(context, operation_id)
    assert (result["result_count"], result["truncated"]) == (1, True)


# --- YRS-013: the shape of a result ------------------------------------------------------------------------------------


def test_a_directory_job_reports_how_many_files_and_bytes_it_read_and_a_file_job_reports_one_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """YRS-013: ``input`` of a directory job has the counts and a null ``sha256``; that of a one-file job is as it was; the finish record has the counts."""
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, _root = _case(tmp_path, yr)

    directory = _accept(context, monkeypatch, path="dir")
    single = _accept(context, monkeypatch, path="dir/a.bin")
    for operation_id in (directory, single):
        assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    context = replace(context)  # the same server, asked again

    assert _result(context, directory)["input"] == {
        "artifact_id": ARTIFACT_ID,
        "path": "dir",
        "file_count": 2,
        "total_bytes": len(b"in dir") + len(b"in sub"),
        "sha256": None,
    }
    file_input = _result(context, single)["input"]
    assert set(file_input) == {"artifact_id", "path", "sha256"}
    assert file_input["path"] == "dir/a.bin"
    assert file_input["sha256"]
    details = _finish_details(case_dir, directory)
    assert (details["file_count"], details["total_bytes"], details["input_sha256"]) == (2, len(b"in dir") + len(b"in sub"), None)
    assert _finish_record(case_dir, directory)[0] == "success"


# --- what the review of the first version found -------------------------------------------------------------------------


def test_a_line_break_anywhere_in_a_path_fails_the_job_before_yr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-009: a line break in a directory's name, not only the file's, would split a line of the list, so it fails the job; ``yr`` is not started.

    The second shape is the dangerous one: a directory named so that what follows the break is the absolute path of a file
    outside the artifact, which ``yr`` would then read as a line of its own.
    """
    outside = tmp_path / "outside-secret.bin"
    outside.write_bytes(b"outside the artifact")
    forged = f"dir/break\n{str(outside).lstrip('/')}"
    for files, shown in (({**FILES, "dir/br\neak/f.bin": b"x"}, "dir/br\neak/f.bin"), ({**FILES, forged: b"inside"}, forged)):
        case_root = tmp_path / str(len(shown))
        case_root.mkdir()
        yr, argvfile = _fake_yr(case_root, monkeypatch, {})
        try:
            context, case_dir, _root = _case(case_root, yr, files)
        except OSError:
            pytest.skip("this platform has no line break in a file name")

        operation_id = _accept(context, monkeypatch, path="dir")
        end = _run(context, case_dir, operation_id)

        assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_EVIDENCE_PATH_INVALID")
        assert _finish_details(case_dir, operation_id)["path"] == shown
        assert _runs(argvfile) == []
        assert str(case_root) not in _finish_record(case_dir, operation_id)[2]


@pytest.mark.skipif(os.name == "nt", reason="NTFS holds no line break in a file name")
def test_a_line_break_in_the_artifact_s_own_path_fails_the_job_without_naming_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-009: the artifact's directory is a part of every line of the list too."""
    base = tmp_path / "ro\not"
    base.mkdir()
    yr, argvfile = _fake_yr(base, monkeypatch, {})
    try:
        context, case_dir, _root = _case(base, yr)
    except OSError:
        pytest.skip("this platform has no line break in a file name")

    operation_id = _accept(context, monkeypatch, path="dir")
    end = _run(context, case_dir, operation_id)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_EVIDENCE_PATH_INVALID")
    assert _runs(argvfile) == []
    assert str(base) not in _finish_record(case_dir, operation_id)[2]


def test_a_junction_is_not_entered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-009: a Windows junction is a directory link that is not a symbolic link, so the walk leaves it out by name (checked here with the test standing in for the OS)."""
    for name in ("keep/a.bin", "junction/b.bin", "keep/deeper/junction/c.bin"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path).name == "junction")

    assert [path.relative_to(tmp_path).as_posix() for path in yara_rule_sets.scan_targets(tmp_path)] == ["keep/a.bin"]


@pytest.mark.skipif(os.name != "nt", reason="a junction is a Windows reparse point")
def test_a_real_junction_to_outside_the_artifact_is_not_scanned(tmp_path: Path) -> None:
    """YRS-009 (Windows): the files behind a junction that leaves the directory are not targets."""
    import _winapi  # noqa: PLC0415 -- Windows only

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.bin").write_bytes(b"outside")
    inside = tmp_path / "artifact"
    (inside / "sub").mkdir(parents=True)
    (inside / "sub" / "a.bin").write_bytes(b"inside")
    _winapi.CreateJunction(str(outside), str(inside / "sub" / "junction"))

    assert [path.relative_to(inside).as_posix() for path in yara_rule_sets.scan_targets(inside)] == ["sub/a.bin"]


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="a directory's mode does not keep a reader out here")
def test_a_directory_that_cannot_be_listed_fails_the_job_with_the_details_of_the_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-011: an unreadable directory is ``E_EVIDENCE_UNREADABLE`` with the same ``details`` a refused read has; ``yr`` is not started."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, root = _case(tmp_path, yr)
    operation_id = _accept(context, monkeypatch, path="dir")
    (root / "dir" / "sub").chmod(0)
    try:
        end = _run(context, case_dir, operation_id)
    finally:
        (root / "dir" / "sub").chmod(0o755)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_EVIDENCE_UNREADABLE")
    details = _finish_details(case_dir, operation_id)
    assert details["path"] == "dir/sub"
    assert details["artifact_id"] == ARTIFACT_ID
    assert details["reason"]
    assert _runs(argvfile) == []
