# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``run`` publishes the hosts it may still write, and gives each one back when it is done (ADR-0024).

A reader that takes no lock refuses a read only while its stores intersect the lock's ``write_hosts``. The
scheduler is the one writer that has to *narrow* that scope as it works, and the rules are exact: the scope
holds the hosts that will actually run (not the ones whose tasks are all skipped), it is in place before the
first task is dispatched, and a host leaves it only after the parent has applied that host's last task -- a
failed or canceled one included. These tests drive a real ``run_case_schedule`` over three hosts and read the
lock from inside each task, and read the case through the MCP tool while the run is in progress (14.8 PAGE-032,
PAGE-034).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from atoami.core import scheduler
from atoami.core.case import CaseManifest, canonicalize_case_request, save_case_manifest
from atoami.core.resolver import ResolvedRunTask
from atoami.core.run_lock import read_lock_holder, reserve_run_lock
from atoami.core.scheduler import WriteScope
from atoami.vocabulary import ArtifactType
from tests.hayabusa_support import write_verbose
from tests.mcp_harness import make_context
from tests.test_scheduler import (
    HAYABUSA_ONE_RECORD,
    HAYABUSA_RUNNER,
    HAYABUSA_TOOL_PATHS,
    run_case_schedule,
)

HOSTS = ("a", "b", "c")


def _manifest(tmp_path: Path, case_id: str = "IR-1") -> CaseManifest:
    hosts = []
    for host in HOSTS:
        evtx_dir = tmp_path / f"{host}-evtx"
        evtx_dir.mkdir(parents=True)
        hosts.append({"host_id": host, "os": "windows", "artifacts": [{"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)}]})
    return canonicalize_case_request(
        {"schema_version": "1.0", "case_id": case_id, "name": case_id, "hosts": hosts}, creation_operation_id="op-create"
    )


def _case(tmp_path: Path) -> tuple[Path, CaseManifest]:
    case_dir = tmp_path / "cases" / "IR-1"
    case_dir.mkdir(parents=True)
    manifest = _manifest(tmp_path)
    save_case_manifest(manifest, case_dir / "case.yaml")
    return case_dir, manifest


def _host_of(evtx_dir: Path) -> str:
    return evtx_dir.name.removesuffix("-evtx")


def _run(case_dir: Path, manifest: CaseManifest, **kwargs: object) -> None:
    run_case_schedule(
        case_id="IR-1", case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, **kwargs
    )


@pytest.fixture
def observed(monkeypatch: pytest.MonkeyPatch) -> dict[str, list]:
    """Stub Hayabusa so each task records the scope the lock shows while it runs, and every scope the scheduler publishes."""
    seen: dict[str, list] = {"during": [], "published": []}
    case_dir_holder: dict[str, Path] = {}

    def fake_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = hayabusa_path
        holder = read_lock_holder(case_dir_holder["dir"])
        seen["during"].append((_host_of(evtx_dir), holder.get("write_hosts") if holder else "no lock"))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    real_rewrite = scheduler.rewrite_write_hosts

    def recording_rewrite(*, case_dir: Path, operation_id: str, write_hosts: list[str]) -> bool:
        case_dir_holder["dir"] = case_dir
        seen["published"].append(list(write_hosts))
        return real_rewrite(case_dir=case_dir, operation_id=operation_id, write_hosts=write_hosts)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", fake_run)
    monkeypatch.setattr(scheduler, "rewrite_write_hosts", recording_rewrite)
    return seen


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_each_host_leaves_the_scope_when_its_last_task_is_done(tmp_path: Path, observed: dict[str, list]) -> None:
    case_dir, manifest = _case(tmp_path)
    _run(case_dir, manifest)
    # While a's task runs the scope is all three; while b's runs, a has already left; and so on.
    assert observed["during"] == [("a", ["a", "b", "c"]), ("b", ["b", "c"]), ("c", ["c"])]
    assert observed["published"] == [["a", "b", "c"], ["b", "c"], ["c"], []]
    assert not (case_dir / "run.lock").exists()


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_host_whose_tasks_are_all_skipped_is_never_in_the_scope(tmp_path: Path, observed: dict[str, list]) -> None:
    case_dir, manifest = _case(tmp_path)
    _run(case_dir, manifest)
    observed["during"].clear()
    observed["published"].clear()
    # b is completed and intact; a and c lose their results and have to run again.
    for host in ("a", "c"):
        (case_dir / host / "evtx-001" / "event_timeline" / "_meta.json").unlink()
    _run(case_dir, manifest)
    assert observed["during"] == [("a", ["a", "c"]), ("c", ["c"])]
    assert observed["published"] == [["a", "c"], ["c"], []]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_run_that_skips_everything_publishes_an_empty_scope_not_the_whole_case(tmp_path: Path, observed: dict[str, list]) -> None:
    case_dir, manifest = _case(tmp_path)
    _run(case_dir, manifest)
    observed["published"].clear()
    _run(case_dir, manifest)
    assert observed["published"] == [[]]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_failed_host_leaves_the_scope_like_any_other(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, observed: dict[str, list]) -> None:
    real = observed
    case_dir, manifest = _case(tmp_path)
    original = scheduler._run_runnable_task_worker

    def failing_b(request: scheduler.WorkerRunRequest) -> scheduler.WorkerRunResult:
        if request.task.host_id == "b":
            return scheduler.WorkerRunResult(task=request.task, status="failed", error_code="E_TOOL_EXEC_FAILED", error="boom", retryable=True)
        return original(request)

    monkeypatch.setattr(scheduler, "_run_runnable_task_worker", failing_b)
    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        _run(case_dir, manifest)
    assert real["during"] == [("a", ["a", "b", "c"]), ("c", ["c"])]
    assert real["published"] == [["a", "b", "c"], ["b", "c"], ["c"], []]


# --- reads while the run is in progress (PAGE-032, PAGE-034) -------------------------------------------------------


def _mcp_query(cases_dir: Path, **arguments: object):
    from atoami.mcp.errors import ToolFailure  # noqa: PLC0415
    from atoami.mcp.query_records import query_records  # noqa: PLC0415

    context = make_context(cases_dir)
    request = {"case_id": "IR-1", "capability": "event_timeline", "source": "all", **arguments}
    try:
        return query_records(context, request)
    except ToolFailure as failure:
        return failure.error_object


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_finished_host_can_be_read_while_the_others_are_still_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PAGE-032: once a's last task is applied, ``host_id=a`` is served with a cursor and the rest are refused naming b and c."""
    case_dir, manifest = _case(tmp_path)
    cases_dir = case_dir.parent
    results: dict[str, object] = {}

    def fake_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = hayabusa_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")
        if _host_of(evtx_dir) == "b":  # a is finished, b is running, c has not started
            results["a"] = _mcp_query(cases_dir, host_id="a", limit=1)
            results["b"] = _mcp_query(cases_dir, host_id="b")
            results["c"] = _mcp_query(cases_dir, host_id="c")
            results["all"] = _mcp_query(cases_dir)

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", fake_run)
    _run(case_dir, manifest)

    served = results["a"]
    assert [item["_host_id"] for item in served.items] == ["a"]
    for host in ("b", "c", "all"):
        refused = results[host]
        assert refused.error_code == "E_QUERY_STORE_BUSY", host
        assert refused.details["write_hosts"] == ["b", "c"], host


def test_a_read_between_the_reservation_and_the_skip_decision_is_refused_for_the_whole_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PAGE-034: until the run knows what it will write, it says nothing, and nothing is the whole case."""
    case_dir, manifest = _case(tmp_path)
    cases_dir = case_dir.parent
    seen: list[object] = []
    original = scheduler._apply_skip_decision

    def spying(settings: scheduler.RunSettings, task: ResolvedRunTask) -> bool:
        seen.append((_mcp_query(cases_dir, host_id=task.host_id), read_lock_holder(case_dir).get("write_hosts", "missing")))
        return original(settings, task)

    monkeypatch.setattr(scheduler, "_apply_skip_decision", spying)
    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", lambda **_: None)
    with pytest.raises(RuntimeError):  # the stub writes nothing, so the tasks fail; the window is what is under test
        _run(case_dir, manifest)
    assert seen
    for refusal, published in seen:
        assert refusal.error_code == "E_QUERY_STORE_BUSY"
        assert refusal.details["write_hosts"] is None
        assert published == "missing"


def test_a_reservation_alone_is_refused_for_the_whole_case(tmp_path: Path) -> None:
    case_dir, _ = _case(tmp_path)
    reserve_run_lock(case_dir=case_dir, case_id="IR-1", operation="run", operation_id="op-1", actor_username="u")
    refusal = _mcp_query(case_dir.parent, host_id="a")
    assert refusal.error_code == "E_QUERY_STORE_BUSY"
    assert refusal.details["write_hosts"] is None


# --- WriteScope itself -------------------------------------------------------------------------------------------------


def _tasks(*hosts: str) -> list[ResolvedRunTask]:
    return [
        ResolvedRunTask(
            host_id=host,
            artifact_id="x",
            artifact_type=ArtifactType.EVTX_DIR,
            artifact_path=Path("x"),
            capability="event_timeline",
            runner_name=HAYABUSA_RUNNER,
            host_os="windows",
        )
        for host in hosts
    ]


def test_a_host_leaves_only_when_its_last_task_is_counted_whatever_order_they_finish_in(tmp_path: Path) -> None:
    from atoami.core.run_lock import case_run_lock  # noqa: PLC0415

    with case_run_lock(case_dir=tmp_path, case_id="IR-1", operation="run", operation_id="op-1", actor_username="u"):
        scope = WriteScope(case_dir=tmp_path, operation_id="op-1", tasks=_tasks("a", "b", "a", "c", "b"))
        scope.publish()
        assert read_lock_holder(tmp_path)["write_hosts"] == ["a", "b", "c"]
        scope.task_finished("b")
        scope.task_finished("a")
        assert read_lock_holder(tmp_path)["write_hosts"] == ["a", "b", "c"]  # no host has run out of tasks yet
        scope.task_finished("a")
        assert read_lock_holder(tmp_path)["write_hosts"] == ["b", "c"]
        scope.task_finished("c")
        assert read_lock_holder(tmp_path)["write_hosts"] == ["b"]
        scope.task_finished("b")
        assert read_lock_holder(tmp_path)["write_hosts"] == []
