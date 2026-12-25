# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``memprocfs.yara``: its arguments, the rules file and the rows (14章 MPF-012, MPF-013; docs/mcp/06-evidence-access.md「MemProcFSのYARA走査」).

Acceptance goes through the tool's handler with the worker start replaced by a fake process. The worker runs for real, with the launch of the
driver replaced by a stand-in that prints the matches a test asks for, as the real driver prints what MemProcFS returned.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import sys
import types
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.core.adhoc_jobs import read_job
from atoami.core.case import _sha256_for_path
from atoami.mcp import adhoc_memory
from atoami.runners.memory import adhoc_worker, memprocfs_yara
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from atoami.runners.memory.memprocfs import DRIVER_PATH
from atoami.runners.memory.memprocfs_driver import driver as memprocfs_driver
from tests.fake_tool import python_script_launcher
from tests.test_file_jobs import _finish_record
from tests.test_mcp_adhoc_memory import ARTIFACT_ID, CASE_ID, HOST_ID, _failure, _memory_case, _spawn_with
from tests.test_yara_rule_sets import _forge

RULE = 'rule c2 { strings: $a = "203.78.103.109" condition: $a }\n'
CONDITION_ONLY = "rule always { condition: true }\n"


def _case(tmp_path: Path, *, rule_sets: dict[str, str] | None = None, forge: Path | None = None) -> tuple[Any, Path]:
    """A windows case with a memory_dir that has no Volatility warm-up, ``tools.memprocfs`` set, and the operator's rule sets configured."""
    context, case_dir = _memory_case(tmp_path, warmup=False)
    stand_in = _stand_in_python(tmp_path)
    tools = yaml.safe_load(context.tools_config_path.read_text(encoding="utf-8"))
    tools["tools"]["memprocfs"] = str(stand_in)
    if forge is not None:
        tools["tools"]["yara_forge"] = str(forge)
    context.tools_config_path.write_text(yaml.safe_dump(tools), encoding="utf-8")
    mcp_config = context.mcp_config.model_copy(deep=True)
    mcp_config.mcp.adhoc.yara.rule_sets = rule_sets or {}
    _rehash(case_dir, tmp_path / "evidence" / ARTIFACT_ID)
    return replace(context, mcp_config=mcp_config), case_dir


def _rehash(case_dir: Path, memory_dir: Path) -> None:
    """Make the manifest hold the hash of what the memory_dir now has, as the worker verifies the files it reads against it."""
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"][0]["sha256"] = _sha256_for_path(memory_dir)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


#: The stand-in for the venv's Python: it ignores ``-I`` and the driver's path and answers ``--version`` or a ``scan`` the way the real driver does,
#: from the plan a test wrote next to it (the matches to print, or how to fail), and logs the argv of each scan.
_STAND_IN = """
import json, os, signal, sys
from pathlib import Path

here = Path(__file__).parent
plan = json.loads((here / "plan.json").read_text(encoding="utf-8")) if (here / "plan.json").exists() else {}
if sys.argv[-1] == "--version":
    print("5.19.4")
    raise SystemExit(0)
with (here / "launches.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if plan.get("exit_code"):
    sys.stderr.write(plan.get("stderr", ""))
    raise SystemExit(plan["exit_code"])
for match in plan.get("matches", []):
    print(json.dumps(match), flush=True)
if plan.get("kill_with_sigsegv"):
    os.kill(os.getpid(), signal.SIGSEGV)
"""


def _stand_in_python(tmp_path: Path) -> Path:
    """The launcher ``tools.memprocfs`` names; the script it runs is the stand-in above."""
    script = tmp_path / "stub-tools" / "memprocfs_stand_in.py"
    script.write_text(_STAND_IN, encoding="utf-8")
    return python_script_launcher(script)


def _arguments(**args: object) -> dict[str, Any]:
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT_ID, "tool": memprocfs_yara.TOOL, "args": args}


def _start(context: Any, **args: object) -> Any:  # noqa: ANN401
    return adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(**args))


def _accept(context: Any, monkeypatch: pytest.MonkeyPatch, **args: object) -> str:  # noqa: ANN401
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return _start(context, **args).operation_id


# --- MPF-012: the arguments ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "field"),
    [
        pytest.param({"rules": RULE, "rule_set": "mine"}, "rules", id="both"),
        pytest.param({"pid": 4}, "rules", id="neither"),
        pytest.param({"rules": 'rule x { strings: $a = "include" condition: $a }'}, "rules", id="include"),
        pytest.param({"rules": "# INCLUDE is fine\\n" + "a" * (memprocfs_yara.MAX_RULES_BYTES + 1)}, "rules", id="262145-bytes"),
        pytest.param({"rule_set": "nope"}, "rule_set", id="unknown-rule-set"),
        pytest.param({"rules": RULE, "address_min": 0x2000, "address_max": 0x1000}, "address_min", id="min-above-max"),
        pytest.param({"rules": RULE, "pid": -1}, "pid", id="negative-pid"),
        pytest.param({"rules": RULE, "pid": 2**32}, "pid", id="pid-too-large"),
        pytest.param({"rules": RULE, "address_min": "soon"}, "address_min", id="not-a-number"),
        pytest.param({"rules": RULE, "unknown": 1}, "unknown", id="unknown-argument"),
    ],
)
def test_a_request_the_table_cannot_run_is_refused_naming_the_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: dict[str, Any], field: str
) -> None:
    context, _ = _case(tmp_path)
    workers = _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, **args))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == field
    assert workers == []


def test_a_rule_set_the_server_does_not_have_lists_the_names_it_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rules = tmp_path / "mine.yar"
    rules.write_text(RULE, encoding="utf-8")
    context, _ = _case(tmp_path, rule_sets={"mine": str(rules)}, forge=_forge(tmp_path))
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, rule_set="nope"))

    assert "mine" in failure.error_object.details["available_rule_sets"]


def test_the_address_range_and_pid_are_accepted_as_hexadecimal_strings_and_stored_as_integers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, case_dir = _case(tmp_path)

    operation_id = _accept(context, monkeypatch, rules=RULE, pid="0xcf4", address_min="0x10000", address_max="0x7ffffffff000")

    assert read_job(case_dir, operation_id)["args"] == {"rules": RULE, "pid": 0xCF4, "address_min": 0x10000, "address_max": 0x7FFFFFFFF000}


def test_the_image_needs_no_volatility_warm_up_but_must_be_a_memory_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """06章: MemProcFS reads the image itself, so an artifact that was never analyzed is accepted (the Volatility tools refuse it)."""
    context, case_dir = _case(tmp_path)

    operation_id = _accept(context, monkeypatch, rules=RULE)

    assert read_job(case_dir, operation_id)["tool"] == memprocfs_yara.TOOL
    refused = _failure(
        lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(
            context, {**_arguments(rules=RULE), "tool": "windows.memmap.Memmap", "args": {"pid": 4}}
        )
    )
    assert refused.error_object.error_code == "E_ADHOC_MEMORY_NOT_ANALYZED"


@pytest.mark.parametrize("switch", ["disabled", "no-path", "no-file"])
def test_without_the_switch_the_path_or_the_file_it_is_unavailable_without_touching_the_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: str
) -> None:
    context, _ = _case(tmp_path)
    tools = yaml.safe_load(context.tools_config_path.read_text(encoding="utf-8"))
    if switch == "disabled":
        mcp_config = context.mcp_config.model_copy(deep=True)
        mcp_config.mcp.adhoc.memory.enabled = False
        context = replace(context, mcp_config=mcp_config)
    elif switch == "no-path":
        del tools["tools"]["memprocfs"]
    else:
        tools["tools"]["memprocfs"] = str(tmp_path / "absent")
    context.tools_config_path.write_text(yaml.safe_dump(tools), encoding="utf-8")
    workers = _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, rules=RULE))

    assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert workers == []


def _venv_with_python(tmp_path: Path, *, library: bool | None) -> Path:
    """A venv whose ``memprocfs`` package has the YARA library (True), has none (False) or does not exist (None); its Python."""
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    if library is not None:
        package = tmp_path / "venv" / "lib" / "python3.13" / "site-packages" / "memprocfs"
        package.mkdir(parents=True)
        (package / "vmm.so").write_bytes(b"")
        if library:
            (package / "vmmyara.so").write_bytes(b"")
    return python


@pytest.mark.parametrize(("library", "expected"), [(True, True), (False, False), (None, None)])
def test_the_library_is_looked_for_in_the_venvs_files_and_a_venv_without_the_package_is_not_judged(
    tmp_path: Path,
    library: bool | None,
    expected: bool | None,  # noqa: FBT001
) -> None:
    assert memprocfs_yara.yara_library_in_venv(_venv_with_python(tmp_path, library=library)) is expected


def test_the_windows_wheel_is_looked_at_for_its_dll(tmp_path: Path) -> None:
    python = tmp_path / "venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    package = tmp_path / "venv" / "Lib" / "site-packages" / "memprocfs"
    package.mkdir(parents=True)

    assert memprocfs_yara.yara_library_in_venv(python) is False
    (package / "vmmyara.dll").write_bytes(b"")
    assert memprocfs_yara.yara_library_in_venv(python) is True


@pytest.mark.parametrize("library", [True, False])
def test_without_the_yara_library_in_the_venv_it_is_unavailable_and_nothing_is_started(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    library: bool,  # noqa: FBT001
) -> None:
    """MPF-014: a scan without the library reads nothing and cannot be told from rules that did not load."""
    from atoami.mcp import adhoc_tools  # noqa: PLC0415

    context, _ = _case(tmp_path)
    tools = yaml.safe_load(context.tools_config_path.read_text(encoding="utf-8"))
    tools["tools"]["memprocfs"] = str(_venv_with_python(tmp_path, library=library))
    context.tools_config_path.write_text(yaml.safe_dump(tools), encoding="utf-8")
    workers = _spawn_with(monkeypatch, "idle")

    item = next(item for item in adhoc_tools._list_adhoc_tools(context, {}).items if item.tool == memprocfs_yara.TOOL)
    if library:
        assert item.available is True
        assert _start(context, rules=RULE).operation_id
    else:
        assert (item.available, item.unavailable_reason) == (False, "tool_not_found")
        assert _failure(lambda: _start(context, rules=RULE)).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
        assert workers == []


def test_a_job_counts_against_the_memory_jobs_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = _case(tmp_path)
    mcp_config = context.mcp_config.model_copy(deep=True)
    mcp_config.mcp.adhoc.memory.max_concurrent = 1
    context = replace(context, mcp_config=mcp_config)
    _accept(context, monkeypatch, rules=RULE)
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, rules=RULE))

    assert failure.error_object.error_code == "E_ADHOC_JOB_LIMIT"


# --- MPF-013: the run ------------------------------------------------------------------------------------------------


def _match(
    rule: str, matches: dict[str, list[int]] | None = None, *, tags: list[str] | None = None, meta: dict[str, str] | None = None
) -> dict[str, Any]:
    return {"id": rule, "tags": tags or [], "meta": meta or {}, "matches": matches or {}}


def _install_driver(
    context: Any,  # noqa: ANN401
    matches: list[dict[str, Any]],
    *,
    exit_code: int = 0,
    stderr: str = "",
    kill_with_sigsegv: bool = False,
) -> None:
    """Tell the stand-in what to print for the next scans (or how to fail); it sits next to ``tools.yaml``."""
    plan = {"matches": matches, "exit_code": exit_code, "stderr": stderr, "kill_with_sigsegv": kill_with_sigsegv}
    (context.tools_config_path.parent / "stub-tools" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")


def _launches(context: Any) -> list[list[str]]:  # noqa: ANN401
    """The argv (after the launcher) of each scan the stand-in ran, in order."""
    log = context.tools_config_path.parent / "stub-tools" / "launches.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _run(context: Any, case_dir: Path, operation_id: str, *, max_rows: int = 1000) -> Any:  # noqa: ANN401
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=max_rows,
    )


def _rows(case_dir: Path, operation_id: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (case_dir / "adhoc" / operation_id / "result.jsonl").read_text(encoding="utf-8").splitlines()]


def test_a_virtual_scan_asks_for_one_process_and_stores_a_row_per_rule_string_and_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE, pid=3316, address_min=0x10000, address_max="0x7ffffffff000")
    _install_driver(
        context,
        [
            _match(
                "c2", {"$a": [0x1C69D8D0000, 0x1C69D8D0100], "$b": [0x7FF612340000]}, tags=["c2", "malware"], meta={"author": "me", "ref": "T1071"}
            ),
            _match("always"),
        ],
    )

    result = _run(context, case_dir, operation_id)

    assert result.end is AdhocJobEnd.COMPLETED
    [command] = _launches(context)
    assert command[:3] == ["-I", str(DRIVER_PATH), "scan"], "the venv's Python runs the driver isolated"
    assert command[command.index("--pid") + 1] == "3316"
    assert command[command.index("--address-min") + 1] == str(0x10000)
    assert command[command.index("--address-max") + 1] == str(0x7FFFFFFFF000 + 0x1000), (
        "the exclusive bound is the page after the one that holds address_max"
    )
    assert command[command.index("--max-results") + 1] == "1001"
    rules_path = Path(command[command.index("--rules") + 1])
    assert rules_path == case_dir / "adhoc" / operation_id / "rules.yar"
    assert rules_path.read_text(encoding="utf-8") == RULE
    separator = command.index("--")
    assert command[separator + 1 :] == ["-device", str(tmp_path / "evidence" / ARTIFACT_ID / "memory.raw"), "-disable-python", "-waitinitialize"]
    assert "-forensic" not in command
    assert "-license-accept-elastic-license-2-0" not in command
    assert _rows(case_dir, operation_id) == [
        {
            "pid": 3316,
            "rule": "c2",
            "tags": '["c2", "malware"]',
            "meta": '{"author": "me", "ref": "T1071"}',
            "pattern": "$a",
            "address": "0x000001c69d8d0000",
        },
        {
            "pid": 3316,
            "rule": "c2",
            "tags": '["c2", "malware"]',
            "meta": '{"author": "me", "ref": "T1071"}',
            "pattern": "$a",
            "address": "0x000001c69d8d0100",
        },
        {
            "pid": 3316,
            "rule": "c2",
            "tags": '["c2", "malware"]',
            "meta": '{"author": "me", "ref": "T1071"}',
            "pattern": "$b",
            "address": "0x00007ff612340000",
        },
        {"pid": 3316, "rule": "always", "tags": "[]", "meta": "{}", "pattern": None, "address": None},
    ]
    job = read_job(case_dir, operation_id)
    assert [column["name"] for column in job["columns"]] == ["pid", "rule", "tags", "meta", "pattern", "address"]
    assert (job["result_count"], job["truncated"], job["tool_version"]) == (4, False, "5.19.4")
    assert "rule_set" not in job


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param({"address_max": 0xFFF}, (None, 0x1000), id="max-in-the-first-page-is-not-zero"),
        pytest.param({"address_max": 0}, (None, 0x1000), id="max-zero-is-the-first-page"),
        pytest.param({"address_max": 0x2FFF}, (None, 0x3000), id="unaligned-max-keeps-its-page"),
        pytest.param({"address_max": 0x3000}, (None, 0x4000), id="aligned-max-is-inclusive"),
        pytest.param({"address_min": 0x1234}, (0x1000, None), id="min-rounds-down"),
        pytest.param({"address_min": 0x1234, "address_max": 0x1234}, (0x1000, 0x2000), id="one-address-is-its-page"),
        pytest.param({"address_max": 2**64 - 1}, (None, None), id="max-at-the-end-gives-no-bound"),
        pytest.param({}, (None, None), id="none-given"),
    ],
)
def test_the_range_given_to_memprocfs_is_the_pages_that_hold_the_range_and_never_zero_or_wider(
    args: dict[str, int], expected: tuple[int | None, int | None]
) -> None:
    """MemProcFS rounds both bounds down and reads a 0 as no bound, so address_max inside the first page must not become 0 (the review's case)."""
    assert memprocfs_yara.library_range(args) == expected


def test_a_range_inside_one_page_is_accepted_and_scans_that_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE, address_min=0x1100, address_max=0x1800)
    _install_driver(context, [])

    _run(context, case_dir, operation_id)

    [command] = _launches(context)
    assert (command[command.index("--address-min") + 1], command[command.index("--address-max") + 1]) == (str(0x1000), str(0x2000))


def test_a_physical_scan_gives_no_pid_and_no_range_and_the_rows_have_no_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=CONDITION_ONLY)
    _install_driver(context, [_match("always"), _match("c2", {"$a": [0x2A000]})])

    _run(context, case_dir, operation_id)

    [command] = _launches(context)
    assert not {"--pid", "--address-min", "--address-max"} & set(command)
    assert _rows(case_dir, operation_id)[0]["pid"] is None
    assert [(row["rule"], row["pattern"], row["address"]) for row in _rows(case_dir, operation_id)] == [
        ("always", None, None),
        ("c2", "$a", "0x000000000002a000"),
    ]


def test_page_files_are_passed_by_the_runners_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    (tmp_path / "evidence" / ARTIFACT_ID / "pagefile.sys").write_bytes(b"pages")
    _rehash(case_dir, tmp_path / "evidence" / ARTIFACT_ID)
    operation_id = _accept(context, monkeypatch, rules=RULE)
    _install_driver(context, [])

    _run(context, case_dir, operation_id)

    [command] = _launches(context)
    assert command[command.index("--") + 1 :] == [
        "-device",
        str(tmp_path / "evidence" / ARTIFACT_ID / "memory.raw"),
        "-pagefile0",
        str(tmp_path / "evidence" / ARTIFACT_ID / "pagefile.sys"),
        "-disable-python",
        "-waitinitialize",
    ]


def test_rows_beyond_max_rows_are_cut_and_the_job_is_truncated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE)
    _install_driver(context, [_match("r", {"$a": [0x1000 * index for index in range(1, 6)]})])

    _run(context, case_dir, operation_id, max_rows=3)

    assert len(_rows(case_dir, operation_id)) == 3
    job = read_job(case_dir, operation_id)
    assert (job["result_count"], job["truncated"]) == (3, True)
    assert _launches(context)[0][_launches(context)[0].index("--max-results") + 1] == "4", "max_rows + 1 is what MemProcFS is asked for"


def test_a_rule_without_strings_that_matches_more_often_than_max_rows_is_cut_and_truncated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MPF-013: MemProcFS 5.19.4 ignored max_results for a condition-only rule (125 matches of one rule in a pid); the job cuts them itself."""
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE)
    _install_driver(context, [_match("always") for _ in range(125)])

    _run(context, case_dir, operation_id, max_rows=10)

    rows = _rows(case_dir, operation_id)
    assert len(rows) == 10
    assert all(row["pattern"] is None and row["address"] is None for row in rows), "one row per match, without a pattern or an address"
    job = read_job(case_dir, operation_id)
    assert (job["result_count"], job["truncated"]) == (10, True)


@pytest.mark.skipif(sys.platform == "win32", reason="a process is killed by SIGSEGV on POSIX only")
def test_a_driver_killed_by_a_signal_fails_the_job_even_after_it_printed_matches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MemProcFS crashes on some rules (5.19.4: SIGSEGV, exit 139): what it printed before is not a finished scan."""
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE)
    _install_driver(context, [_match("r", {"$a": [0x1000]})], kill_with_sigsegv=True)

    result = _run(context, case_dir, operation_id)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    job = read_job(case_dir, operation_id)
    assert job.get("error_code") == "E_TOOL_EXEC_FAILED"
    assert job.get("finished_at") is not None


def test_exactly_max_rows_is_not_truncated_but_as_many_matches_as_asked_for_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    exact = _accept(context, monkeypatch, rules=RULE)
    _install_driver(context, [_match("r", {"$a": [0x1000, 0x2000, 0x3000]})])
    _run(context, case_dir, exact, max_rows=3)
    assert read_job(case_dir, exact)["truncated"] is False

    # MemProcFS stops at the number of matches it was asked for: reaching it may have left matches unfound.
    reached = _accept(context, monkeypatch, rules=RULE)
    _install_driver(
        context, [_match("r1", {"$a": [0x1000]}), _match("r2", {"$a": [0x2000]}), _match("r3", {"$a": [0x3000]}), _match("r4", {"$a": [0x4000]})]
    )
    _run(context, case_dir, reached, max_rows=3)
    assert read_job(case_dir, reached)["truncated"] is True


def test_max_results_is_never_more_than_memprocfs_accepts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE)
    _install_driver(context, [])

    _run(context, case_dir, operation_id, max_rows=1_000_000)

    assert _launches(context)[0][_launches(context)[0].index("--max-results") + 1] == str(memprocfs_yara.MAX_RESULTS_LIMIT)


def _rule_files(tmp_path: Path, **files: str) -> Path:
    directory = tmp_path / "operator-rules"
    directory.mkdir()
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
    return directory


def test_a_rule_set_is_read_once_in_path_order_and_joined_by_one_line_feed_into_the_one_file_whose_hash_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _rule_files(
        tmp_path,
        **{
            "b.yar": "rule b { condition: true } // no newline",
            "a.yara": "rule a { condition: true }\n",
            "ignored.txt": "rule z { condition: true }",
        },
    )
    context, case_dir = _case(tmp_path, rule_sets={"mine": str(directory)})
    operation_id = _accept(context, monkeypatch, rule_set="mine")
    _install_driver(context, [_match("a")])

    _run(context, case_dir, operation_id)
    # What was scanned is what the hash says, whatever happens to the operator's files afterwards.
    (directory / "a.yara").write_text("rule changed { condition: false }", encoding="utf-8")

    rules_path = Path(_launches(context)[0][_launches(context)[0].index("--rules") + 1])
    assert rules_path.read_text(encoding="utf-8") == "rule a { condition: true }\n\nrule b { condition: true } // no newline"
    job = read_job(case_dir, operation_id)
    import hashlib  # noqa: PLC0415

    assert job["rule_set"]["sha256"] == hashlib.sha256(rules_path.read_bytes()).hexdigest()
    assert job["rule_set"]["name"] == "mine"


def test_a_rule_set_given_as_one_file_is_that_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rules = tmp_path / "one.yar"
    rules.write_text(RULE, encoding="utf-8")
    context, case_dir = _case(tmp_path, rule_sets={"one": str(rules)})
    operation_id = _accept(context, monkeypatch, rule_set="one")
    _install_driver(context, [])

    _run(context, case_dir, operation_id)

    assert Path(_launches(context)[0][_launches(context)[0].index("--rules") + 1]).read_text(encoding="utf-8") == RULE


def test_a_rule_set_with_an_include_cannot_be_run_and_nothing_is_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = _rule_files(tmp_path, **{"a.yar": 'include "other.yar"\nrule a { condition: true }\n'})
    context, case_dir = _case(tmp_path, rule_sets={"mine": str(directory)})
    operation_id = _accept(context, monkeypatch, rule_set="mine")
    _install_driver(context, [])

    result = _run(context, case_dir, operation_id)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_RULES_INVALID")
    assert _launches(context) == []
    assert "sha256" not in (read_job(case_dir, operation_id).get("rule_set") or {})


def test_a_rule_set_whose_files_are_gone_is_unavailable_at_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = _rule_files(tmp_path, **{"a.yar": RULE})
    context, case_dir = _case(tmp_path, rule_sets={"mine": str(directory)})
    operation_id = _accept(context, monkeypatch, rule_set="mine")
    (directory / "a.yar").unlink()
    _install_driver(context, [])

    result = _run(context, case_dir, operation_id)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TOOL_UNAVAILABLE")


def test_rules_that_did_not_load_end_the_job_as_invalid_rules_with_no_diagnostic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules="rule broken {")
    _install_driver(
        context,
        [],
        exit_code=memprocfs_yara.RULES_NOT_LOADED_EXIT,
        stderr=memprocfs_yara.RULES_NOT_LOADED_MARK + "\n/srv/secret/path\n",
    )

    result = _run(context, case_dir, operation_id)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_RULES_INVALID")
    log = json.dumps(read_job(case_dir, operation_id))
    assert "/srv/secret" not in log


def test_any_other_failure_of_the_driver_is_a_tool_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """06章: a pid with no such process is MemProcFS's failure, classified as the Volatility jobs' are."""
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE, pid=99999)
    _install_driver(context, [], exit_code=1, stderr="RuntimeError: Vmm.process(): Process not found.")

    result = _run(context, case_dir, operation_id)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")


def test_a_line_that_is_not_a_match_is_a_schema_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE)
    _install_driver(context, [{"unexpected": True}])

    result = _run(context, case_dir, operation_id)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_OUTPUT_SCHEMA_MISMATCH")


@pytest.mark.parametrize(
    "address", [float("inf"), 1.5, "4096", -1, 1 << 64, True], ids=["infinity", "float", "text", "negative", "over-64-bits", "boolean"]
)
def test_an_address_that_is_not_a_64_bit_unsigned_integer_is_a_schema_mismatch(address: object) -> None:
    line = json.dumps({"id": "r", "tags": [], "meta": {}, "matches": {"$a": [address]}})

    with pytest.raises(ValueError, match="^E_TOOL_OUTPUT_SCHEMA_MISMATCH: "):
        list(memprocfs_yara.rows([line], pid=None))


# --- the driver's scan, against a stand-in memprocfs ----------------------------------------------------------------


class _Search:
    def __init__(self, results: list[dict[str, Any]], *, success: bool = True, searched: int = 4096) -> None:
        self.results, self.is_completed_success, self.bytes_searched = results, success, searched
        self.started = False
        #: The binding's own default: what the search stops at unless it is set before it starts.
        self.max_results = 65536

    def start(self) -> None:
        self.started = True

    def result(self) -> list[dict[str, Any]]:
        assert self.started, "the search is started before its result is read"
        return self.results


def _vmm_with(search: _Search, calls: list[tuple[str, tuple[Any, ...]]]) -> Any:  # noqa: ANN401
    class Process:
        def search_yara(self, *args: Any) -> _Search:  # noqa: ANN401
            calls.append(("process", args))
            return search

    class Maps:
        def memmap(self) -> list[list[int]]:
            """The physical memory map as the binding returns it, ``[base, size]`` per range: IR03's ends at 0x80000000, after a gap."""
            return [[0x1000, 0x9E000], [0xFF77000, 0x70089000]]

    class Vmm:
        closed = False
        maps = Maps()

        def process(self, pid: int) -> Process:
            calls.append(("pid", (pid,)))
            return Process()

        def search_yara(self, *args: Any) -> _Search:  # noqa: ANN401
            calls.append(("physical", args))
            return search

        def close(self) -> None:
            Vmm.closed = True

    return Vmm


@pytest.fixture(autouse=True)
def _leechcore_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """The driver loads LeechCore before it imports ``memprocfs`` (ADR-0210); neither exists outside the MemProcFS venv."""
    monkeypatch.setattr(memprocfs_driver, "load_leechcore", lambda: None)


def test_the_driver_loads_leechcore_first_so_that_a_missing_os_library_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """MPF-026 (ADR-0210): ``memprocfs`` swallows a failure to load its libraries and says only that ``vmmpyc`` is missing; the driver raises the cause."""
    cause = "libusb-1.0.so.0: cannot open shared object file: No such file or directory"

    def _fail() -> None:
        raise OSError(cause)

    monkeypatch.setattr(memprocfs_driver, "load_leechcore", _fail)
    monkeypatch.setitem(sys.modules, "memprocfs", types.SimpleNamespace(Vmm=lambda _arguments: pytest.fail("memprocfs must not be reached")))

    with pytest.raises(OSError, match=r"libusb-1\.0\.so\.0"):
        memprocfs_driver.main(["scan", "--rules", "r.yar", "--max-results", "1", "--", "-device", "image"])
    with pytest.raises(OSError, match=r"libusb-1\.0\.so\.0"):
        memprocfs_driver.main(["--output-dir", "out", "--", "-device", "image"])


def test_the_driver_scans_a_process_or_physical_memory_and_prints_each_match(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    results = [_match("c2", {"$a": [4096]}), _match("always")]
    calls: list[tuple[str, tuple[Any, ...]]] = []
    search = _Search(results)
    vmm = _vmm_with(search, calls)
    monkeypatch.setitem(sys.modules, "memprocfs", types.SimpleNamespace(Vmm=lambda arguments: calls.append(("open", tuple(arguments))) or vmm()))
    rules = str(tmp_path / "rules.yar")

    assert (
        memprocfs_driver.main(
            [
                "scan",
                "--rules",
                rules,
                "--max-results",
                "11",
                "--pid",
                "3316",
                "--address-min",
                "4096",
                "--address-max",
                "8192",
                "--",
                "-device",
                "image",
            ]
        )
        == 0
    )
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == results
    assert calls == [("open", ("-device", "image")), ("pid", (3316,)), ("process", ([rules], 4096, 8192))]
    assert search.max_results == 11, "set on the search before it started: the binding ignores the positional argument"

    calls.clear()
    assert memprocfs_driver.main(["scan", "--rules", rules, "--max-results", "5", "--", "-device", "image"]) == 0
    assert calls[1] == ("physical", ([rules], 0, 0x80000000)), (
        "physical memory reads an upper bound of 0 as nothing: the end of its memory map is given"
    )
    assert search.max_results == 5
    assert vmm.closed


@pytest.mark.parametrize(("address_min", "searched"), [(0x7FFFF000, True), (0x80000000, False), (0x90000000, False)])
def test_a_physical_scan_that_starts_at_or_past_the_end_of_memory_searches_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    address_min: int,
    searched: bool,  # noqa: FBT001
) -> None:
    """MPF-013: without address_max the range ends at the end of memory; MemProcFS refuses an upper bound at or below the lower one."""
    calls: list[tuple[str, tuple[Any, ...]]] = []
    vmm = _vmm_with(_Search([_match("c2", {"$a": [4096]})]), calls)
    monkeypatch.setitem(sys.modules, "memprocfs", types.SimpleNamespace(Vmm=lambda _arguments: vmm()))
    argv = ["scan", "--rules", str(tmp_path / "r.yar"), "--max-results", "5", "--address-min", str(address_min), "--", "-device", "image"]

    assert memprocfs_driver.main(argv) == 0

    assert bool(calls) is searched
    assert bool(capsys.readouterr().out) is searched
    assert vmm.closed


def test_the_version_is_the_first_line_and_the_second_says_whether_the_yara_library_is_there(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    package = tmp_path / "memprocfs"
    package.mkdir()
    monkeypatch.setattr(memprocfs_driver, "distribution", lambda _name: types.SimpleNamespace(locate_file=lambda name: tmp_path / name))
    monkeypatch.setattr(memprocfs_driver, "version", lambda _name: "5.19.4")
    library = "vmmyara.dll" if sys.platform == "win32" else "vmmyara.so"

    assert memprocfs_driver.main(["--version"]) == 0
    absent = capsys.readouterr().out
    (package / library).write_bytes(b"x")
    assert memprocfs_driver.main(["--version"]) == 0
    present = capsys.readouterr().out

    assert absent.splitlines()[0] == "5.19.4"
    assert (memprocfs_yara.parse_yara_library(absent), memprocfs_yara.parse_yara_library(present)) == (False, True)
    assert memprocfs_yara.parse_yara_library("5.19.4\n") is None, "an old driver, or one that could not be asked, does not say"
    assert memprocfs_driver.YARA_LIBRARY_KEY == memprocfs_yara.YARA_LIBRARY_KEY


def test_a_search_that_read_nothing_and_did_not_succeed_is_reported_as_rules_not_loaded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """MemProcFS gives no other sign that the rules could not be loaded."""
    calls: list[tuple[str, tuple[Any, ...]]] = []
    vmm = _vmm_with(_Search([], success=False, searched=0), calls)
    monkeypatch.setitem(sys.modules, "memprocfs", types.SimpleNamespace(Vmm=lambda _arguments: vmm()))

    rc = memprocfs_driver.main(["scan", "--rules", str(tmp_path / "r.yar"), "--max-results", "5", "--", "-device", "image"])

    assert rc == memprocfs_driver.RULES_NOT_LOADED_EXIT
    assert memprocfs_driver.RULES_NOT_LOADED in capsys.readouterr().err
    assert vmm.closed


def test_a_search_that_failed_after_reading_keeps_what_it_found_and_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    vmm = _vmm_with(_Search([_match("c2", {"$a": [4096]})], success=False, searched=4096), [])
    monkeypatch.setitem(sys.modules, "memprocfs", types.SimpleNamespace(Vmm=lambda _arguments: vmm()))

    rc = memprocfs_driver.main(["scan", "--rules", str(tmp_path / "r.yar"), "--max-results", "5", "--", "-device", "image"])

    captured = capsys.readouterr()
    assert rc == 1
    assert "c2" in captured.out
    assert "did not complete" in captured.err


def test_the_driver_and_the_worker_agree_on_the_rules_not_loaded_signal() -> None:
    assert memprocfs_driver.RULES_NOT_LOADED == memprocfs_yara.RULES_NOT_LOADED_MARK
    assert memprocfs_driver.RULES_NOT_LOADED_EXIT == memprocfs_yara.RULES_NOT_LOADED_EXIT


def test_the_job_kind_and_the_worker_body_are_the_ones_the_catalog_declares() -> None:
    from atoami.mcp.adhoc_catalog import CATALOG, InputUnit  # noqa: PLC0415

    [tool] = [item for item in CATALOG if item.name == memprocfs_yara.TOOL]
    assert (tool.input_unit, tool.external_tool, tool.config_section, tool.requires_warmup) == (InputUnit.ARTIFACT, "memprocfs", "memory", False)
    assert tool.columns == memprocfs_yara.COLUMNS
    assert adhoc_worker._execute_memprocfs_yara  # noqa: SLF001 -- the one body the worker dispatches this tool to


@pytest.mark.parametrize("name", memprocfs_yara.LINUX_YARA_LIBRARIES)
def test_either_linux_library_alone_counts_for_the_venv_check_and_for_the_drivers_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str
) -> None:
    """MemProcFS loads vmmyara2.so when vmmyara.so cannot be loaded, so a venv with only the second one can scan."""
    python = _venv_with_python(tmp_path, library=False)
    package = tmp_path / "venv" / "lib" / "python3.13" / "site-packages" / "memprocfs"
    (package / name).write_bytes(b"")
    monkeypatch.setattr(memprocfs_driver.sys, "platform", "linux")
    # Not what is checked here, and Windows has no time.tzset() for a platform that only says it is Linux.
    monkeypatch.setattr(memprocfs_driver, "use_utc_as_local_time", lambda: None)
    monkeypatch.setattr(memprocfs_driver, "distribution", lambda _name: types.SimpleNamespace(locate_file=lambda item: package.parent / item))
    monkeypatch.setattr(memprocfs_driver, "version", lambda _name: "5.19.4")

    assert memprocfs_yara.yara_library_in_venv(python) is True
    assert memprocfs_yara.yara_library_paths(python) == [package / name]
    assert memprocfs_driver.main(["--version"]) == 0
    assert memprocfs_yara.parse_yara_library(capsys.readouterr().out) is True


@pytest.mark.parametrize("how", ["missing", "unopenable"])
@pytest.mark.parametrize("stderr", [None, memprocfs_yara.RULES_NOT_LOADED_MARK], ids=["after-write", "at-load"])
def test_rules_that_cannot_be_read_back_are_named_as_such(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, stderr: str | None) -> None:
    """MPF-033: the job's own ``rules.yar`` removed or blocked, before its hash or while the driver loads it."""
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch, rules=RULE)
    _install_driver(context, [])

    def broken(path: Path) -> None:
        path.unlink()
        if how == "unopenable":
            path.mkdir()

    if stderr is None:
        write_bytes = Path.write_bytes

        def write_and_break(path: Path, data: bytes) -> int:
            written = write_bytes(path, data)
            if path.name == memprocfs_yara.RULES_FILENAME:
                broken(path)
            return written

        monkeypatch.setattr(Path, "write_bytes", write_and_break)
    else:

        def scan(command: list[str], **_kwargs: object) -> None:
            broken(Path(command[command.index("--rules") + 1]))
            msg = f"E_TOOL_EXEC_FAILED: memprocfs.yara exited with code 3: {stderr}"
            raise RuntimeError(msg)

        monkeypatch.setattr(adhoc_worker, "run_tool_streaming", scan)

    result = _run(context, case_dir, operation_id)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    message = _finish_record(case_dir, operation_id)[2]
    assert "(rules.yar) is missing or cannot be opened; antivirus software may have" in message
    assert str(tmp_path) not in message


@pytest.mark.parametrize("how", ["missing", "unopenable"])
@pytest.mark.parametrize("broken_file", ["source", "written"])
def test_a_rule_set_s_files_that_cannot_be_read_are_named_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, broken_file: str
) -> None:
    """MPF-033: a rule file of the set gone or blocked after it was listed, and ``rules.yar`` before its hash."""
    directory = _rule_files(tmp_path, **{"a.yar": RULE})
    context, case_dir = _case(tmp_path, rule_sets={"mine": str(directory)})
    operation_id = _accept(context, monkeypatch, rule_set="mine")
    _install_driver(context, [])

    def broken(path: Path) -> None:
        path.unlink()
        if how == "unopenable":
            path.mkdir()

    if broken_file == "source":
        rules_text = memprocfs_yara.rules_text

        def read_after_breaking(args: dict[str, Any], rule_files: list[Path]) -> str:
            broken(rule_files[0])
            return rules_text(args, rule_files)

        monkeypatch.setattr(memprocfs_yara, "rules_text", read_after_breaking)
    else:
        write_bytes = Path.write_bytes

        def write_and_break(path: Path, data: bytes) -> int:
            written = write_bytes(path, data)
            if path.name == memprocfs_yara.RULES_FILENAME:
                broken(path)
            return written

        monkeypatch.setattr(Path, "write_bytes", write_and_break)

    result = _run(context, case_dir, operation_id)

    code = "E_ADHOC_TOOL_UNAVAILABLE" if broken_file == "source" else "E_TOOL_EXEC_FAILED"
    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, code)
    message = _finish_record(case_dir, operation_id)[2]
    assert "antivirus software may have" in message
    assert str(tmp_path) not in message
