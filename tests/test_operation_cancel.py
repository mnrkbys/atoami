# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A run that was asked to stop is recorded as canceled, not as completed.

``run_case_schedule`` returns normally when a cancellation ended the run (the CLI's ``cancel`` is a success), so the
terminal record is the only place the outcome can be told apart. These tests cancel a real scheduler mid-run, in the
shape an MCP-started worker has, and read the result back through ``get_operation_status``
(docs/design/09-result-store.md「enum規約」, 14.8 OPS-005 and OPS-011).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from atoami.cli import main
from atoami.core import operation_log
from atoami.core.operation_control import request_cancel
from atoami.core.run_lock import read_lock_holder, reserve_run_lock
from atoami.core.store import load_case_status
from tests.mcp_harness import make_context, ok
from tests.test_run_scope import CASE_ID, _World

if TYPE_CHECKING:
    from pathlib import Path

OP = "01JBRCANCEL"


@pytest.mark.parametrize("command", ["run", "reanalyze"])
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_canceled_worker_ends_its_operation_as_canceled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    world = _World(tmp_path, monkeypatch)
    assert (
        operation_log.append_operation_accepted(
            case_dir=world.case_dir, case_id=CASE_ID, operation=command, operation_id=OP, actor_username="alice", actor_origin="mcp_stdio"
        )
        is None
    )
    reserve_run_lock(case_dir=world.case_dir, case_id=CASE_ID, operation=command, operation_id=OP, actor_username="alice")

    from atoami.runners.evtx import hayabusa  # noqa: PLC0415

    run_one = hayabusa.run_hayabusa_on_evtx_dir
    calls: list[int] = []

    def cancel_during_the_first_task(**kwargs: object) -> None:
        calls.append(1)
        if len(calls) == 1:
            request_cancel(case_dir=world.case_dir, operation_id=OP, actor_username="alice")
        run_one(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(hayabusa, "run_hayabusa_on_evtx_dir", cancel_during_the_first_task)
    argv = [
        command, "--case-id", CASE_ID, "--cases-dir", str(world.cases_dir), *world.options,
        "--_background-worker", "--_operation-id", OP, "--_actor-origin", "mcp_stdio",
    ]  # fmt: skip
    assert main(argv) == 0  # the CLI's own exit status for a canceled run is unchanged

    counts = load_case_status(world.case_dir, CASE_ID).status_counts
    assert counts["canceled"] >= 1
    end = world.log("case_run_complete")[-1]
    assert (end["result_status"], end["error_code"], end["actor_origin"]) == ("failed", "E_CANCELED_BY_USER", "mcp_stdio")
    status = ok(make_context(world.cases_dir), "get_operation_status", {"case_id": CASE_ID, "operation_ids": [OP], "wait_seconds": 0})["operations"][
        0
    ]
    assert (status["state"], status["error_code"]) == ("canceled", None)
    assert read_lock_holder(world.case_dir) is None


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_run_that_was_not_canceled_still_completes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _World(tmp_path, monkeypatch)
    assert world.run() == 0
    end = world.log("case_run_complete")[-1]
    assert (end["result_status"], end["error_code"]) == ("success", None)
