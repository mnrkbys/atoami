# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``yara_x.scan``'s ``rule_set`` and its rows' ``path`` and ``meta`` (docs/design/14-quality-and-ops.md 14.56 YRS-001 to YRS-007, ADR-0170).

Acceptance is exercised through the tool's handler with the worker start replaced by a fake process; the worker runs for
real against the executable stub of ``tests/test_file_jobs.py`` in place of ``yr``.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.config import load_mcp_config
from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.core.integrity import sha256_of_file
from atoami.mcp import adhoc_memory, adhoc_result
from atoami.runners.files import file_job, yara_rule_sets, yara_x
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID
from tests.mcp_harness import MCP_CONFIG_PATH
from tests.test_file_jobs import (
    ARTIFACT_ID,
    RULES,
    _arguments,
    _fake_yr,
    _file_case,
    _finish_record,
    _nothing_accepted,
    _rows,
    _runs,
    _scan_line,
    _with_tools,
)
from tests.test_mcp_adhoc_memory import _failure, _spawn_with, unavailable_message

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


def _forge(tmp_path: Path, release: str = "20261115") -> Path:
    """A ``yara_forge/<tag>/`` directory with the three package files."""
    directory = tmp_path / "yara_forge" / release
    directory.mkdir(parents=True)
    for package in yara_rule_sets.FORGE_PACKAGES:
        yara_rule_sets.forge_rule_file(directory, package).write_text(f"rule forge_{package} {{ condition: true }}\n", encoding="utf-8")
    return directory


def _server(tmp_path: Path, yr: Path | str, *, rule_sets: dict[str, str] | None = None, forge: Path | None = None) -> tuple[McpContext, Path, Path]:
    """A case with real files, ``tools.yara_x`` (and ``tools.yara_forge``) set, and the operator's rule sets configured."""
    context, case_dir, root = _file_case(tmp_path, yr)
    tools = {"yara_x": str(yr)} | ({} if forge is None else {"yara_forge": str(forge)})
    context = _with_tools(context, tmp_path, tools)
    mcp_config = context.mcp_config.model_copy(deep=True)
    mcp_config.mcp.adhoc.yara.rule_sets = rule_sets or {}
    return replace(context, mcp_config=mcp_config), case_dir, root


def _accept(context: McpContext, monkeypatch: pytest.MonkeyPatch, **args: object) -> str:
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(args=args)).operation_id


def _run(context: McpContext, case_dir: Path, operation_id: str) -> Any:  # noqa: ANN401 -- the worker's end
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=1000,
    )


def _result(context: McpContext, operation_id: str) -> dict[str, Any]:
    handler = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler
    return handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()


# --- YRS-001: which rules a request gives ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param({"rules": RULES, "rule_set": "mine"}, id="both"),
        pytest.param({}, id="neither"),
        pytest.param({"rule_set": "nope"}, id="not-configured"),
        pytest.param({"rule_set": "/etc/x"}, id="absolute-path"),
        pytest.param({"rule_set": "../x"}, id="relative-path"),
        pytest.param({"rule_set": "a" * 65}, id="65-characters"),
    ],
)
def test_a_request_gives_exactly_one_of_the_rules_and_a_name_the_server_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: dict[str, object]
) -> None:
    """YRS-001: both, neither, an unknown name, a path, and a 65-character name are ``E_ADHOC_PARAM_INVALID``; an unknown name lists the names."""
    rules_file = tmp_path / "mine.yar"
    rules_file.write_text(RULES, encoding="utf-8")
    context, case_dir, _root = _server(tmp_path, "/tools/yr", rule_sets={"mine": str(rules_file)}, forge=_forge(tmp_path))
    workers = _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(args=args)))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    if "rule_set" in args and "rules" not in args:
        assert failure.error_object.details["available_rule_sets"] == ["forge-core", "forge-extended", "forge-full", "mine"]
    assert workers == []
    assert _nothing_accepted(case_dir)


# --- YRS-002: the names a server has -----------------------------------------------------------------------------------


def test_the_names_are_the_forge_packages_when_set_and_the_operators(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-002: ``tools.yara_forge`` set gives the three Forge names; unset gives none; the operator's names are always there."""
    one, two = tmp_path / "one.yar", tmp_path / "two"
    one.write_text(RULES, encoding="utf-8")
    two.mkdir()
    (two / "a.yar").write_text(RULES, encoding="utf-8")
    sets = {"one": str(one), "two": str(two)}
    with_forge, _case, _root = _server(tmp_path, "/tools/yr", rule_sets=sets, forge=_forge(tmp_path))
    assert list(adhoc_memory.available_rule_sets(with_forge)) == ["forge-core", "forge-extended", "forge-full", "one", "two"]  # noqa: SLF001
    _spawn_with(monkeypatch, "idle")
    assert _accept(with_forge, monkeypatch, rule_set="forge-core")
    # tools.yaml is rewritten without ``yara_forge``.
    without_forge, _case, _root = _server(tmp_path, "/tools/yr", rule_sets=sets)
    assert list(adhoc_memory.available_rule_sets(without_forge)) == ["one", "two"]  # noqa: SLF001
    assert _accept(without_forge, monkeypatch, rule_set="two")
    refused = _failure(lambda: _accept(without_forge, monkeypatch, rule_set="forge-core"))
    assert refused.error_object.error_code == "E_ADHOC_PARAM_INVALID"


@pytest.mark.parametrize("which", ["file", "directory-without-rules", "forge"])
def test_a_rule_set_whose_files_are_gone_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str) -> None:
    """YRS-002: a named rule set whose files are not there is ``E_ADHOC_TOOL_UNAVAILABLE``, and nothing is accepted."""
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "notes.txt").write_text("not a rule", encoding="utf-8")
    forge = _forge(tmp_path)
    yara_rule_sets.forge_rule_file(forge, "core").unlink()
    paths = {"file": str(tmp_path / "gone.yar"), "directory-without-rules": str(empty), "forge": ""}
    context, case_dir, _root = _server(tmp_path, "/tools/yr", rule_sets={"mine": paths[which]} if which != "forge" else {}, forge=forge)
    workers = _spawn_with(monkeypatch, "idle")

    failure = _failure(
        lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(args={"rule_set": "forge-core" if which == "forge" else "mine"}))
    )

    assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert workers == []
    assert _nothing_accepted(case_dir)


# --- YRS-003: the configuration ----------------------------------------------------------------------------------------


def _mcp_yaml(tmp_path: Path, rule_sets: object) -> Path:
    loaded = yaml.safe_load(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    loaded["mcp"]["adhoc"]["yara"]["rule_sets"] = rule_sets
    path = tmp_path / "conf" / "mcp.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(loaded), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "rule_sets",
    [
        pytest.param({"Upper": "x.yar"}, id="name-with-capitals"),
        pytest.param({"-lead": "x.yar"}, id="name-starts-with-a-dash"),
        pytest.param({"a" * 65: "x.yar"}, id="65-characters"),
        pytest.param({"forge-mine": "x.yar"}, id="forge-prefix"),
        pytest.param({"mine": 3}, id="value-not-a-string"),
        pytest.param({"mine": " "}, id="value-blank"),
        pytest.param(["mine"], id="not-a-mapping"),
    ],
)
def test_a_rule_sets_entry_of_the_wrong_shape_is_refused_at_startup(tmp_path: Path, rule_sets: object) -> None:
    """YRS-003: the name's shape, the ``forge-`` prefix and the value's type are checked when the configuration is loaded."""
    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID"):
        load_mcp_config(_mcp_yaml(tmp_path, rule_sets))


def test_a_relative_rule_set_path_is_read_from_the_directory_of_mcp_yaml(tmp_path: Path) -> None:
    """YRS-003: a relative path is resolved from ``mcp.yaml``'s directory, an absolute one stays as it is; the path need not exist."""
    outside = str(tmp_path / "opt" / "rules")

    config = load_mcp_config(_mcp_yaml(tmp_path, {"rel": "rules/x.yar", "abs": outside}))

    assert config.mcp.adhoc.yara.rule_sets == {"rel": str((tmp_path / "conf" / "rules" / "x.yar").absolute()), "abs": outside}


# --- YRS-004: the operator's rules -------------------------------------------------------------------------------------


def test_a_rule_file_is_compiled_where_it_is_and_may_include(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-004: the file goes to ``yr compile`` as it is, even with ``include``, while the request's own ``rules`` still refuse ``include``."""
    rules_file = tmp_path / "ops" / "main.yar"
    rules_file.parent.mkdir()
    (rules_file.parent / "other.yar").write_text("rule other { condition: true }\n", encoding="utf-8")
    rules_file.write_text(f'include "{rules_file.parent / "other.yar"}"\n' + RULES, encoding="utf-8")
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _server(tmp_path, yr, rule_sets={"mine": str(rules_file)})

    operation_id = _accept(context, monkeypatch, rule_set="mine")
    end = _run(context, case_dir, operation_id)
    refused = _failure(lambda: _accept(context, monkeypatch, rules='include "x"\n' + RULES))

    assert end.end is AdhocJobEnd.COMPLETED
    compile_run = _runs(argvfile)[0]
    assert compile_run["argv"][1:] == ["compile", "--include-dir", str(rules_file.parent), "--output", "rules.yarc", str(rules_file)]
    assert refused.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert not (job_dir(case_dir, operation_id) / "rules.yar").exists()


def test_a_directory_is_compiled_as_its_yar_and_yara_files_in_path_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-004: ``.yar`` and ``.yara`` at any depth, in the order of their paths; other extensions are left out."""
    directory = tmp_path / "ops"
    for name in ("b.yar", "a/z.yara", "a/y.yar", "c.txt", "a/readme.md", "d.YAR"):
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(RULES, encoding="utf-8")
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _server(tmp_path, yr, rule_sets={"mine": str(directory)})

    operation_id = _accept(context, monkeypatch, rule_set="mine")
    end = _run(context, case_dir, operation_id)

    assert end.end is AdhocJobEnd.COMPLETED
    given = _runs(argvfile)[0]["argv"][-3:]
    assert given == [str(directory / "a" / "y.yar"), str(directory / "a" / "z.yara"), str(directory / "b.yar")]


def test_a_forge_package_is_its_one_rule_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-002 / YRS-005: ``forge-extended`` compiles ``yara-rules-extended.yar`` of ``tools.yara_forge`` and reports the release."""
    forge = _forge(tmp_path, "20261115")
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _server(tmp_path, yr, forge=forge)

    operation_id = _accept(context, monkeypatch, rule_set="forge-extended")
    end = _run(context, case_dir, operation_id)

    assert end.end is AdhocJobEnd.COMPLETED
    assert _runs(argvfile)[0]["argv"][-1] == str(forge / "yara-rules-extended.yar")
    assert _result(context, operation_id)["rule_set"] == {
        "name": "forge-extended",
        "sha256": sha256_of_file(job_dir(case_dir, operation_id) / "rules.yarc"),
        "version": "20261115",
    }


# --- YRS-005: what a result records of the rules -----------------------------------------------------------------------


def test_a_result_names_the_rule_set_and_the_sha256_of_the_compiled_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-005: the sha256 is that of ``rules.yarc`` and changes with the rule file or with a file it includes, and not with where the rules are kept."""
    main, included = tmp_path / "one" / "main.yar", tmp_path / "one" / "dep.yar"
    main.parent.mkdir()
    main.write_text(f'include "{included}"\n' + RULES, encoding="utf-8")
    included.write_text("rule dep { condition: true }\n", encoding="utf-8")
    moved = tmp_path / "two" / "main.yar"
    moved.parent.mkdir()
    moved.write_text(main.read_text(encoding="utf-8"), encoding="utf-8")
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"output": [_scan_line([{"identifier": "hello", "tags": [], "strings": []}])]})
    context, case_dir, _root = _server(tmp_path, yr, rule_sets={"mine": str(main), "moved": str(moved)})

    def sha(name: str) -> str:
        operation_id = _accept(context, monkeypatch, rule_set=name)
        assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
        recorded = _result(context, operation_id)["rule_set"]
        assert recorded["name"] == name
        assert recorded["version"] is None
        assert recorded["sha256"] == sha256_of_file(job_dir(case_dir, operation_id) / "rules.yarc")
        assert read_job(case_dir, operation_id)["rule_set"]["sha256"] == recorded["sha256"]
        return recorded["sha256"]

    before = sha("mine")
    included.write_text("rule dep { condition: false }\n", encoding="utf-8")
    after_include = sha("mine")
    main.write_text(main.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    after_file = sha("mine")

    assert len({before, after_include, after_file}) == 3
    # The same text under another path and name compiles to the same bytes.
    moved.write_text(main.read_text(encoding="utf-8"), encoding="utf-8")
    assert sha("moved") == after_file


def test_the_finish_record_and_the_access_log_keep_the_name_not_the_rules_or_the_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-005: the finish record has the rule set's name, version and sha256 and no server path; the request is logged by name."""
    forge = _forge(tmp_path)
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _server(tmp_path, yr, forge=forge)
    arguments = _arguments(args={"rule_set": "forge-core"})
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments).operation_id
    _run(context, case_dir, operation_id)

    import sqlite3
    from contextlib import closing

    from atoami.core.operation_log import operation_log_path

    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        details = json.loads(
            conn.execute(
                "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_analysis_finish'", (operation_id,)
            ).fetchone()[0]
        )
    logged = adhoc_memory._logged_file_arguments(arguments)  # noqa: SLF001

    assert details["rule_set"] == {
        "name": "forge-core",
        "version": forge.name,
        "sha256": sha256_of_file(job_dir(case_dir, operation_id) / "rules.yarc"),
    }
    assert str(forge) not in json.dumps(details)
    assert logged["args"] == {"rule_set": "forge-core"}


def test_a_job_with_its_own_rules_has_no_rule_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-005: ``rules`` keeps its behavior: the result has no ``rule_set``."""
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _server(tmp_path, yr)
    operation_id = _accept(context, monkeypatch, rules=RULES)

    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    assert _result(context, operation_id)["rule_set"] is None
    assert "rule_set" not in read_job(case_dir, operation_id)


# --- YRS-006: rules that do not compile --------------------------------------------------------------------------------


def test_a_rule_set_that_does_not_compile_keeps_its_diagnostic_and_paths_on_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """YRS-006: ``E_ADHOC_RULES_INVALID`` names the rule set; the diagnostic (and the server's path in it) is in the worker's standard error, not the message."""
    rules_file = tmp_path / "ops" / "broken.yar"
    rules_file.parent.mkdir()
    rules_file.write_text("rule broken {", encoding="utf-8")
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"compile_stderr": "  = note: SECRET-DIAGNOSTIC\n"})
    context, case_dir, _root = _server(tmp_path, yr, rule_sets={"mine": str(rules_file)})
    operation_id = _accept(context, monkeypatch, rule_set="mine")

    end = _run(context, case_dir, operation_id)

    status, code, message = _finish_record(case_dir, operation_id)
    assert (end.end, status, code) == (AdhocJobEnd.FAILED, "failed", "E_ADHOC_RULES_INVALID")
    assert "mine" in message
    assert "SECRET-DIAGNOSTIC" not in message
    assert str(tmp_path) not in message
    assert "SECRET-DIAGNOSTIC" in capsys.readouterr().err
    assert "sha256" not in read_job(case_dir, operation_id).get("rule_set", {})
    # NRH-001: for a rule set the refusal says the caller cannot fix it, with no diagnostic.
    hint = unavailable_message(context, operation_id, CASE_ID)
    assert adhoc_result._NEXT_STEP["E_ADHOC_RULES_INVALID"] in hint
    assert "SECRET-DIAGNOSTIC" not in hint


def test_the_diagnostic_of_a_request_s_own_rules_is_still_in_the_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-006: rules written in the request are the caller's to fix, so their diagnostic is in the message."""
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"compile_stderr": "  = note: SHOWN-DIAGNOSTIC\n"})
    context, case_dir, _root = _server(tmp_path, yr)
    operation_id = _accept(context, monkeypatch, rules=RULES)

    _run(context, case_dir, operation_id)

    assert "SHOWN-DIAGNOSTIC" in _finish_record(case_dir, operation_id)[2]


# --- YRS-007: the columns a row has ------------------------------------------------------------------------------------


def test_meta_joins_each_entry_as_key_equals_value_in_the_order_yr_printed_them() -> None:
    """YRS-007: strings as they are (``=`` and ``; `` inside included), numbers and booleans as JSON writes them, no metadata is null."""
    line = json.dumps(
        {
            "path": "/x/y",
            "rules": [
                {
                    "identifier": "r",
                    "tags": [],
                    "meta": [["description", "a=b; c"], ["score", 75], ["flag", True], ["ratio", 1.5], ["off", False]],
                    "strings": [],
                },
                {"identifier": "bare", "tags": [], "strings": []},
                {"identifier": "empty", "tags": [], "meta": [], "strings": []},
            ],
        }
    )

    rows = list(yara_x.rows([line]))

    assert [row["meta"] for row in rows] == ["description=a=b; c; score=75; flag=true; ratio=1.5; off=false", None, None]
    assert {row["path"] for row in rows} == {"/x/y"}


def test_the_path_of_a_one_file_job_is_the_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-007: whatever ``yr`` printed as the file, a one-file job's ``path`` is the request's ``path`` and its rows carry ``meta``."""
    output = json.dumps({"path": "/server/only/knows", "rules": [{"identifier": "hello", "tags": [], "meta": [["author", "me"]], "strings": []}]})
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {"output": [output]})
    context, case_dir, _root = _server(tmp_path, yr)
    operation_id = _accept(context, monkeypatch, rules=RULES)

    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED

    assert _rows(case_dir, operation_id) == [
        {"path": "dir/sample.bin", "rule": "hello", "tags": None, "meta": "author=me", "pattern": None, "offset": None, "match": None}
    ]
    assert "--print-meta" in _runs(argvfile)[1]["argv"]
    assert ARTIFACT_ID  # the request named the file collection of the shared case


# --- an include written relative to its rule file ----------------------------------------------------------------------


def test_a_relative_include_is_found_beside_its_rule_file_though_the_job_runs_elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-004: ``include "dep.inc"`` in an operator's file, in a file or in a nested directory of a directory, resolves where that file lies."""
    directory = tmp_path / "ops"
    (directory / "nested").mkdir(parents=True)
    (directory / "main.yar").write_text('include "dep.inc"\n' + RULES, encoding="utf-8")
    (directory / "dep.inc").write_text("rule dep { condition: true }\n", encoding="utf-8")
    (directory / "nested" / "inner.yar").write_text('include "inner.inc"\nrule inner { condition: true }\n', encoding="utf-8")
    (directory / "nested" / "inner.inc").write_text("rule inner_dep { condition: true }\n", encoding="utf-8")
    yr, argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _server(tmp_path, yr, rule_sets={"file": str(directory / "main.yar"), "dir": str(directory)})

    for name in ("file", "dir"):
        operation_id = _accept(context, monkeypatch, rule_set=name)
        assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED, name

    file_run, dir_run = (run for run in _runs(argvfile) if run["argv"][1] == "compile")
    assert Path(file_run["cwd"]).resolve() != directory.resolve()
    assert file_run["argv"].count("--include-dir") == 1
    assert [file_run["argv"][i + 1] for i, arg in enumerate(file_run["argv"]) if arg == "--include-dir"] == [str(directory)]
    assert [dir_run["argv"][i + 1] for i, arg in enumerate(dir_run["argv"]) if arg == "--include-dir"] == [str(directory), str(directory / "nested")]


# --- YRS-023: the job's own rules file removed or blocked ----------------------------------------------------------------


def _break(path: Path, how: str) -> None:
    """``missing``: gone. ``unopenable``: still there, and opening it fails (a directory fails on every platform)."""
    path.unlink(missing_ok=True)
    if how == "unopenable":
        path.mkdir()


@pytest.mark.parametrize("how", ["missing", "unopenable"])
@pytest.mark.parametrize(
    ("after", "name"),
    [
        pytest.param("compile-rejected", "rules.yar", id="source-before-compile"),
        pytest.param("compile", "rules.yarc", id="compiled-after-compile"),
        pytest.param("scan-failed", "rules.yarc", id="compiled-at-scan"),
    ],
)
def test_a_rules_file_of_the_job_that_cannot_be_read_is_named_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, after: str, name: str
) -> None:
    plan = {"compile-rejected": {"compile_stderr": "cannot open"}, "compile": {}, "scan-failed": {}}[after]
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, plan)
    context, case_dir, _root = _server(tmp_path, yr)
    operation_id = _accept(context, monkeypatch, rules=RULES)
    run_tool, run_streaming = file_job.run_tool, file_job.run_tool_streaming

    def compiling(command: list[str], **kwargs: Any) -> Any:  # noqa: ANN401 -- the completed process
        completed = run_tool(command, **kwargs)
        if command[1] == "compile" and after != "scan-failed":
            _break(job_dir(case_dir, operation_id) / name, how)
        return completed

    def scanning(command: list[str], **kwargs: Any) -> Any:  # noqa: ANN401
        if after == "scan-failed":
            _break(job_dir(case_dir, operation_id) / name, how)
            msg = "E_TOOL_EXEC_FAILED: yara_x scan exited with code 1: can not open"
            raise RuntimeError(msg)
        return run_streaming(command, **kwargs)

    monkeypatch.setattr(file_job, "run_tool", compiling)
    monkeypatch.setattr(file_job, "run_tool_streaming", scanning)

    end = _run(context, case_dir, operation_id)

    _status, code, message = _finish_record(case_dir, operation_id)
    assert (end.end, code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert f"({name}) is missing or cannot be opened; antivirus software may have" in message
    assert str(tmp_path) not in message


@pytest.mark.parametrize("how", ["missing", "unopenable"])
def test_a_rule_set_file_that_cannot_be_read_at_the_compile_is_named_as_such(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    rules_file = tmp_path / "ops" / "mine.yar"
    rules_file.parent.mkdir()
    rules_file.write_text(RULES, encoding="utf-8")
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"compile_stderr": "cannot open"})
    context, case_dir, _root = _server(tmp_path, yr, rule_sets={"mine": str(rules_file)})
    operation_id = _accept(context, monkeypatch, rule_set="mine")
    run_tool = file_job.run_tool

    def compiling(command: list[str], **kwargs: Any) -> Any:  # noqa: ANN401
        if command[1] == "compile":
            _break(rules_file, how)
        return run_tool(command, **kwargs)

    monkeypatch.setattr(file_job, "run_tool", compiling)

    end = _run(context, case_dir, operation_id)

    _status, code, message = _finish_record(case_dir, operation_id)
    assert (end.end, code) == (AdhocJobEnd.FAILED, "E_ADHOC_TOOL_UNAVAILABLE")
    assert "rule set 'mine' cannot be opened; antivirus software may have" in message
    assert str(tmp_path) not in message


@pytest.mark.parametrize("how", ["missing", "unopenable"])
def test_a_rule_set_s_compiled_rules_that_cannot_be_read_for_the_hash_are_named_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    rules_file = tmp_path / "ops" / "mine.yar"
    rules_file.parent.mkdir()
    rules_file.write_text(RULES, encoding="utf-8")
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {})
    context, case_dir, _root = _server(tmp_path, yr, rule_sets={"mine": str(rules_file)})
    operation_id = _accept(context, monkeypatch, rule_set="mine")
    run_tool = file_job.run_tool

    def compiling(command: list[str], **kwargs: Any) -> Any:  # noqa: ANN401
        completed = run_tool(command, **kwargs)
        if command[1] == "compile":
            _break(job_dir(case_dir, operation_id) / "rules.yarc", how)
        return completed

    monkeypatch.setattr(file_job, "run_tool", compiling)

    end = _run(context, case_dir, operation_id)

    _status, code, message = _finish_record(case_dir, operation_id)
    assert (end.end, code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert "(rules.yarc) is missing or cannot be opened" in message
