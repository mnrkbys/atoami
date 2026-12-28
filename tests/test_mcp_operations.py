# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``start_analysis``, ``start_extraction`` and ``cancel_analysis``: starting, refusing and stopping work.

The worker is never really started here (``subprocess.Popen`` is replaced, as in the CLI's own launch tests); what is
checked is everything the server decides -- what it refuses before reserving the case, what it records and as whom,
what it hands the worker and what it keeps from it -- and, by running the worker's command in this process, that the
operation it starts ends in the state ``get_operation_status`` reports (docs/mcp/07-tool-catalog.md「投入系」,
14.8 OPS-001 to OPS-026, ANN-001 to 003 and 006, MCPT-003 and 006, TRUST-017).
"""

from __future__ import annotations

import errno
import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from dissect.target import container
from dissect.target.exceptions import ContainerError
from jsonschema import Draft202012Validator

from atoami.cli import background, main
from atoami.core import operation_log, run_lock
from atoami.core.operation_control import cancel_request_path, is_cancel_requested
from atoami.extract.extractor import ExtractError
from atoami.mcp import operations
from atoami.mcp.server import TOOLS
from tests.mcp_harness import call_tool, error, make_context, ok, with_client
from tests.subprocess_support import patch_subprocess
from tests.synthetic_image import build_disk_image

CASE_ID = "IR-OPS"
HOST_ID = "DC01"
CLIENT = "claude-desktop"


class _Process:
    pid = 4242

    def poll(self) -> int | None:
        return None


class _Spawned:
    """What the launcher handed ``Popen``."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    @property
    def command(self) -> list[str]:
        return self.calls[-1][0]

    def argv(self) -> list[str]:
        """The worker's CLI arguments: its command without ``python -m atoami.cli``."""
        return self.command[3:]


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> _Spawned:
    seen = _Spawned()

    def popen(command: list[str], **kwargs: Any) -> _Process:  # noqa: ANN401 -- Popen's own keywords
        seen.calls.append((command, kwargs))
        return _Process()

    patch_subprocess(monkeypatch, background, "Popen", popen)
    monkeypatch.setattr(background, "_ADOPTION_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(background, "_EXIT_SETTLE_SECONDS", 0.0)
    return seen


def _case(tmp_path: Path, *, disk_image: bool = False) -> tuple[Path, Path]:
    """A case made by the CLI itself: one Windows host, and optionally one registered disk image."""
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
    if disk_image:
        image = tmp_path / "evidence" / "disk.raw"
        image.parent.mkdir()
        image.write_bytes(build_disk_image())
        argv = [
            "add-artifact",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            HOST_ID,
            "--type",
            "disk_image",
            "--path",
            str(image),
        ]
        assert main(argv) == 0
    return cases_dir, cases_dir / CASE_ID


def _entries(case_dir: Path, *events: str) -> list[dict[str, Any]]:
    path = case_dir / "operations_log.sqlite"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute("SELECT * FROM operation_entries ORDER BY id")]
    return [row for row in rows if not events or row["event_type"] in events]


def _start(cases_dir: Path, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return ok(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID, **arguments})


def _release(case_dir: Path) -> None:
    """Forget the reservation of an operation whose worker never really existed, so the next call may reserve."""
    holder = run_lock.read_lock_holder(case_dir)
    assert holder is not None
    run_lock.release_reservation(case_dir=case_dir, operation_id=holder["operation_id"])


# --- start_analysis ---------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("spawned")
def test_an_analysis_is_accepted_recorded_as_the_server_and_left_reserved_for_its_worker(tmp_path: Path) -> None:
    """OPS-001: the handle is returned with the operation reserved and not yet started."""
    cases_dir, case_dir = _case(tmp_path)
    result = ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, "host_id": HOST_ID})
    assert set(result) == {"operation_id", "accepted_at", "warnings"}
    assert result["warnings"] == []
    accepted = _entries(case_dir, "operation_accepted")[-1]
    assert (accepted["operation_id"], accepted["timestamp"]) == (result["operation_id"], result["accepted_at"])
    assert (accepted["actor_origin"], accepted["actor_client"]) == ("mcp_stdio", CLIENT)
    assert (accepted["host_id"], accepted["artifact_id"], json.loads(accepted["details"])) == (HOST_ID, None, {"operation": "run"})
    status = status_of(cases_dir, result["operation_id"])
    assert (status["state"], status["is_current"], status["scope"]) == ("accepted", True, {"host_id": HOST_ID, "artifact_id": None})


def ok_as(cases_dir: Path, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """A successful call made as a named client."""
    result = call_tool(make_context(cases_dir), name, arguments, client_name=CLIENT)
    assert not result.is_error, result.structured_content
    assert result.structured_content is not None
    return result.structured_content


def status_of(cases_dir: Path, operation_id: str) -> dict[str, Any]:
    return ok(make_context(cases_dir), "get_operation_status", {"case_id": CASE_ID, "operation_ids": [operation_id], "wait_seconds": 0})[
        "operations"
    ][0]


def test_the_worker_is_the_cli_re_entered_with_the_operation_the_handle_and_the_origin(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path)
    result = ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID})
    argv = spawned.argv()
    assert argv[0] == "run"
    assert f"--case-id={CASE_ID}" in argv
    assert f"--cases-dir={cases_dir.absolute()}" in argv
    assert "--_background-worker" in argv
    assert f"--_operation-id={result['operation_id']}" in argv
    assert "--_actor-origin=mcp_stdio" in argv
    assert not any(token.startswith("--background") for token in argv)


def test_the_worker_never_touches_the_servers_standard_streams(tmp_path: Path, spawned: _Spawned) -> None:
    """The server's stdin and stdout are the protocol: a worker that read or wrote them would corrupt it."""
    cases_dir, case_dir = _case(tmp_path)
    ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID})
    _, kwargs = spawned.calls[-1]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"].name.endswith("stdout.log")
    assert kwargs["stderr"].name.endswith("stderr.log")
    assert all(kwargs[key] == value for key, value in background.DETACHED_SPAWN_KWARGS.items())


@pytest.mark.parametrize(("arguments", "command"), [({}, "run"), ({"mode": "differential"}, "run"), ({"mode": "force"}, "reanalyze")])
def test_the_mode_picks_run_or_reanalyze(tmp_path: Path, spawned: _Spawned, arguments: dict[str, Any], command: str) -> None:
    cases_dir, case_dir = _case(tmp_path)
    result = ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, **arguments})
    assert spawned.argv()[0] == command
    assert json.loads(_entries(case_dir, "operation_accepted")[-1]["details"]) == {"operation": command}
    assert status_of(cases_dir, result["operation_id"])["operation"] == command


def test_a_forced_analysis_is_a_new_operation_every_time(tmp_path: Path, spawned: _Spawned) -> None:
    """ANN-001: nothing makes a repeated ``mode=force`` call a no-op."""
    cases_dir, case_dir = _case(tmp_path)
    first = ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, "mode": "force"})
    _release(case_dir)
    second = ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, "mode": "force"})
    assert first["operation_id"] != second["operation_id"]
    assert len(spawned.calls) == 2


@pytest.mark.parametrize("mode", ["differential", "force"])
def test_a_reason_to_keep_orphan_sources_reaches_the_worker_as_its_flag(tmp_path: Path, spawned: _Spawned, mode: str) -> None:
    """OSC-008: ``keep_orphan_sources`` is the CLI's ``--keep-orphan-sources``, for either mode."""
    cases_dir, _case_dir = _case(tmp_path)
    ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, "mode": mode, "keep_orphan_sources": "-hold for the audit"})
    assert "--keep-orphan-sources=-hold for the audit" in spawned.argv()


def test_without_a_reason_the_worker_is_not_told_to_keep_anything(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _case_dir = _case(tmp_path)
    ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID})
    assert not any(token.startswith("--keep-orphan-sources") for token in spawned.argv())


@pytest.mark.parametrize("mode", ["differential", "force"])
def test_a_secrets_path_reaches_the_worker_as_an_absolute_secrets_option_and_is_not_read(
    tmp_path: Path, spawned: _Spawned, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """BRW-053: ``secrets_path`` is the CLI's ``--secrets``, made absolute from the server's directory; the server never opens the file."""
    cases_dir, _case_dir = _case(tmp_path)
    monkeypatch.chdir(tmp_path)
    ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, "mode": mode, "secrets_path": "outside/secrets.json"})
    assert f"--secrets={tmp_path / 'outside' / 'secrets.json'}" in spawned.argv()
    assert not (tmp_path / "outside").exists()


def test_without_a_secrets_path_the_worker_is_not_given_one(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _case_dir = _case(tmp_path)
    ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID})
    assert not any(token.startswith("--secrets") for token in spawned.argv())


def test_capabilities_reach_the_worker_as_repeated_capability_flags(tmp_path: Path, spawned: _Spawned) -> None:
    """RDG-009: mode=force's capabilities becomes the CLI's repeatable --capability, one flag per name."""
    cases_dir, _case_dir = _case(tmp_path)
    ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, "mode": "force", "capabilities": ["event_timeline", "registry_entries"]})
    argv = spawned.argv()
    assert argv[0] == "reanalyze"
    assert "--capability=event_timeline" in argv
    assert "--capability=registry_entries" in argv


def test_without_capabilities_the_worker_is_not_given_any(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _case_dir = _case(tmp_path)
    ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, "mode": "force"})
    assert not any(token.startswith("--capability") for token in spawned.argv())


def test_capabilities_with_mode_differential_is_refused_before_anything_is_reserved(tmp_path: Path, spawned: _Spawned) -> None:
    """RDG-009: capabilities does not change the differential skip decision, so it is not accepted with it."""
    cases_dir, case_dir = _case(tmp_path)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID, "mode": "differential", "capabilities": ["event_timeline"]})
    assert (body["error_code"], body["details"]["field"]) == ("E_QUERY_INVALID_PARAM", "capabilities")
    _nothing_was_started(case_dir, spawned)


def test_capabilities_with_the_default_mode_is_also_refused(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID, "capabilities": ["event_timeline"]})
    assert (body["error_code"], body["details"]["field"]) == ("E_QUERY_INVALID_PARAM", "capabilities")
    _nothing_was_started(case_dir, spawned)


def test_an_unknown_capability_name_is_refused_before_anything_is_reserved(tmp_path: Path, spawned: _Spawned) -> None:
    """RDG-009: the same mistake query_records rejects, with the same code and shape."""
    cases_dir, case_dir = _case(tmp_path)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID, "mode": "force", "capabilities": ["not_a_real_capability"]})
    assert body["error_code"] == "E_QUERY_CAPABILITY_NOT_FOUND"
    assert body["details"]["capability"] == "not_a_real_capability"
    assert "event_timeline" in body["details"]["available_capabilities"]
    _nothing_was_started(case_dir, spawned)


@pytest.mark.parametrize("path", ["", "   "])
def test_an_empty_secrets_path_is_refused_before_anything_is_reserved(tmp_path: Path, spawned: _Spawned, path: str) -> None:
    cases_dir, case_dir = _case(tmp_path)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID, "secrets_path": path})
    assert (body["error_code"], body["details"]["field"]) == ("E_QUERY_INVALID_PARAM", "secrets_path")
    _nothing_was_started(case_dir, spawned)


@pytest.mark.parametrize("reason", ["", "   "])
def test_an_empty_reason_is_refused_before_anything_is_reserved(tmp_path: Path, spawned: _Spawned, reason: str) -> None:
    cases_dir, case_dir = _case(tmp_path)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID, "keep_orphan_sources": reason})
    assert (body["error_code"], body["details"]["field"]) == ("E_QUERY_INVALID_PARAM", "keep_orphan_sources")
    _nothing_was_started(case_dir, spawned)


def _nothing_was_started(case_dir: Path, spawned: _Spawned) -> None:
    assert spawned.calls == []
    assert run_lock.read_lock_holder(case_dir) is None
    assert _entries(case_dir, "operation_accepted") == []
    assert not (case_dir / ".operations").exists()


@pytest.mark.parametrize(
    ("arguments", "code", "field"),
    [
        ({"artifact_id": "a-1"}, "E_QUERY_INVALID_PARAM", "artifact_id"),
        ({"host_id": "NOPE"}, "E_INPUT_NOT_FOUND", "host_id"),
        ({"host_id": HOST_ID, "artifact_id": "NOPE"}, "E_INPUT_NOT_FOUND", "artifact_id"),
    ],
)
def test_a_scope_that_cannot_be_run_is_refused_before_anything_is_reserved(
    tmp_path: Path, spawned: _Spawned, arguments: dict[str, Any], code: str, field: str
) -> None:
    cases_dir, case_dir = _case(tmp_path)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID, **arguments})
    assert (body["error_code"], body["details"]["field"]) == (code, field)
    _nothing_was_started(case_dir, spawned)


def test_an_unknown_case_is_not_found_and_nothing_is_created(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _ = _case(tmp_path)
    for name, extra in (
        ("start_analysis", {}),
        ("start_extraction", {"host_id": HOST_ID, "artifact_id": "x"}),
        ("cancel_analysis", {"operation_id": "o"}),
    ):
        body = error(make_context(cases_dir), name, {"case_id": "missing", **extra})
        assert body["error_code"] == "E_QUERY_CASE_NOT_FOUND", name
    assert spawned.calls == []
    assert not (cases_dir / "missing").exists()


def test_a_case_that_another_operation_holds_refuses_and_names_the_holder(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path)
    run_lock.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="01JBROTHER", actor_username="bob")
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID})
    assert body["error_code"] == "E_STATE_CONFLICT_RUNNING"
    assert body["details"] == {"current_operation_id": "01JBROTHER"}
    assert "get_operation_status does not know it" in body["message"]
    assert spawned.calls == []
    assert _entries(case_dir, "operation_accepted") == []
    assert run_lock.read_lock_holder(case_dir)["operation_id"] == "01JBROTHER"


def test_a_worker_that_cannot_be_started_is_an_operation_that_failed_to_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OPS-017: the acceptance exists, so the failure carries the handle, and the state says why."""
    cases_dir, case_dir = _case(tmp_path)

    def no_exec(*_a: object, **_k: object) -> None:
        msg = "no exec"
        raise OSError(msg)

    patch_subprocess(monkeypatch, background, "Popen", no_exec)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID})
    assert body["error_code"] == "E_OPERATION_WORKER_SPAWN_FAILED"
    operation_id = body["details"]["operation_id"]
    status = status_of(cases_dir, operation_id)
    assert (status["state"], status["error_code"]) == ("failed", "E_OPERATION_WORKER_SPAWN_FAILED")
    aborted = _entries(case_dir, "operation_aborted")[-1]
    assert aborted["actor_origin"] == "mcp_stdio"
    assert run_lock.read_lock_holder(case_dir) is None


def test_an_acceptance_that_cannot_be_written_returns_no_handle_and_starts_nothing(
    tmp_path: Path, spawned: _Spawned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OPS-013."""
    cases_dir, case_dir = _case(tmp_path)
    real = operation_log.append_operation_entry

    def failing_for_accepted(**kwargs: Any) -> str | None:  # noqa: ANN401 -- forwards append_operation_entry's own signature
        return "W_OPERATION_LOG_WRITE_FAILED: simulated" if kwargs["event_type"] == "operation_accepted" else real(**kwargs)

    monkeypatch.setattr(operation_log, "append_operation_entry", failing_for_accepted)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID})
    assert body["error_code"] == "E_OPERATION_NOT_ACCEPTED"
    assert "operation_id" not in body["details"]
    assert spawned.calls == []
    assert run_lock.read_lock_holder(case_dir) is None


def test_the_operation_the_worker_runs_ends_in_the_state_the_status_reports(tmp_path: Path, spawned: _Spawned) -> None:
    """The recorded argv is a real worker invocation: run in this process it takes the reservation and ends the operation."""
    cases_dir, case_dir = _case(tmp_path)
    result = ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID, "host_id": HOST_ID})
    assert main(spawned.argv()) == 1  # the case holds no analyzable artifact
    status = status_of(cases_dir, result["operation_id"])
    assert (status["state"], status["error_code"], status["is_current"]) == ("failed", "E_NO_SUPPORTED_ARTIFACT", False)
    assert status["accepted_at"] <= status["completed_at"]
    ends = _entries(case_dir, "case_run_complete", "operation_aborted")
    assert {entry["actor_origin"] for entry in ends} == {"mcp_stdio"}
    assert run_lock.read_lock_holder(case_dir) is None


# --- start_extraction -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("withheld", ["force", "drop_adhoc", "drop_paths"])
def test_the_extraction_options_that_destroy_output_are_not_offered(tmp_path: Path, spawned: _Spawned, withheld: str) -> None:
    """MCPT-006."""
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    body = error(
        make_context(cases_dir), "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001", withheld: True}
    )
    assert body["error_code"] == "E_TOOL_PARAM_UNSUPPORTED"
    assert body["details"]["field"] == withheld
    assert spawned.calls == []
    assert _entries(case_dir, "operation_accepted") == []


@pytest.mark.parametrize(
    ("arguments", "field"),
    [
        ({"profile": "windows_triage", "paths": ["/Windows/x"]}, "paths"),
        ({"as_artifact_type": "file_collection"}, "paths"),
        ({"paths": ["Windows/relative"]}, "paths"),
        ({"paths": ["/ok"], "as_artifact_type": "nonsense_type"}, "paths"),
    ],
)
def test_an_extraction_the_cli_would_not_accept_is_refused_before_reserving(
    tmp_path: Path, spawned: _Spawned, arguments: dict[str, Any], field: str
) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    body = error(make_context(cases_dir), "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001", **arguments})
    assert (body["error_code"], body["details"]["field"]) == ("E_QUERY_INVALID_PARAM", field)
    _nothing_was_started(case_dir, spawned)


def test_only_a_disk_image_can_be_extracted(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    evtx = tmp_path / "evidence" / "Logs"
    evtx.mkdir()
    (evtx / "a.evtx").write_bytes(b"ElfFile\x00")
    assert (
        main(["add-artifact", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--type", "evtx_dir", "--path", str(evtx)])
        == 0
    )
    body = error(make_context(cases_dir), "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "evtx_dir-001"})
    assert (body["error_code"], body["details"]["field"]) == ("E_QUERY_INVALID_PARAM", "artifact_id")
    assert (
        error(make_context(cases_dir), "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "nope"})["error_code"]
        == "E_INPUT_NOT_FOUND"
    )
    assert (
        error(make_context(cases_dir), "start_extraction", {"case_id": CASE_ID, "host_id": "nope", "artifact_id": "x"})["error_code"]
        == "E_INPUT_NOT_FOUND"
    )
    _nothing_was_started(case_dir, spawned)


def test_an_extraction_is_accepted_with_the_operation_shape_and_the_trust_mark(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    arguments = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": "disk_image-001",
        "paths": ["/Windows/System32/config/SAM"],
        "partition": "p2",
    }
    result = ok_as(cases_dir, "start_extraction", arguments)
    assert set(result) == {"operation_id", "accepted_at", "preview", "content_trust", "warnings"}
    assert (result["preview"], result["content_trust"]) == (None, "untrusted_evidence")
    argv = spawned.argv()
    assert argv[0] == "extract"
    assert {"--path=/Windows/System32/config/SAM", "--partition=p2", f"--host-id={HOST_ID}", "--artifact-id=disk_image-001"} <= set(argv)
    assert "--dry-run" not in argv
    assert "--force" not in argv
    accepted = _entries(case_dir, "operation_accepted")[-1]
    assert (accepted["actor_origin"], accepted["host_id"], accepted["artifact_id"]) == ("mcp_stdio", HOST_ID, "disk_image-001")
    assert json.loads(accepted["details"]) == {"operation": "extract"}
    assert status_of(cases_dir, result["operation_id"])["state"] == "accepted"


@pytest.mark.usefixtures("spawned")
def test_an_extraction_is_a_new_operation_every_time(tmp_path: Path) -> None:
    """ANN-002."""
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001"}
    first = ok_as(cases_dir, "start_extraction", arguments)
    _release(case_dir)
    second = ok_as(cases_dir, "start_extraction", arguments)
    assert first["operation_id"] != second["operation_id"]


def test_the_extraction_the_worker_runs_ends_completed_with_its_start_recorded_as_the_server(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    result = ok_as(cases_dir, "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001"})
    assert main(spawned.argv()) == 0
    status = status_of(cases_dir, result["operation_id"])
    assert (status["state"], status["operation"], status["error_code"]) == ("completed", "extract", None)
    assert status["accepted_at"] <= status["started_at"] <= status["completed_at"]
    entries = _entries(case_dir, "artifact_extract_start", "artifact_extract")
    assert [entry["event_type"] for entry in entries] == ["artifact_extract_start", "artifact_extract"]
    assert {entry["actor_origin"] for entry in entries} == {"mcp_stdio"}


def _tree(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def test_a_dry_run_previews_without_a_lock_a_record_or_an_operation(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    before = _tree(cases_dir)
    log_before = _entries(case_dir)
    result = ok_as(cases_dir, "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001", "dry_run": True})
    assert (result["operation_id"], result["accepted_at"]) == (None, None)
    assert result["preview"]["mode"] == "dry-run"
    assert result["preview"]["action"] == "extract"
    assert result["preview"]["impact"]["would_create_count"] >= 1
    assert result["preview"]["integrity_status"] == "not_verified"
    assert result["content_trust"] == "untrusted_evidence"
    assert spawned.calls == []
    assert run_lock.read_lock_holder(case_dir) is None
    assert _entries(case_dir) == log_before
    assert _tree(cases_dir) == before


@pytest.mark.usefixtures("spawned")
def test_an_adhoc_dry_run_without_a_partition_previews_the_single_missing_path_warning(tmp_path: Path) -> None:
    """G7F-003 through MCP: the preview carries one volume-less W_EXTRACT_TARGET_MISSING, only for the path no volume has."""
    cases_dir, _ = _case(tmp_path, disk_image=True)
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001", "dry_run": True}
    result = ok_as(cases_dir, "start_extraction", {**arguments, "paths": ["/Windows/System32/config/SYSTEM", "/Windows/gone.exe"]})

    missing = [w for w in result["preview"]["warnings"] if "W_EXTRACT_TARGET_MISSING" in w]
    assert missing == ["W_EXTRACT_TARGET_MISSING: /Windows/gone.exe"]


@pytest.mark.usefixtures("spawned")
def test_a_dry_run_is_not_refused_while_another_operation_runs(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    run_lock.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="01JBROTHER", actor_username="bob")
    result = ok_as(cases_dir, "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001", "dry_run": True})
    assert result["preview"] is not None
    assert run_lock.read_lock_holder(case_dir)["operation_id"] == "01JBROTHER"


@pytest.mark.usefixtures("spawned")
def test_a_dry_runs_preview_carries_the_image_derived_strings_and_the_trust_mark(tmp_path: Path) -> None:
    """TRUST-017: the matched paths are text from inside the image."""
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    arguments = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": "disk_image-001",
        "paths": ["/Windows/System32/winevt/Logs/*.evtx"],
        "dry_run": True,
    }
    result = ok_as(cases_dir, "start_extraction", arguments)
    assert result["content_trust"] == "untrusted_evidence"
    matched = result["preview"]["impact"]["matched_paths"]
    assert matched
    assert all(path.startswith("/Windows/System32/winevt/Logs/") for path in matched)
    assert "label" in result["preview"]["volumes"][0]


def _dry_run_failure(cases_dir: Path, **extra: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001", "dry_run": True, **extra}
    body = error(make_context(cases_dir), "start_extraction", arguments)
    assert str(cases_dir.parent) not in body["message"]
    return body


@pytest.mark.parametrize(
    ("cause", "code"),
    [
        ("missing", "E_INPUT_NOT_FOUND"),
        ("Failed to open container", "E_IMAGE_OPEN_FAILED"),
        ("Failed to detect container", "E_IMAGE_UNSUPPORTED_CONTAINER"),
        ("profile", "E_EXTRACT_PROFILE_INVALID"),
        ("manifest", "E_EXTRACT_IO_FAILED"),
    ],
)
def test_a_failed_dry_run_answers_with_the_causes_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    """EDR-001."""
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    image = tmp_path / "evidence" / "disk.raw"
    extra: dict[str, Any] = {}
    if cause == "missing":
        image.unlink()
    elif cause.startswith("Failed to"):
        # dissect's own refusal, not a broken file: its half-built containers raise again when they are collected.
        def refuse(_path: Path) -> None:
            msg = f"{cause} {image}"
            raise ContainerError(msg)

        monkeypatch.setattr(container, "open", refuse)
    elif cause == "profile":
        extra = {"profile": "no-such-profile"}
    else:
        earlier = case_dir / HOST_ID / "extracted" / "disk_image-001"
        earlier.mkdir(parents=True)
        (earlier / "extract_manifest.json").write_text("{", encoding="utf-8")

    body = _dry_run_failure(cases_dir, **extra)

    assert (body["error_code"], body["details"]) == (code, {"host_id": HOST_ID, "artifact_id": "disk_image-001"})
    assert f"{code}:" in caplog.text


def test_a_dry_run_failure_outside_the_list_is_internal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EDR-003."""
    cases_dir, _ = _case(tmp_path, disk_image=True)

    def fail(_args: object) -> None:
        msg = "E_SOMETHING_ELSE: /srv/x"
        raise ExtractError(msg)

    monkeypatch.setattr(operations, "preview_extraction", fail)
    body = _dry_run_failure(cases_dir)
    assert body["error_code"] == "E_INTERNAL"
    assert "/srv/x" not in body["message"]


def test_a_full_disk_during_a_dry_run_is_not_reported_as_an_extraction_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EDR-002."""
    cases_dir, _ = _case(tmp_path, disk_image=True)

    def fail(_args: object) -> None:
        msg = "E_EXTRACT_IO_FAILED: could not create a directory"
        raise ExtractError(msg) from OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(operations, "preview_extraction", fail)
    assert _dry_run_failure(cases_dir)["error_code"] == "E_DISK_FULL"


# --- cancel_analysis --------------------------------------------------------------------------------------------------


def _running(case_dir: Path, operation_id: str, *, operation: str = "run") -> None:
    run_lock.reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation=operation, operation_id=operation_id, actor_username="alice")
    assert run_lock.adopt_reserved_run_lock(case_dir=case_dir, operation_id=operation_id)


def _cancel(cases_dir: Path, operation_id: str) -> dict[str, Any]:
    return ok_as(cases_dir, "cancel_analysis", {"case_id": CASE_ID, "operation_id": operation_id})


def test_cancelling_when_nothing_runs_is_not_running(tmp_path: Path) -> None:
    """OPS-009."""
    cases_dir, _ = _case(tmp_path)
    assert error(make_context(cases_dir), "cancel_analysis", {"case_id": CASE_ID, "operation_id": "01JBROP"})["error_code"] == "E_STATE_NOT_RUNNING"


def test_a_stale_handle_stops_nothing_and_names_the_operation_that_does_run(tmp_path: Path) -> None:
    """OPS-007, OPS-008: the handle of a finished operation must not stop the one that replaced it."""
    cases_dir, case_dir = _case(tmp_path)
    _running(case_dir, "01JBRB")
    body = error(make_context(cases_dir), "cancel_analysis", {"case_id": CASE_ID, "operation_id": "01JBRA"})
    assert body["error_code"] == "E_OPERATION_NOT_CURRENT"
    assert body["details"] == {"current_operation_id": "01JBRB"}
    assert not is_cancel_requested(case_dir=case_dir, operation_id="01JBRB")
    assert not list(case_dir.glob("*cancel*"))
    assert _entries(case_dir, "case_cancel") == []
    assert run_lock.read_lock_holder(case_dir)["operation_id"] == "01JBRB"


def test_a_handle_that_cannot_be_a_file_name_is_a_stale_handle_not_a_path(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)
    _running(case_dir, "01JBRB")
    body = error(make_context(cases_dir), "cancel_analysis", {"case_id": CASE_ID, "operation_id": "../../escape"})
    assert body["error_code"] == "E_OPERATION_NOT_CURRENT"
    assert not (case_dir.parent / "escape").exists()


def test_the_current_operation_is_asked_to_stop_and_the_call_does_not_wait(tmp_path: Path) -> None:
    """OPS-010: accepted at once, recorded as the server, the operation still holding the case."""
    cases_dir, case_dir = _case(tmp_path)
    _running(case_dir, "01JBRA")
    result = _cancel(cases_dir, "01JBRA")
    assert set(result) == {"operation_id", "cancel_requested_at", "warnings"}
    assert result["operation_id"] == "01JBRA"
    assert cancel_request_path(case_dir, "01JBRA").is_file()
    assert is_cancel_requested(case_dir=case_dir, operation_id="01JBRA")
    assert run_lock.read_lock_holder(case_dir)["operation_id"] == "01JBRA"
    cancelled = _entries(case_dir, "case_cancel")
    assert [(entry["operation_id"], entry["actor_origin"]) for entry in cancelled] == [("01JBRA", "mcp_stdio")]


def test_asking_twice_is_accepted_and_records_once(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)
    _running(case_dir, "01JBRA")
    first = _cancel(cases_dir, "01JBRA")
    second = _cancel(cases_dir, "01JBRA")
    assert first["cancel_requested_at"] == second["cancel_requested_at"]
    assert len(_entries(case_dir, "case_cancel")) == 1


def test_a_holder_that_takes_no_cancellation_is_a_conflict(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path)
    _running(case_dir, "01JBRA", operation="create-case")
    body = error(make_context(cases_dir), "cancel_analysis", {"case_id": CASE_ID, "operation_id": "01JBRA"})
    assert body["error_code"] == "E_STATE_CONFLICT_RUNNING"
    assert not is_cancel_requested(case_dir=case_dir, operation_id="01JBRA")


def test_a_cancelled_operation_is_reported_canceled(tmp_path: Path) -> None:
    """OPS-011: once the worker ends the operation as the cancellation, the status says canceled."""
    cases_dir, case_dir = _case(tmp_path)
    assert (
        operation_log.append_operation_accepted(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="01JBRA", actor_username="alice")
        is None
    )
    _running(case_dir, "01JBRA")
    _cancel(cases_dir, "01JBRA")
    operation_log.record_case_operation(
        case_dir=case_dir,
        case_id=CASE_ID,
        event_type="case_run_complete",
        result_status="failed",
        actor_username="alice",
        actor_origin="mcp_stdio",
        operation_id="01JBRA",
        error_code="E_CANCELED_BY_USER",
        message="canceled",
    )
    run_lock.release_run_lock(case_dir)
    assert status_of(cases_dir, "01JBRA")["state"] == "canceled"


# --- the contract of the three tools ---------------------------------------------------------------------------------


def test_the_three_tools_are_listed_with_the_annotations_the_chapter_gives(tmp_path: Path) -> None:
    """MCPT-003, ANN-001 to ANN-003, ANN-006: the values come from the tool's meaning, not from the ``--confirm`` boundary."""
    cases_dir, _ = _case(tmp_path)

    async def listed(client: Any) -> list[Any]:  # noqa: ANN401 -- the SDK client
        return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in with_client(make_context(cases_dir), listed)}
    expected = {
        "start_analysis": (False, False, True),
        "start_extraction": (False, False, False),
        "cancel_analysis": (False, False, True),
    }
    for name, (read_only, idempotent, destructive) in expected.items():
        annotations = tools[name].annotations
        assert (annotations.read_only_hint, annotations.idempotent_hint, annotations.destructive_hint, annotations.open_world_hint) == (
            read_only,
            idempotent,
            destructive,
            False,
        ), name


@pytest.mark.usefixtures("spawned")
def test_the_results_conform_to_their_output_schemas(tmp_path: Path) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    schemas = {spec.name: spec.result_model.model_json_schema() for spec in TOOLS}
    started = ok_as(cases_dir, "start_analysis", {"case_id": CASE_ID})
    Draft202012Validator(schemas["start_analysis"]).validate(started)
    _release(case_dir)
    for dry_run in (True, False):
        arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001", "dry_run": dry_run}
        Draft202012Validator(schemas["start_extraction"]).validate(ok_as(cases_dir, "start_extraction", arguments))
    _release(case_dir)
    _running(case_dir, "01JBRA")
    Draft202012Validator(schemas["cancel_analysis"]).validate(_cancel(cases_dir, "01JBRA"))


def test_a_really_started_worker_takes_the_reservation_and_ends_the_operation(tmp_path: Path) -> None:
    """The one test that spawns the real worker process: nothing is faked between the tool and the state it reports."""
    import time  # noqa: PLC0415

    cases_dir, case_dir = _case(tmp_path)
    context = make_context(cases_dir)
    started = ok(context, "start_analysis", {"case_id": CASE_ID})
    deadline = time.monotonic() + 60
    status = status_of(cases_dir, started["operation_id"])
    while status["state"] in {"accepted", "running"} and time.monotonic() < deadline:
        time.sleep(0.2)
        status = status_of(cases_dir, started["operation_id"])
    # The case holds nothing analyzable, so the worker fails -- after taking the reservation, under the server's origin.
    assert (status["state"], status["error_code"]) == ("failed", "E_NO_SUPPORTED_ARTIFACT")
    assert {entry["actor_origin"] for entry in _entries(case_dir, "operation_accepted", "case_run_start", "case_run_complete")} == {"mcp_stdio"}
    assert (case_dir / ".operations" / started["operation_id"] / "stderr.log").exists()


# --- the worker runs under the server's configuration -----------------------------------------------------------------


def test_an_analysis_worker_is_given_the_config_the_server_loaded(tmp_path: Path, spawned: _Spawned, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server validated and listed Runners under one ``config.yaml``; the worker must not fall back to the CLI default."""
    import dataclasses  # noqa: PLC0415

    from atoami.cli import run_command  # noqa: PLC0415

    cases_dir, _ = _case(tmp_path)
    config = tmp_path / "other-config.yaml"
    config.write_text((Path(__file__).resolve().parents[1] / "config" / "config.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    context = dataclasses.replace(make_context(cases_dir), config_path=config)
    ok(context, "start_analysis", {"case_id": CASE_ID})
    assert f"--config={config.absolute()}" in spawned.argv()

    loaded: list[Path] = []
    real = run_command.load_runtime_config
    monkeypatch.setattr(run_command, "load_runtime_config", lambda path: (loaded.append(path), real(path))[1])
    main(spawned.argv())
    assert loaded == [config.absolute()]


@pytest.mark.parametrize(("mode", "module"), [("differential", "run_command"), ("force", "reanalyze_command")])
def test_an_analysis_worker_resolves_its_tools_from_the_tools_config_the_server_was_given(
    tmp_path: Path, spawned: _Spawned, monkeypatch: pytest.MonkeyPatch, mode: str, module: str
) -> None:
    """The server's RECmd comes from one ``tools.yaml``; the analysis must not fall back to another."""
    import dataclasses  # noqa: PLC0415
    import importlib  # noqa: PLC0415

    cases_dir, _ = _case(tmp_path)
    tools = tmp_path / "chosen-tools.yaml"
    tools.write_text("tools:\n  hayabusa: /chosen/hayabusa\n", encoding="utf-8")
    context = dataclasses.replace(make_context(cases_dir), tools_config_path=tools)
    ok(context, "start_analysis", {"case_id": CASE_ID, "mode": mode})
    assert f"--tools-config={tools.absolute()}" in spawned.argv()

    command = importlib.import_module(f"atoami.cli.{module}")
    resolved: list[Path] = []
    real = command.resolve_tool_paths
    monkeypatch.setattr(command, "resolve_tool_paths", lambda tasks, path: (resolved.append(path), real(tasks, path))[1])
    main(spawned.argv())
    assert resolved == [tools.absolute()]


def test_a_server_without_a_chosen_tools_config_leaves_the_workers_default_alone(tmp_path: Path, spawned: _Spawned) -> None:
    import dataclasses  # noqa: PLC0415

    cases_dir, _ = _case(tmp_path)
    context = dataclasses.replace(make_context(cases_dir), tools_config_path=None, config_path=None)
    ok(context, "start_analysis", {"case_id": CASE_ID})
    assert not any(token.startswith(("--tools-config", "--config")) for token in spawned.argv())


def test_an_extraction_worker_takes_no_runtime_config(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, _ = _case(tmp_path, disk_image=True)
    ok(make_context(cases_dir), "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001"})
    assert not any(token.startswith("--config") for token in spawned.argv())


# --- what is an operation and what is not -------------------------------------------------------------------------------


def test_a_case_that_vanishes_before_the_launch_is_not_found_and_returns_no_handle(
    tmp_path: Path, spawned: _Spawned, monkeypatch: pytest.MonkeyPatch
) -> None:
    from atoami.mcp import operations  # noqa: PLC0415

    cases_dir, case_dir = _case(tmp_path)
    real = operations.load_catalog

    def catalog_then_vanish(*args: Any) -> Any:  # noqa: ANN401 -- forwards load_catalog's own signature
        catalog = real(*args)
        (case_dir / "case.yaml").unlink()
        return catalog

    monkeypatch.setattr(operations, "load_catalog", catalog_then_vanish)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID})
    assert body["error_code"] == "E_QUERY_CASE_NOT_FOUND"
    assert "operation_id" not in body["details"]
    assert spawned.calls == []


@pytest.mark.usefixtures("spawned")
def test_an_io_failure_before_the_acceptance_is_not_a_traceable_operation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, case_dir = _case(tmp_path)

    def denied(**_kwargs: object) -> None:
        msg = "denied"
        raise PermissionError(msg)

    monkeypatch.setattr(background, "reserve_run_lock", denied)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID})
    assert body["error_code"] == "E_INTERNAL"
    assert "operation_id" not in body["details"]
    assert _entries(case_dir, "operation_accepted") == []


def test_a_missing_executable_after_the_acceptance_is_a_failed_start_with_a_handle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``Popen``'s own ``FileNotFoundError`` is a spawn failure: the acceptance is already on record."""
    cases_dir, case_dir = _case(tmp_path)

    def missing(*_a: object, **_k: object) -> None:
        msg = "python not found"
        raise FileNotFoundError(msg)

    patch_subprocess(monkeypatch, background, "Popen", missing)
    body = error(make_context(cases_dir), "start_analysis", {"case_id": CASE_ID})
    assert body["error_code"] == "E_OPERATION_WORKER_SPAWN_FAILED"
    assert status_of(cases_dir, body["details"]["operation_id"])["state"] == "failed"


def test_a_holder_with_an_acceptance_record_is_to_be_waited_on_through_get_operation_status(tmp_path: Path, spawned: _Spawned) -> None:
    cases_dir, case_dir = _case(tmp_path, disk_image=True)
    operation_log.append_operation_accepted(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="01JBROTHER", actor_username="bob")
    _running(case_dir, "01JBROTHER")
    body = error(make_context(cases_dir), "start_extraction", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk_image-001"})
    assert body["error_code"] == "E_STATE_CONFLICT_RUNNING"
    assert "get_operation_status on current_operation_id" in body["message"]
    assert "is_current is false" in body["message"]
    assert spawned.calls == []


def test_start_extraction_description_says_one_lock_taking_operation_runs_at_a_time() -> None:
    from atoami.mcp.operations import START_EXTRACTION_TOOL

    assert "E_STATE_CONFLICT_RUNNING" in START_EXTRACTION_TOOL.description
    assert "get_operation_status" in START_EXTRACTION_TOOL.description
