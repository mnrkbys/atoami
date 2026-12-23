# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The background launch as the MCP server uses it, and the actor origin a worker carries from the launcher.

``start_analysis`` and ``start_extraction`` start the same worker ``--background`` does, from the server process
(docs/mcp/07-tool-catalog.md「監査記録」, docs/design/07-job-scheduler.md「バックグラウンド実行」). Two things have to
hold for that: the worker must not touch the server's stdin/stdout, which are the protocol channel, and every record
the operation leaves -- acceptance, abort, the end -- must say who asked, not "cli".
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from atoami.cli import background, main
from atoami.cli.background import BackgroundLaunch, launch_background_operation
from atoami.core.run_lock import read_lock_holder
from tests.subprocess_support import patch_subprocess

CASE_ID = "IR-LAUNCH"


class _Process:
    pid = 4242

    def poll(self) -> int | None:
        return None


@pytest.fixture(autouse=True)
def _fast_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(background, "_ADOPTION_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(background, "_EXIT_SETTLE_SECONDS", 0.0)


def _case(tmp_path: Path) -> tuple[Path, Path]:
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    return cases_dir, cases_dir / CASE_ID


def _entries(case_dir: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(case_dir / "operations_log.sqlite")) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM operation_entries ORDER BY id")]


def _launch(case_dir: Path, **overrides: object) -> BackgroundLaunch:
    values: dict[str, Any] = {
        "case_id": CASE_ID,
        "case_dir": case_dir,
        "operation": "run",
        "operation_id": "01JBRLAUNCH",
        "actor_username": "alice",
        "actor_origin": "mcp_stdio",
        "worker_command": [sys.executable, "-m", "atoami.cli", "run", "--_background-worker"],
        "host_id": "DC01",
        "actor_client": "claude-desktop",
    }
    return BackgroundLaunch(**{**values, **overrides})


def test_the_worker_is_detached_and_given_none_of_the_launchers_standard_streams(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, case_dir = _case(tmp_path)
    seen: dict[str, Any] = {}

    def popen(command: list[str], **kwargs: object) -> _Process:
        seen.update(command=command, **kwargs)
        return _Process()

    patch_subprocess(monkeypatch, background, "Popen", popen)
    started = launch_background_operation(_launch(case_dir))
    assert seen["command"][-1] == "--_background-worker"
    assert seen["stdin"] is subprocess.DEVNULL
    # The server's stdout is the JSON-RPC channel: the worker writes to files, never to it.
    assert seen["stdout"].name.endswith("stdout.log")
    assert seen["stderr"].name.endswith("stderr.log")
    assert all(seen[key] == value for key, value in background._DETACHED_SPAWN_KWARGS.items())
    assert started.log_dir == case_dir / ".operations" / "01JBRLAUNCH"


def test_the_acceptance_names_who_asked_and_which_client_they_said_they_were(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, case_dir = _case(tmp_path)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_a, **_k: _Process())
    launch_background_operation(_launch(case_dir))
    accepted = next(entry for entry in _entries(case_dir) if entry["event_type"] == "operation_accepted")
    assert (accepted["actor_origin"], accepted["actor_client"], accepted["actor_username"]) == ("mcp_stdio", "claude-desktop", "alice")
    assert (accepted["host_id"], accepted["artifact_id"]) == ("DC01", None)
    assert read_lock_holder(case_dir)["state"] == "reserved"


@pytest.mark.parametrize(
    ("operation", "scope"), [("extract", []), ("verify-artifact", []), ("run", None), ("reanalyze", None), ("replace-artifact", None)]
)
def test_the_reservation_a_launch_leaves_publishes_the_scope_its_operation_name_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, scope: list[str] | None
) -> None:
    """ADR-0270: while the worker has not adopted the reservation, a read is refused only if the operation may write a normalized store."""
    _, case_dir = _case(tmp_path)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_a, **_k: _Process())
    launch_background_operation(_launch(case_dir, operation=operation))
    holder = read_lock_holder(case_dir)
    assert holder["state"] == "reserved"
    assert holder.get("write_hosts") == scope


def test_a_spawn_failure_is_aborted_under_the_same_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, case_dir = _case(tmp_path)

    def no_exec(*_a: object, **_k: object) -> None:
        msg = "no exec"
        raise OSError(msg)

    patch_subprocess(monkeypatch, background, "Popen", no_exec)
    with pytest.raises(OSError, match="no exec"):
        launch_background_operation(_launch(case_dir))
    aborted = next(entry for entry in _entries(case_dir) if entry["event_type"] == "operation_aborted")
    assert (aborted["actor_origin"], aborted["error_code"]) == ("mcp_stdio", "E_OPERATION_WORKER_SPAWN_FAILED")
    assert read_lock_holder(case_dir) is None


def test_a_launch_into_a_directory_that_is_not_a_case_starts_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_subprocess(monkeypatch, background, "Popen", lambda *_a, **_k: pytest.fail("spawned for a missing case"))
    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        launch_background_operation(_launch(tmp_path / "nope"))


def test_a_worker_that_fails_early_records_the_origin_it_was_started_with(tmp_path: Path) -> None:
    """The worker is the CLI re-entered: ``--_actor-origin`` is how it learns it acts for the server."""
    cases_dir, case_dir = _case(tmp_path)
    background.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="reanalyze", operation_id="op-w", actor_username="alice")
    argv = [
        "reanalyze", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "nope",
        "--_background-worker", "--_operation-id", "op-w", "--_actor-origin", "mcp_stdio",
    ]  # fmt: skip
    assert main(argv) == 1
    aborted = next(entry for entry in _entries(case_dir) if entry["event_type"] == "operation_aborted")
    assert (aborted["actor_origin"], aborted["error_code"]) == ("mcp_stdio", "E_INPUT_NOT_FOUND")


def test_a_foreground_run_records_the_origin_on_its_acceptance_and_its_end(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)
    main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--_actor-origin", "mcp_stdio"])
    origins = {
        entry["event_type"]: entry["actor_origin"]
        for entry in _entries(case_dir)
        if entry["event_type"] in {"operation_accepted", "case_run_complete"}
    }
    assert origins == {"operation_accepted": "mcp_stdio", "case_run_complete": "mcp_stdio"}


def test_an_operator_who_gives_no_origin_is_the_cli(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)
    main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)])
    assert {entry["actor_origin"] for entry in _entries(case_dir) if entry["event_type"] in {"operation_accepted", "case_run_complete"}} == {"cli"}


def test_the_origin_option_is_internal_and_only_known_origins_parse(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["run", "--help"])
    assert "_actor-origin" not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["run", "--case-id", CASE_ID, "--_actor-origin", "nonsense"])


def test_the_worker_is_given_the_secrets_path_in_absolute_form(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BRW-053: a relative ``--secrets`` is replayed and then overridden by its absolute form, whatever directory the worker starts in."""
    import argparse  # noqa: PLC0415

    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(
        invoked_argv=["run", "--case-id", "c1", "--secrets", "rel/secrets.json", "--background"], secrets=Path("rel/secrets.json")
    )

    command = background._worker_command(args=args, operation_id="op1")  # noqa: SLF001 -- the worker's command line is the unit

    assert command[command.index("--_background-worker") - 2 :][:2] == ["--secrets", str(tmp_path / "rel" / "secrets.json")]
    assert "--background" not in command

    without = argparse.Namespace(invoked_argv=["run", "--case-id", "c1", "--background"], secrets=None)
    assert "--secrets" not in background._worker_command(args=without, operation_id="op1")  # noqa: SLF001
