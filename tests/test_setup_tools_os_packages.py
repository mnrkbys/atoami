# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The OS-package check that opens every ``install`` and ``update`` (14章 STL-075, STL-074, ADR-0210).

The handlers are replaced by stand-ins that report what the host lacks and record what they were asked to install, so what is
checked is the orchestrator's rule: ask every targeted tool first, count a tool once, and install nothing when anything is missing.
"""

# ruff: noqa: S101

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from atoami.tool_setup import base
from atoami.tool_setup.base import ExecutionResult, ToolSetupHandler, os_packages_error, run_setup_step
from atoami.tool_setup.orchestrator import ToolSetupOrchestrator
from atoami.tool_setup.settings import SetupToolsSettings
from tests.subprocess_support import patch_subprocess

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.tool_setup.base import PlannedStep, SetupAction, ToolName


class _Stub(ToolSetupHandler):
    def __init__(self, name: ToolName, problems: list[str], *, unavailable: str | None = None) -> None:
        super().__init__(SetupToolsSettings())
        self._name = name
        self._problems = problems
        self._unavailable = unavailable
        self.asked = 0
        self.installed = 0

    @property
    def tool(self) -> ToolName:
        return self._name

    def unavailable_reason(self) -> str | None:
        return self._unavailable

    def os_requirement_problems(self) -> list[str]:
        self.asked += 1
        return self._problems

    def plan_install(self) -> PlannedStep:
        raise AssertionError

    def plan_update(self) -> PlannedStep:
        raise AssertionError

    def _install_or_update(self, *, action: SetupAction, tools_root: Path, config_path: Path) -> ExecutionResult:  # noqa: ARG002
        self.installed += 1
        return ExecutionResult(tool=self._name, action=action, status="success", installed_path="", details="")


_ICU = "E_SETUP_ICU_NOT_FOUND: no ICU"
_USB = "E_SETUP_LIBUSB_NOT_FOUND: no libusb"
_DIE = "E_SETUP_DIE_NOT_FOUND: no diec"


def _orchestrator(*stubs: _Stub) -> ToolSetupOrchestrator:
    orchestrator = ToolSetupOrchestrator(SetupToolsSettings())
    orchestrator._handlers = {stub.tool: stub for stub in stubs}  # noqa: SLF001 -- the tools are replaced by stand-ins
    return orchestrator


def _run(orchestrator: ToolSetupOrchestrator, tools: list[ToolName], tmp_path: Path, action: SetupAction = "install") -> list[ExecutionResult]:
    return orchestrator.execute(action, tools, tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")


@pytest.mark.parametrize("action", ["install", "update"])
def test_several_missing_requirements_are_listed_together_and_nothing_is_installed(tmp_path: Path, action: SetupAction) -> None:
    first, die, eztools = _Stub("hayabusa", []), _Stub("die", [_DIE]), _Stub("eztools", [_ICU])
    orchestrator = _orchestrator(first, die, eztools, _Stub("memprocfs", [_USB]))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_OS_PACKAGES_MISSING: 3 ") as raised:
        _run(orchestrator, ["hayabusa", "die", "eztools", "memprocfs"], tmp_path, action)

    lines = str(raised.value).splitlines()[1:]
    assert lines == [f"- {_DIE}", f"- {_ICU}", f"- {_USB}"]
    assert first.installed == die.installed == eztools.installed == 0
    assert not (tmp_path / "tools").exists()


def test_one_missing_requirement_is_raised_with_its_own_code(tmp_path: Path) -> None:
    first = _Stub("hayabusa", [])
    orchestrator = _orchestrator(first, _Stub("eztools", [_ICU]))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_ICU_NOT_FOUND: no ICU$"):
        _run(orchestrator, ["hayabusa", "eztools"], tmp_path)

    assert first.installed == 0


def test_only_the_named_tools_are_asked(tmp_path: Path) -> None:
    hayabusa, die = _Stub("hayabusa", []), _Stub("die", [_DIE])
    orchestrator = _orchestrator(hayabusa, die)

    (result,) = _run(orchestrator, ["hayabusa"], tmp_path)

    assert result.tool == "hayabusa"
    # Twice for the named tool: the orchestrator's check and the one that opens its own ``install``.
    assert (hayabusa.asked, die.asked) == (2, 0)


def test_a_tool_named_twice_is_counted_once_and_still_runs_in_the_given_order(tmp_path: Path) -> None:
    memprocfs, hayabusa = _Stub("memprocfs", [_USB]), _Stub("hayabusa", [])
    orchestrator = _orchestrator(hayabusa, memprocfs)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_LIBUSB_NOT_FOUND: no libusb$"):
        _run(orchestrator, ["memprocfs", "memprocfs"], tmp_path)

    assert memprocfs.asked == 1
    memprocfs._problems = []  # noqa: SLF001
    results = _run(orchestrator, ["memprocfs", "hayabusa", "memprocfs"], tmp_path)
    assert [result.tool for result in results] == ["memprocfs", "hayabusa", "memprocfs"]


def test_a_tool_this_host_cannot_install_is_not_asked(tmp_path: Path) -> None:
    unavailable = _Stub("memprocfs", [_USB], unavailable="E_SETUP_NOT_IMPLEMENTED: no wheel")
    orchestrator = _orchestrator(_Stub("hayabusa", []), unavailable)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_IMPLEMENTED"):
        _run(orchestrator, ["hayabusa", "memprocfs"], tmp_path)

    assert unavailable.asked == 0


def test_a_run_whose_requirements_are_met_installs_every_tool(tmp_path: Path) -> None:
    stubs = [_Stub("hayabusa", []), _Stub("die", [])]

    results = _run(_orchestrator(*stubs), ["hayabusa", "die"], tmp_path)

    assert [result.tool for result in results] == ["hayabusa", "die"]
    assert [stub.installed for stub in stubs] == [1, 1]


def test_a_handler_used_alone_stops_the_same_way(tmp_path: Path) -> None:
    stub = _Stub("die", [_DIE])

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIE_NOT_FOUND"):
        stub.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert stub.installed == 0


def test_no_problem_is_no_error() -> None:
    assert os_packages_error([]) is None


# --- STL-074: a Windows start that fails because a DLL is missing -----------------------------------------------------------


def _fake_run(monkeypatch: pytest.MonkeyPatch, *, returncode: int, stdout: str = "", stderr: str = "") -> None:
    patch_subprocess(
        monkeypatch,
        base,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr),
    )


def test_a_start_that_fails_for_a_missing_dll_without_output_names_the_dll_and_the_redistributable(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, returncode=0xC0000135)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: evtx_dump did not start: a DLL the tool needs was not found") as raised:
        run_setup_step(
            ["evtx_dump.exe", "--version"], tool="evtx_dump", stage="version", failure_message="E_SETUP_INSTALL_FAILED: evtx_dump did not start"
        )

    assert "vcruntime140.dll" in str(raised.value)
    assert "Visual C++ Redistributable" in str(raised.value)


def test_the_same_exit_with_output_keeps_the_output(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, returncode=0xC0000135, stderr="the loader said something")

    with pytest.raises(RuntimeError, match=r"did not start: the loader said something$"):
        run_setup_step(["x.exe"], tool="evtx_dump", stage="version", failure_message="E_SETUP_INSTALL_FAILED: evtx_dump did not start")


def test_another_exit_without_output_is_an_unknown_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, returncode=3)

    with pytest.raises(RuntimeError, match=r"did not start: unknown error$"):
        run_setup_step(["x.exe"], tool="evtx_dump", stage="version", failure_message="E_SETUP_INSTALL_FAILED: evtx_dump did not start")
