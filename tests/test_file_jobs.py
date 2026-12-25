# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Ad-hoc jobs that read one file of an artifact, and ``yara_x.scan`` (docs/design/14-quality-and-ops.md 14.53, ADR-0167).

Acceptance (AFT-001 to AFT-006, AFT-014) is exercised through the tool's handler with the worker start replaced by a fake
process; the worker (AFT-007 to AFT-012) runs for real against an executable Python stub in place of ``yr``, which records
the argv and the working directory of every run it is given.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import adhoc_jobs, adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job, result_jsonl_path
from atoami.core.integrity import sha256_of_file
from atoami.core.operation_log import has_operation_entry, operation_log_path
from atoami.mcp import adhoc_memory, adhoc_result
from atoami.mcp.access_log import access_log_path
from atoami.mcp.errors import ToolFailure
from atoami.runners.files import yara_x
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, evidence_case, give_table, write_files
from tests.mcp_harness import make_context, write_case
from tests.test_mcp_adhoc_memory import _failure, _spawn_with, _write_warmup, unavailable_message

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

ARTIFACT_ID = "file_collection-001"
TOOL = "yara_x.scan"
RULES = 'rule hello { strings: $a = "hello" condition: $a }'
FILES = {"dir/sample.bin": b"hello world", "other.txt": b"other"}


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the 5-second start watch from costing the suite real time."""
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


# The stub: ``--version`` answers like yr, ``compile`` and ``scan`` record their argv and working directory and then do what the plan says.
_FAKE_YR = """
import json, os, sys, time

plan = json.loads(open(os.environ["FAKE_YR_PLAN"], encoding="utf-8").read())
args = sys.argv[1:]
if args[:1] == ["--version"]:
    time.sleep(plan.get("version_delay", 0))
    print("yara-x-cli 9.9.9")
    raise SystemExit(0)
with open(plan["argvfile"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": sys.argv, "cwd": os.getcwd()}) + "\\n")
if args[0] == "compile":
    time.sleep(plan.get("compile_delay", 0))
    if plan.get("compile_stderr"):
        # Like yr, the diagnostic names the rules file the way the command line gave it.
        sys.stderr.write("error[E001]: syntax error\\n --> " + args[-1] + ":1:10\\n" + plan["compile_stderr"])
        raise SystemExit(1)
    # What a compiled rule is made of: the rule files, and the file a rule file's ``include "..."`` line reads.
    sources = [name for name in args[args.index("--output") + 2 :] if os.path.isfile(name)]
    # Like yr, a relative include is looked for in the --include-dir directories, or in the working directory when there are none.
    search = [args[i + 1] for i, arg in enumerate(args) if arg == "--include-dir"] or [os.getcwd()]
    data = b"compiled"
    for name in sources:
        text = open(name, "rb").read()
        data += text
        for line in text.decode("utf-8", "replace").splitlines():
            if line.startswith('include "'):
                target = line.split('"')[1]
                found = [os.path.join(d, target) for d in search if os.path.isfile(os.path.join(d, target))]
                if os.path.isabs(target):
                    found = [target]
                if not found:
                    sys.stderr.write("error[E043]: include file not found: " + target + "\\n")
                    raise SystemExit(1)
                data += open(found[0], "rb").read()
    with open(args[args.index("--output") + 1], "wb") as handle:
        handle.write(data)
    raise SystemExit(0)
for line in plan.get("output", []):
    print(line)
    sys.stdout.flush()
if plan.get("hang"):
    time.sleep(plan["hang"])
if plan.get("stderr"):
    sys.stderr.write(plan["stderr"])
raise SystemExit(plan.get("exit_code", 0))
"""


def _fake_yr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any]) -> tuple[Path, Path]:
    """The stub as a real executable the worker starts directly; returns it and the file that records its runs."""
    argvfile = tmp_path / "yr-runs.jsonl"
    script = tmp_path / "fake-yr.py"
    script.write_text(f"#!{sys.executable}\n{_FAKE_YR}", encoding="utf-8")
    plan_path = tmp_path / "yr-plan.json"
    plan_path.write_text(json.dumps({"argvfile": str(argvfile), **plan}), encoding="utf-8")
    monkeypatch.setenv("FAKE_YR_PLAN", str(plan_path))
    if os.name == "nt":
        launcher = tmp_path / "fake-yr.bat"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "%~dpn0.py" %*\r\n', encoding="utf-8")
        return launcher, argvfile
    script.chmod(0o755)
    return script, argvfile


def _runs(argvfile: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in argvfile.read_text(encoding="utf-8").splitlines()] if argvfile.exists() else []


def stub_tool_files(tmp_path: Path, tools: dict[str, str]) -> dict[str, str]:
    """``tools`` with every path that names no file replaced by an empty stub file.

    Acceptance looks for the executable (ADR-0173), so a path no test runs still has to name a file. A path that exists is kept
    (a script that is run, or the directory of a rule set such as ``yara_forge``).
    """
    present: dict[str, str] = {}
    for key, value in tools.items():
        if Path(value).exists():
            present[key] = value
            continue
        stub = tmp_path / "stub-tools" / key
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text("", encoding="utf-8")
        present[key] = str(stub)
    return present


def _with_tools(context: McpContext, tmp_path: Path, tools: dict[str, str]) -> McpContext:
    path = tmp_path / "tools.yaml"
    path.write_text(yaml.safe_dump({"tools": stub_tool_files(tmp_path, tools)}), encoding="utf-8")
    return replace(context, tools_config_path=path)


def _file_case(
    tmp_path: Path, yr: Path | str = "/tools/yr", *, files: dict[str, bytes | str] | None = None, table: bool = True
) -> tuple[McpContext, Path, Path]:
    """A case whose ``file_collection`` holds real files, an integrity table for it when ``table``, and ``tools.yara_x`` set."""
    context, case_dir, root = evidence_case(tmp_path, FILES if files is None else files)
    if table:
        give_table(case_dir, root)
    return _with_tools(context, tmp_path, {"yara_x": str(yr)}), case_dir, root


def _arguments(**overrides: object) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": ARTIFACT_ID,
        "path": "dir/sample.bin",
        "tool": TOOL,
        "args": {"rules": RULES},
    }
    arguments.update(overrides)
    return arguments


def _start(context: McpContext, **overrides: object) -> Any:  # noqa: ANN401 -- the tool's result model
    return adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(**overrides))


def _nothing_accepted(case_dir: Path) -> bool:
    """Neither an acceptance record nor a job directory exists."""
    no_record = not operation_log_path(case_dir).exists() or not any(
        has_operation_entry(case_dir=case_dir, event_type="operation_accepted", result_status="success", operation_id=name)
        for name in adhoc_jobs._job_directories(case_dir)  # noqa: SLF001
    )
    return no_record and adhoc_jobs._job_directories(case_dir) == []  # noqa: SLF001


def _accept_and_run(  # noqa: PLR0913 -- the case, the stub's plan, the request, and the worker's two bounds
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan: dict[str, Any],
    *,
    arguments: dict[str, Any] | None = None,
    table: bool = True,
    timeout_seconds: float = 30.0,
    max_rows: int = 1000,
    before_run: Any = None,  # noqa: ANN401 -- a callable taking (case_dir, root)
) -> tuple[McpContext, Path, Path, str, Any, Path]:
    """Accept a job through the tool, then run its worker in this process; returns the context, case, root, operation, end and the stub's record."""
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, plan)
    context, case_dir, root = _file_case(tmp_path, yr, table=table)
    with monkeypatch.context() as patched:
        # The detached worker is not started; the worker below runs in this process, with the real process start.
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, {**_arguments(), **(arguments or {})}).operation_id
    if before_run is not None:
        before_run(case_dir, root)
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=timeout_seconds,
        max_rows=max_rows,
    )
    return context, case_dir, root, operation_id, end, argvfile


def _finish_record(case_dir: Path, operation_id: str) -> tuple[str, str | None, str | None]:
    """(result_status, error_code, message) of the ``adhoc_analysis_finish`` record."""
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        return conn.execute(
            "SELECT result_status, error_code, message FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_analysis_finish'",
            (operation_id,),
        ).fetchone()


def _rows(case_dir: Path, operation_id: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in result_jsonl_path(case_dir, operation_id).read_text(encoding="utf-8").splitlines()]


def _scan_line(rules: list[dict[str, Any]]) -> str:
    return json.dumps({"path": "sample.bin", "rules": rules})


# --- AFT-001: what the request names ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        pytest.param({"tool": "yara_x.pe_header", "args": {}, "path": None}, "E_ADHOC_PARAM_INVALID", id="no-path-for-another-tool"),
        pytest.param({"tool": "yara_x.pe_header", "args": {}, "path": "dir"}, "E_ADHOC_PARAM_INVALID", id="directory-for-another-tool"),
        pytest.param({"path": "dir/missing.bin"}, "E_EVIDENCE_NOT_FOUND", id="missing"),
        pytest.param({"path": "dir/../other.txt"}, "E_EVIDENCE_PATH_INVALID", id="dot-dot"),
        pytest.param({"path": "/etc/hostname"}, "E_EVIDENCE_PATH_INVALID", id="absolute"),
        pytest.param({"path": "dir\\sample.bin"}, "E_EVIDENCE_PATH_INVALID", id="backslash"),
    ],
)
def test_a_path_that_names_no_file_of_the_artifact_is_refused_and_accepts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, object], code: str
) -> None:
    """AFT-001: the path rules are ``read_evidence_file``'s; a directory is the request's fault; nothing is recorded or created."""
    context, case_dir, _root = _file_case(tmp_path)
    workers = _spawn_with(monkeypatch, "idle")
    arguments = _arguments(**overrides)
    if overrides.get("path", "") is None:
        del arguments["path"]

    failure = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments))

    assert failure.error_object.error_code == code
    assert _nothing_accepted(case_dir)
    assert workers == []


def test_a_link_that_leaves_the_artifact_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-001: a path that resolves outside the artifact is ``E_EVIDENCE_PATH_INVALID``."""
    context, case_dir, root = _file_case(tmp_path)
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")
    try:
        (root / "escape.bin").symlink_to(outside)
    except OSError:
        pytest.skip("this platform cannot create symbolic links here")
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, path="escape.bin"))

    assert failure.error_object.error_code == "E_EVIDENCE_PATH_INVALID"
    assert _nothing_accepted(case_dir)


def test_a_volatility_tool_refuses_a_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-001: the tools that read the whole ``memory_dir`` take no ``path``."""
    memory_dir = write_files(tmp_path / "evidence" / "mem1", {"memory.raw": b"image bytes"})
    entry = {"host_id": "h1", "hostname": None, "os": "windows", "artifacts": [artifact_entry("mem1", "memory_dir", memory_dir)]}
    case_dir = write_case(tmp_path / "cases", "c1", hosts=[entry])
    _write_warmup(case_dir, memory_dir / "memory.raw")
    context = _with_tools(make_context(tmp_path / "cases"), tmp_path, {"volatility3": str(tmp_path / "vol")})
    _spawn_with(monkeypatch, "idle")
    arguments = {"case_id": "c1", "host_id": "h1", "artifact_id": "mem1", "tool": "windows.memmap.Memmap", "args": {"pid": 4}}

    accepted = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)
    refused = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, {**arguments, "path": "memory.raw"}))

    assert accepted.operation_id
    assert refused.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert refused.error_object.details["field"] == "path"
    assert len(adhoc_jobs._job_directories(case_dir)) == 1  # noqa: SLF001 -- only the accepted job


# --- AFT-002 / AFT-003: what can be the target, with no warm-up ---------------------------------------------------------


def test_the_artifacts_whose_files_can_be_read_are_accepted_without_any_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-002 / AFT-003: a ``file_collection`` (never analyzed), a ``derived_files`` and an extracted artifact are targets."""
    context, case_dir, _root = _file_case(tmp_path)
    extra = {
        "dump-001": (
            "derived_files",
            {"derived_from": {"artifact_id": "mem1", "operation_id": "op-1", "tool": "windows.dumpfiles.DumpFiles", "args": {}}},
        ),
        "evtx_dir-001": ("evtx_dir", {"derived_from": {"artifact_id": "disk-1", "partition_key": "p1"}}),
    }
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    for artifact_id, (artifact_type, metadata) in extra.items():
        root = write_files(tmp_path / "evidence" / artifact_id, {"dir/sample.bin": b"hello"})
        manifest["hosts"][0]["artifacts"].append(artifact_entry(artifact_id, artifact_type, root, metadata=metadata))
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    _spawn_with(monkeypatch, "idle")
    context = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    context.mcp_config.mcp.adhoc.files.max_concurrent = 3

    accepted = [_start(context, artifact_id=name).operation_id for name in (ARTIFACT_ID, *extra)]

    assert len(set(accepted)) == 3
    assert {read_job(case_dir, operation_id)["artifact_id"] for operation_id in accepted} == {ARTIFACT_ID, *extra}


def test_a_pruned_derived_artifact_and_a_disk_image_are_not_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-002: no files to read is ``E_EVIDENCE_NOT_MATERIALIZED``; a ``disk_image`` holds no file a tool reads."""
    context, case_dir, _root = _file_case(tmp_path)
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    pruned = artifact_entry("prefetch_dir-001", "prefetch_dir", write_files(tmp_path / "evidence" / "gone", {"a.pf": b"x"}))
    pruned["metadata"] = {"derived_from": {"artifact_id": "disk-1", "partition_key": "p1"}}
    image = tmp_path / "evidence" / "disk.raw"
    image.write_bytes(b"disk")
    manifest["hosts"][0]["artifacts"] += [pruned, artifact_entry("disk_image-001", "disk_image", image)]
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (tmp_path / "evidence" / "gone" / "a.pf").unlink()
    (tmp_path / "evidence" / "gone").rmdir()
    _spawn_with(monkeypatch, "idle")

    not_there = _failure(lambda: _start(context, artifact_id="prefetch_dir-001", path="a.pf"))
    disk = _failure(lambda: _start(context, artifact_id="disk_image-001", path="."))

    assert not_there.error_object.error_code == "E_EVIDENCE_NOT_MATERIALIZED"
    assert disk.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert _nothing_accepted(case_dir)


# --- AFT-004: availability ----------------------------------------------------------------------------------------------


def test_the_tool_is_unavailable_without_its_path_or_when_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-004: ``tools.yara_x`` unset, or ``mcp.adhoc.yara.enabled: false``, is ``E_ADHOC_TOOL_UNAVAILABLE`` and creates nothing."""
    context, case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    unset = _with_tools(context, tmp_path, {"volatility3": "/tools/vol"})
    off = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    off.mcp_config.mcp.adhoc.yara.enabled = False

    for unavailable in (unset, off):
        assert _failure(lambda unavailable=unavailable: _start(unavailable)).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"

    assert not adhoc_jobs.adhoc_dir(case_dir).exists()


# --- AFT-005: the two kinds of job are counted apart --------------------------------------------------------------------


def test_file_jobs_and_volatility_jobs_are_counted_against_their_own_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-005: a case full of file jobs still takes a Volatility job, and the reverse."""
    memory_dir = write_files(tmp_path / "evidence" / "mem1", {"memory.raw": b"image bytes"})
    collection = write_files(tmp_path / "evidence" / ARTIFACT_ID, FILES)
    entry = {
        "host_id": HOST_ID,
        "hostname": None,
        "os": "windows",
        "artifacts": [artifact_entry("mem1", "memory_dir", memory_dir), artifact_entry(ARTIFACT_ID, "file_collection", collection)],
    }
    case_dir = write_case(tmp_path / "cases", CASE_ID, hosts=[entry])
    marker_dir = case_dir / HOST_ID / "mem1"
    marker_dir.mkdir(parents=True)
    from atoami.runners.memory import volatility  # noqa: PLC0415 -- the warm-up marker's writer is this module's

    identity = volatility._image_identity(memory_dir / "memory.raw", plugins=volatility._warm_up_plugins("windows"))  # noqa: SLF001
    (marker_dir / volatility.WORK_DIR_NAME).mkdir()
    (marker_dir / volatility.WORK_DIR_NAME / volatility.WARMUP_FILE).write_text(json.dumps(identity), encoding="utf-8")
    context = _with_tools(make_context(tmp_path / "cases"), tmp_path, {"yara_x": "/tools/yr", "volatility3": "/tools/vol"})
    limits = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    limits.mcp_config.mcp.adhoc.files.max_concurrent = 1
    limits.mcp_config.mcp.adhoc.memory.max_concurrent = 1
    _spawn_with(monkeypatch, "idle")
    plugin = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "mem1", "tool": "windows.memmap.Memmap", "args": {"pid": 4}}

    first_file = _start(limits).operation_id
    full_of_files = _failure(lambda: _start(limits))
    plugin_alongside = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(limits, plugin).operation_id
    full_of_plugins = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(limits, plugin))

    assert full_of_files.error_object.error_code == "E_ADHOC_JOB_LIMIT"
    assert full_of_files.error_object.details["running_operation_ids"] == [first_file]
    assert full_of_plugins.error_object.error_code == "E_ADHOC_JOB_LIMIT"
    assert full_of_plugins.error_object.details["running_operation_ids"] == [plugin_alongside]


# --- AFT-006: the rules -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param({"rules": ""}, id="empty"),
        pytest.param({"rules": "a" * (yara_x.MAX_RULES_BYTES + 1)}, id="too-long"),
        pytest.param({"rules": "あ" * (yara_x.MAX_RULES_BYTES // 3 + 1)}, id="too-long-in-bytes"),
        pytest.param({"rules": 'include "/etc/passwd"\nrule r { condition: true }'}, id="include-statement"),
        pytest.param({"rules": "// include\nrule r { condition: true }"}, id="include-in-comment"),
        pytest.param({"rules": 'rule r { strings: $a = "include" condition: $a }'}, id="include-in-string"),
        pytest.param({"rules": "rule includes { condition: true }"}, id="include-in-identifier"),
        pytest.param({"rules": "rule r { strings: $a = /include/ condition: $a }"}, id="include-in-regex"),
        pytest.param({"rules": RULES, "define": "a=1"}, id="argument-not-in-the-table"),
        pytest.param({"rules": RULES, "relaxed_re_syntax": "true"}, id="relaxed-not-boolean"),
        pytest.param({"rules": f"{RULES}\x00"}, id="nul"),
        pytest.param({"rules": 7}, id="rules-not-a-string"),
        pytest.param({}, id="no-rules"),
    ],
)
def test_rules_the_table_refuses_are_not_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: dict[str, Any]) -> None:
    """AFT-006: the size, the text ``include`` wherever it stands, and an argument the table does not have."""
    context, case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, args=args))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert _nothing_accepted(case_dir)


def test_the_text_include_is_refused_by_case_so_capitals_are_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-006: ``INCLUDE`` is a name like any other."""
    context, case_dir, _root = _file_case(tmp_path)
    _spawn_with(monkeypatch, "idle")

    operation_id = _start(context, args={"rules": 'rule INCLUDE { strings: $a = "hello" condition: $a }', "relaxed_re_syntax": True}).operation_id

    assert read_job(case_dir, operation_id)["args"]["relaxed_re_syntax"] is True


# --- AFT-014 and the acceptance record -----------------------------------------------------------------------------------


def test_acceptance_stores_the_request_and_the_log_keeps_the_rules_by_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-014: ``job.json`` holds the path and the rules; the access log holds ``yara_x``, the path, and the rules' sha256 and size only."""
    context, case_dir, _root = _file_case(tmp_path)
    workers = _spawn_with(monkeypatch, "idle")
    arguments = _arguments(path="./dir//sample.bin")

    outcome = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)
    from atoami.mcp import server  # noqa: PLC0415 -- the dispatch's recorder

    server._append_access_entry(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, arguments, outcome)  # noqa: SLF001
    refused = {**arguments, "args": {"rules": 'include "x"'}}
    with pytest.raises(ToolFailure) as caught:
        adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, refused)
    server._append_access_entry(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, refused, caught.value)  # noqa: SLF001

    job = read_job(case_dir, outcome.operation_id)
    assert (job["operation"], job["tool"], job["path"], job["args"]) == ("adhoc_analysis", TOOL, "dir/sample.bin", {"rules": RULES})
    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        rows = conn.execute("SELECT tool, result_status, args FROM access_entries ORDER BY id").fetchall()
    accepted_args, refused_args = (json.loads(row[2]) for row in rows)
    assert [row[0] for row in rows] == ["yara_x", "yara_x"]
    assert accepted_args["path"] == "./dir//sample.bin"
    assert accepted_args["args"] == {"rules_sha256": __import__("hashlib").sha256(RULES.encode()).hexdigest(), "rules_bytes": len(RULES.encode())}
    assert refused_args["args"]["rules_bytes"] == len('include "x"')
    assert RULES not in json.dumps(accepted_args)
    assert 'include "x"' not in json.dumps(refused_args)
    # The worker is handed the limits of mcp.adhoc.yara.
    command = workers[0].command
    assert command[command.index("--timeout-seconds") + 1] == str(float(context.mcp_config.mcp.adhoc.yara.timeout_seconds))
    assert command[command.index("--max-rows") + 1] == str(context.mcp_config.mcp.adhoc.yara.max_rows)


# --- AFT-007: rules that do not compile ---------------------------------------------------------------------------------


def test_rules_yr_cannot_compile_end_the_job_with_the_diagnostic_and_no_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-007: ``E_ADHOC_RULES_INVALID`` with the first 2000 characters of ``yr``'s standard error, and ``yr scan`` never started."""
    filler = "x" * 3000
    context, case_dir, _root, operation_id, end, argvfile = _accept_and_run(tmp_path, monkeypatch, {"compile_stderr": filler})

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_RULES_INVALID")
    status, code, message = _finish_record(case_dir, operation_id)
    assert (status, code) == ("failed", "E_ADHOC_RULES_INVALID")
    diagnostic = "error[E001]: syntax error\n --> rules.yar:1:10\n" + filler
    assert diagnostic[:2000] in message
    assert diagnostic[:2001] not in message
    # The server's paths are not the client's to see: the rules file is named relative to the job directory.
    assert str(job_dir(case_dir, operation_id)) not in message
    assert str(case_dir) not in message
    assert [run["argv"][1] for run in _runs(argvfile)] == ["compile"]
    assert read_job(case_dir, operation_id)["error_code"] == "E_ADHOC_RULES_INVALID"
    # NRH-001: the refusal of get_adhoc_result writes its fixed next step for rules, not the diagnostic the record holds.
    hint = unavailable_message(context, operation_id, CASE_ID)
    assert adhoc_result._NEXT_STEP["E_ADHOC_RULES_INVALID"] in hint
    assert "syntax error" not in hint


# --- AFT-008 / AFT-008a: the file is verified, and only as far as it must be ----------------------------------------------


def test_with_a_trusted_table_only_the_file_read_is_checked_and_the_sha256_is_the_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-008: another file changing after acceptance does not matter; the file read changing ends the job before ``yr`` starts."""

    def change_other(_case_dir: Path, root: Path) -> None:
        (root / "other.txt").write_bytes(b"changed")

    _, case_dir, root, operation_id, end, argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": []}, before_run=change_other)

    assert end.end is AdhocJobEnd.COMPLETED
    assert read_job(case_dir, operation_id)["input_sha256"] == sha256_of_file(root / "dir" / "sample.bin")
    assert len(_runs(argvfile)) == 2

    def change_file(_case_dir: Path, root: Path) -> None:
        (root / "dir" / "sample.bin").write_bytes(b"changed")

    other = tmp_path / "second"
    other.mkdir()
    _, case_dir, _root, operation_id, end, argvfile = _accept_and_run(other, monkeypatch, {"output": []}, before_run=change_file)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_INPUT_HASH_MISMATCH")
    assert _runs(argvfile) == []
    assert _finish_record(case_dir, operation_id)[1] == "E_INPUT_HASH_MISMATCH"


def test_without_a_trusted_table_the_whole_artifact_is_checked_but_the_sha256_is_still_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AFT-008a: an untouched artifact completes, with the file's own sha256 (not the artifact's); any file changing is a mismatch."""
    _, case_dir, root, operation_id, end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": []}, table=False)

    assert end.end is AdhocJobEnd.COMPLETED
    input_sha256 = read_job(case_dir, operation_id)["input_sha256"]
    assert input_sha256 == sha256_of_file(root / "dir" / "sample.bin")
    assert input_sha256 != read_job(case_dir, operation_id).get("artifact_sha256")

    for number, changed in enumerate(("dir/sample.bin", "other.txt"), start=1):
        directory = tmp_path / f"run-{number}"
        directory.mkdir()

        def change(_case_dir: Path, root: Path, changed: str = changed) -> None:
            (root / changed).write_bytes(b"changed")

        _, _, _, _, end, argvfile = _accept_and_run(directory, monkeypatch, {"output": []}, table=False, before_run=change)

        assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_INPUT_HASH_MISMATCH")
        assert _runs(argvfile) == []


# --- AFT-009 to AFT-011: rows, limits, the result -----------------------------------------------------------------------


def test_the_rows_are_one_per_matched_string_and_the_columns_are_the_declarations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-009: strings, tags, a rule matched by its condition alone, a rule that matched nothing, and two rules."""
    output = _scan_line(
        [
            {
                "identifier": "tagged",
                "tags": ["t1", "t2"],
                "strings": [{"identifier": "$a", "offset": 0, "match": "hello"}, {"identifier": "$b", "offset": 6, "match": "\\x00MZ"}],
            },
            {"identifier": "by_condition", "tags": [], "strings": []},
        ]
    )
    _, case_dir, _root, operation_id, end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": [output]})

    assert end.end is AdhocJobEnd.COMPLETED
    assert _rows(case_dir, operation_id) == [
        {"path": "dir/sample.bin", "rule": "tagged", "tags": "t1 t2", "meta": None, "pattern": "$a", "offset": 0, "match": "hello"},
        {"path": "dir/sample.bin", "rule": "tagged", "tags": "t1 t2", "meta": None, "pattern": "$b", "offset": 6, "match": "\\x00MZ"},
        {"path": "dir/sample.bin", "rule": "by_condition", "tags": None, "meta": None, "pattern": None, "offset": None, "match": None},
    ]
    job = read_job(case_dir, operation_id)
    assert job["columns"] == [{"name": name, "type": kind} for name, kind in yara_x.COLUMNS]
    assert [(job["result_count"], job["truncated"], job["tool_version"])] == [(3, False, "9.9.9")]


def test_no_match_is_no_row_and_a_completed_job_with_an_empty_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-009: a rule that did not match leaves no row; ``yr`` printing nothing is a result of zero rows."""
    _, case_dir, _root, operation_id, end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": [_scan_line([])]})

    assert end.end is AdhocJobEnd.COMPLETED
    assert _rows(case_dir, operation_id) == []
    assert read_job(case_dir, operation_id)["result_count"] == 0


def test_a_line_that_is_not_a_scan_is_a_schema_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-009: an output ``yr`` should not print is named, not stored as rows."""
    _, _case_dir, _root, _operation_id, end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": ["not json"]})

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_SCHEMA_MISMATCH")


def test_the_scan_stops_at_max_rows_and_the_job_completes_truncated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-010: once ``max_rows`` rows are stored the tool is stopped and ``truncated`` is true."""
    strings = [{"identifier": "$a", "offset": number, "match": "x"} for number in range(10)]
    output = _scan_line([{"identifier": "many", "tags": [], "strings": strings}])
    _, case_dir, _root, operation_id, end, _argvfile = _accept_and_run(
        tmp_path, monkeypatch, {"output": [output], "hang": 120}, max_rows=4, timeout_seconds=60.0
    )

    assert end.end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, operation_id)
    assert (job["result_count"], job["truncated"]) == (4, True)
    assert len(_rows(case_dir, operation_id)) == 4


def test_a_scan_past_the_timeout_ends_the_job_with_e_adhoc_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-010."""
    _, case_dir, _root, operation_id, end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": [], "hang": 120}, timeout_seconds=2.0)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert _finish_record(case_dir, operation_id)[1] == "E_ADHOC_TIMEOUT"


def test_get_adhoc_result_reports_the_file_the_tool_and_its_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-011: ``input`` is the artifact, the path and the file's sha256; ``tool`` is the catalog name with the tool's name and version."""
    output = _scan_line([{"identifier": "hello", "tags": ["x"], "strings": [{"identifier": "$a", "offset": 0, "match": "hello"}]}])
    context, case_dir, root, operation_id, end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": [output]})
    assert end.end is AdhocJobEnd.COMPLETED

    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()

    assert result["input"] == {"artifact_id": ARTIFACT_ID, "path": "dir/sample.bin", "sha256": sha256_of_file(root / "dir" / "sample.bin")}
    assert result["tool"] == {"id": TOOL, "name": "YARA-X", "version": "9.9.9"}
    assert result["columns"] == [{"name": name, "type": kind} for name, kind in yara_x.COLUMNS]
    assert result["items"] == [
        {"_row": 0, "path": "dir/sample.bin", "rule": "hello", "tags": "x", "meta": None, "pattern": "$a", "offset": 0, "match": "hello"}
    ]
    assert (result["content_trust"], result["page"]["first_row"], result["basis"]) == ("untrusted_evidence", 0, [])
    assert result["args"] == {"rules": RULES}


def test_list_adhoc_jobs_shows_the_job_without_its_path_or_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-011 / 07章: the listing names the tool and the artifact and returns neither the request nor the path."""
    context, _case_dir, _root, operation_id, _end, _argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": []})

    listed = adhoc_result.LIST_ADHOC_JOBS_TOOL.handler(context, {"case_id": CASE_ID, "tool": TOOL}).model_dump()

    [item] = listed["items"]
    assert (item["operation_id"], item["operation"], item["tool"], item["artifact_id"], item["state"]) == (
        operation_id,
        "adhoc_analysis",
        TOOL,
        ARTIFACT_ID,
        "completed",
    )
    assert "path" not in item
    assert RULES not in json.dumps(item)


# --- AFT-012: how yr is started -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("relaxed", [False, True])
def test_yr_is_started_as_the_chapter_gives_in_the_job_directory_with_absolute_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relaxed: bool
) -> None:
    """AFT-012: ``compile`` then ``scan`` with the fixed flags; ``--relaxed-re-syntax`` only when asked; nothing else is passed."""
    args: dict[str, Any] = {"rules": RULES, "relaxed_re_syntax": relaxed}
    _, case_dir, root, operation_id, end, argvfile = _accept_and_run(tmp_path, monkeypatch, {"output": []}, arguments={"args": args})

    assert end.end is AdhocJobEnd.COMPLETED
    compile_run, scan_run = _runs(argvfile)
    directory = job_dir(case_dir, operation_id)
    expected_compile = ["compile", *(["--relaxed-re-syntax"] if relaxed else []), "--output", "rules.yarc", "rules.yar"]
    assert compile_run["argv"][1:] == expected_compile
    assert scan_run["argv"][1:] == [
        "scan",
        "--compiled-rules",
        "--output-format",
        "ndjson",
        "--print-strings",
        "--print-tags",
        "--print-meta",
        "--disable-console-logs",
        "rules.yarc",
        str(root / "dir" / "sample.bin"),
    ]
    assert {Path(run["cwd"]).resolve() for run in (compile_run, scan_run)} == {directory.resolve()}
    # The executable and the file read are absolute; what the worker made in the job directory is named relative to it.
    assert Path(compile_run["argv"][0]).is_absolute()
    assert Path(scan_run["argv"][0]).is_absolute()
    assert Path(scan_run["argv"][-1]).is_absolute()
    assert (directory / "rules.yar").read_text(encoding="utf-8") == RULES


#: A stage that must outlast every deadline here; the job stops it at the deadline, so the test does not wait for it.
_ENDLESS = 60.0
_STOPPED_BY = 30.0


@pytest.mark.parametrize(
    ("plan", "deadline", "stages_started"),
    [
        pytest.param({"version_delay": _ENDLESS}, 2.0, 0, id="slow-version"),
        # Each stage fits in the budget on its own (3 s and 4 s of 6 s), with seconds to spare for starting the stub on a loaded machine; the two
        # together do not (7 s), so only one deadline over both ends the job in ``compile``. A deadline of its own for each stage would let both finish.
        pytest.param({"version_delay": 3.0, "compile_delay": 4.0}, 6.0, 1, id="version-and-compile-together"),
    ],
)
def test_one_deadline_bounds_every_yr_run_of_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], deadline: float, stages_started: int
) -> None:
    """Review of step 2: ``timeout_seconds`` bounds ``--version``, ``compile`` and ``scan`` together; an exhausted budget starts no further run."""
    started = time.monotonic()
    _, case_dir, _root, operation_id, end, argvfile = _accept_and_run(tmp_path, monkeypatch, {**plan, "output": []}, timeout_seconds=deadline)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert time.monotonic() - started < _STOPPED_BY  # stopped at the deadline, not after a stage's own delay
    assert _finish_record(case_dir, operation_id)[1] == "E_ADHOC_TIMEOUT"
    assert len(_runs(argvfile)) == stages_started
