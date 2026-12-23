# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``run --host-id`` / ``--artifact-id`` (docs/design/11-entrypoints.md 11.1節).

``run`` narrows to one host or one artifact exactly as ``reanalyze`` does, and keeps what makes it a ``run``: the
differential decision (a completed runner is skipped unless ``--force``). The scope has to hold in every place it
can leak: which tasks execute, which hosts the lock publishes, what the status of the hosts left out looks like,
what the background worker is told, and what the operation log records.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from textwrap import dedent

import pytest

from atoami.cli import background, main
from atoami.core.run_lock import read_lock_holder
from atoami.core.store import load_case_status
from tests.hayabusa_support import write_verbose
from tests.subprocess_support import patch_subprocess

CASE_ID = "IR-RS"
CONFIG = dedent(
    """
    capabilities:
      event_timeline:
        artifact_types: [evtx_dir]
        runners:
          - class: atoami.runners.evtx.hayabusa.HayabusaRunner
            os: [windows]
            enabled: true
    """
).strip()


class _World:
    """A case with host-1 (two artifacts) and host-2 (one), and a stubbed Hayabusa that records what it was asked to run."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.cases_dir = tmp_path / "cases"
        self.case_dir = self.cases_dir / CASE_ID
        self.ran: list[str] = []
        self.lock_scopes: list[object] = []
        config = tmp_path / "config.yaml"
        config.write_text(CONFIG + "\n", encoding="utf-8")
        tools = tmp_path / "tools.yaml"
        tools.write_text("tools:\n  hayabusa: C:/Tools/Hayabusa/hayabusa.exe\n", encoding="utf-8")
        self.options = ["--config", str(config), "--tools-config", str(tools), "--no-export-normalized-json", "--max-workers", "1"]
        assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(self.cases_dir)]) == 0
        for host, artifacts in (("host-1", ("evtx-001", "evtx-002")), ("host-2", ("evtx-001",))):
            assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(self.cases_dir), "--host-id", host, "--os", "windows"]) == 0
            for artifact in artifacts:
                evtx = tmp_path / f"{host}-{artifact}"
                evtx.mkdir()
                add = ["add-artifact", "--case-id", CASE_ID, "--cases-dir", str(self.cases_dir), "--host-id", host]
                assert main([*add, "--type", "evtx_dir", "--path", str(evtx), "--artifact-id", artifact]) == 0

        def fake_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
            _ = hayabusa_path
            holder = read_lock_holder(self.case_dir)
            self.lock_scopes.append(holder.get("write_hosts") if holder else None)
            self.ran.append(evtx_dir.name.removeprefix("host-").replace("-evtx-", "/evtx-"))
            output_path.parent.mkdir(parents=True, exist_ok=True)
            write_verbose(output_path, evtx_dir, '{"Timestamp":"2026-03-31T23:13:04.893666Z"}\n', encoding="utf-8")

        monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", fake_run)

    def run(self, *extra: str, command: str = "run") -> int:
        return main([command, "--case-id", CASE_ID, "--cases-dir", str(self.cases_dir), *self.options, *extra])

    def take_ran(self) -> list[str]:
        ran, self.ran = sorted(self.ran), []
        return ran

    def log(self, *events: str) -> list[sqlite3.Row]:
        with closing(sqlite3.connect(self.case_dir / "operations_log.sqlite")) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM operation_entries ORDER BY id").fetchall()
        return [row for row in rows if row["event_type"] in events]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(tmp_path, monkeypatch)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_without_a_scope_run_covers_every_host(world: _World) -> None:
    assert world.run() == 0
    assert world.take_ran() == ["1/evtx-001", "1/evtx-002", "2/evtx-001"]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_host_scope_runs_only_that_hosts_tasks(world: _World) -> None:
    assert world.run("--host-id", "host-1") == 0
    assert world.take_ran() == ["1/evtx-001", "1/evtx-002"]
    status = load_case_status(world.case_dir, CASE_ID)
    assert "host-1" in status.results
    assert "host-2" not in status.results


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_an_artifact_scope_runs_only_that_artifact(world: _World) -> None:
    assert world.run("--host-id", "host-1", "--artifact-id", "evtx-002") == 0
    assert world.take_ran() == ["1/evtx-002"]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_the_lock_publishes_only_the_scoped_hosts_while_it_runs(world: _World) -> None:
    assert world.run("--host-id", "host-2") == 0
    assert world.lock_scopes == [["host-2"]]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_scoped_run_is_still_differential(world: _World) -> None:
    assert world.run("--host-id", "host-1") == 0
    world.take_ran()
    assert world.run("--host-id", "host-1") == 0
    assert world.take_ran() == [], "a completed runner is skipped, as it is for an unscoped run"
    assert world.run("--host-id", "host-1", "--force") == 0
    assert world.take_ran() == ["1/evtx-001", "1/evtx-002"]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_scoped_run_leaves_the_status_of_the_other_hosts_alone(world: _World) -> None:
    assert world.run() == 0
    before = load_case_status(world.case_dir, CASE_ID).results["host-2"]
    world.take_ran()
    assert world.run("--host-id", "host-1", "--force") == 0
    assert load_case_status(world.case_dir, CASE_ID).results["host-2"] == before
    assert world.take_ran() == ["1/evtx-001", "1/evtx-002"]


def test_an_artifact_scope_needs_a_host(world: _World, capsys: pytest.CaptureFixture[str]) -> None:
    assert world.run("--artifact-id", "evtx-001") == 1
    assert "E_INPUT_INVALID" in capsys.readouterr().err
    # Refused before anything was launched: no reservation, no acceptance, nothing run.
    assert read_lock_holder(world.case_dir) is None
    assert world.log("operation_accepted") == []
    assert world.take_ran() == []


@pytest.mark.parametrize(
    ("scope", "needle"),
    [
        (["--host-id", "nope"], "host_id not found: nope"),
        (["--host-id", "host-1", "--artifact-id", "nope"], "artifact_id not found: nope"),
        (["--host-id", "host-2", "--artifact-id", "evtx-002"], "artifact_id not found: evtx-002"),  # that artifact belongs to host-1
    ],
)
def test_a_scope_the_case_does_not_have_is_an_error_not_an_empty_success(
    world: _World, capsys: pytest.CaptureFixture[str], scope: list[str], needle: str
) -> None:
    assert world.run(*scope) == 1
    err = capsys.readouterr().err
    assert "E_INPUT_NOT_FOUND" in err
    assert needle in err
    assert world.take_ran() == []
    # The reservation made before the case was read is closed with the code, then released.
    assert read_lock_holder(world.case_dir) is None
    (aborted,) = world.log("operation_aborted")
    assert aborted["error_code"] == "E_INPUT_NOT_FOUND"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_the_acceptance_and_the_completion_record_the_scope(world: _World) -> None:
    assert world.run("--host-id", "host-1", "--artifact-id", "evtx-001") == 0
    (accepted,) = world.log("operation_accepted")
    assert (accepted["host_id"], accepted["artifact_id"], accepted["details"]) == ("host-1", "evtx-001", '{"operation":"run"}')
    (completed,) = world.log("case_run_complete")
    assert completed["message"] == "case run completed; host=host-1; artifact=evtx-001"


def test_a_background_run_carries_the_scope_to_its_worker(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    spawned: list[list[str]] = []

    class _Process:
        pid = 1

        def poll(self) -> None:
            return None

    patch_subprocess(monkeypatch, background, "Popen", lambda command, **_k: spawned.append(command) or _Process())
    monkeypatch.setattr(background, "_ADOPTION_WAIT_SECONDS", 0.05)
    assert world.run("--host-id", "host-1", "--background") == 0
    (command,) = spawned
    assert command[command.index("--host-id") + 1] == "host-1"
    assert "--_background-worker" in command
    (accepted,) = world.log("operation_accepted")
    assert accepted["host_id"] == "host-1"
