# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``start_adhoc_analysis`` acceptance: the conditions that accept, the worker start, and both records.

Exercises the tool pair's handlers directly, with the worker start replaced by a fake process and the
dispatch's access-log recording mirrored by ``_dispatched`` (the AHM rows docs/design/14-quality-and-ops.md
14.8 lists: AHM-002, 006, 007, 008, 009, 010, 011, 013, 016, 018, 021).
"""

from __future__ import annotations

import base64
import errno
import json
import multiprocessing
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Self

import pytest
import yaml
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS

from atoami.cli import main
from atoami.config import DEFAULT_TOOLS_CONFIG_PATH, load_tool_path
from atoami.core import adhoc_cancel, adhoc_jobs, adhoc_launch
from atoami.core.operation_control import cancel_request_path, is_cancel_requested
from atoami.core.operation_log import has_operation_entry, record_case_operation
from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result, operations, server
from atoami.mcp.access_log import access_log_path
from atoami.mcp.adhoc_catalog import ANALYSIS, declaration
from atoami.mcp.errors import ToolFailure
from atoami.mcp.operation_status import _read_entries
from atoami.mcp.tools import check_input_schema
from atoami.runners.memory import adhoc, volatility
from atoami.runners.memory.adhoc import MAX_COMMAND_LINE_CHARS, build_adhoc_command, command_line_units
from atoami.runners.memory.inputs import MemoryInputs, resolve_memory_inputs
from atoami.runners.memory.volatility import resolve_job_inputs
from tests.adhoc_command_line import PESYMBOLS, args_of_length
from tests.mcp_harness import host_entry, make_context, write_case, write_lock
from tests.mcp_harness import operation_status as operation_status_of
from tests.subprocess_support import patch_subprocess

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.mcp.context import McpContext

CASE_ID = "c1"
HOST_ID = "h1"
ARTIFACT_ID = "mem1"
PLUGIN = "windows.memmap.Memmap"


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the 5-second start watch from costing the suite real time."""
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


def _memory_case(tmp_path: Path, *, warmup: bool = True) -> tuple[McpContext, Path]:
    """One windows case whose memory_dir artifact is a real directory holding a real image file."""
    memory_dir = tmp_path / "evidence" / ARTIFACT_ID
    memory_dir.mkdir(parents=True)
    image = memory_dir / "memory.raw"
    image.write_bytes(b"image bytes")
    entry = host_entry(HOST_ID, artifacts=((ARTIFACT_ID, "memory_dir"),))
    entry["artifacts"][0]["path"] = str(memory_dir)
    case_dir = write_case(tmp_path / "cases", CASE_ID, hosts=[entry])
    if warmup:
        _write_warmup(case_dir, image)
    # Acceptance looks for the executable (ADR-0173); no test here runs it, so an empty file stands in for Volatility.
    vol = tmp_path / "stub-tools" / "vol"
    vol.parent.mkdir(parents=True, exist_ok=True)
    vol.write_text("", encoding="utf-8")
    tools = tmp_path / "tools.yaml"
    tools.write_text(yaml.safe_dump({"tools": {"volatility3": str(vol)}}), encoding="utf-8")
    return replace(make_context(tmp_path / "cases"), tools_config_path=tools), case_dir


def _write_warmup(case_dir: Path, image: Path, host_os: str = "windows") -> None:
    """The marker ``ensure_warm_symbols`` would have left for this image, written the same way it writes it."""
    identity = volatility._image_identity(image, plugins=volatility._warm_up_plugins(host_os))  # noqa: SLF001
    marker_dir = case_dir / HOST_ID / ARTIFACT_ID / volatility.WORK_DIR_NAME
    marker_dir.mkdir(parents=True, exist_ok=True)
    (marker_dir / volatility.WARMUP_FILE).write_text(json.dumps(identity), encoding="utf-8")


def _arguments(**overrides: object) -> dict[str, Any]:
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT_ID, "tool": PLUGIN, "args": {"pid": 4}, **overrides}


class _FakeWorker:
    """The spawn stand-in: ``action`` is what the worker process does instead of running Volatility."""

    def __init__(self, command: list[str], *, action: str) -> None:
        self.command = command
        self._code = 1 if action == "dead" else None
        self._case_dir = case_dir = Path(command[command.index("--case-dir") + 1])
        self._operation_id = operation_id = command[command.index("--operation-id") + 1]
        self._start_at_first_poll = action == "start_and_exit"
        if action == "start":
            adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC))
        elif action == "vanish":
            shutil.rmtree(adhoc_jobs.job_dir(case_dir, operation_id))

    def poll(self) -> int | None:
        if self._start_at_first_poll:
            # The worker started the job and ended in the instant between the watcher reading the job and polling the process.
            self._start_at_first_poll = False
            adhoc_jobs.update_job(self._case_dir, self._operation_id, started_at=datetime.now(UTC))
            self._code = 1
        return self._code


def _spawn_with(monkeypatch: pytest.MonkeyPatch, action: str) -> list[_FakeWorker]:
    """Replace the detached spawn with a fake worker, keeping the command it was given."""
    workers: list[_FakeWorker] = []

    def fake_popen(command: list[str], **_kwargs: object) -> _FakeWorker:
        worker = _FakeWorker(command, action=action)
        workers.append(worker)
        return worker

    patch_subprocess(monkeypatch, adhoc_launch, "Popen", fake_popen)
    if action == "idle":
        # This worker never starts the job, so acceptance would sit out its whole watch for the start.
        # Set here because ``_fast_start_watch`` below reaches this module only, not the modules that import this helper.
        monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    return workers


def _access_rows(case_dir: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(access_log_path(case_dir))) as conn:
        conn.row_factory = sqlite3.Row
        return [{**dict(row), "args": json.loads(row["args"])} for row in conn.execute("SELECT * FROM access_entries ORDER BY id")]


def _failure(call: Any) -> ToolFailure:  # noqa: ANN401
    with pytest.raises(ToolFailure) as excinfo:
        call()
    return excinfo.value


def _dispatched(spec: Any, context: McpContext, arguments: dict[str, Any]) -> Any:  # noqa: ANN401
    """Run a handler the way ``mcp/server.py`` dispatch does: build and append its access entry either way."""
    try:
        outcome = spec.handler(context, arguments)
    except ToolFailure as failure:
        server._append_access_entry(spec, context, arguments, failure)  # noqa: SLF001
        raise
    server._append_access_entry(spec, context, arguments, outcome)  # noqa: SLF001
    return outcome


#: The tool whose jobs the tests that use the ``job_tool`` fixture are about. Acceptance, status and cancel hold for a dump job as they
#: do for a plugin run (docs/design/14-quality-and-ops.md 14.26), so those tests run once for each.
_JOB: dict[str, Any] = {"spec": adhoc_memory.START_MEMORY_PLUGIN_TOOL, "operation": "adhoc_analysis"}


@pytest.fixture(params=["adhoc_analysis", "adhoc_derivation"])
def job_tool(request: pytest.FixtureRequest) -> Any:  # noqa: ANN401
    previous = dict(_JOB)
    dump = request.param == "adhoc_derivation"
    _JOB.update(spec=adhoc_derivation.START_ADHOC_DERIVATION_TOOL if dump else adhoc_memory.START_MEMORY_PLUGIN_TOOL, operation=request.param)
    yield request.param
    _JOB.update(previous)


def _start(context: McpContext, arguments: dict[str, Any]) -> Any:  # noqa: ANN401
    return _dispatched(_JOB["spec"], context, arguments)


def _result(context: McpContext, arguments: dict[str, Any]) -> Any:  # noqa: ANN401
    return _dispatched(adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL, context, arguments)


def test_accepted_job_starts_worker_and_records_everything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-002: the accepted job, the detached worker command, the operation log and the access log all agree on the one operation_id."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")

    result = _start(context, _arguments())

    operation_id = result.operation_id
    assert result.accepted_at
    job = adhoc_jobs.read_job(case_dir, operation_id)
    assert job["tool"] == PLUGIN
    assert job["args"] == {"pid": 4}
    assert job["started_at"] is not None
    assert has_operation_entry(case_dir=case_dir, event_type="operation_accepted", result_status="success", operation_id=operation_id)

    (command,) = [worker.command for worker in workers]
    assert command[1:3] == ["-m", "atoami.runners.memory.adhoc_worker"]
    assert "--config" not in command
    assert command[command.index("--tools") + 1] == str(context.tools_config_path or Path("config/tools.yaml"))
    assert command[command.index("--timeout-seconds") + 1] == "3600.0"
    assert command[command.index("--max-rows") + 1] == "1000000"
    assert command[command.index("--actor-origin") + 1] == context.actor_origin
    assert (case_dir / ".operations" / operation_id / "stdout.log").exists()

    (row,) = _access_rows(case_dir)
    assert row["event_type"] == "adhoc_query"
    assert row["result_status"] == "success"
    assert row["tool"] == "volatility3"
    assert row["tool_version"] is None
    assert row["result_count"] is None
    assert row["args"] == {"tool": PLUGIN, "args": {"pid": 4}, "operation_id": operation_id}


@pytest.mark.parametrize("reason", ["missing", "stale"])
@pytest.mark.usefixtures("job_tool")
def test_unwarmed_artifact_is_refused_without_accepting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    """AHM-006: no current warm-up marker means no job, no operation record; the refusal names the missing precondition."""
    context, case_dir = _memory_case(tmp_path, warmup=reason == "stale")
    if reason == "stale":
        (tmp_path / "evidence" / ARTIFACT_ID / "memory.raw").write_bytes(b"image bytes grown")
    _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments()))

    assert failure.error_object.error_code == "E_ADHOC_MEMORY_NOT_ANALYZED"
    assert not next(case_dir.joinpath("adhoc").iterdir(), None) or all(entry.name == "accept.lock" for entry in (case_dir / "adhoc").iterdir())
    (row,) = _access_rows(case_dir)
    assert (row["result_status"], row["error_code"], row["failure_phase"]) == ("error", "E_ADHOC_MEMORY_NOT_ANALYZED", "tool_unavailable")
    # The refusal came after the target resolved, so the verified columns may hold what the request named.
    assert (row["host_id"], row["artifact_id"]) == (HOST_ID, ARTIFACT_ID)


@pytest.mark.usefixtures("job_tool")
def test_jobs_over_the_limit_are_refused_listing_the_running_ones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-007 (accept side): running and not-yet-started jobs both count, and the refusal lists them."""
    context, case_dir = _memory_case(tmp_path)
    config = context.mcp_config.model_copy(deep=True)
    config.mcp.adhoc.memory.max_concurrent = 1
    context = replace(context, mcp_config=config)
    _spawn_with(monkeypatch, "do_nothing")

    first = _start(context, _arguments())

    failure = _failure(lambda: _start(context, _arguments()))
    assert failure.error_object.error_code == "E_ADHOC_JOB_LIMIT"
    assert failure.error_object.details["running_operation_ids"] == [first.operation_id]
    assert failure.error_object.details["max_concurrent"] == 1
    assert "get_operation_status" in failure.error_object.message  # the next step: wait for one of the running jobs
    assert not has_operation_entry(case_dir=case_dir, event_type="operation_accepted", result_status="success", operation_id="op-second")


@pytest.mark.usefixtures("job_tool")
def test_worker_that_never_started_the_job_is_expired_and_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-009 (accept side): a worker that dies before writing started_at leaves the job abandoned, recorded once, refused with its code."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "dead")

    failure = _failure(lambda: _start(context, _arguments()))

    assert failure.error_object.error_code == "E_OPERATION_WORKER_EXITED_BEFORE_START"
    operation_id = failure.error_object.details["operation_id"]
    job = adhoc_jobs.read_job(case_dir, operation_id)
    assert job.get("started_at") is None
    assert job["abandoned_at"] is not None
    assert has_operation_entry(case_dir=case_dir, event_type="operation_aborted", result_status="failed", operation_id=operation_id)
    (row,) = _access_rows(case_dir)
    assert row["args"]["operation_id"] == operation_id
    assert row["failure_phase"] == "execution_failed"
    assert workers[0]._code == 1  # noqa: SLF001 -- the fake really was watched while dead


@pytest.mark.usefixtures("job_tool")
def test_a_worker_that_started_the_job_and_ended_at_once_leaves_the_acceptance_standing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-009: a job that started and failed fast is accepted; it is not an abandoned one, and the caller gets its operation_id."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start_and_exit")

    result = _start(context, _arguments())

    job = adhoc_jobs.read_job(case_dir, result.operation_id)
    assert job["started_at"] is not None
    assert job.get("abandoned_at") is None
    assert not has_operation_entry(case_dir=case_dir, event_type="operation_aborted", result_status="failed", operation_id=result.operation_id)


@pytest.mark.parametrize(
    ("operation", "write_hosts", "refused"),
    [
        ("run", None, False),
        ("reanalyze", None, False),
        ("extract", None, False),
        ("delete-artifact", ["other-host"], False),
        ("delete-artifact", ["h1"], True),
        ("replace-artifact", ["h1"], True),
        ("delete-case", None, True),
    ],
)
@pytest.mark.usefixtures("job_tool")
def test_only_deleting_operations_over_the_target_refuse_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, write_hosts: list[str] | None, refused: bool
) -> None:
    """AHM-010/016: the pipeline's own operations and deletes over other hosts accept; deletes over this host refuse."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")
    fields: dict[str, Any] = {"operation": operation, "operation_id": "op-lock"}
    if write_hosts is not None:
        fields["write_hosts"] = write_hosts
    lock = write_lock(case_dir, **fields)

    if refused:
        failure = _failure(lambda: _start(context, _arguments()))
        assert failure.error_object.error_code == "E_STATE_CONFLICT_RUNNING"
        assert failure.error_object.details["running_operation_id"] == "op-lock"
    else:
        assert _start(context, _arguments()).operation_id
    lock.unlink()


@pytest.mark.parametrize("switch", ["disabled", "no-path"])
@pytest.mark.usefixtures("job_tool")
def test_unavailable_volatility_refuses_without_a_case_touch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: str) -> None:
    """AHM-006: switched off, or no volatility3 path in the tools.yaml the server resolves, refuses before anything is created."""
    context, case_dir = _memory_case(tmp_path)
    if switch == "disabled":
        config = context.mcp_config.model_copy(deep=True)
        config.mcp.adhoc.memory.enabled = False
        context = replace(context, mcp_config=config)
    else:
        tools = tmp_path / "tools.yaml"
        tools.write_text(yaml.safe_dump({"tools": {}}), encoding="utf-8")
        context = replace(context, tools_config_path=tools)
    _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments()))

    assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert all(entry.name == "accept.lock" for entry in (case_dir / "adhoc").iterdir()) if (case_dir / "adhoc").exists() else True
    (row,) = _access_rows(case_dir)
    assert (row["result_status"], row["failure_phase"]) == ("error", "tool_unavailable")
    # Nothing resolved the target on this path, so the request's identifiers stay unverified.
    assert (row["host_id"], row["artifact_id"]) == (None, None)
    assert (row["requested_host_id"], row["requested_artifact_id"]) == (HOST_ID, ARTIFACT_ID)


@pytest.mark.usefixtures("job_tool")
def test_case_removed_during_the_start_wait_is_not_regrown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-018/021 (accept side): the job gone during the watch -- here a removal -- refuses, and nothing grows the case back."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "vanish")

    failure = _failure(lambda: _start(context, _arguments()))

    assert failure.error_object.error_code == "E_OPERATION_WORKER_EXITED_BEFORE_START"
    assert case_dir.exists()
    assert not (case_dir / "adhoc" / failure.error_object.details["operation_id"]).exists()


@pytest.mark.usefixtures("job_tool")
def test_case_directory_already_gone_is_not_regrown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-021: a case that was deleted mid-flight is answered as not found, and the accept lock must not re-grow it."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")
    shutil.rmtree(case_dir)

    failure = _failure(lambda: _start(context, _arguments()))

    assert failure.error_object.error_code == "E_QUERY_CASE_NOT_FOUND"
    assert not case_dir.exists()
    assert not (case_dir / "access_log.sqlite").exists()


def test_plugin_outside_the_allowlist_is_refused_as_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The 06章 step-3 allowlist runs over the request before anything is created."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments(tool="windows.bad.Bad")))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "tool"
    assert "E_ADHOC_PARAM_INVALID" not in failure.error_object.message
    assert not failure.error_object.message.startswith("E_")
    assert all(entry.name == "accept.lock" for entry in (case_dir / "adhoc").iterdir())
    (row,) = _access_rows(case_dir)
    assert "E_ADHOC_PARAM_INVALID" not in row["message"]


@pytest.mark.parametrize(
    ("case_id", "untouched"),
    [
        ("../sibling", lambda t: t / "cases" / "sibling" / "adhoc"),
        ("..", lambda t: t / "adhoc"),
        (".", lambda t: t / "cases" / "adhoc"),
        ("ghost", lambda t: t / "cases" / "ghost" / "adhoc"),
        ("nope", lambda t: t / "cases" / "nope"),
    ],
    ids=["parent", "dotdot", "dot", "ghost-dir", "absent"],
)
def test_a_case_id_outside_its_own_directory_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_id: str, untouched: Callable[[Path], Path]
) -> None:
    """P1 regression: purging and the accept lock run only inside a directory proven to be a case of this store."""
    context, _ = _memory_case(tmp_path)
    write_case(tmp_path / "cases", "sibling", hosts=[host_entry("h2")])
    (tmp_path / "cases" / "ghost").mkdir()
    workers = _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments(case_id=case_id)))

    assert failure.error_object.error_code == "E_QUERY_CASE_NOT_FOUND"
    assert not untouched(tmp_path).exists()
    assert workers == []


def test_absolute_case_id_is_refused_where_it_stands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An absolute path never reaches the filesystem as a case directory, not even as an empty one."""
    context, _ = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments(case_id=str(tmp_path / "outside"))))

    assert failure.error_object.error_code == "E_QUERY_CASE_NOT_FOUND"
    assert not (tmp_path / "outside").exists()


@pytest.mark.usefixtures("job_tool")
def test_case_removed_while_the_log_is_prepared_is_not_regrown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-021: a removal landing between acceptance and the spawn is answered as gone; no directory grows the case back."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")
    real_log_dir = adhoc_launch.operation_log_dir

    def rmtree_then_log_dir(case_dir_arg: Path, operation_id: str) -> Path:
        shutil.rmtree(case_dir_arg, ignore_errors=True)
        return real_log_dir(case_dir_arg, operation_id)

    monkeypatch.setattr(adhoc_launch, "operation_log_dir", rmtree_then_log_dir)

    failure = _failure(lambda: _start(context, _arguments()))

    assert failure.error_object.error_code == "E_OPERATION_WORKER_EXITED_BEFORE_START"
    assert not case_dir.exists()
    assert workers == []


@pytest.mark.usefixtures("job_tool")
def test_log_preparation_failure_abandons_the_job_and_records_everything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker the server cannot even prepare leaves the same pair of records a failed spawn leaves, and refuses with its id."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")
    # A log directory rooted inside a regular file: every mkdir and open under it is an OSError, deterministically.
    monkeypatch.setattr(adhoc_launch, "operation_log_dir", lambda case_dir_arg, operation_id: case_dir_arg / "case.yaml" / operation_id)

    failure = _failure(lambda: _start(context, _arguments()))

    assert failure.error_object.error_code == "E_OPERATION_WORKER_SPAWN_FAILED"
    operation_id = failure.error_object.details["operation_id"]
    job = adhoc_jobs.read_job(case_dir, operation_id)
    assert job is not None
    assert job["abandoned_at"] is not None
    assert has_operation_entry(case_dir=case_dir, event_type="operation_aborted", result_status="failed", operation_id=operation_id)
    (row,) = _access_rows(case_dir)
    assert row["error_code"] == "E_OPERATION_WORKER_SPAWN_FAILED"
    assert (row["host_id"], row["artifact_id"], row["args"]["operation_id"]) == (HOST_ID, ARTIFACT_ID, operation_id)
    assert workers == []


@pytest.mark.usefixtures("job_tool")
def test_a_log_directory_that_cannot_be_written_for_want_of_space_is_e_disk_full_with_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DSK-016: a full case filesystem is the operator's to free, not a worker that cannot start (ADR-0214); the job is abandoned the same way."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")

    def full(case_dir_arg: Path, operation_id: str) -> Path:
        raise OSError(errno.ENOSPC, "No space left on device", str(case_dir_arg / operation_id))

    monkeypatch.setattr(adhoc_launch, "operation_log_dir", full)

    failure = _failure(lambda: _start(context, _arguments()))

    body = failure.error_object
    assert body.error_code == "E_DISK_FULL"
    assert body.details["location"] == "case"
    assert str(tmp_path) not in body.message
    job = adhoc_jobs.read_job(case_dir, body.details["operation_id"])
    assert job is not None
    assert job["abandoned_at"] is not None
    assert workers == []


def test_argument_keys_outside_the_plugin_allowlist_never_reach_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """3.7節: a refusal logs the request's arguments through the same allowlist a success is logged with."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    smuggled = _failure(lambda: _start(context, _arguments(args={"pid": 4, "evil": "out-of-allowlist"})))
    bad_value = _failure(lambda: _start(context, _arguments(args={"pid": "four"})))
    bad_plugin = _failure(lambda: _start(context, _arguments(tool="windows.bad.Bad")))

    assert [failure.error_object.error_code for failure in (smuggled, bad_value, bad_plugin)] == ["E_ADHOC_PARAM_INVALID"] * 3
    assert [failure.error_object.details["field"] for failure in (smuggled, bad_value, bad_plugin)] == ["evil", "pid", "tool"]
    rows = _access_rows(case_dir)
    assert [row["args"] for row in rows] == [
        {"tool": PLUGIN, "args": {"pid": 4}},
        {"tool": PLUGIN, "args": {"pid": "four"}},
        {"tool": "windows.bad.Bad"},
    ]


def test_a_key_added_inside_a_strings_pair_never_reaches_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The position's two fields are the whole entry: a refusal over a third key (the string, say) logs the entry without it."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    failure = _failure(
        lambda: _start(
            context,
            _arguments(tool="string_mappings.StringMappings", args={"strings": [{"file": "mem.raw", "file_offset": 1, "string": "review-marker"}]}),
        )
    )

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "strings[0]"
    (row,) = _access_rows(case_dir)
    assert row["args"] == {"tool": "string_mappings.StringMappings", "args": {"strings": [{"file": "mem.raw", "file_offset": 1}]}}


def test_a_valid_yara_string_beyond_the_identifier_bound_is_logged_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """3.7節: the logged arguments must re-run the query, and the table lets a YARA string run to 4096 bytes."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")
    yara = "A" * 1500

    result = _start(context, _arguments(tool="windows.vadyarascan.VadYaraScan", args={"yara_string": yara}))

    assert result.operation_id
    (row,) = _access_rows(case_dir)
    assert row["args"]["args"] == {"yara_string": yara}


def test_an_oversize_yara_string_is_logged_cut_to_the_tables_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What runs past the table's byte bound is the refusal's proof, and the log keeps it to that bound."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments(tool="windows.vadyarascan.VadYaraScan", args={"yara_string": "B" * 5000})))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "yara_string"
    (row,) = _access_rows(case_dir)
    assert row["args"]["args"] == {"yara_string": "B" * 4096}


@pytest.mark.usefixtures("job_tool")
def test_a_failing_acceptance_record_rolls_the_job_back_and_refuses_as_not_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The operation log is the acceptance's other half: its storage failure rolls the job off and answers over the operation."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")
    monkeypatch.setattr(adhoc_memory, "append_operation_accepted", lambda **_kwargs: "injected storage fault")

    failure = _failure(lambda: _start(context, _arguments()))

    assert failure.error_object.error_code == "E_OPERATION_NOT_ACCEPTED"
    assert failure.error_object.details["operation_id"]
    assert failure.error_object.details["resolved_host_id"] == HOST_ID
    assert adhoc_jobs.read_job(case_dir, failure.error_object.details["operation_id"]) is None
    assert workers == []
    (row,) = _access_rows(case_dir)
    assert (row["result_status"], row["error_code"], row["failure_phase"]) == ("error", "E_OPERATION_NOT_ACCEPTED", "execution_failed")
    assert (row["host_id"], row["artifact_id"]) == (HOST_ID, ARTIFACT_ID)
    assert row["args"]["operation_id"] == failure.error_object.details["operation_id"]


# --- get_operation_status over a memory job -----------------------------------------------------


def _status(context: McpContext, operation_id: str) -> Any:  # noqa: ANN401
    return operation_status_of(context, CASE_ID, operation_id)


def _finish(
    context: McpContext,
    case_dir: Path,
    operation_id: str,
    *,
    rows: list[dict[str, Any]] | None = None,
    result_status: str = "success",
    error_code: str | None = None,
) -> None:
    """Bring a job to its end the way the worker does: stored rows, job fields, the finish record."""
    with adhoc_jobs.accept_lock(case_dir):
        _finish_locked(case_dir, operation_id, rows, context, result_status, error_code)


def _finish_locked(
    case_dir: Path,
    operation_id: str,
    rows: list[dict[str, Any]] | None,
    context: McpContext,
    result_status: str,
    error_code: str | None,
) -> None:
    """The same end without taking the accept lock, for a finish that lands inside a held one."""
    if rows is not None:
        path = adhoc_jobs.result_jsonl_path(case_dir, operation_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8", newline="\n")
    adhoc_jobs.update_job(
        case_dir,
        operation_id,
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
        tool_version="2.58.0",
        input_sha256="a" * 64,
        columns=[{"name": "pid", "type": "integer"}],
        result_count=len(rows) if rows is not None else 0,
        truncated=False,
    )
    record_case_operation(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type=f"{_JOB['operation']}_finish",
        result_status=result_status,
        actor_username=context.actor_username,
        actor_origin=context.actor_origin,
        operation_id=operation_id,
        host_id=HOST_ID,
        artifact_id=ARTIFACT_ID,
        error_code=error_code,
    )


@pytest.mark.usefixtures("job_tool")
def test_operation_status_walks_the_job_through_its_states(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-008: accepted, running, indeterminate and completed, derived the way the catalog's table derives them."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments()).operation_id

    body = _status(context, operation_id)
    assert (body.state, body.operation, body.is_current) == ("accepted", _JOB["operation"], False)

    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC))
    record_case_operation(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type=f"{_JOB['operation']}_start",
        result_status="success",
        actor_username=context.actor_username,
        actor_origin=context.actor_origin,
        operation_id=operation_id,
        host_id=HOST_ID,
        artifact_id=ARTIFACT_ID,
    )
    started_at = next(entry.timestamp for entry in _read_entries(case_dir, operation_id) if entry.event_type == f"{_JOB['operation']}_start")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: True)
    body = _status(context, operation_id)
    assert (body.state, body.is_current) == ("running", True)
    assert body.started_at == started_at

    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    body = _status(context, operation_id)
    assert (body.state, body.error_code) == ("indeterminate", "E_OPERATION_RECORD_INCOMPLETE")

    _finish(context, case_dir, operation_id, rows=[{"pid": 4}])
    body = _status(context, operation_id)
    assert body.state == "completed"
    assert body.completed_at is not None
    assert body.started_at == started_at


def _started_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path, str, str]:
    """An accepted, started job whose lock is not held, with the start record on the log."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments()).operation_id
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC))
    record_case_operation(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type=f"{_JOB['operation']}_start",
        result_status="success",
        actor_username=context.actor_username,
        actor_origin=context.actor_origin,
        operation_id=operation_id,
        host_id=HOST_ID,
        artifact_id=ARTIFACT_ID,
    )
    started_at = next(entry.timestamp for entry in _read_entries(case_dir, operation_id) if entry.event_type == f"{_JOB['operation']}_start")
    return context, case_dir, operation_id, started_at


@pytest.mark.usefixtures("job_tool")
def test_a_job_finishing_while_the_lock_is_observed_completes_on_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """review P1: the worker publishes the finish before releasing the lock, so the lock-first read must see it."""
    context, case_dir, operation_id, _started = _started_job(tmp_path, monkeypatch)
    first = {"seen": False}

    def finishing_lock(*_address: object) -> bool:
        if not first["seen"]:
            first["seen"] = True
            _finish_locked(case_dir, operation_id, [{"pid": 4}], context, "success", None)
            return True
        return False

    monkeypatch.setattr(adhoc_jobs, "job_lock_held", finishing_lock)
    body = _status(context, operation_id)
    assert body.state == "completed"
    assert body.completed_at is not None


def test_a_job_finishing_while_the_lock_is_observed_returns_its_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """review P1: the same order in the result path, where memory_plugin_state answers readiness."""
    context, case_dir, operation_id, _started = _started_job(tmp_path, monkeypatch)
    first = {"seen": False}

    def finishing_lock(*_address: object) -> bool:
        if not first["seen"]:
            first["seen"] = True
            _finish_locked(case_dir, operation_id, [{"pid": 4}], context, "success", None)
            return True
        return False

    monkeypatch.setattr(adhoc_jobs, "job_lock_held", finishing_lock)
    result = _result(context, {"case_id": CASE_ID, "operation_id": operation_id})
    assert [row["pid"] for row in result.items] == [4]


@pytest.mark.usefixtures("job_tool")
def test_started_at_is_the_start_record_and_survives_the_job_record_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """docs/mcp/07-tool-catalog.md「時刻の出所」: started_at is the start record's entry time, not a job.json field."""
    context, case_dir, operation_id, started_at = _started_job(tmp_path, monkeypatch)
    _finish(context, case_dir, operation_id, rows=[{"pid": 4}])
    shutil.rmtree(adhoc_jobs.job_dir(case_dir, operation_id))
    body = _status(context, operation_id)
    assert body.state == "completed"
    assert body.started_at == started_at
    assert body.completed_at is not None


@pytest.mark.parametrize(
    ("result_status", "finish_error", "expected_state", "expected_error"),
    [
        pytest.param("failed", "E_CANCELED_BY_USER", "canceled", None, id="canceled"),
        pytest.param("failed", "E_ADHOC_TIMEOUT", "failed", "E_ADHOC_TIMEOUT", id="timeout"),
    ],
)
@pytest.mark.usefixtures("job_tool")
def test_end_records_decide_the_terminal_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result_status: str,
    finish_error: str,
    expected_state: str,
    expected_error: str | None,
) -> None:
    """AHM-008: lines 1-3 -- the finish record answers, and no lock state changes it afterwards."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, result_status=result_status, error_code=finish_error)
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: True)
    body = _status(context, operation_id)
    assert (body.state, body.error_code) == (expected_state, expected_error)


@pytest.mark.usefixtures("job_tool")
def test_a_job_abandoned_before_its_worker_reported_a_start_is_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-008: line 7 -- the abandonment is answered with the code the worker never reported."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments()).operation_id
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, operation_id, abandoned_at=datetime.now(UTC))
    body = _status(context, operation_id)
    assert (body.state, body.error_code) == ("failed", "E_OPERATION_WORKER_EXITED_BEFORE_START")


# --- get_adhoc_result -------------------------------------------------------------------


def test_result_refusals_name_what_makes_the_result_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-013: not ready names the state, deletion is expired, and the wrong kind of operation is refused outright."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id

    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id}))
    assert failure.error_object.error_code == "E_ADHOC_RESULT_NOT_READY"
    assert failure.error_object.details["state"] == "accepted"
    assert failure.error_object.details["resolved_host_id"] == HOST_ID

    _finish(context, case_dir, operation_id, rows=[{"pid": 4}])
    shutil.rmtree(adhoc_jobs.job_dir(case_dir, operation_id))
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id}))
    assert failure.error_object.error_code == "E_ADHOC_RESULT_DELETED"
    # A result is deleted by a person or with its target, never by the clock, so the message must not promise an expiry.
    assert "delete-adhoc-job" in failure.error_object.message
    assert "limited time" not in failure.error_object.message

    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": "01HDNEVERACCEPTED"}))
    assert failure.error_object.error_code == "E_OPERATION_NOT_FOUND"

    record_case_operation(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type="operation_accepted",
        result_status="success",
        actor_username=context.actor_username,
        actor_origin=context.actor_origin,
        operation_id="01JRUNOPERATION",
        details={"operation": "run"},
    )
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": "01JRUNOPERATION"}))
    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"

    failure = _failure(lambda: _result(context, {"case_id": "no-such-case", "operation_id": operation_id}))
    assert failure.error_object.error_code == "E_QUERY_CASE_NOT_FOUND"


def test_the_result_pages_rows_and_binds_the_cursor_to_its_operation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-013: the envelope carries the job's provenance and the cursor only ever advances its own operation."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": n} for n in range(5)])

    body = _result(context, {"case_id": CASE_ID, "operation_id": operation_id})
    assert (body.provenance, body.content_trust) == ("adhoc", "untrusted_evidence")
    assert (body.tool.id, body.tool.name, body.tool.version) == (PLUGIN, "Volatility 3", "2.58.0")
    assert body.args == {"pid": 4}
    assert (body.input.artifact_id, body.input.sha256) == (ARTIFACT_ID, "a" * 64)
    assert [column.name for column in body.columns] == ["pid"]
    assert [row["pid"] for row in body.items] == list(range(5))
    assert (body.result_count, body.truncated, body.page.next_cursor) == (5, False, None)

    first = _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 2})
    assert [row["pid"] for row in first.items] == [0, 1]
    assert first.page.next_cursor is not None
    second = _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 2, "cursor": first.page.next_cursor})
    assert [row["pid"] for row in second.items] == [2, 3]
    third = _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 2, "cursor": second.page.next_cursor})
    assert ([row["pid"] for row in third.items], third.page.next_cursor) == ([4], None)
    counted = [row["result_count"] for row in _access_rows(case_dir) if row["event_type"] == "adhoc_result"]
    assert counted == [5, 2, 2, 1]

    second_job = _start(context, _arguments(tool="windows.mftscan.MFTScan", args={}))
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": second_job.operation_id, "cursor": first.page.next_cursor}))
    assert failure.error_object.error_code == "E_QUERY_CURSOR_INVALID"
    assert failure.error_object.details == {"reason": "arguments_differ", "mismatched_arguments": ["operation_id"]}
    assert "operation_id" in failure.error_object.message
    # ``fields`` and ``limit`` are not bound: the same cursor reads on with another projection and page size.
    reshaped = _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 1, "fields": ["pid"], "cursor": first.page.next_cursor})
    assert [row["pid"] for row in reshaped.items] == [2]
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 1_000_000}))
    assert failure.error_object.error_code == "E_QUERY_INVALID_PARAM"


@pytest.mark.parametrize(
    "offset",
    [
        pytest.param(-1, id="negative"),
        pytest.param(1, id="inside the first row"),
        pytest.param(3, id="inside a later row"),
        pytest.param("end", id="the end of the file, where no row starts"),
        pytest.param("beyond", id="past the end of the file"),
    ],
)
def test_a_cursor_that_is_not_the_start_of_a_row_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offset: int | str) -> None:
    """The cursor is a byte offset; one that is no row's start, or that lies outside the file, was never handed out."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": n} for n in range(3)])
    size = adhoc_jobs.result_jsonl_path(case_dir, operation_id).stat().st_size
    position = {"end": size, "beyond": size + 10}.get(offset, offset) if isinstance(offset, str) else offset
    cursor = adhoc_result._encode_result_cursor(operation_id, position, 0, [])

    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "cursor": cursor}))
    assert failure.error_object.error_code == "E_QUERY_CURSOR_INVALID"
    assert failure.error_object.details == {"reason": "undecodable"}


def test_a_cursor_that_does_not_decode_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": 1}])

    def encoded(payload: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

    query = {"operation_id": operation_id, "where": []}
    boolean_offset = encoded({"tool": "get_adhoc_result", "query": query, "offset": True, "row": 0})
    negative_row = encoded({"tool": "get_adhoc_result", "query": query, "offset": 0, "row": -1})
    for cursor in ("not base64!", "e30", boolean_offset, negative_row):
        failure = _failure(lambda cursor=cursor: _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "cursor": cursor}))
        assert failure.error_object.error_code == "E_QUERY_CURSOR_INVALID", cursor
        assert failure.error_object.details == {"reason": "undecodable"}
    other_tool = encoded({"tool": "query_records", "query": query, "offset": 0, "row": 0})
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "cursor": other_tool}))
    assert (failure.error_object.error_code, failure.error_object.details) == ("E_QUERY_CURSOR_INVALID", {"reason": "other_tool"})


def test_the_usage_of_each_plugin_states_its_input_contract() -> None:
    """07章「ツールごとの`usage`と`result_notes`」: the consumer must be able to build the shapes."""
    assert "list_adhoc_tools" in adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["args"]["description"]
    usages = []
    for plugin in adhoc_memory.PLUGINS:
        tool = declaration(ANALYSIS, plugin)
        assert tool is not None
        usages.append(tool.usage)
        assert plugin in tool.usage
    text = "".join(usages)
    for token in ("{file, file_offset}", "ちょうど一方", "integer", "boolean", "1024", "4096", "非負", "E_ADHOC_PARAM_INVALID"):
        assert token in text


def test_a_paged_read_decodes_only_its_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """review P2: a page of one out of a large result must not read or decode the whole file."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": n} for n in range(500)])

    decoded: list[str] = []
    original_loads = json.loads

    def counting_loads(text: bytes) -> Any:  # noqa: ANN401
        decoded.append(text)
        return original_loads(text)

    monkeypatch.setattr(adhoc_result, "json", SimpleNamespace(loads=counting_loads, dumps=json.dumps))
    stored = adhoc_jobs.result_jsonl_path(case_dir, operation_id).read_bytes().splitlines(keepends=True)
    offset = sum(len(line) for line in stored[:400])
    page = _result(
        context,
        {
            "case_id": CASE_ID,
            "operation_id": operation_id,
            "limit": 1,
            "cursor": adhoc_result._encode_result_cursor(operation_id, offset, 400, []),
        },
    )
    assert ([row["pid"] for row in page.items], page.result_count, page.page.next_cursor is not None) == ([400], 500, True)
    assert page.page.first_row == 400
    assert [text for text in decoded if isinstance(text, bytes)] == [json.dumps({"pid": 400}).encode() + b"\n"]


def test_a_result_deleted_mid_fetch_is_reported_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """review P2: a deletion may remove the file between the is-file check and the read; the answer is the contract error."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": 1}])
    original = adhoc_result._read_result_page

    def deleted_page(path: Path, request: Any) -> Any:  # noqa: ANN401 -- forwards the reader's own arguments
        shutil.rmtree(adhoc_jobs.job_dir(case_dir, operation_id))
        return original(path, request)

    monkeypatch.setattr(adhoc_result, "_read_result_page", deleted_page)
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id}))
    assert failure.error_object.error_code == "E_ADHOC_RESULT_DELETED"


def test_result_calls_record_adhoc_result_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-018: every call -- read or refused -- leaves one ``adhoc_result`` row naming only its paging parameters."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": 4}, {"pid": 9}])

    _result(context, {"case_id": CASE_ID, "operation_id": operation_id})
    _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 1})
    _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": "01HDNEVERACCEPTED"}))

    rows = [row for row in _access_rows(case_dir) if row["event_type"] == "adhoc_result"]
    whole, paged, refused = rows
    assert whole["args"] == {"operation_id": operation_id}
    assert paged["args"] == {"operation_id": operation_id, "limit": 1}
    assert (whole["result_count"], paged["result_count"]) == (2, 1)
    for row in rows:
        assert row["requested_scope"] == "case"
    assert (whole["result_status"], whole["host_id"], whole["artifact_id"]) == ("success", HOST_ID, ARTIFACT_ID)
    assert whole["tool_version"] == "2.58.0"
    assert (refused["result_status"], refused["error_code"]) == ("error", "E_OPERATION_NOT_FOUND")
    assert (refused["host_id"], refused["artifact_id"]) == (None, None)


# --- cancel_analysis over a memory job ----------------------------------------------------------


@pytest.mark.usefixtures("job_tool")
def test_cancel_stops_a_running_job_without_touching_the_run_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-011: a running job is asked to stop by its own handle, and the case's run-lock holder is not its target."""
    context, case_dir = _memory_case(tmp_path)
    write_lock(case_dir, operation_id="01JRUNLOCKHOLDER")
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC))
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: True)

    result = operations.CANCEL_ANALYSIS_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id})
    assert result.operation_id == operation_id
    assert result.cancel_requested_at
    assert cancel_request_path(case_dir, operation_id).is_file()
    assert is_cancel_requested(case_dir=case_dir, operation_id=operation_id)
    assert has_operation_entry(case_dir=case_dir, event_type="case_cancel", result_status="success", operation_id=operation_id)
    assert not cancel_request_path(case_dir, "01JRUNLOCKHOLDER").exists()


@pytest.mark.usefixtures("job_tool")
def test_a_cancel_landing_after_the_job_ended_is_withdrawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """07章: the ask is re-checked after filing; a job that ended meanwhile leaves no request behind."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC))
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: True)
    original = adhoc_cancel.request_cancel

    def finishing_cancel(*, case_dir: Path, operation_id: str, actor_username: str) -> bool:
        filed = original(case_dir=case_dir, operation_id=operation_id, actor_username=actor_username)
        monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
        _finish(context, case_dir, operation_id, rows=[{"pid": 4}])
        return filed

    monkeypatch.setattr(adhoc_cancel, "request_cancel", finishing_cancel)
    result = operations.CANCEL_ANALYSIS_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id})
    assert result.operation_id == operation_id
    assert not cancel_request_path(case_dir, operation_id).exists()


@pytest.mark.usefixtures("job_tool")
def test_cancel_refuses_a_job_that_never_started_and_records_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-011: an accepted job is not running, so nothing is asked and the refusal names the state."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    operation_id = _start(context, _arguments()).operation_id

    failure = _failure(lambda: operations.CANCEL_ANALYSIS_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}))
    assert failure.error_object.error_code == "E_STATE_NOT_RUNNING"
    assert failure.error_object.details["state"] == "accepted"
    assert not cancel_request_path(case_dir, operation_id).exists()


_QUOTE_HEAVY_SYMBOL = '"' * 255 + " "


def test_a_request_inside_every_bound_but_too_long_to_start_is_refused_before_it_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-002: the command line is built from the real tool and image paths at acceptance; nothing is accepted that cannot start."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "start")
    arguments = _arguments(
        tool="windows.pe_symbols.PESymbols", args={"source": "kernel", "module": "ntdll.dll", "symbols": [_QUOTE_HEAVY_SYMBOL] * 64}
    )

    failure = _failure(lambda: _start(context, arguments))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "args"
    assert "E_ADHOC_PARAM_INVALID" not in failure.error_object.message
    assert not workers
    assert not (case_dir / "adhoc").exists() or not [entry for entry in (case_dir / "adhoc").iterdir() if entry.is_dir()]
    (row,) = _access_rows(case_dir)
    assert (row["result_status"], row["error_code"]) == ("denied", "E_ADHOC_PARAM_INVALID")
    assert "operation_id" not in row["args"]


def test_acceptance_counts_the_page_files_the_worker_will_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-002: the command judged at acceptance carries the page files as the worker places them, not the image alone."""
    context, case_dir = _memory_case(tmp_path)
    memory_dir = tmp_path / "evidence" / ARTIFACT_ID
    (memory_dir / "pagefile.sys").write_bytes(b"PAGE")
    saved = case_dir / HOST_ID / ARTIFACT_ID / volatility.WORK_DIR_NAME
    table = [
        {"columns": [{"name": "Number", "type": "integer"}, {"name": "Name", "type": "string"}, {"name": "Size", "type": "integer"}]},
        {"values": [0, "\\??\\C:\\pagefile.sys", 16]},
    ]
    (saved / volatility.PAGING_TABLE_FILE).write_text("".join(f"{json.dumps(line)}\n" for line in table), encoding="utf-8")
    vol_path = load_tool_path(
        context.tools_config_path or DEFAULT_TOOLS_CONFIG_PATH, "volatility3", missing_error="E_CONFIG_TOOL_VOLATILITY3_REQUIRED"
    )
    image_only = resolve_memory_inputs(memory_dir, swap_files=None, warnings=[])
    placed = resolve_job_inputs(root=memory_dir, swap_files=None, output_dir=case_dir / HOST_ID / ARTIFACT_ID, warnings=[])
    assert any(path is not None for path in placed.swap_paths)

    def measure(inputs: MemoryInputs) -> Callable[[dict[str, Any]], int]:
        def length(args: dict[str, Any]) -> int:
            with monkeypatch.context() as patch:
                patch.setattr(adhoc, "MAX_COMMAND_LINE_CHARS", 10**9)
                return command_line_units(build_adhoc_command(vol_path=vol_path, inputs=inputs, tool=PESYMBOLS, args=args))

        return length

    fits_without_the_page_file = args_of_length(measure(image_only), MAX_COMMAND_LINE_CHARS)
    assert measure(placed)(fits_without_the_page_file) > MAX_COMMAND_LINE_CHARS
    workers = _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments(tool=PESYMBOLS, args=fits_without_the_page_file)))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert not workers
    fits_with_it = args_of_length(measure(placed), MAX_COMMAND_LINE_CHARS)
    assert _start(context, _arguments(tool=PESYMBOLS, args=fits_with_it)).operation_id


def test_acceptance_counts_the_coverage_file_the_worker_will_name_for_pe_headers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-002 + PEH-014: a request that fits only without ``--coverage-file`` is refused at acceptance, not accepted and then failed by the worker."""
    context, case_dir = _memory_case(tmp_path)
    memory_dir = tmp_path / "evidence" / ARTIFACT_ID
    vol_path = load_tool_path(
        context.tools_config_path or DEFAULT_TOOLS_CONFIG_PATH, "volatility3", missing_error="E_CONFIG_TOOL_VOLATILITY3_REQUIRED"
    )
    placed = resolve_job_inputs(root=memory_dir, swap_files=None, output_dir=case_dir / HOST_ID / ARTIFACT_ID, warnings=[])
    args = {"pid": [4]}
    with monkeypatch.context() as patch:
        patch.setattr(adhoc, "MAX_COMMAND_LINE_CHARS", 10**9)
        without_the_file = command_line_units(build_adhoc_command(vol_path=vol_path, inputs=placed, tool="pe_headers.PEHeaders", args=args))
    workers = _spawn_with(monkeypatch, "start")
    monkeypatch.setattr(adhoc, "MAX_COMMAND_LINE_CHARS", without_the_file)

    failure = _failure(lambda: _start(context, _arguments(tool="pe_headers.PEHeaders", args=args)))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert not workers
    monkeypatch.setattr(adhoc, "MAX_COMMAND_LINE_CHARS", without_the_file + 400)
    assert _start(context, _arguments(tool="pe_headers.PEHeaders", args=args)).operation_id


def test_the_same_request_with_plain_symbols_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")
    arguments = _arguments(tool="windows.pe_symbols.PESymbols", args={"source": "kernel", "module": "ntdll.dll", "symbols": ["s" * 256] * 64})

    assert _start(context, arguments).operation_id


def _cancel(context: McpContext, operation_id: str) -> Any:  # noqa: ANN401
    return operations.CANCEL_ANALYSIS_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id})


@pytest.mark.usefixtures("job_tool")
def test_cancel_refuses_a_job_that_already_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-011: a finished job is not running, so nothing is asked of it and the refusal names the state."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": 1}])

    failure = _failure(lambda: _cancel(context, operation_id))

    assert failure.error_object.error_code == "E_STATE_NOT_RUNNING"
    assert failure.error_object.details["state"] == "completed"
    assert not cancel_request_path(case_dir, operation_id).exists()


@pytest.mark.usefixtures("job_tool")
def test_cancel_asks_only_the_job_it_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-011: of two running jobs, the handle of one stops that one."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    first = _start(context, _arguments()).operation_id
    second = _start(context, _arguments()).operation_id
    for operation_id in (first, second):
        with adhoc_jobs.accept_lock(case_dir):
            adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC))
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: True)

    assert _cancel(context, first).operation_id == first

    assert cancel_request_path(case_dir, first).is_file()
    assert not cancel_request_path(case_dir, second).exists()


@pytest.mark.usefixtures("job_tool")
def test_canceling_a_job_during_an_analysis_leaves_the_analysis_to_its_own_handle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-011: the run-lock holder is asked only through its own operation_id, and asking it does not touch the job."""
    context, case_dir = _memory_case(tmp_path)
    write_lock(case_dir, operation="run", operation_id="01JRUNLOCKHOLDER")
    _spawn_with(monkeypatch, "idle")
    job = _start(context, _arguments()).operation_id
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, job, started_at=datetime.now(UTC))
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: True)

    _cancel(context, job)
    assert not cancel_request_path(case_dir, "01JRUNLOCKHOLDER").exists()

    assert _cancel(context, "01JRUNLOCKHOLDER").operation_id == "01JRUNLOCKHOLDER"
    assert cancel_request_path(case_dir, "01JRUNLOCKHOLDER").is_file()
    assert cancel_request_path(case_dir, job).is_file()

    stale = _failure(lambda: _cancel(context, "01JNOTTHEHOLDER"))
    assert stale.error_object.error_code == "E_OPERATION_NOT_CURRENT"
    assert not cancel_request_path(case_dir, "01JNOTTHEHOLDER").exists()


#: How many processes try to accept at once, and the ``mcp.adhoc.memory.max_concurrent`` they all face.
_RACERS, _SLOTS = 6, 2


def _accept_in_a_process(cases_dir: str, tools_config: str, barrier: Any, results: Any) -> None:  # noqa: ANN401 -- multiprocessing handles
    """One acceptance, from a process of its own: the report is the operation_id, or the error code of the refusal."""
    with pytest.MonkeyPatch.context() as patch:
        # An idle worker keeps the job waiting to start, which is what holds a slot; one that wrote started_at
        # without holding the job lock would be a finished job and free its slot at once.
        _spawn_with(patch, "idle")
        # The stub tools config of _memory_case comes in as an argument: the child must not fall back to the real config/tools.yaml.
        context = replace(make_context(Path(cases_dir)), tools_config_path=Path(tools_config))
        barrier.wait(timeout=60)
        try:
            results.put(("accepted", adhoc_memory.start_adhoc_analysis(context, _arguments()).operation_id))
        except ToolFailure as failure:
            results.put(("refused", failure.error_object.error_code))


def test_acceptances_from_separate_processes_never_pass_the_limit(tmp_path: Path) -> None:
    """AHM-007: the accept lock serializes the count and the publish across processes, not only across threads."""
    context, case_dir = _memory_case(tmp_path)
    assert context.mcp_config.mcp.adhoc.memory.max_concurrent == _SLOTS
    spawn = multiprocessing.get_context("spawn")
    barrier, results = spawn.Barrier(_RACERS), spawn.Queue()
    racers = [
        spawn.Process(target=_accept_in_a_process, args=(str(tmp_path / "cases"), str(context.tools_config_path), barrier, results))
        for _ in range(_RACERS)
    ]
    for racer in racers:
        racer.start()
    outcomes = [results.get(timeout=120) for _ in racers]
    for racer in racers:
        racer.join(timeout=30)

    accepted = [value for kind, value in outcomes if kind == "accepted"]
    assert len(accepted) == _SLOTS
    assert sorted(value for kind, value in outcomes if kind == "refused") == ["E_ADHOC_JOB_LIMIT"] * (_RACERS - _SLOTS)
    for operation_id in accepted:
        assert has_operation_entry(case_dir=case_dir, event_type="operation_accepted", result_status="success", operation_id=operation_id)
    assert len([entry for entry in (case_dir / "adhoc").iterdir() if entry.is_dir()]) == _SLOTS


def test_the_tool_enum_is_the_values_of_the_chapters_tables_and_not_the_bundled_strings_plugin() -> None:
    """AHM-019 / AFT: the nine Volatility plugins of the chapter's table and the file tools its sections list; ``string_mappings.StringMappings`` stands where Volatility's ``windows.strings.Strings`` was."""
    import re  # noqa: PLC0415 -- used by this test only

    chapter = (Path(__file__).resolve().parents[1] / "docs" / "mcp" / "06-evidence-access.md").read_text(encoding="utf-8")
    table = chapter.split("#### 対象とするプラグインと引数")[1].split("- **URIを取る引数は公開しない。**")[0]
    listed = [name for name in re.findall(r"^\| `([A-Za-z_.]+)`\s+\|", table, re.MULTILINE) if "." in name]
    yara_section = chapter.split("#### YARA-X（`yara_x.scan`）")[1].split("\n#### ")[0]  # noqa: RUF001 -- the chapter's own heading
    pe_section = chapter.split("#### PEの情報（`yara_x.pe_*`）")[1].split("\n#### ")[0]  # noqa: RUF001 -- the chapter's own heading
    die_section = chapter.split("#### Detect It Easy（`die.scan`・`die.entropy`）")[1].split("\n#### ")[0]  # noqa: RUF001 -- the chapter's own heading
    capa_section = chapter.split("#### capa（`capa.scan`）")[1].split("\n#### ")[0]  # noqa: RUF001 -- the chapter's own heading
    floss_section = chapter.split("#### FLOSS（`floss.strings`）")[1].split("\n#### ")[0]  # noqa: RUF001 -- the chapter's own heading
    prefetch_section = chapter.split("##### Prefetch（")[1].split("\n##### ")[0]  # noqa: RUF001 -- the chapter's own heading
    # Each table of a section names its tools in its first column; the PE section does so twice (its rows, then its columns).
    file_tools = [
        *(name for name in re.findall(r"^\| `([a-z_.]+)`\s+\|", yara_section, re.MULTILINE) if "." in name),
        *dict.fromkeys(re.findall(r"^\| `(yara_x\.[a-z_]+)`\s+\|", pe_section, re.MULTILINE)),
        *dict.fromkeys(re.findall(r"^\| `(die\.[a-z_]+)`\s+\|", die_section, re.MULTILINE)),
        *re.findall(r"^\| `(capa\.[a-z_]+)`\s+\|", capa_section, re.MULTILINE),
        *re.findall(r"^\| `(floss\.[a-z_]+)`\s+\|", floss_section, re.MULTILINE),
        *re.findall(r"^##### Windowsイベントログ（`(evtx_dump\.[a-z_]+)`）", chapter, re.MULTILINE),  # noqa: RUF001 -- the chapter's own heading
        *re.findall(r"^\| `(prefetch\.[a-z_]+)`\s+\|", prefetch_section, re.MULTILINE),
    ]

    enum = adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["tool"]["enum"]

    assert len(listed) == 10
    assert file_tools[0] == "yara_x.scan"
    assert len(file_tools) == 22
    # ``cyberchef.bake`` is declared after the file tools; its section (06章「CyberChef」) is not a table of tools.
    # ``speakeasy.emulate`` follows it; its section (06章「エミュレーション」) holds one table row naming it.
    # ``sevenzip.list`` follows ``cyberchef.bake``; its section (06章「7-Zip」) holds one table row naming it (ADR-0224).
    assert "| `sevenzip.list` |" in chapter.split("### 7-Zip（`sevenzip.list`・`sevenzip.extract`）")[1].split("\n### ")[0]  # noqa: RUF001 -- the chapter's own heading
    emulation_heading = "### エミュレーション（`speakeasy.emulate`）"  # noqa: RUF001 -- the chapter's own heading
    assert "| `speakeasy.emulate` |" in chapter.split(emulation_heading)[1].split("\n### ")[0]
    # ``memprocfs.yara`` is declared after the Volatility plugins; its section (06章「MemProcFSのYARA走査」) names it in its own title.
    assert "### MemProcFSのYARA走査（`memprocfs.yara`）" in chapter  # noqa: RUF001 -- the chapter's own heading
    # ``memprocfs.string_owner`` follows it; its section (06章「MemProcFSの文字列の持ち主」) names it in its own title (ADR-0213).
    assert "### MemProcFSの文字列の持ち主（`memprocfs.string_owner`）" in chapter  # noqa: RUF001 -- the chapter's own heading
    # ``memprocfs.pe_headers`` follows it, and ``memprocfs.vad_dump`` (a derivation) is in the section of both (06章「MemProcFSによる領域のダンプとPEヘッダー」, ADR-0218).
    assert "### MemProcFSによる領域のダンプとPEヘッダー（`memprocfs.vad_dump`・`memprocfs.pe_headers`）" in chapter  # noqa: RUF001 -- the chapter's own heading
    assert enum == [
        *listed,
        "memprocfs.yara",
        "memprocfs.string_owner",
        "memprocfs.pe_headers",
        *file_tools,
        "cyberchef.bake",
        "sevenzip.list",
        "speakeasy.emulate",
    ]
    assert len(enum) == 38
    assert "string_mappings.StringMappings" in enum
    assert "process_strings.ProcessStrings" not in enum
    assert "windows.strings.Strings" not in enum


# --- list_adhoc_jobs (AJC-008, AJC-009) -----------------------------------------------------------------


def _list(context: McpContext, **arguments: object) -> Any:  # noqa: ANN401
    return adhoc_result.LIST_ADHOC_JOBS_TOOL.handler(context, {"case_id": CASE_ID, **arguments})


def _three_jobs(context: McpContext, case_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A finished analysis (oldest), a failed analysis, and a derivation waiting to start (newest)."""
    _spawn_with(monkeypatch, "idle")
    now = datetime.now(UTC)
    finished = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments()).operation_id
    _finish(context, case_dir, finished, rows=[{"pid": 4}, {"pid": 8}, {"pid": 12}])
    failed = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(tool="windows.mftscan.MFTScan", args={})).operation_id
    _finish(context, case_dir, failed, result_status="failed", error_code="E_ADHOC_TIMEOUT")
    waiting = _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _arguments()).operation_id
    adhoc_jobs.update_job(case_dir, finished, accepted_at=now.replace(microsecond=0) - timedelta(seconds=30), result_bytes=42)
    adhoc_jobs.update_job(case_dir, failed, accepted_at=now.replace(microsecond=0) - timedelta(seconds=20), error_code="E_ADHOC_TIMEOUT")
    adhoc_jobs.update_job(case_dir, waiting, accepted_at=now.replace(microsecond=0) - timedelta(seconds=10))
    return {"finished": finished, "failed": failed, "waiting": waiting}


def test_list_adhoc_jobs_returns_every_job_newest_first_with_the_state_the_status_tool_gives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-008: all jobs once, descending by acceptance; state equals get_operation_status; no args, no content_trust."""
    context, case_dir = _memory_case(tmp_path)
    ids = _three_jobs(context, case_dir, monkeypatch)

    result = _list(context)

    assert [item.operation_id for item in result.items] == [ids["waiting"], ids["failed"], ids["finished"]]
    for item in result.items:
        assert item.state == _status(context, item.operation_id).state
    waiting, failed, finished = result.items
    assert (waiting.operation, waiting.state, waiting.derived_artifact_ids, waiting.result_count) == ("adhoc_derivation", "accepted", None, None)
    assert (failed.state, failed.error_code, failed.result_count, failed.result_bytes) == ("failed", "E_ADHOC_TIMEOUT", None, None)
    assert (finished.state, finished.result_count, finished.truncated, finished.result_bytes, finished.error_code) == (
        "completed",
        3,
        False,
        42,
        None,
    )
    assert (finished.tool, finished.host_id, finished.artifact_id, finished.basis_count) == (PLUGIN, HOST_ID, ARTIFACT_ID, 0)
    body = result.model_dump()
    assert "content_trust" not in body
    assert all("args" not in item for item in body["items"])


def test_list_adhoc_jobs_gives_a_derivation_job_its_derived_artifact_ids_like_the_status_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AJC-008: a completed derivation lists its one artifact, or an empty array without files; analysis and unfinished jobs list ``null``."""
    context, case_dir = _memory_case(tmp_path)
    ids = _three_jobs(context, case_dir, monkeypatch)
    done: list[str] = []
    for artifact_id in ("derived_files-001", None):
        operation_id = _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _arguments()).operation_id
        done.append(operation_id)
        adhoc_jobs.update_job(case_dir, operation_id, started_at=datetime.now(UTC), finished_at=datetime.now(UTC), dump_artifact_id=artifact_id)
        record_case_operation(
            case_dir=case_dir,
            case_id=CASE_ID,
            event_type="adhoc_derivation_finish",
            result_status="success",
            actor_username=context.actor_username,
            actor_origin=context.actor_origin,
            operation_id=operation_id,
            host_id=HOST_ID,
            artifact_id=ARTIFACT_ID,
            details={"dump_artifact_id": artifact_id},
        )
    wrote, empty = done

    listed = {item.operation_id: item.derived_artifact_ids for item in _list(context).items}

    assert listed[wrote] == ["derived_files-001"] == _status(context, wrote).derived_artifact_ids
    assert listed[empty] == [] == _status(context, empty).derived_artifact_ids
    assert (listed[ids["waiting"]], listed[ids["failed"]], listed[ids["finished"]]) == (None, None, None)
    assert "dump_artifact_id" not in _list(context).items[0].model_dump()


def test_list_adhoc_jobs_filters_and_pages_without_repeats_or_gaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-009: filters narrow the listing; a cursor continues it even after a newer job is accepted; bad filters are refused."""
    context, case_dir = _memory_case(tmp_path)
    ids = _three_jobs(context, case_dir, monkeypatch)

    assert [item.operation_id for item in _list(context, operation="adhoc_analysis").items] == [ids["failed"], ids["finished"]]
    assert [item.operation_id for item in _list(context, tool="windows.mftscan.MFTScan").items] == [ids["failed"]]
    assert [item.operation_id for item in _list(context, state="completed").items] == [ids["finished"]]
    assert [item.operation_id for item in _list(context, host_id=HOST_ID, artifact_id=ARTIFACT_ID).items] == [
        ids["waiting"],
        ids["failed"],
        ids["finished"],
    ]
    assert _list(context, host_id="other").items == []

    first = _list(context, limit=2)
    assert [item.operation_id for item in first.items] == [ids["waiting"], ids["failed"]]
    assert first.page.next_cursor is not None
    newer = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments()).operation_id
    second = _list(context, limit=2, cursor=first.page.next_cursor)
    assert [item.operation_id for item in second.items] == [ids["finished"]]
    assert second.page.next_cursor is None
    assert newer not in {item.operation_id for item in second.items}

    for bad in ({"tool": "no.such.Tool"}, {"operation": "memory_plugin"}, {"state": "done"}, {"artifact_id": ARTIFACT_ID}):
        assert _failure(lambda bad=bad: _list(context, **bad)).error_object.error_code == "E_QUERY_INVALID_PARAM"
    failure = _failure(lambda: _list(context, tool="windows.mftscan.MFTScan", cursor=first.page.next_cursor))
    assert failure.error_object.error_code == "E_QUERY_CURSOR_INVALID"
    assert failure.error_object.details == {"reason": "arguments_differ", "mismatched_arguments": ["tool"]}
    failure = _failure(lambda: _list(context, state="completed", host_id=HOST_ID, cursor=first.page.next_cursor))
    assert failure.error_object.details == {"reason": "arguments_differ", "mismatched_arguments": ["host_id", "state"]}


# --- delete-adhoc-job (AJC-010) -------------------------------------------------------------------------


def test_delete_adhoc_job_removes_the_directory_and_the_log_still_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-010: the directory goes and adhoc_job_delete is recorded; the listing drops the job, the result says deleted, the status stays completed."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": 4}])

    argv = ["delete-adhoc-job", "--case-id", CASE_ID, "--cases-dir", str(tmp_path / "cases"), "--operation-id", operation_id]
    assert main(argv) == 1  # no --confirm
    assert adhoc_jobs.job_dir(case_dir, operation_id).exists()
    assert main([*argv, "--confirm"]) == 0

    assert not adhoc_jobs.job_dir(case_dir, operation_id).exists()
    assert has_operation_entry(case_dir=case_dir, event_type="adhoc_job_delete", result_status="success", operation_id=operation_id)
    assert _list(context).items == []
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id}))
    assert failure.error_object.error_code == "E_ADHOC_RESULT_DELETED"
    assert _status(context, operation_id).state == "completed"


def test_list_adhoc_jobs_shows_the_metadata_of_the_state_it_derived(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-008: a job that ends between the listing's first read and its state derivation is shown completed, with its finish fields."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments()).operation_id
    derive = adhoc_result.job_state_and_error

    def finish_then_derive(case_dir_: Path, operation_id_: str) -> tuple[str, str | None] | None:
        _finish(context, case_dir, operation_id, rows=[{"pid": 4}])
        return derive(case_dir_, operation_id_)

    monkeypatch.setattr(adhoc_result, "job_state_and_error", finish_then_derive)

    (item,) = _list(context).items

    assert (item.state, item.result_count, item.truncated) == ("completed", 1, False)
    assert item.finished_at is not None


# --- basis (AJC-004, AJC-005, AJC-006) -------------------------------------------------------------------


def _finished_analysis(context: McpContext, case_dir: Path, rows: int = 3) -> str:
    """A completed analysis job with ``rows`` stored rows, to point a ``basis`` at."""
    operation_id = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": index} for index in range(rows)])
    return operation_id


def test_a_basis_is_kept_in_the_job_the_acceptance_record_the_log_and_the_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-004: first and last row, none, and the most (16) are accepted; the same value is stored and read back."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    seen = _finished_analysis(context, case_dir)

    for basis in ([], [{"operation_id": seen, "row": 0}, {"operation_id": seen, "row": 2}], [{"operation_id": seen, "row": 1}] * 16):
        result = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(basis=basis))
        assert adhoc_jobs.read_job(case_dir, result.operation_id)["basis"] == basis
        accepted = next(entry for entry in _read_entries(case_dir, result.operation_id) if entry.event_type == "operation_accepted")
        assert json.loads(accepted.details)["basis"] == basis
        assert _access_rows(case_dir)[-1]["args"]["basis"] == basis
        _finish(context, case_dir, result.operation_id, rows=[{"pid": 1}])
        assert _result(context, {"case_id": CASE_ID, "operation_id": result.operation_id}).basis == [
            adhoc_result.BasisRow(**entry) for entry in basis
        ]
    assert _list(context, limit=1).items[0].basis_count == 16


def test_a_derivation_job_accepts_a_basis_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-004: the dump tool takes the same basis; the worker registers it (see test_mcp_dump_files)."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    seen = _finished_analysis(context, case_dir)
    basis = [{"operation_id": seen, "row": 1}]

    result = _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _arguments(basis=basis))

    assert adhoc_jobs.read_job(case_dir, result.operation_id)["basis"] == basis


def test_a_basis_that_names_no_stored_row_is_refused_and_nothing_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-005: too many entries, a row past the result, a negative row, and jobs that are not completed analyses of this case."""
    context, case_dir = _memory_case(tmp_path)
    workers = _spawn_with(monkeypatch, "idle")
    seen = _finished_analysis(context, case_dir)
    failed = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments()).operation_id
    _finish(context, case_dir, failed, result_status="failed", error_code="E_ADHOC_TIMEOUT")
    waiting = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments()).operation_id
    dump = _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _arguments()).operation_id
    adhoc_jobs.update_job(case_dir, dump, started_at=datetime.now(UTC), finished_at=datetime.now(UTC))
    deleted = _finished_analysis(context, case_dir)
    shutil.rmtree(adhoc_jobs.job_dir(case_dir, deleted))
    jobs_before = sorted(path.name for path in adhoc_jobs.adhoc_dir(case_dir).iterdir())
    workers_before = len(workers)

    refused = [
        [{"operation_id": seen, "row": 0}] * 17,
        [{"operation_id": seen, "row": 3}],
        [{"operation_id": seen, "row": -1}],
        [{"operation_id": seen, "row": True}],
        [{"operation_id": failed, "row": 0}],
        [{"operation_id": waiting, "row": 0}],
        [{"operation_id": dump, "row": 0}],
        [{"operation_id": deleted, "row": 0}],
        [{"operation_id": "no-such-operation", "row": 0}],
        [{"operation_id": "..", "row": 0}],
        [{"operation_id": seen, "row": 0, "note": "x"}],
        [{"operation_id": seen}],
        [{"operation_id": seen, "row": 0}, {"operation_id": seen, "row": 99}],
        {"operation_id": seen, "row": 0},
    ]
    for basis in refused:
        failure = _failure(lambda basis=basis: _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(basis=basis)))
        assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID", basis
        assert failure.error_object.details["field"] == "basis", basis
    assert sorted(path.name for path in adhoc_jobs.adhoc_dir(case_dir).iterdir()) == jobs_before
    assert len(workers) == workers_before


def test_a_basis_job_of_another_case_is_not_a_basis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-005: the check reads this case's jobs only, so another case's operation_id names nothing."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    other = write_case(tmp_path / "cases", "c2", hosts=[host_entry(HOST_ID, artifacts=((ARTIFACT_ID, "memory_dir"),))])
    elsewhere = adhoc_jobs.job_dir(other, "op-elsewhere")
    elsewhere.parent.mkdir(exist_ok=True)

    failure = _failure(
        lambda: _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(basis=[{"operation_id": elsewhere.name, "row": 0}]))
    )

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"


def test_the_first_row_of_each_page_counts_the_rows_already_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-006: page.first_row is the number of the page's first row (0 based), null for a page with no row, and a basis can use it."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    seen = _finished_analysis(context, case_dir, rows=5)

    first = _result(context, {"case_id": CASE_ID, "operation_id": seen, "limit": 2})
    second = _result(context, {"case_id": CASE_ID, "operation_id": seen, "limit": 2, "cursor": first.page.next_cursor})
    third = _result(context, {"case_id": CASE_ID, "operation_id": seen, "limit": 2, "cursor": second.page.next_cursor})

    assert [first.page.first_row, second.page.first_row, third.page.first_row] == [0, 2, 4]
    assert [item["pid"] for item in third.items] == [4]
    assert third.page.next_cursor is None
    last_row = third.page.first_row + len(third.items) - 1
    accepted = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _arguments(basis=[{"operation_id": seen, "row": last_row}]))
    assert accepted.operation_id


def test_the_first_row_is_null_for_a_job_that_stored_no_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-006: an empty result has a page without items, so no first row."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    empty = _finished_analysis(context, case_dir, rows=0)

    result = _result(context, {"case_id": CASE_ID, "operation_id": empty})

    assert result.items == []
    assert result.page.first_row is None


def test_a_late_page_reads_only_its_own_bytes_and_still_knows_its_first_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-006: the cursor carries the row number, so reading page N does not read the N-1 pages before it."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _finished_analysis(context, case_dir, rows=3000)
    result_file = adhoc_jobs.result_jsonl_path(case_dir, operation_id)
    total = result_file.stat().st_size
    first = _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 100})
    assert (first.page.first_row, len(first.items)) == (0, 100)
    lines = result_file.read_bytes().splitlines(keepends=True)
    late_cursor = adhoc_result._encode_result_cursor(operation_id, total - len(lines[-1]), 2999, [])  # noqa: SLF001

    read = {"bytes": 0}
    real_open = Path.open

    class _Counting:
        def __init__(self, handle: Any) -> None:  # noqa: ANN401
            self._handle = handle

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            self._handle.close()

        def fileno(self) -> int:
            return self._handle.fileno()

        def seek(self, *args: int) -> int:
            return self._handle.seek(*args)

        def tell(self) -> int:
            return self._handle.tell()

        def read(self, *args: int) -> bytes:
            data = self._handle.read(*args)
            read["bytes"] += len(data)
            return data

        def readline(self) -> bytes:
            data = self._handle.readline()
            read["bytes"] += len(data)
            return data

    def counting_open(self: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        handle = real_open(self, *args, **kwargs)
        return _Counting(handle) if self == result_file and args[:1] == ("rb",) else handle

    monkeypatch.setattr(Path, "open", counting_open)
    last = _result(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 1, "cursor": late_cursor})

    assert [row["pid"] for row in last.items] == [2999]
    assert last.page.first_row == 2999
    assert 0 < read["bytes"] < total // 100


# --- the length of a returned value (ADR-0192, QVC-*) ------------------------------------------------------


def _long_result(context: McpContext, case_dir: Path, rows: list[dict[str, Any]]) -> str:
    """A completed analysis whose rows carry a ``hex`` column and a ``details`` object besides ``pid``."""
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=rows)
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, operation_id, columns=[{"name": "pid", "type": "integer"}, {"name": "hex", "type": "hex"}])
    return operation_id


def test_the_result_cuts_long_values_and_a_page_read_again_returns_the_same_rows_in_pieces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """QVC-010: two rows identical in every column stay two rows, at the same _row, with or without a cursor."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    whole = "".join(f"{index % 256:02x}" for index in range(2500))
    same = {"pid": 4, "hex": whole, "details": {"note": whole, "n": 1}}
    operation_id = _long_result(context, case_dir, [same, same, {"pid": 5, "hex": "ab"}])
    base = {"case_id": CASE_ID, "operation_id": operation_id}

    first = _result(context, {**base, "limit": 2})
    assert [row["_row"] for row in first.items] == [0, 1]
    assert [row["hex"] for row in first.items] == [whole[:1024]] * 2
    assert first.items[0]["details"] == {"note": whole[:1024], "n": 1}
    assert first.items[0]["_truncated"] == {"/hex": 5000, "/details/note": 5000}
    assert "W_QUERY_VALUE_TRUNCATED" in first.warnings

    def pieces(arguments: dict[str, Any]) -> list[list[Any]]:
        parts: list[list[Any]] = [[], []]
        for start in range(0, 5000, 2048):
            page = _result(context, {**arguments, "limit": 2, "fields": ["hex"], "max_value_chars": 2048, "value_offset": start})
            assert [row["_row"] for row in page.items] == [0, 1]
            for part, row in zip(parts, page.items, strict=True):
                part.append(row["hex"])
        return parts

    assert [("".join(part)) for part in pieces(base)] == [whole] * 2
    # A continuation cursor: the page after the first row is read again with only the window changed.
    one = _result(context, {**base, "limit": 1})
    cursor = one.page.next_cursor
    assert cursor is not None
    again = _result(context, {**base, "limit": 1, "cursor": cursor, "max_value_chars": 4096, "value_offset": 0})
    assert [(row["_row"], row["hex"]) for row in again.items] == [(1, whole[:4096])]
    rest = _result(context, {**base, "limit": 1, "cursor": cursor, "max_value_chars": 4096, "value_offset": 4096})
    assert again.items[0]["hex"] + rest.items[0]["hex"] == whole
    last = _result(context, {**base, "limit": 5, "cursor": cursor})
    assert [row["_row"] for row in last.items] == [1, 2]
    assert "_truncated" not in last.items[1]


def test_the_result_does_not_cut_what_the_server_adds_or_select_it_with_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """QVC-006: ``_row`` is never cut; QVC-007: ``where`` sees the stored value; ``_row`` and ``_truncated`` are not columns; ``_row`` in ``fields`` is a no-op, ``_truncated`` is unknown."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _long_result(context, case_dir, [{"pid": 1, "hex": "a" * 3000 + "ff"}, {"pid": 2, "hex": "b"}])
    base = {"case_id": CASE_ID, "operation_id": operation_id}
    page = _result(context, {**base, "where": {"hex": {"contains": "ff"}}, "fields": ["pid"], "max_value_chars": 1, "value_offset": 9000})
    assert [(row["_row"], row["pid"]) for row in page.items] == [(0, 1)]
    assert [column.name for column in page.columns] == ["pid"]
    assert [row["_row"] for row in _result(context, {**base, "fields": ["_row"]}).items] == [0, 1]
    failure = _failure(lambda: _result(context, {**base, "fields": ["_truncated"]}))
    assert failure.error_object.error_code == "E_QUERY_FIELD_UNKNOWN"


def test_the_result_does_not_bind_the_two_arguments_to_its_cursor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """QVC-008."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _long_result(context, case_dir, [{"pid": index, "hex": "c" * 2000} for index in range(4)])
    base = {"case_id": CASE_ID, "operation_id": operation_id, "limit": 2}
    cursor = _result(context, base).page.next_cursor
    page = _result(context, {**base, "cursor": cursor, "max_value_chars": 10, "value_offset": 1990})
    assert [(row["_row"], row["hex"]) for row in page.items] == [(2, "c" * 10), (3, "c" * 10)]


@pytest.mark.parametrize(
    ("arguments", "field"),
    [({"max_value_chars": 0}, "max_value_chars"), ({"max_value_chars": 65537}, "max_value_chars"), ({"value_offset": -1}, "value_offset")],
)
def test_the_result_refuses_a_value_window_out_of_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any], field: str
) -> None:
    """QVC-009."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _long_result(context, case_dir, [{"pid": 1, "hex": "a"}])
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id, **arguments}))
    assert failure.error_object.error_code == "E_QUERY_INVALID_PARAM"
    assert failure.error_object.details["field"] == field


def test_the_result_tool_offers_the_two_arguments() -> None:
    """QVC-013 (the description is checked against 07章 by test_mcp_server)."""
    assert {"max_value_chars", "value_offset"} <= set(adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.input_schema["properties"])


# --- a job without a result: not ready, or ended without one (AHM-013) -------------------------------------------------


_SECRET_MESSAGE = "SECRET stderr of the external tool"  # noqa: S105 -- a marker, not a password


def _not_ready(context: McpContext, operation_id: str) -> dict[str, Any]:
    """The ``details`` of the refusal, whose code follows the state; the whole of it is checked for the end record's message."""
    failure = _failure(lambda: _result(context, {"case_id": CASE_ID, "operation_id": operation_id}))
    error = failure.error_object.model_dump(mode="json")
    ended = error["details"]["state"] in {"failed", "canceled", "indeterminate"}
    assert error["error_code"] == ("E_ADHOC_RESULT_UNAVAILABLE" if ended else "E_ADHOC_RESULT_NOT_READY")
    assert "SECRET" not in json.dumps(error)
    if ended:
        # No particular field is promised: indeterminate has neither a message nor a tool_error, only get_operation_status's own error_code.
        assert "get_operation_status" in error["message"]
    return error["details"]


def unavailable_message(context: McpContext, operation_id: str, case_id: str = CASE_ID) -> str:
    """The ``message`` of the ``E_ADHOC_RESULT_UNAVAILABLE`` ``get_adhoc_result`` answers a job that ended without a result with."""
    failure = _failure(lambda: _result(context, {"case_id": case_id, "operation_id": operation_id}))
    assert failure.error_object.error_code == "E_ADHOC_RESULT_UNAVAILABLE"
    return failure.error_object.message


def _record(context: McpContext, case_dir: Path, operation_id: str, event_type: str, error_code: str | None, message: str | None) -> None:
    record_case_operation(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type=event_type,
        result_status="failed",
        actor_username=context.actor_username,
        actor_origin=context.actor_origin,
        operation_id=operation_id,
        host_id=HOST_ID,
        artifact_id=ARTIFACT_ID,
        error_code=error_code,
        message=message,
    )


def test_not_ready_names_the_end_records_error_code_only_for_a_job_that_ended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AHM-013: no key while accepted or running; the end record's code (``E_CANCELED_*`` included) or ``null`` once failed, canceled or indeterminate."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context.mcp_config.mcp.adhoc.memory.max_concurrent = 20
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)

    waiting = _start(context, _arguments()).operation_id
    assert _not_ready(context, waiting) == _details(waiting, "accepted")

    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, waiting, started_at=datetime.now(UTC))
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: True)
    assert _not_ready(context, waiting) == _details(waiting, "running")

    # Started, no end record, no lock: indeterminate, and the code get_operation_status derives is not the record's.
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    assert _status(context, waiting).error_code == "E_OPERATION_RECORD_INCOMPLETE"
    assert _not_ready(context, waiting) == _details(waiting, "indeterminate", None)

    # Never started and given up on: failed with a derived code, which the refusal does not repeat.
    abandoned = _start(context, _arguments()).operation_id
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, abandoned, abandoned_at=datetime.now(UTC))
    assert _status(context, abandoned).error_code == "E_OPERATION_WORKER_EXITED_BEFORE_START"
    assert _not_ready(context, abandoned) == _details(abandoned, "failed", None)

    failed = _start(context, _arguments()).operation_id
    _record(context, case_dir, failed, f"{_JOB['operation']}_finish", "E_TOOL_EXEC_FAILED", _SECRET_MESSAGE)
    assert _not_ready(context, failed) == _details(failed, "failed", "E_TOOL_EXEC_FAILED")

    aborted = _start(context, _arguments()).operation_id
    _record(context, case_dir, aborted, "operation_aborted", "E_INTERNAL", _SECRET_MESSAGE)
    assert _not_ready(context, aborted) == _details(aborted, "failed", "E_INTERNAL")

    canceled = _start(context, _arguments()).operation_id
    _record(context, case_dir, canceled, f"{_JOB['operation']}_finish", "E_CANCELED_BY_USER", _SECRET_MESSAGE)
    assert _status(context, canceled).error_code is None
    assert _not_ready(context, canceled) == _details(canceled, "canceled", "E_CANCELED_BY_USER")


def _details(operation_id: str, state: str, *code: str | None) -> dict[str, Any]:
    """The ``details`` of the refusal: the key is there (as ``null`` too) only when ``code`` is given."""
    return {
        "operation_id": operation_id,
        "state": state,
        "resolved_host_id": HOST_ID,
        "resolved_artifact_id": ARTIFACT_ID,
        **({"error_code": code[0]} if code else {}),
    }


# --- NRH-001, NRH-002: the next step the refusal writes itself ----------------------------------------------------


#: The codes of 06章「結果の取得」's table, each with what its next step must say; defined here, not read from the implementation.
_TABLE_NEXT_STEPS = {
    "E_ADHOC_OUTPUT_NOT_TEXT": ("start_adhoc_derivation", "Decode text", "To Hex", "list of files"),
    "E_ADHOC_OUTPUT_TOO_LARGE": ("Narrow the input range", "recipe", "derivation job has the same limit"),
    "E_ADHOC_TIMEOUT": ("Narrow the target", "run it again"),
    "E_ADHOC_RULES_INVALID": ("given in rules", "get_operation_status", "rule_set", "operator"),
    "E_ADHOC_INPUT_UNPARSEABLE": ("cannot be read as the format", "another file or tool"),
    "E_ADHOC_PASSWORD_REQUIRED": ("right password", "args.password"),
    "E_TOOL_EXEC_FAILED": ("tool's diagnostics", "get_operation_status"),
    "E_CANCELED_BY_USER": ("canceled", "run the same request again"),
    "E_RESOURCE_EXHAUSTED": ("evidence is unchanged", "run the same request again"),
}


def test_the_implemented_next_steps_are_exactly_the_tables_codes() -> None:
    """NRH-001: removing or adding a code in the implementation is a failure of this test, not a quiet change."""
    assert set(adhoc_result._NEXT_STEP) == set(_TABLE_NEXT_STEPS)


@pytest.mark.parametrize("code", sorted(_TABLE_NEXT_STEPS))
def test_unavailable_adds_the_fixed_next_step_of_a_listed_end_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """NRH-001: each code of the table gets its sentence, chosen by the code alone; the end record's message is never copied."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _record(context, case_dir, operation_id, f"{_JOB['operation']}_finish", code, _SECRET_MESSAGE)

    message = unavailable_message(context, operation_id)

    assert "Next step:" in message
    for phrase in _TABLE_NEXT_STEPS[code]:
        assert phrase in message, phrase
    assert "get_operation_status" in message
    assert "SECRET" not in message


def test_unavailable_adds_no_next_step_for_an_unlisted_code_or_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """NRH-002: a code the table lacks, and ``null`` (an indeterminate job), only point at get_operation_status."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    context.mcp_config.mcp.adhoc.memory.max_concurrent = 20
    unlisted = _start(context, _arguments()).operation_id
    _record(context, case_dir, unlisted, f"{_JOB['operation']}_finish", "E_INTERNAL", _SECRET_MESSAGE)
    indeterminate = _start(context, _arguments()).operation_id
    monkeypatch.setattr(adhoc_jobs, "job_lock_held", lambda *_address: False)
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, indeterminate, started_at=datetime.now(UTC))

    for operation_id in (unlisted, indeterminate):
        message = unavailable_message(context, operation_id)
        assert "Next step" not in message
        assert "get_operation_status" in message
        assert "SECRET" not in message


# --- ADR-0193 / G11-001: a boolean column of a result takes 0 and 1 as well as true and false ---------------------------


def test_g11_001_a_boolean_result_column_takes_zero_and_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": 1, "hit": 1}, {"pid": 2, "hit": 0}, {"pid": 3, "hit": 1}])
    with adhoc_jobs.accept_lock(case_dir):
        adhoc_jobs.update_job(case_dir, operation_id, columns=[{"name": "pid", "type": "integer"}, {"name": "hit", "type": "boolean"}])
    base = {"case_id": CASE_ID, "operation_id": operation_id}

    def pids(where: dict[str, Any]) -> list[int]:
        return [row["pid"] for row in _result(context, {**base, "where": where}).items]

    assert pids({"hit": True}) == pids({"hit": 1}) == pids({"hit": {"eq": 1}}) == [1, 3]
    assert pids({"hit": False}) == pids({"hit": 0}) == pids({"hit": {"ne": 1}}) == [2]
    for refused in (2, -1, 0.5, "1"):
        failure = _failure(lambda refused=refused: _result(context, {**base, "where": {"hit": refused}}))
        assert failure.error_object.error_code == "E_QUERY_INVALID_PARAM"
        assert failure.error_object.details["field"] == "hit"
    failure = _failure(lambda: _result(context, {**base, "where": {"hit": {"in": [1]}}}))
    assert failure.error_object.error_code == "E_QUERY_FILTER_UNSUPPORTED"


def test_g11_004_the_state_and_the_next_step_are_separate_sentences(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments()).operation_id
    _record(context, case_dir, operation_id, f"{_JOB['operation']}_finish", "E_ADHOC_TIMEOUT", _SECRET_MESSAGE)
    message = unavailable_message(context, operation_id)
    assert f"ended without a result; the operation is failed. Next step: {adhoc_result._NEXT_STEP['E_ADHOC_TIMEOUT']}" in message


def test_g11_003_the_analysis_description_mentions_xor_brute_force() -> None:
    """The text itself is checked against 07章 by test_mcp_server."""
    assert "XOR Brute Force" in adhoc_memory.START_MEMORY_PLUGIN_TOOL.description


@pytest.mark.parametrize("spec_name", ["analysis", "derivation"])
def test_the_input_schema_declares_the_shape_of_a_basis_element_and_nothing_stricter(spec_name: str) -> None:
    """AJC-005: both tools publish the same items; additionalProperties and maxItems stay the tool's to judge (03章)."""
    spec = adhoc_memory.START_MEMORY_PLUGIN_TOOL if spec_name == "analysis" else adhoc_derivation.START_ADHOC_DERIVATION_TOOL

    basis = spec.input_schema["properties"]["basis"]

    assert basis["items"] == {
        "type": "object",
        "properties": {"operation_id": {"type": "string"}, "row": {"type": "integer", "minimum": 0}},
        "required": ["operation_id", "row"],
    }
    assert "maxItems" not in basis


@pytest.mark.parametrize(
    "element",
    ["e0ef998a60634261ab78978fa026d72a:6", {"operation_id": "x"}, {"row": 0}, {"operation_id": "x", "row": -1}, {"operation_id": "x", "row": "0"}],
    ids=["string", "no-row", "no-operation-id", "negative-row", "row-as-text"],
)
def test_a_basis_element_the_schema_can_refuse_is_a_protocol_error(element: object) -> None:
    """AJC-005: the server's shared layer answers before the handler runs."""
    arguments = {"case_id": CASE_ID, "host_id": "h", "tool": "windows.memmap.Memmap", "basis": [element]}

    with pytest.raises(MCPError) as refused:
        check_input_schema(adhoc_memory.START_MEMORY_PLUGIN_TOOL, arguments)

    assert refused.value.error.code == INVALID_PARAMS
    assert "basis.0" in refused.value.error.message


def test_an_extra_key_passes_the_schema_and_is_refused_by_the_tool_with_an_example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AJC-005: what the schema does not express is the tool's E_ADHOC_PARAM_INVALID, and its message shows the right form."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    seen = _finished_analysis(context, case_dir)
    arguments = _arguments(basis=[{"operation_id": seen, "row": 0, "note": "x"}])
    check_input_schema(adhoc_memory.START_MEMORY_PLUGIN_TOOL, arguments)

    failure = _failure(lambda: _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, arguments))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert 'e.g. {"operation_id": "<operation_id of an ad-hoc analysis job>", "row": 6}' in failure.error_object.message


@pytest.mark.parametrize(("plugin", "args"), [("windows.vadyarascan.VadYaraScan", {"yara_string": "x"}), (PLUGIN, {"pid": 4})])
def test_every_page_of_a_result_carries_the_tools_notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin: str, args: dict[str, Any]) -> None:
    """TDN-012: the first page, a later one and one with no rows; a tool with nothing to add has no such key."""
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, _arguments(tool=plugin, args=args)).operation_id
    _finish(context, case_dir, operation_id, rows=[{"pid": n} for n in range(3)])
    call = {"case_id": CASE_ID, "operation_id": operation_id, "limit": 2}

    first = _result(context, call)
    later = _result(context, {**call, "cursor": first.page.next_cursor})
    empty_id = _start(context, _arguments(tool=plugin, args=args)).operation_id
    _finish(context, case_dir, empty_id, rows=[])
    nothing = _result(context, {**call, "operation_id": empty_id})

    tool = declaration(ANALYSIS, plugin)
    assert tool is not None
    assert nothing.items == []
    for page in (first, later, nothing):
        assert page.model_dump().get("result_notes") == tool.result_notes
        assert ("result_notes" in page.model_dump()) is (tool.result_notes is not None)
