# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools update-rules`` against its contract (14.9節 STL-062..STL-073, ADR-0132).

Nothing is downloaded or run for real: the upstream commands (Hayabusa's own `update-rules`,
`RECmd --sync`) are the same functions `install`/`update` already call, replaced here exactly the
way `tests/test_setup_tools_contract.py` replaces them for those commands.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from atoami.cli import main
from atoami.tool_setup.handlers.eztools import EZToolsSetupHandler
from atoami.tool_setup.handlers.hayabusa import HayabusaSetupHandler
from atoami.tool_setup.settings import SetupToolsSettings
from atoami.tool_setup.update_rules import (
    RULES_UPDATABLE_TOOLS,
    execute_update_rules,
    plan_update_rules,
    validate_tool_names,
)

SETUP_CONFIG = str(Path("config/setup-tools.yaml"))
SETTINGS = SetupToolsSettings()


def _write_tools_yaml(path: Path, **tools: Path) -> None:
    body = "tools:\n" + "".join(f"  {key}: {value}\n" for key, value in tools.items())
    path.write_text(body, encoding="utf-8")


def _git_head(commit: str) -> dict[str, str]:
    return {".git/HEAD": commit}


def _write_rules_git(rules_dir: Path, commit: str) -> None:
    git_dir = rules_dir / ".git"
    git_dir.mkdir(parents=True, exist_ok=True)
    (git_dir / "HEAD").write_text(commit, encoding="utf-8")


_COMMIT_BEFORE = "a" * 40
_COMMIT_AFTER = "b" * 40


# ---------------------------------------------------------------------------
# STL-062: --tool/--all validation
# ---------------------------------------------------------------------------


def test_tool_and_all_are_mutually_exclusive_and_required(capsys: pytest.CaptureFixture[str]) -> None:
    """STL-062: both omitted and both given are refused with E_INPUT_INVALID."""
    rc = main(["setup-tools", "update-rules", "--setup-config", SETUP_CONFIG, "--dry-run"])
    assert rc == 1
    assert "E_INPUT_INVALID" in capsys.readouterr().err

    rc = main(["setup-tools", "update-rules", "--setup-config", SETUP_CONFIG, "--dry-run", "--tool", "hayabusa", "--all"])
    assert rc == 1
    assert "E_INPUT_INVALID" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["evtx_dump", "pstrings", "rg", "volatility3", "not_a_tool"])
def test_a_name_outside_the_rule_bearing_tools_is_refused(capsys: pytest.CaptureFixture[str], name: str) -> None:
    """STL-062: a ToolName update-rules does not apply to is E_INPUT_INVALID, the same as a wholly unknown name."""
    rc = main(["setup-tools", "update-rules", "--setup-config", SETUP_CONFIG, "--dry-run", "--tool", name])
    assert rc == 1
    stderr = capsys.readouterr().err
    assert "E_INPUT_INVALID" in stderr
    assert name in stderr


def test_all_resolves_to_every_rule_bearing_tool_in_fixed_order() -> None:
    """STL-062, YRS-022: --all is hayabusa, eztools, then yara_forge, matching 11.1節's fixed order."""
    assert RULES_UPDATABLE_TOOLS == ("hayabusa", "eztools", "yara_forge")
    assert validate_tool_names(None, update_all=True) == ["hayabusa", "eztools", "yara_forge"]


# ---------------------------------------------------------------------------
# STL-063: the tool must already be installed
# ---------------------------------------------------------------------------


def test_an_unrecorded_hayabusa_is_refused_before_anything_runs(tmp_path: Path) -> None:
    tools_config = tmp_path / "tools.yaml"
    _write_tools_yaml(tools_config)

    with pytest.raises(ValueError, match="E_SETUP_TOOL_NOT_INSTALLED"):
        execute_update_rules(["hayabusa"], tools_config_path=tools_config, settings=SETTINGS)
    with pytest.raises(ValueError, match="E_SETUP_TOOL_NOT_INSTALLED"):
        plan_update_rules(["hayabusa"], tools_config_path=tools_config)


def test_a_recorded_hayabusa_path_with_no_file_there_is_also_refused(tmp_path: Path) -> None:
    tools_config = tmp_path / "tools.yaml"
    _write_tools_yaml(tools_config, hayabusa=tmp_path / "missing-hayabusa.exe")

    with pytest.raises(ValueError, match="E_SETUP_TOOL_NOT_INSTALLED"):
        execute_update_rules(["hayabusa"], tools_config_path=tools_config, settings=SETTINGS)


def test_an_unrecorded_recmd_is_refused_before_anything_runs(tmp_path: Path) -> None:
    tools_config = tmp_path / "tools.yaml"
    _write_tools_yaml(tools_config)

    with pytest.raises(ValueError, match="E_SETUP_TOOL_NOT_INSTALLED"):
        execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)


def test_a_dotnet_recmd_with_no_recorded_dotnet_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """eztools on Linux additionally needs tools.dotnet recorded."""
    monkeypatch.setattr("atoami.tool_setup.update_rules._require_icu", lambda: None)
    recmd = tmp_path / "RECmd.dll"
    recmd.write_bytes(b"fake")
    tools_config = tmp_path / "tools.yaml"
    _write_tools_yaml(tools_config, recmd=recmd)

    with pytest.raises(ValueError, match="E_SETUP_TOOL_NOT_INSTALLED"):
        execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)


def test_malformed_tools_yaml_is_not_reported_as_not_installed(tmp_path: Path) -> None:
    """Reviewer finding: a config-parsing failure must reach the caller unchanged, not as E_SETUP_TOOL_NOT_INSTALLED."""
    tools_config = tmp_path / "tools.yaml"
    tools_config.write_text("tools: [unterminated\n", encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_FILE_INVALID") as excinfo:
        execute_update_rules(["hayabusa"], tools_config_path=tools_config, settings=SETTINGS)
    assert "E_SETUP_TOOL_NOT_INSTALLED" not in str(excinfo.value)


def test_a_non_mapping_tools_yaml_root_is_not_reported_as_not_installed(tmp_path: Path) -> None:
    """Reviewer finding: the same distinction for a syntactically valid YAML file whose root is not a mapping."""
    tools_config = tmp_path / "tools.yaml"
    tools_config.write_text("- not\n- a\n- mapping\n", encoding="utf-8")

    with pytest.raises(TypeError, match="E_CONFIG_FILE_INVALID") as excinfo:
        execute_update_rules(["hayabusa"], tools_config_path=tools_config, settings=SETTINGS)
    assert "E_SETUP_TOOL_NOT_INSTALLED" not in str(excinfo.value)


def test_dry_run_does_not_require_icu_even_when_recmd_is_a_dll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reviewer finding: --dry-run must preview update-rules on a host lacking libicuuc, same as install/update's own planner."""
    monkeypatch.setattr("atoami.tool_setup.handlers.eztools.find_library", lambda _name: None)
    tools_config = _eztools_fixture(tmp_path, recmd_name="RECmd.dll", with_dotnet=True)

    (step,) = plan_update_rules(["eztools"], tools_config_path=tools_config)

    assert step["tool"] == "eztools"


def test_apply_still_requires_icu_when_recmd_is_a_dll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ICU precondition still applies once update-rules actually runs RECmd, just not during planning."""
    monkeypatch.setattr("atoami.tool_setup.handlers.eztools.find_library", lambda _name: None)
    tools_config = _eztools_fixture(tmp_path, recmd_name="RECmd.dll", with_dotnet=True)

    with pytest.raises(RuntimeError, match="E_SETUP_ICU_NOT_FOUND"):
        execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)


# ---------------------------------------------------------------------------
# STL-064 / STL-065 / STL-066: Hayabusa's own update-rules
# ---------------------------------------------------------------------------


def _hayabusa_fixture(tmp_path: Path, *, with_git: bool = True) -> tuple[Path, Path]:
    executable = tmp_path / "hayabusa.exe"
    executable.write_bytes(b"fake")
    rules_dir = tmp_path / "rules"
    if with_git:
        _write_rules_git(rules_dir, _COMMIT_BEFORE)
    tools_config = tmp_path / "tools.yaml"
    _write_tools_yaml(tools_config, hayabusa=executable)
    return tools_config, rules_dir


def test_hayabusa_update_rules_is_called_once_and_commits_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-064."""
    tools_config, rules_dir = _hayabusa_fixture(tmp_path)
    calls: list[Path] = []

    def _fake_update_rules(executable: Path) -> str:
        calls.append(executable)
        _write_rules_git(rules_dir, _COMMIT_AFTER)
        return "ok"

    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(_fake_update_rules))

    (result,) = execute_update_rules(["hayabusa"], tools_config_path=tools_config, settings=SETTINGS)

    assert len(calls) == 1
    assert result["installed_path"] == (tmp_path / "hayabusa.exe").as_posix()
    assert result["details"] == f"rules_commit_before={_COMMIT_BEFORE};rules_commit_after={_COMMIT_AFTER}"
    assert result["action"] == "update-rules"
    assert result["status"] == "success"


@pytest.mark.parametrize("missing_side", ["before", "after"])
def test_an_unreadable_commit_is_omitted_from_details_without_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing_side: str,
) -> None:
    """STL-065."""
    with_git = missing_side != "before"
    tools_config, rules_dir = _hayabusa_fixture(tmp_path, with_git=with_git)

    def _fake_update_rules(_executable: Path) -> str:
        if missing_side == "after":
            import shutil

            shutil.rmtree(rules_dir / ".git")
        else:
            _write_rules_git(rules_dir, _COMMIT_AFTER)
        return "ok"

    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(_fake_update_rules))

    (result,) = execute_update_rules(["hayabusa"], tools_config_path=tools_config, settings=SETTINGS)

    if missing_side == "before":
        assert result["details"] == f"rules_commit_after={_COMMIT_AFTER}"
    else:
        assert result["details"] == f"rules_commit_before={_COMMIT_BEFORE}"
    assert result["status"] == "success"
    assert "warning" in capsys.readouterr().err


def test_a_failed_update_rules_restores_the_previous_rules_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-066."""
    tools_config, rules_dir = _hayabusa_fixture(tmp_path)
    executable = tmp_path / "hayabusa.exe"
    config_before = tools_config.read_text(encoding="utf-8")

    def _failing_update_rules(_executable: Path) -> str:
        (rules_dir / "partial-write").write_text("corrupt", encoding="utf-8")
        msg = "E_SETUP_INSTALL_FAILED: hayabusa update-rules failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(_failing_update_rules))

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        execute_update_rules(["hayabusa"], tools_config_path=tools_config, settings=SETTINGS)

    assert (rules_dir / ".git" / "HEAD").read_text(encoding="utf-8") == _COMMIT_BEFORE
    assert not (rules_dir / "partial-write").exists()
    assert executable.read_bytes() == b"fake"
    assert tools_config.read_text(encoding="utf-8") == config_before


# ---------------------------------------------------------------------------
# STL-067 / STL-068 / STL-069: RECmd --sync
# ---------------------------------------------------------------------------


def _eztools_fixture(tmp_path: Path, *, recmd_name: str = "RECmd.exe", with_dotnet: bool = False) -> Path:
    recmd = tmp_path / recmd_name
    recmd.write_bytes(b"fake")
    (tmp_path / "BatchExamples").mkdir()
    (tmp_path / "BatchExamples" / "DFIRBatch.reb").write_text("original batch", encoding="utf-8")
    (tmp_path / "RECmd.runtimeconfig.json").write_text(
        json.dumps({"runtimeOptions": {"framework": {"name": "Microsoft.NETCore.App", "version": "10.0.0"}}}),
        encoding="utf-8",
    )
    tools_config = tmp_path / "tools.yaml"
    if with_dotnet:
        dotnet = tmp_path / "dotnet"
        dotnet.write_bytes(b"fake")
        _write_tools_yaml(tools_config, recmd=recmd, dotnet=dotnet)
    else:
        _write_tools_yaml(tools_config, recmd=recmd)
    return tools_config


def test_eztools_sync_is_called_once_and_reports_no_sync_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-067 (Windows-shaped: recmd is not a .dll, no dotnet needed)."""
    tools_config = _eztools_fixture(tmp_path)
    calls: list[list[str]] = []

    def _fake_sync(command: list[str], *, runtimeconfig: Path, linux: bool, dotnet_version: str | None) -> None:  # noqa: ARG001 -- runtimeconfig matches the real signature
        calls.append(command)
        assert linux is False
        assert dotnet_version is None

    monkeypatch.setattr(EZToolsSetupHandler, "_sync_recmd", staticmethod(_fake_sync))

    (result,) = execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)

    assert calls == [[str(tmp_path / "RECmd.exe"), "--sync"]]
    assert result["installed_path"] == (tmp_path / "RECmd.exe").as_posix()
    assert result["details"] == ""


def test_eztools_sync_on_linux_runs_recmd_through_the_recorded_dotnet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-067 (Linux-shaped: RECmd.dll, dotnet recorded and required)."""
    monkeypatch.setattr("atoami.tool_setup.update_rules._require_icu", lambda: None)
    tools_config = _eztools_fixture(tmp_path, recmd_name="RECmd.dll", with_dotnet=True)
    calls: list[list[str]] = []

    def _fake_sync(command: list[str], *, runtimeconfig: Path, linux: bool, dotnet_version: str | None) -> None:  # noqa: ARG001 -- runtimeconfig matches the real signature
        calls.append(command)
        assert linux is True
        assert dotnet_version is None

    monkeypatch.setattr(EZToolsSetupHandler, "_sync_recmd", staticmethod(_fake_sync))

    (result,) = execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)

    assert calls == [[str(tmp_path / "dotnet"), str(tmp_path / "RECmd.dll"), "--sync"]]
    assert result["details"] == ""


def test_dotnet_not_found_stops_without_touching_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-068 (ADR-0211): the host's "no runtime" exit is ``E_SETUP_DOTNET_NOT_FOUND``; the host never started, so ``BatchExamples/`` is as it was."""
    tools_config = _eztools_fixture(tmp_path)

    def _fake_sync(_command: list[str], *, runtimeconfig: Path, linux: bool, dotnet_version: str | None) -> None:  # noqa: ARG001 -- stand-in matches the real signature
        msg = "E_SETUP_DOTNET_NOT_FOUND: Microsoft.NETCore.App 10.0.0 is not available"
        raise RuntimeError(msg)

    monkeypatch.setattr(EZToolsSetupHandler, "_sync_recmd", staticmethod(_fake_sync))

    with pytest.raises(RuntimeError, match="^E_SETUP_DOTNET_NOT_FOUND"):
        execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)

    assert (tmp_path / "BatchExamples" / "DFIRBatch.reb").read_text(encoding="utf-8") == "original batch"


def test_a_sync_failure_restores_the_previous_batch_examples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-069."""
    tools_config = _eztools_fixture(tmp_path)
    recmd = tmp_path / "RECmd.exe"
    config_before = tools_config.read_text(encoding="utf-8")

    def _failing_sync(_command: list[str], *, runtimeconfig: Path, linux: bool, dotnet_version: str | None) -> None:  # noqa: ARG001 -- stand-in matches the real signature
        (tmp_path / "BatchExamples" / "DFIRBatch.reb").write_text("corrupted", encoding="utf-8")
        msg = "E_SETUP_RECMD_SYNC_FAILED: RECmd --sync exited 1"
        raise RuntimeError(msg)

    monkeypatch.setattr(EZToolsSetupHandler, "_sync_recmd", staticmethod(_failing_sync))

    with pytest.raises(RuntimeError, match="E_SETUP_RECMD_SYNC_FAILED"):
        execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)

    assert (tmp_path / "BatchExamples" / "DFIRBatch.reb").read_text(encoding="utf-8") == "original batch"
    assert recmd.read_bytes() == b"fake"
    assert tools_config.read_text(encoding="utf-8") == config_before


# ---------------------------------------------------------------------------
# STL-070: --all stops at the first failure, in fixed order
# ---------------------------------------------------------------------------


def test_all_stops_at_the_first_failure_in_fixed_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-070: hayabusa before eztools; a failing hayabusa means eztools never runs."""
    (tmp_path / "haya").mkdir()
    (tmp_path / "ez").mkdir()
    hayabusa_config, _rules_dir = _hayabusa_fixture(tmp_path / "haya")
    eztools_config = _eztools_fixture(tmp_path / "ez")
    # A single tools.yaml recording both, so one execute_update_rules call can order them.
    tools_config = tmp_path / "tools.yaml"
    _write_tools_yaml(tools_config, hayabusa=tmp_path / "haya" / "hayabusa.exe", recmd=tmp_path / "ez" / "RECmd.exe")
    _ = (hayabusa_config, eztools_config)

    def _failing_update_rules(_executable: Path) -> str:
        msg = "E_SETUP_INSTALL_FAILED: boom"
        raise RuntimeError(msg)

    eztools_calls: list[str] = []
    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(_failing_update_rules))
    monkeypatch.setattr(EZToolsSetupHandler, "_sync_recmd", staticmethod(lambda *a, **k: eztools_calls.append("called") or True))  # noqa: ARG005

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        execute_update_rules(["hayabusa", "eztools"], tools_config_path=tools_config, settings=SETTINGS)

    assert eztools_calls == []


def test_eztools_alone_never_touches_hayabusa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-070: selecting one tool leaves the other alone, even when both are recorded."""
    tools_config = _eztools_fixture(tmp_path)
    _write_rules_git(tmp_path / "rules", _COMMIT_BEFORE)  # would be touched if hayabusa ran

    hayabusa_calls: list[str] = []
    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(lambda _p: hayabusa_calls.append("called")))
    monkeypatch.setattr(EZToolsSetupHandler, "_sync_recmd", staticmethod(lambda *a, **k: True))  # noqa: ARG005

    execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)

    assert hayabusa_calls == []


# ---------------------------------------------------------------------------
# STL-071: config/recmd_batches/ is out of scope
# ---------------------------------------------------------------------------


def test_repository_recmd_batches_are_never_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-071: update-rules never reads or writes config/recmd_batches/."""
    tools_config = _eztools_fixture(tmp_path)
    monkeypatch.setattr(EZToolsSetupHandler, "_sync_recmd", staticmethod(lambda *a, **k: True))  # noqa: ARG005

    batches_dir = Path("config/recmd_batches")
    before = {p: p.read_bytes() for p in batches_dir.rglob("*") if p.is_file()} if batches_dir.is_dir() else {}

    execute_update_rules(["eztools"], tools_config_path=tools_config, settings=SETTINGS)

    after = {p: p.read_bytes() for p in batches_dir.rglob("*") if p.is_file()} if batches_dir.is_dir() else {}
    assert after == before


# ---------------------------------------------------------------------------
# STL-072: --dry-run
# ---------------------------------------------------------------------------


def test_dry_run_reports_steps_without_running_anything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """STL-072."""
    tools_config, rules_dir = _hayabusa_fixture(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(lambda _p: calls.append("called")))

    rc = main(
        [
            "setup-tools",
            "update-rules",
            "--setup-config",
            SETUP_CONFIG,
            "--tools-config",
            str(tools_config),
            "--tool",
            "hayabusa",
            "--dry-run",
        ],
    )

    assert rc == 0
    assert calls == []
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"
    assert payload["action"] == "setup-tools-update-rules"
    (step,) = payload["steps"]
    assert set(step) == {"tool", "action", "summary"}
    assert step["tool"] == "hayabusa"
    assert step["action"] == "update-rules"
    assert (rules_dir / ".git" / "HEAD").read_text(encoding="utf-8") == _COMMIT_BEFORE


def test_dry_run_still_checks_that_the_tool_is_installed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """STL-063/STL-072: a missing record fails --dry-run the same way it fails apply."""
    tools_config = tmp_path / "tools.yaml"
    _write_tools_yaml(tools_config)

    rc = main(
        ["setup-tools", "update-rules", "--setup-config", SETUP_CONFIG, "--tools-config", str(tools_config), "--tool", "hayabusa", "--dry-run"],
    )

    assert rc == 1
    assert "E_SETUP_TOOL_NOT_INSTALLED" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# STL-073: apply JSON shape
# ---------------------------------------------------------------------------


def test_apply_result_shape_has_no_artifacts_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """STL-073."""
    tools_config, _rules_dir = _hayabusa_fixture(tmp_path)
    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(lambda _p: "ok"))

    rc = main(
        [
            "setup-tools",
            "update-rules",
            "--setup-config",
            SETUP_CONFIG,
            "--tools-config",
            str(tools_config),
            "--tool",
            "hayabusa",
        ],
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "apply"
    assert payload["action"] == "setup-tools-update-rules"
    (result,) = payload["results"]
    assert set(result) == {"tool", "action", "status", "installed_path", "details"}
    assert result["action"] == "update-rules"
