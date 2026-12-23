# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Completion logging shared by `run` and `reanalyze` (docs/design/07-job-scheduler.md)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from atoami.cli.background import OperationContext
from atoami.cli.case_run import record_case_run_failure, record_case_run_success, resolve_tool_paths
from atoami.core.resolver import ResolvedRunTask
from atoami.core.store import load_case_status
from atoami.vocabulary import ArtifactType

CASE_ID = "IR-CASE-RUN-001"
LOG_WRITE_WARNING = "W_OPERATION_LOG_WRITE_FAILED"


@pytest.fixture
def operation(tmp_path: Path) -> OperationContext:
    case_dir = tmp_path / CASE_ID
    case_dir.mkdir(parents=True)
    return OperationContext(
        case_id=CASE_ID,
        case_dir=case_dir,
        operation_id="op-1",
        actor_username="tester",
        actor_origin="cli",
        adopt_reservation=False,
    )


def _fail_the_log_write(monkeypatch) -> None:
    """Make the best-effort operation log report that it could not record the entry."""
    monkeypatch.setattr(
        "atoami.core.operation_log.append_operation_entry",
        lambda **_kwargs: LOG_WRITE_WARNING,
    )


def test_a_successful_run_surfaces_a_failed_log_write(operation: OperationContext, monkeypatch) -> None:
    """An incomplete audit trail must be visible on a run that otherwise looks clean."""
    _fail_the_log_write(monkeypatch)

    record_case_run_success(operation, "case run completed")

    assert LOG_WRITE_WARNING in load_case_status(operation.case_dir, CASE_ID).warnings


def test_a_failed_run_surfaces_a_failed_log_write(operation: OperationContext, monkeypatch) -> None:
    _fail_the_log_write(monkeypatch)

    record_case_run_failure(operation, "E_TOOL_EXEC_FAILED: hayabusa exited with code 2")

    assert LOG_WRITE_WARNING in load_case_status(operation.case_dir, CASE_ID).warnings


def test_a_failure_is_logged_with_the_error_code_from_its_message(operation: OperationContext, monkeypatch) -> None:
    recorded: dict[str, object] = {}

    def _capture(**kwargs: object) -> None:
        recorded.update(kwargs)

    monkeypatch.setattr("atoami.core.operation_log.append_operation_entry", _capture)

    record_case_run_failure(operation, "E_TOOL_EXEC_FAILED: hayabusa exited with code 2")

    assert recorded["result_status"] == "failed"
    assert recorded["error_code"] == "E_TOOL_EXEC_FAILED"
    assert recorded["retryable"] is False
    assert recorded["operation_id"] == "op-1"


def test_a_success_is_logged_without_an_error_code(operation: OperationContext, monkeypatch) -> None:
    recorded: dict[str, object] = {}

    def _capture(**kwargs: object) -> None:
        recorded.update(kwargs)

    monkeypatch.setattr("atoami.core.operation_log.append_operation_entry", _capture)

    record_case_run_success(operation, "case run completed")

    assert recorded["result_status"] == "success"
    assert recorded["error_code"] is None
    assert recorded["retryable"] is None


# ---------------------------------------------------------------------------
# tools.dotnet is required only for a .dll tool (docs/design/05「run時のtools必須条件」)
# ---------------------------------------------------------------------------


def _lecmd_task(tmp_path: Path) -> ResolvedRunTask:
    return ResolvedRunTask(
        host_id="host-1",
        artifact_id="lnk-001",
        artifact_type=ArtifactType.LNK_DIR,
        artifact_path=tmp_path / "lnk",
        capability="lnk_access",
        runner_name="atoami.runners.lnk.lecmd.LECmdRunner",
    )


def _tools_yaml(tmp_path: Path, tools: dict[str, str]) -> Path:
    path = tmp_path / "tools.yaml"
    path.write_text(yaml.safe_dump({"tools": tools}), encoding="utf-8")
    return path


def test_a_dll_tool_requires_tools_dotnet(tmp_path: Path) -> None:
    tools_yaml = _tools_yaml(tmp_path, {"lecmd": "/opt/tools/eztools/net/LECmd.dll"})

    with pytest.raises(ValueError, match=r"^E_CONFIG_TOOL_DOTNET_REQUIRED"):
        resolve_tool_paths([_lecmd_task(tmp_path)], tools_yaml)


def test_a_dll_tool_is_resolved_together_with_tools_dotnet(tmp_path: Path) -> None:
    tools_yaml = _tools_yaml(tmp_path, {"lecmd": "/opt/tools/eztools/net/LECmd.dll", "dotnet": "/opt/tools/eztools/dotnet/dotnet"})

    assert resolve_tool_paths([_lecmd_task(tmp_path)], tools_yaml) == {
        "lecmd": Path("/opt/tools/eztools/net/LECmd.dll"),
        "dotnet": Path("/opt/tools/eztools/dotnet/dotnet"),
    }


def test_an_executable_tool_needs_no_tools_dotnet(tmp_path: Path) -> None:
    tools_yaml = _tools_yaml(tmp_path, {"lecmd": "C:/Tools/eztools/net/LECmd.exe"})

    assert resolve_tool_paths([_lecmd_task(tmp_path)], tools_yaml) == {"lecmd": Path("C:/Tools/eztools/net/LECmd.exe")}
