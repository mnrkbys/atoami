# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``operation_accepted`` and ``operation_aborted``: the two records a status question about an operation starts from.

``get_operation_status`` derives everything from the operation's entries in ``operations_log.sqlite`` and the lock
(docs/mcp/07-tool-catalog.md「状態の導出」), and that derivation is only sound if two things hold on the writing
side, which is what these tests pin (docs/design/03-data-model.md 3.6節, 14.8 OPS-013 to OPS-022):

* an operation whose handle is handed back has an acceptance record that is *stored* -- if it cannot be, the
  operation is not started and no handle exists, because a handle whose record was lost reads as "no such operation";
* an operation that is accepted and then never starts is closed by an ``operation_aborted`` that names why, written
  *before* the reservation is released, so no interruption leaves a reservation-less operation without a terminal record.

Reading the state back is the MCP tool's job (a later slice); this is the evidence it will read.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from atoami.cli import background, main
from atoami.core import operation_log
from atoami.core.operation_log import EVENT_TYPES
from atoami.core.run_lock import read_lock_holder, reserve_run_lock
from atoami.core.store import load_case_status
from tests.subprocess_support import patch_subprocess

CASE_ID = "IR-ACC"
DOCS = Path(__file__).resolve().parents[1] / "docs" / "design"


def _case(tmp_path: Path) -> tuple[Path, Path]:
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    return cases_dir, cases_dir / CASE_ID


def _entries(case_dir: Path, *events: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(case_dir / "operations_log.sqlite")) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM operation_entries ORDER BY id").fetchall()
    return [dict(row) for row in rows if not events or row["event_type"] in events]


class _Process:
    """A spawned process the launcher can observe; ``exit_code`` ``None`` means still running."""

    pid = 4242

    def __init__(self, exit_code: int | None) -> None:
        self._exit_code = exit_code

    def poll(self) -> int | None:
        return self._exit_code


@pytest.fixture
def fast_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    """No waiting on a worker that was never really started."""
    monkeypatch.setattr(background, "_ADOPTION_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(background, "_EXIT_SETTLE_SECONDS", 0.0)


def _launch(cases_dir: Path, *extra: str, command: str = "run") -> int:
    return main([command, "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--background", *extra])


# --- the vocabulary -----------------------------------------------------------------------------------------------


def test_the_event_types_are_the_chapters_list() -> None:
    """09章「enum規約」 is the canonical list; the set in the code mirrors it exactly."""
    text = (DOCS / "09-result-store.md").read_text(encoding="utf-8")
    block = text.split("- `event_type`:", 1)[1].split("- `result_status`:", 1)[0]
    assert set(re.findall(r"`([a-z_]+)`", block)) == EVENT_TYPES


# --- accepted: a handle is only handed back once it can be asked about ---------------------------------------------


@pytest.mark.usefixtures("fast_launcher")
def test_a_background_launch_records_the_acceptance_before_the_worker_is_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, case_dir = _case(tmp_path)
    seen_at_spawn: list[list[dict[str, Any]]] = []

    def popen(*_args: object, **_kwargs: object) -> _Process:
        seen_at_spawn.append(_entries(case_dir, "operation_accepted"))
        return _Process(None)

    patch_subprocess(monkeypatch, background, "Popen", popen)
    assert _launch(cases_dir) == 0
    (before_spawn,) = seen_at_spawn
    (entry,) = before_spawn
    assert (entry["event_type"], entry["result_status"], entry["actor_origin"]) == ("operation_accepted", "success", "cli")
    assert (entry["host_id"], entry["artifact_id"]) == (None, None)  # the whole case
    assert entry["details"] == '{"operation":"run"}'
    holder = read_lock_holder(case_dir)
    assert (holder["state"], holder["operation_id"]) == ("reserved", entry["operation_id"])


@pytest.mark.parametrize(
    ("command", "extra", "scope"),
    [
        ("reanalyze", ["--host-id", "h1"], ("h1", None)),
        ("reanalyze", ["--host-id", "h1", "--artifact-id", "a1"], ("h1", "a1")),
        ("extract", ["--host-id", "h1", "--artifact-id", "a1"], ("h1", "a1")),
    ],
)
@pytest.mark.usefixtures("fast_launcher")
def test_the_accepted_scope_and_operation_name_are_the_ones_requested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, extra: list[str], scope: tuple
) -> None:
    cases_dir, case_dir = _case(tmp_path)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_a, **_k: _Process(None))
    assert _launch(cases_dir, *extra, command=command) == 0
    (entry,) = _entries(case_dir, "operation_accepted")
    assert (entry["host_id"], entry["artifact_id"]) == scope
    assert entry["details"] == f'{{"operation":"{command}"}}'


def test_an_acceptance_that_cannot_be_stored_starts_nothing_and_returns_no_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """OPS-013: the handle's whole promise rests on this record, so it is the one write that is not best-effort."""
    cases_dir, case_dir = _case(tmp_path)
    (case_dir / "operations_log.sqlite").unlink()
    (case_dir / "operations_log.sqlite").mkdir()  # a directory where the database belongs: every append fails
    spawned: list[object] = []
    patch_subprocess(monkeypatch, background, "Popen", lambda *a, **_k: spawned.append(a) or _Process(None))

    assert _launch(cases_dir) == 1
    captured = capsys.readouterr()
    assert "E_OPERATION_NOT_ACCEPTED" in captured.err
    assert "operation_id=" not in captured.out + captured.err
    assert "started" not in captured.out
    assert spawned == []
    assert read_lock_holder(case_dir) is None  # nothing was accepted, so the case is not left reserved


def test_a_foreground_command_records_acceptance_best_effort_and_carries_on(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A foreground command hands back no handle first, so the strict rule does not reach it (3.6節)."""
    cases_dir, case_dir = _case(tmp_path)
    (case_dir / "operations_log.sqlite").unlink()
    (case_dir / "operations_log.sqlite").mkdir()
    # The command fails for its own reason after the acceptance step, which is what shows it got that far.
    rc = main(["reanalyze", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "nope"])
    assert rc == 1
    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err
    warnings = load_case_status(case_dir, CASE_ID).warnings
    assert any(warning.startswith("W_OPERATION_LOG_WRITE_FAILED") for warning in warnings)
    assert read_lock_holder(case_dir) is None


def test_a_foreground_command_records_the_acceptance_too(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)
    assert main(["reanalyze", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "nope"]) == 1
    (accepted,) = _entries(case_dir, "operation_accepted")
    assert (accepted["host_id"], accepted["details"]) == ("nope", '{"operation":"reanalyze"}')


# --- aborted: an accepted operation that never starts says why before it lets go ------------------------------------


def _aborted(case_dir: Path) -> dict[str, Any]:
    (entry,) = _entries(case_dir, "operation_aborted")
    return entry


def _order_check(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Record, at the moment of each release, whether the ``operation_aborted`` entry is already in the log."""
    observed: list[bool] = []
    real = background.release_reservation

    def release(*, case_dir: Path, operation_id: str) -> bool:
        observed.append(bool(_entries(case_dir, "operation_aborted")))
        return real(case_dir=case_dir, operation_id=operation_id)

    monkeypatch.setattr(background, "release_reservation", release)
    return observed


def test_a_worker_that_cannot_be_spawned_is_aborted_with_that_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OPS-017."""
    cases_dir, case_dir = _case(tmp_path)
    observed = _order_check(monkeypatch)

    def no_exec(*_: object, **__: object) -> None:
        msg = "cannot start the worker"
        raise OSError(msg)

    patch_subprocess(monkeypatch, background, "Popen", no_exec)
    with pytest.raises(OSError, match="cannot start"):
        _launch(cases_dir)

    entry = _aborted(case_dir)
    assert (entry["result_status"], entry["error_code"], entry["retryable"]) == ("failed", "E_OPERATION_WORKER_SPAWN_FAILED", 0)
    assert "cannot start the worker" in entry["message"]
    assert entry["operation_id"] == _entries(case_dir, "operation_accepted")[0]["operation_id"]
    assert observed == [True], "the record has to exist before the reservation is released"
    assert read_lock_holder(case_dir) is None


def test_a_log_directory_that_cannot_be_created_counts_as_a_spawn_failure(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)
    (case_dir / ".operations").write_text("not a directory", encoding="utf-8")
    with pytest.raises(OSError):  # noqa: PT011 -- the filesystem's own error is what propagates
        _launch(cases_dir)
    assert _aborted(case_dir)["error_code"] == "E_OPERATION_WORKER_SPAWN_FAILED"
    assert read_lock_holder(case_dir) is None


def test_a_worker_that_fails_before_taking_the_lock_aborts_with_its_own_error_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OPS-018."""
    cases_dir, case_dir = _case(tmp_path)
    reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="reanalyze", operation_id="op-w", actor_username="tester")
    observed = _order_check(monkeypatch)
    # the cli package's own release goes through background.abort_reservation, which is the one patched above
    rc = main(
        ["reanalyze", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "nope", "--_background-worker", "--_operation-id", "op-w"]
    )
    assert rc == 1
    entry = _aborted(case_dir)
    assert (entry["operation_id"], entry["error_code"], entry["result_status"]) == ("op-w", "E_INPUT_NOT_FOUND", "failed")
    assert "host_id not found: nope" in entry["message"]
    assert observed == [True]
    assert read_lock_holder(case_dir) is None


def test_a_worker_that_dies_of_an_unclassified_exception_is_aborted_as_internal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import atoami.cli as cli_module  # noqa: PLC0415

    cases_dir, case_dir = _case(tmp_path)
    reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="op-w", actor_username="tester")

    def explode(_args: object) -> int:
        msg = "disk went away"
        raise PermissionError(msg)

    monkeypatch.setattr(cli_module, "run_case", explode)
    with pytest.raises(PermissionError):
        main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--_background-worker", "--_operation-id", "op-w"])
    entry = _aborted(case_dir)
    assert (entry["error_code"], entry["operation_id"]) == ("E_INTERNAL", "op-w")
    assert read_lock_holder(case_dir) is None


@pytest.mark.usefixtures("fast_launcher")
def test_a_process_that_exits_without_adopting_has_its_reservation_reclaimed_with_that_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OPS-019."""
    cases_dir, case_dir = _case(tmp_path)
    observed = _order_check(monkeypatch)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_a, **_k: _Process(1))
    assert _launch(cases_dir) == 0
    assert _aborted(case_dir)["error_code"] == "E_OPERATION_WORKER_EXITED_BEFORE_START"
    assert observed == [True]
    assert read_lock_holder(case_dir) is None


@pytest.mark.usefixtures("fast_launcher")
def test_a_slow_worker_is_not_aborted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A deadline passing with the process alive is a slow start: the reservation stays the worker's, and nothing is closed."""
    cases_dir, case_dir = _case(tmp_path)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_a, **_k: _Process(None))
    assert _launch(cases_dir) == 0
    assert _entries(case_dir, "operation_aborted") == []
    assert read_lock_holder(case_dir)["state"] == "reserved"


def test_a_reservation_that_is_not_this_operations_is_neither_recorded_nor_released(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)
    reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="op-other", actor_username="u")
    assert not background.abort_reservation(
        case_dir=case_dir, case_id=CASE_ID, operation_id="op-mine", actor_username="u", error_code="E_INTERNAL", message="x"
    )
    assert _entries(case_dir, "operation_aborted") == []
    assert read_lock_holder(case_dir)["operation_id"] == "op-other"
    # and one that is already running (adopted) is no reservation at all
    from atoami.core.run_lock import adopt_reserved_run_lock  # noqa: PLC0415

    adopt_reserved_run_lock(case_dir=case_dir, operation_id="op-other")
    assert not background.abort_reservation(
        case_dir=case_dir, case_id=CASE_ID, operation_id="op-other", actor_username="u", error_code="E_INTERNAL", message="x"
    )
    assert read_lock_holder(case_dir)["state"] == "running"


def test_an_abort_that_cannot_be_written_still_releases_the_case_and_leaves_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OPS-022: the abort is best-effort. What it must not do is keep the case reserved for a worker that is not coming."""
    cases_dir, case_dir = _case(tmp_path)
    real = operation_log.append_operation_entry

    def failing_for_aborted(**kwargs: Any) -> str | None:  # noqa: ANN401 -- forwards append_operation_entry's own signature
        if kwargs["event_type"] == "operation_aborted":
            return "W_OPERATION_LOG_WRITE_FAILED: simulated"
        return real(**kwargs)

    monkeypatch.setattr(operation_log, "append_operation_entry", failing_for_aborted)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_a, **_k: (_ for _ in ()).throw(OSError("no exec")))
    with pytest.raises(OSError, match="no exec"):
        _launch(cases_dir)
    assert _entries(case_dir, "operation_aborted") == []
    assert read_lock_holder(case_dir) is None
    assert any(warning.startswith("W_OPERATION_LOG_WRITE_FAILED") for warning in load_case_status(case_dir, CASE_ID).warnings)


# --- review round 1 -----------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_foreground_runs_lost_acceptance_record_survives_the_run_as_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scheduler clears the previous run's case warnings when it starts; one about *this* run must not go with them."""
    from tests.test_run_scope import CASE_ID as SCOPE_CASE_ID  # noqa: PLC0415
    from tests.test_run_scope import _World  # noqa: PLC0415

    world = _World(tmp_path, monkeypatch)
    real = operation_log.append_operation_entry

    def failing_for_accepted(**kwargs: Any) -> str | None:  # noqa: ANN401 -- forwards append_operation_entry's own signature
        if kwargs["event_type"] == "operation_accepted":
            return "W_OPERATION_LOG_WRITE_FAILED: simulated"
        return real(**kwargs)

    monkeypatch.setattr(operation_log, "append_operation_entry", failing_for_accepted)
    assert world.run("--host-id", "host-2") == 0
    warnings = load_case_status(world.case_dir, SCOPE_CASE_ID).warnings
    assert any(warning.startswith("W_OPERATION_LOG_WRITE_FAILED") for warning in warnings)
    assert world.log("operation_accepted") == []

    # and a later run that records its acceptance normally does not inherit the warning
    monkeypatch.setattr(operation_log, "append_operation_entry", real)
    assert world.run("--host-id", "host-2") == 0
    assert load_case_status(world.case_dir, SCOPE_CASE_ID).warnings == []


def test_a_reservation_is_released_even_when_the_abort_trace_cannot_be_kept(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The log is unwritable and status.json is corrupt: aggregating the failure raises, and the case must still be handed back."""
    cases_dir, case_dir = _case(tmp_path)
    (case_dir / "operations_log.sqlite").unlink()
    (case_dir / "operations_log.sqlite").mkdir()
    (case_dir / "status.json").write_text("{not json", encoding="utf-8")
    reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="reanalyze", operation_id="op-w", actor_username="tester")

    rc = main(
        ["reanalyze", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "nope", "--_background-worker", "--_operation-id", "op-w"]
    )

    assert rc == 1
    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err, "the original failure is the one reported"
    assert read_lock_holder(case_dir) is None


def test_a_foreground_acceptance_whose_aggregation_fails_does_not_fail_the_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, case_dir = _case(tmp_path)
    (case_dir / "operations_log.sqlite").unlink()
    (case_dir / "operations_log.sqlite").mkdir()
    (case_dir / "status.json").write_text("{not json", encoding="utf-8")
    rc = main(["reanalyze", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "nope"])
    assert rc == 1
    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err
    assert read_lock_holder(case_dir) is None
