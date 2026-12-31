# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``start_adhoc_derivation`` acceptance: MDP-002, MDP-003, MDP-015 and the records of an accepted dump job.

The worker start is replaced by the fake process of ``test_mcp_adhoc_memory``; what the worker does with a
dump job is exercised with the worker itself (docs/design/14-quality-and-ops.md 14.26).
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import adhoc_jobs
from atoami.core.operation_control import cancel_request_path
from atoami.core.operation_log import append_operation_accepted, has_operation_entry, record_case_operation
from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result, operation_status, operations
from atoami.mcp.adhoc_catalog import DERIVATION, declaration
from atoami.mcp.errors import ToolFailure
from atoami.runners.memory.adhoc import DUMP_PLUGINS, AdhocParamError, build_dump_command, validate_dump_args
from atoami.runners.memory.inputs import MemoryInputs
from atoami.runners.memory.volatility import PLUGIN_DIR
from tests.test_mcp_adhoc_memory import (
    ARTIFACT_ID,
    CASE_ID,
    HOST_ID,
    _access_rows,
    _dispatched,
    _failure,
    _fast_start_watch,  # noqa: F401 -- an autouse fixture the module under test needs
    _memory_case,
    _spawn_with,
    _status,
)
from tests.test_memory_adhoc import _REQUIREMENTS_PROBE, LIST_ELEMENT_TYPE, REQUIREMENT_CLASS, VOL_BIN_DIR, requires_volatility

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

DUMPFILES = "windows.dumpfiles.DumpFiles"
PEDUMP = "windows.pedump.PEDump"
MEMMAP = "windows.memmap.Memmap"
VADINFO = "windows.vadinfo.VadInfo"


#: Arguments that Volatility takes as a list and the table takes as one value (``vadinfo``'s ``address`` belongs to one process).
SINGLE_OF_LIST = {(VADINFO, "pid")}


def _arguments(plugin: str = DUMPFILES, args: dict[str, Any] | None = None, **overrides: object) -> dict[str, Any]:
    return {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": ARTIFACT_ID,
        "tool": plugin,
        "args": {"pid": 4} if args is None else args,
        **overrides,
    }


def _start(context: McpContext, arguments: dict[str, Any]) -> Any:  # noqa: ANN401
    return _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, arguments)


REFUSED = [
    pytest.param(DUMPFILES, {}, "args", id="dumpfiles-no-narrowing"),
    pytest.param(DUMPFILES, {"ignore_case": True}, "args", id="dumpfiles-ignore-case-alone"),
    pytest.param(DUMPFILES, {"pid": 4, "ignore_case": True}, "ignore_case", id="dumpfiles-ignore-case-without-filter"),
    pytest.param(DUMPFILES, {"filter": "x", "virtaddr": [1]}, "filter", id="dumpfiles-filter-with-virtaddr"),
    pytest.param(DUMPFILES, {"filter": "x", "physaddr": [1]}, "filter", id="dumpfiles-filter-with-physaddr"),
    pytest.param(DUMPFILES, {"pid": 4, "virtaddr": [1]}, "pid", id="dumpfiles-pid-with-virtaddr"),
    pytest.param(DUMPFILES, {"pid": 4, "physaddr": [1]}, "pid", id="dumpfiles-pid-with-physaddr"),
    pytest.param(DUMPFILES, {"virtaddr": []}, "virtaddr", id="dumpfiles-empty-array"),
    pytest.param(DUMPFILES, {"virtaddr": list(range(257))}, "virtaddr", id="dumpfiles-too-many-addresses"),
    pytest.param(DUMPFILES, {"filter": "x" * 1025}, "filter", id="dumpfiles-long-filter"),
    pytest.param(DUMPFILES, {"pid": 4, "dump": True}, "dump", id="dumpfiles-unknown-argument"),
    pytest.param(PEDUMP, {"pid": [4]}, "base", id="pedump-no-base"),
    pytest.param(PEDUMP, {"base": 1}, "pid", id="pedump-neither-pid-nor-kernel-module"),
    pytest.param(PEDUMP, {"base": 1, "pid": [4], "kernel_module": True}, "pid", id="pedump-both"),
    pytest.param(PEDUMP, {"base": 1, "kernel_module": False}, "kernel_module", id="pedump-kernel-module-false"),
    pytest.param(PEDUMP, {"base": 1, "pid": 4}, "pid", id="pedump-scalar-pid"),
    pytest.param(MEMMAP, {}, "pid", id="memmap-no-pid"),
    pytest.param(MEMMAP, {"pid": 4, "dump": True}, "dump", id="memmap-dump-is-not-the-requests"),
    pytest.param(VADINFO, {"pid": 4}, "address", id="vadinfo-no-address"),
    pytest.param(VADINFO, {"address": 4096}, "pid", id="vadinfo-no-pid"),
    pytest.param(VADINFO, {"pid": [4, 8], "address": 4096}, "pid", id="vadinfo-several-pids"),
    pytest.param(VADINFO, {"pid": 4, "address": 4096, "maxsize": 0}, "maxsize", id="vadinfo-maxsize-is-not-the-requests"),
    pytest.param(VADINFO, {"pid": 4, "address": 4096, "dump": True}, "dump", id="vadinfo-dump-is-not-the-requests"),
    pytest.param("windows.pslist.PsList", {}, "tool", id="not-a-dump-plugin"),
    pytest.param("windows.mftscan.MFTScan", {}, "tool", id="analysis-only-tool"),
    pytest.param("pe_headers.PEHeaders", {"pid": [4]}, "tool", id="pe-headers-is-an-analysis-tool"),
]

ACCEPTED = [
    pytest.param(DUMPFILES, {"pid": 4}, id="dumpfiles-pid"),
    pytest.param(DUMPFILES, {"virtaddr": [1, 2]}, id="dumpfiles-virtaddr"),
    pytest.param(DUMPFILES, {"physaddr": [1]}, id="dumpfiles-physaddr"),
    pytest.param(DUMPFILES, {"filter": r"\.exe$", "ignore_case": True}, id="dumpfiles-filter-ignore-case"),
    pytest.param(PEDUMP, {"base": 4096, "pid": [4, 8]}, id="pedump-pid"),
    pytest.param(PEDUMP, {"base": 4096, "kernel_module": True}, id="pedump-kernel-module"),
    pytest.param(MEMMAP, {"pid": 4}, id="memmap-pid"),
    pytest.param(VADINFO, {"pid": 4, "address": 0x7FF600001234}, id="vadinfo-pid-and-address"),
]


@pytest.mark.parametrize(("plugin", "args", "field"), REFUSED)
def test_a_request_without_the_narrowing_a_plugin_needs_is_refused(plugin: str, args: dict[str, Any], field: str) -> None:
    """MDP-002: the narrowing is required per plugin; a refusal names the argument it is about."""
    with pytest.raises(AdhocParamError) as excinfo:
        validate_dump_args(plugin, args)
    assert excinfo.value.field == field


def test_a_scalar_pid_for_pedump_is_told_to_be_an_array_with_the_callers_own_value() -> None:
    """MDP-002: PEDump takes ``pid`` as an array even for one process (one ``base`` is shared by system DLLs); the refusal shows ``[1234]``."""
    with pytest.raises(AdhocParamError) as excinfo:
        validate_dump_args(PEDUMP, {"base": 4096, "pid": 1234})
    assert excinfo.value.field == "pid"
    assert "array of integers" in str(excinfo.value)
    assert "[1234]" in str(excinfo.value)


@pytest.mark.parametrize("pid", [-1, 4294967296])
def test_an_out_of_range_scalar_pid_gets_the_array_shape_and_bounds_not_an_invalid_example(pid: int) -> None:
    """MDP-002: the refusal does not propose ``[pid]`` when the array would reject that very value."""
    with pytest.raises(AdhocParamError) as excinfo:
        validate_dump_args(PEDUMP, {"base": 4096, "pid": pid})
    assert excinfo.value.field == "pid"
    assert "array of integers" in str(excinfo.value)
    assert f"[{pid}]" not in str(excinfo.value)
    assert "between 0 and 4294967295" in str(excinfo.value)


@pytest.mark.parametrize(("plugin", "args"), ACCEPTED)
def test_a_request_that_meets_the_narrowing_is_accepted(plugin: str, args: dict[str, Any]) -> None:
    validate_dump_args(plugin, args)


def test_max_bytes_may_lower_the_servers_cap_but_not_raise_it() -> None:
    """MDP-002: a ``max_bytes`` over ``mcp.adhoc.memory.dump_max_bytes`` is refused; at or under it is kept."""
    validate_dump_args(MEMMAP, {"pid": 4}, max_bytes=100, limit=100)
    validate_dump_args(MEMMAP, {"pid": 4}, max_bytes=1, limit=100)
    for bad in (101, 0, -1, True, "5", 1.5):
        with pytest.raises(AdhocParamError) as excinfo:
            validate_dump_args(MEMMAP, {"pid": 4}, max_bytes=bad, limit=100)
        assert excinfo.value.field == "max_bytes"


@pytest.mark.parametrize(("plugin", "args", "field"), REFUSED[:6])
def test_the_tool_refuses_with_the_allowlist_error_and_accepts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin: str, args: dict[str, Any], field: str
) -> None:
    """MDP-002 through the tool: ``E_ADHOC_PARAM_INVALID``, the argument in ``details.field``, and no job."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments(plugin, args)))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == field
    assert workers == []
    assert not [entry for entry in (case_dir / "adhoc").iterdir() if entry.name != "accept.lock"]


def test_a_max_bytes_over_the_servers_cap_is_refused_by_the_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")
    cap = context.mcp_config.mcp.adhoc.memory.dump_max_bytes

    failure = _failure(lambda: _start(context, _arguments(MEMMAP, {"pid": 4}, max_bytes=cap + 1)))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "max_bytes"


def test_the_servers_default_cap_is_four_gibibytes(tmp_path: Path) -> None:
    context, _ = _memory_case(tmp_path)
    assert context.mcp_config.mcp.adhoc.memory.dump_max_bytes == 4 * 1024**3


def _inputs(tmp_path: Path) -> MemoryInputs:
    return MemoryInputs(image_path=tmp_path / "memory.raw", swap_paths=(None, tmp_path / "pagefile.sys"))


ACCEPTED_COMMANDS = [
    (DUMPFILES, {"pid": 4, "filter": "a b", "ignore_case": True}, [DUMPFILES, "--pid=4", "--filter=a b", "--ignore-case"]),
    (DUMPFILES, {"virtaddr": [1, 2, 3]}, [DUMPFILES, "--virtaddr", "1", "2", "3"]),
    (DUMPFILES, {"physaddr": [5]}, [DUMPFILES, "--physaddr", "5"]),
    (PEDUMP, {"base": 4096, "pid": [4, 8]}, [PEDUMP, "--base=4096", "--pid", "4", "8"]),
    (PEDUMP, {"base": 4096, "kernel_module": True}, [PEDUMP, "--base=4096", "--kernel-module"]),
    (MEMMAP, {"pid": 4}, [MEMMAP, "--pid=4", "--dump"]),
    (VADINFO, {"pid": 4, "address": 4096}, [VADINFO, "--pid=4", "--address=4096", "--dump", "--maxsize=0"]),
]


@pytest.mark.parametrize(("plugin", "args", "expected_tail"), ACCEPTED_COMMANDS)
def test_the_command_puts_the_output_directory_before_the_plugin_and_dump_after_it(
    tmp_path: Path, plugin: str, args: dict[str, Any], expected_tail: list[str]
) -> None:
    """MDP-003: ``-o`` is the job's ``files/``; ``--dump`` comes from the builder for memmap; booleans are flags; arrays are listed."""
    output = tmp_path / "adhoc" / "op" / "files"

    command = build_dump_command(vol_path=tmp_path / "vol", inputs=_inputs(tmp_path), tool=plugin, args=args, output_dir=output)

    assert command[command.index("-o") + 1] == str(output)
    assert command.index("-o") < command.index(plugin) == command.index("-f") + 2
    verbosity = "-vvvvv" if plugin == DUMPFILES and {"virtaddr", "physaddr"} & set(args) else "-vv"
    assert command.index(verbosity) < command.index(plugin)
    assert verbosity not in expected_tail
    assert command[command.index(plugin) :] == expected_tail


def test_ignore_case_false_adds_no_flag(tmp_path: Path) -> None:
    command = build_dump_command(
        vol_path=tmp_path / "vol",
        inputs=_inputs(tmp_path),
        tool=DUMPFILES,
        args={"filter": "x", "ignore_case": False},
        output_dir=tmp_path / "files",
    )
    assert "--ignore-case" not in command


def test_a_command_over_the_line_limit_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AdhocParamError):
        build_dump_command(
            vol_path=tmp_path / "vol",
            inputs=_inputs(tmp_path),
            tool=DUMPFILES,
            args={"virtaddr": [2**64 - 1] * 256},
            output_dir=tmp_path / ("d" * 30000),
        )


def test_the_dump_plugin_table_is_the_chapters_four() -> None:
    assert list(DUMP_PLUGINS) == [DUMPFILES, PEDUMP, MEMMAP, VADINFO]


def test_an_accepted_dump_job_records_everything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-016 (accept side): the job keeps the cap, the operation log names ``derived_files``, the access log names the cap."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")

    result = _start(context, _arguments(PEDUMP, {"base": 4096, "pid": [4]}, max_bytes=1000))

    job = adhoc_jobs.read_job(case_dir, result.operation_id)
    assert (job["tool"], job["args"], job["max_bytes"]) == (PEDUMP, {"base": 4096, "pid": [4]}, 1000)
    assert job["artifact_id"] == ARTIFACT_ID
    (command,) = [worker.command for worker in workers]
    assert command[1:3] == ["-m", "atoami.runners.memory.adhoc_worker"]
    assert has_operation_entry(case_dir=case_dir, event_type="operation_accepted", result_status="success", operation_id=result.operation_id)
    accepted = next(entry for entry in operation_status._read_entries(case_dir, result.operation_id) if entry.event_type == "operation_accepted")  # noqa: SLF001
    assert '"operation": "adhoc_derivation"' in (accepted.details or "").replace('":"', '": "')
    (row,) = _access_rows(case_dir)
    assert row["event_type"] == "adhoc_query"
    assert row["tool"] == "volatility3"
    assert row["args"] == {
        "tool": PEDUMP,
        "args": {"base": 4096, "pid": [4]},
        "max_bytes": 1000,
        "operation_id": result.operation_id,
    }


def test_a_dump_job_without_max_bytes_keeps_the_servers_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    result = _start(context, _arguments(MEMMAP, {"pid": 4}))

    assert adhoc_jobs.read_job(case_dir, result.operation_id)["max_bytes"] == context.mcp_config.mcp.adhoc.memory.dump_max_bytes
    (row,) = _access_rows(case_dir)
    assert "max_bytes" not in row["args"]


def test_the_limit_on_running_jobs_counts_dumps_with_plugin_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The case's ``max_concurrent`` is shared by both tools (05章)."""
    context, _ = _memory_case(tmp_path)
    config = context.mcp_config.model_copy(deep=True)
    config.mcp.adhoc.memory.max_concurrent = 1
    context = replace(context, mcp_config=config)
    _spawn_with(monkeypatch, "do_nothing")
    _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(MEMMAP, {"pid": 4}))

    failure = _failure(lambda: _start(context, _arguments(MEMMAP, {"pid": 4})))

    assert failure.error_object.error_code == "E_ADHOC_JOB_LIMIT"


def test_a_dump_plugin_that_only_the_dump_tool_runs_is_refused_by_start_adhoc_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    for plugin in (DUMPFILES, PEDUMP):
        failure = _failure(lambda plugin=plugin: _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(plugin)))
        assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"


def test_an_analysis_only_tool_is_refused_by_start_adhoc_derivation_when_the_handler_is_called_directly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AJC-002: past the input schema (a direct handler call) the server's own check refuses it, and nothing is accepted."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _arguments("windows.mftscan.MFTScan", {})))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "tool"
    assert workers == []
    assert not adhoc_jobs.adhoc_dir(case_dir).exists() or not any(adhoc_jobs.adhoc_dir(case_dir).glob("*/"))


def test_get_adhoc_result_refuses_a_dump_operation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-015: a dump job is refused, and the message tells the investigator how to read what the job wrote."""
    context, _ = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")
    started = _start(context, _arguments(MEMMAP, {"pid": 4}))

    failure = _failure(
        lambda: _dispatched(adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL, context, {"case_id": CASE_ID, "operation_id": started.operation_id})
    )

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details == {"field": "operation_id", "operation": "adhoc_derivation"}
    message = failure.error_object.message
    assert "is an ad-hoc derivation" in message
    assert "reads only analysis jobs (start_adhoc_analysis)" in message
    assert "derived_artifact_ids from get_operation_status as artifact_id to list_evidence_files" in message


def test_get_adhoc_result_refuses_an_operation_of_another_kind(tmp_path: Path) -> None:
    """MDP-015: any other accepted operation is refused with a message naming its kind (``extract`` reaches this branch too)."""
    context, case_dir = _memory_case(tmp_path)
    append_operation_accepted(case_dir=case_dir, case_id=CASE_ID, operation="extract", operation_id="op-extract", actor_username="alice")

    failure = _failure(lambda: _dispatched(adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL, context, {"case_id": CASE_ID, "operation_id": "op-extract"}))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details == {"field": "operation_id", "operation": "extract"}
    assert "was accepted as 'extract'" in failure.error_object.message
    assert "reads only analysis jobs started by start_adhoc_analysis" in failure.error_object.message


def test_the_tool_error_is_a_documented_code() -> None:
    assert isinstance(ToolFailure(error_code="E_ADHOC_DUMP_TOO_LARGE", message="x"), ToolFailure)
    assert isinstance(ToolFailure(error_code="E_ADHOC_DUMP_OUTPUT_INVALID", message="x"), ToolFailure)


# --- MDP-001: the dump table and the installed Volatility ---------------------------------------------


@pytest.fixture(scope="module")
def dump_requirements() -> list[dict[str, Any]]:
    """What the installed Volatility says each dump plugin needs, asked in one subprocess."""
    answered = subprocess.run(  # noqa: S603
        [str(VOL_BIN_DIR / "python"), "-c", _REQUIREMENTS_PROBE, json.dumps(list(DUMP_PLUGINS)), str(PLUGIN_DIR)],
        capture_output=True,
        text=True,
        timeout=180,
        check=True,
    )
    return json.loads(answered.stdout)


@requires_volatility
def test_the_dump_table_matches_what_the_installed_volatility_needs(dump_requirements: list[dict[str, Any]]) -> None:
    """MDP-001: every argument of the table exists in Volatility with the table's kind; ``base`` is required there too."""
    assert [entry["plugin"] for entry in dump_requirements] == list(DUMP_PLUGINS)
    for entry in dump_requirements:
        plugin = entry["plugin"]
        by_name = {requirement["name"]: requirement for requirement in entry["requirements"]}
        for name, spec in DUMP_PLUGINS[plugin].items():
            # Volatility spells a requirement either way (``kernel_module``, ``ignore-case``); its CLI option is always hyphenated.
            requirement = by_name.get(name) or by_name.get(name.replace("_", "-"))
            assert requirement is not None, f"{plugin}: {name} is not a requirement of the plugin"
            if (plugin, name) in SINGLE_OF_LIST:
                # Volatility takes a list; the request gives one value, which the builder passes as ``--pid=N`` (06章).
                assert requirement["class"] == "ListRequirement", f"{plugin}: {name} is no list in Volatility"
                continue
            assert requirement["class"] in REQUIREMENT_CLASS[spec.kind], f"{plugin}: {name} is a {requirement['class']}, the table says {spec.kind}"
            assert requirement["optional"] or spec.required, f"{plugin}: {name} is optional here but Volatility needs it"
            if spec.kind in LIST_ELEMENT_TYPE:
                assert requirement["element_type"] == LIST_ELEMENT_TYPE[spec.kind], f"{plugin}: {name} lists {requirement['element_type']}"
    pedump = next(entry for entry in dump_requirements if entry["plugin"] == PEDUMP)
    assert next(requirement for requirement in pedump["requirements"] if requirement["name"] == "base")["optional"] is False


@requires_volatility
def test_memmap_has_the_dump_option_the_builder_adds(dump_requirements: list[dict[str, Any]]) -> None:
    memmap = next(entry for entry in dump_requirements if entry["plugin"] == MEMMAP)
    dump = next((requirement for requirement in memmap["requirements"] if requirement["name"] == "dump"), None)
    assert dump is not None
    assert dump["class"] == "BooleanRequirement"


@requires_volatility
@pytest.mark.parametrize(("plugin", "args", "_tail"), [pytest.param(*case, id=f"{index}-{case[0]}") for index, case in enumerate(ACCEPTED_COMMANDS)])
def test_the_installed_volatility_accepts_the_dump_argv(plugin: str, args: dict[str, Any], _tail: list[str], tmp_path: Path) -> None:
    """MDP-003 against the real CLI: argparse takes ``-o``, every option and ``--dump``; what fails afterwards is the image."""
    image = tmp_path / "mem.raw"
    image.write_bytes(b"not an image")
    (tmp_path / "files").mkdir()  # Volatility refuses an output directory that does not exist, so the worker makes it first
    command = build_dump_command(
        vol_path=VOL_BIN_DIR / "vol",
        inputs=MemoryInputs(image_path=image, swap_paths=(None,)),
        tool=plugin,
        args=args,
        output_dir=tmp_path / "files",
    )
    answered = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)  # noqa: S603
    assert answered.returncode != 2, answered.stderr
    assert "usage:" not in answered.stderr, answered.stderr
    assert "unrecognized arguments" not in answered.stderr, answered.stderr


def _finish(context: McpContext, case_dir: Path, operation_id: str, *, result_status: str, error_code: str | None, details: dict[str, Any]) -> None:
    adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC), finished_at=datetime.now(UTC))
    record_case_operation(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type="adhoc_derivation_finish",
        result_status=result_status,
        actor_username=context.actor_username,
        actor_origin=context.actor_origin,
        operation_id=operation_id,
        host_id=HOST_ID,
        artifact_id=ARTIFACT_ID,
        error_code=error_code,
        details=details,
    )


def test_operation_status_of_a_dump_returns_the_registered_artifact_when_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-004 (status side): ``derived_artifact_ids`` comes from the finish record; ``scope.artifact_id`` stays the ``memory_dir``."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments(MEMMAP, {"pid": 4})).operation_id

    waiting = _status(context, operation_id)
    assert (waiting.operation, waiting.state, waiting.derived_artifact_ids) == ("adhoc_derivation", "accepted", None)

    _finish(
        context, case_dir, operation_id, result_status="success", error_code=None, details={"dump_artifact_id": "derived_files-001", "file_count": 2}
    )
    done = _status(context, operation_id)

    assert (done.state, done.derived_artifact_ids, done.scope.artifact_id) == ("completed", ["derived_files-001"], ARTIFACT_ID)


def test_a_dump_that_wrote_no_file_completes_without_an_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-005 (status side)."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments(MEMMAP, {"pid": 4})).operation_id

    _finish(context, case_dir, operation_id, result_status="success", error_code=None, details={"dump_artifact_id": None, "file_count": 0})

    done = _status(context, operation_id)
    assert (done.state, done.derived_artifact_ids, done.dump_failures) == ("completed", [], None)


@pytest.mark.parametrize(("plugin", "args"), [(VADINFO, {"pid": 4, "address": 4096}), (MEMMAP, {"pid": 4})])
def test_a_completed_derivation_carries_its_tools_notes_with_no_file_written_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin: str, args: dict[str, Any]
) -> None:
    """TDN-012 (derivation side): there are no result pages, so the status carries them."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments(plugin, args)).operation_id
    assert _status(context, operation_id).result_notes is None

    _finish(context, case_dir, operation_id, result_status="success", error_code=None, details={"dump_artifact_id": None, "file_count": 0})

    tool = declaration(DERIVATION, plugin)
    assert tool is not None
    assert _status(context, operation_id).model_dump()["result_notes"] == tool.result_notes


@pytest.mark.parametrize(
    ("error_code", "state"),
    [("E_ADHOC_DUMP_TOO_LARGE", "failed"), ("E_ADHOC_DUMP_OUTPUT_INVALID", "failed"), ("E_CANCELED_BY_USER", "canceled")],
)
def test_a_dump_that_did_not_complete_has_no_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str, state: str) -> None:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments(MEMMAP, {"pid": 4})).operation_id

    _finish(context, case_dir, operation_id, result_status="failed", error_code=error_code, details={"dump_artifact_id": None})

    done = _status(context, operation_id)
    assert (done.state, done.error_code if state == "failed" else None, done.derived_artifact_ids) == (
        state,
        error_code if state == "failed" else None,
        None,
    )


def test_another_operation_has_a_null_dump_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(MEMMAP, {"pid": 4})).operation_id

    body = _status(context, operation_id)

    assert (body.operation, body.derived_artifact_ids) == ("adhoc_analysis", None)
    assert body.model_dump()["derived_artifact_ids"] is None
    assert "dump_artifact_id" not in body.model_dump()


def test_cancel_asks_a_running_dump_to_stop_by_its_own_handle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-009 (request side): a running dump job takes the cancel request like a plugin job; one not running is refused with its state."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments(MEMMAP, {"pid": 4})).operation_id
    cancel = operations.CANCEL_ANALYSIS_TOOL.handler

    refused = _failure(lambda: cancel(context, {"case_id": CASE_ID, "operation_id": operation_id}))
    assert (refused.error_object.error_code, refused.error_object.details["state"]) == ("E_STATE_NOT_RUNNING", "accepted")

    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC))
    record_case_operation(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type="adhoc_derivation_start",
        result_status="success",
        actor_username=context.actor_username,
        actor_origin=context.actor_origin,
        operation_id=operation_id,
        host_id=HOST_ID,
        artifact_id=ARTIFACT_ID,
    )
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: True)

    accepted = cancel(context, {"case_id": CASE_ID, "operation_id": operation_id})

    assert accepted.operation_id == operation_id
    assert cancel_request_path(case_dir, operation_id).is_file()
