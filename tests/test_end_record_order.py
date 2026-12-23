# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""An operation records how it ended before it releases the case lock.

``get_operation_status`` reads the lock and then the log, and that is only sound if a lock seen gone has its end
record already in the log (docs/design/07-job-scheduler.md「バックグラウンド実行」, docs/design/09-result-store.md「enum規約」,
14.8 OPS-025 and OPS-027). Each test watches the lock at the moment the end entry is appended.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import extract_command, main
from atoami.core import operation_log
from atoami.core.operation_control import request_cancel
from atoami.core.run_lock import read_lock_holder
from tests.synthetic_image import build_disk_image
from tests.test_extract_command import CASE_ID as EXTRACT_CASE
from tests.test_extract_command import _extract_argv, _prepare_case
from tests.test_run_scope import _World

# These tests fake a runner in the test process, which a task's own child process would not see (CA-003 F-0068).
pytestmark = pytest.mark.usefixtures("task_workers_run_in_this_process")

if TYPE_CHECKING:
    from pathlib import Path

END_EVENTS = {"case_run_complete", "artifact_extract"}


def _watch_the_lock(monkeypatch: pytest.MonkeyPatch, case_dir: Path, *, lose_the_record: bool = False) -> list[tuple[str, str, bool]]:
    """Record ``(event, result_status, lock_is_held)`` for every end entry as it is appended.

    ``lose_the_record`` makes each end append report a write failure *and* makes adding that warning to the case
    status fail too -- the case where every part of recording the end is unavailable.
    """
    seen: list[tuple[str, str, bool]] = []
    real = operation_log.append_operation_entry

    def watching(**kwargs: Any) -> str | None:  # noqa: ANN401 -- forwards append_operation_entry's own signature
        if kwargs["event_type"] in END_EVENTS:
            seen.append((kwargs["event_type"], kwargs["result_status"], read_lock_holder(case_dir) is not None))
            if lose_the_record:
                return "W_OPERATION_LOG_WRITE_FAILED: simulated"
        return real(**kwargs)

    if lose_the_record:

        def status_unusable(**_kwargs: object) -> None:
            msg = "E_STORE_STATUS_CORRUPT: simulated"
            raise RuntimeError(msg)

        monkeypatch.setattr(operation_log, "append_case_warnings", status_unusable)

    monkeypatch.setattr(operation_log, "append_operation_entry", watching)
    monkeypatch.setattr(extract_command, "append_operation_entry", watching)
    return seen


def test_a_run_records_its_success_while_it_still_holds_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _World(tmp_path, monkeypatch)
    seen = _watch_the_lock(monkeypatch, world.case_dir)
    assert world.run() == 0
    assert seen == [("case_run_complete", "success", True)]
    assert read_lock_holder(world.case_dir) is None


def test_a_run_records_its_failure_while_it_still_holds_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _World(tmp_path, monkeypatch)
    seen = _watch_the_lock(monkeypatch, world.case_dir)
    assert main(["create-case", "--case-id", "IR-EMPTY", "--cases-dir", str(world.cases_dir)]) == 0
    seen.clear()
    empty_seen = _watch_the_lock(monkeypatch, world.cases_dir / "IR-EMPTY")
    assert main(["run", "--case-id", "IR-EMPTY", "--cases-dir", str(world.cases_dir), *world.options]) == 1  # no analyzable artifact
    assert empty_seen == [("case_run_complete", "failed", True)]
    assert read_lock_holder(world.cases_dir / "IR-EMPTY") is None


def test_a_run_records_its_cancellation_while_it_still_holds_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.runners.evtx import hayabusa  # noqa: PLC0415

    world = _World(tmp_path, monkeypatch)
    seen = _watch_the_lock(monkeypatch, world.case_dir)
    run_one = hayabusa.run_hayabusa_on_evtx_dir
    asked: list[bool] = []

    def cancel_during_the_first_task(**kwargs: object) -> None:
        if not asked:
            asked.append(True)
            holder = read_lock_holder(world.case_dir)
            assert holder is not None
            request_cancel(case_dir=world.case_dir, operation_id=holder["operation_id"], actor_username="alice")
        run_one(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(hayabusa, "run_hayabusa_on_evtx_dir", cancel_during_the_first_task)
    assert world.run() == 0
    assert seen == [("case_run_complete", "failed", True)]


def test_an_end_record_that_cannot_be_written_does_not_keep_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _World(tmp_path, monkeypatch)
    real = operation_log.append_operation_entry

    def failing_for_the_end(**kwargs: Any) -> str | None:  # noqa: ANN401 -- forwards append_operation_entry's own signature
        return "W_OPERATION_LOG_WRITE_FAILED: simulated" if kwargs["event_type"] == "case_run_complete" else real(**kwargs)

    monkeypatch.setattr(operation_log, "append_operation_entry", failing_for_the_end)
    assert world.run() == 0
    assert read_lock_holder(world.case_dir) is None
    assert world.log("case_run_complete") == []


def test_an_extract_records_its_success_and_its_failure_while_it_still_holds_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    case_dir = cases_dir / EXTRACT_CASE
    seen = _watch_the_lock(monkeypatch, case_dir)
    assert main(_extract_argv(cases_dir)) == 0
    assert seen == [("artifact_extract", "success", True)]

    seen.clear()
    assert main(_extract_argv(cases_dir, "--profile", "no-such-profile")) == 1
    assert seen == [("artifact_extract", "failed", True)]
    assert read_lock_holder(case_dir) is None


def test_an_extract_end_record_that_cannot_be_written_does_not_keep_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    real = operation_log.append_operation_entry

    def failing_for_the_end(**kwargs: Any) -> str | None:  # noqa: ANN401 -- forwards append_operation_entry's own signature
        return "W_OPERATION_LOG_WRITE_FAILED: simulated" if kwargs["event_type"] == "artifact_extract" else real(**kwargs)

    monkeypatch.setattr(operation_log, "append_operation_entry", failing_for_the_end)
    main(_extract_argv(cases_dir, "--profile", "no-such-profile"))
    assert read_lock_holder(cases_dir / EXTRACT_CASE) is None


# --- a record that cannot be kept never changes the outcome it describes ------------------------------------------------


def test_a_run_whose_end_cannot_be_recorded_keeps_its_outcome_and_tries_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _World(tmp_path, monkeypatch)
    seen = _watch_the_lock(monkeypatch, world.case_dir, lose_the_record=True)
    assert world.run() == 0
    assert seen == [("case_run_complete", "success", True)]
    assert read_lock_holder(world.case_dir) is None


def test_a_failed_run_whose_end_cannot_be_recorded_keeps_its_error_and_tries_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = _World(tmp_path, monkeypatch)
    assert main(["create-case", "--case-id", "IR-EMPTY", "--cases-dir", str(world.cases_dir)]) == 0
    empty = world.cases_dir / "IR-EMPTY"
    seen = _watch_the_lock(monkeypatch, empty, lose_the_record=True)
    assert main(["run", "--case-id", "IR-EMPTY", "--cases-dir", str(world.cases_dir), *world.options]) == 1
    assert seen == [("case_run_complete", "failed", True)]
    assert "E_NO_SUPPORTED_ARTIFACT" in capsys.readouterr().err
    assert read_lock_holder(empty) is None


def test_a_canceled_run_whose_end_cannot_be_recorded_keeps_its_outcome_and_tries_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.runners.evtx import hayabusa  # noqa: PLC0415

    world = _World(tmp_path, monkeypatch)
    seen = _watch_the_lock(monkeypatch, world.case_dir, lose_the_record=True)
    run_one = hayabusa.run_hayabusa_on_evtx_dir
    asked: list[bool] = []

    def cancel_during_the_first_task(**kwargs: object) -> None:
        if not asked:
            asked.append(True)
            request_cancel(case_dir=world.case_dir, operation_id=read_lock_holder(world.case_dir)["operation_id"], actor_username="alice")
        run_one(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(hayabusa, "run_hayabusa_on_evtx_dir", cancel_during_the_first_task)
    assert world.run() == 0
    assert seen == [("case_run_complete", "failed", True)]
    assert read_lock_holder(world.case_dir) is None


def test_a_failed_extract_whose_end_cannot_be_recorded_keeps_its_error_and_tries_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    case_dir = cases_dir / EXTRACT_CASE
    seen = _watch_the_lock(monkeypatch, case_dir, lose_the_record=True)
    assert main(_extract_argv(cases_dir, "--profile", "no-such-profile")) == 1
    assert seen == [("artifact_extract", "failed", True)]
    err = capsys.readouterr().err
    assert "no-such-profile" in err
    assert "E_STORE_STATUS_CORRUPT" not in err
    assert read_lock_holder(case_dir) is None


def test_a_worker_that_cannot_take_the_lock_records_that_failure_and_leaves_the_holder_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing ran, so the only place the failure can be recorded is after the failed acquisition."""
    from atoami.core.run_lock import reserve_run_lock  # noqa: PLC0415

    world = _World(tmp_path, monkeypatch)
    reserve_run_lock(case_dir=world.case_dir, case_id="IR-RS", operation="run", operation_id="01JBROTHER", actor_username="bob")
    argv = ["run", "--case-id", "IR-RS", "--cases-dir", str(world.cases_dir), *world.options, "--_background-worker", "--_operation-id", "01JBRMINE"]
    assert main(argv) == 1
    ends = [(row["operation_id"], row["result_status"], row["error_code"]) for row in world.log("case_run_complete")]
    assert ends == [("01JBRMINE", "failed", "E_STATE_CONFLICT_RUNNING")]
    assert read_lock_holder(world.case_dir)["operation_id"] == "01JBROTHER"
