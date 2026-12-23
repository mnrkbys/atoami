# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from textwrap import dedent

import pytest
import yaml

from atoami.cli import _common, case_commands, main
from atoami.config import current_platform, save_tool_path
from atoami.core.case import canonicalize_case_request, load_case_manifest, save_case_manifest
from atoami.core.operation_log import append_operation_entry
from atoami.core.run_lock import reserve_run_lock
from atoami.core.store import TaskResult, TaskStatus, load_case_status
from atoami.tool_setup.base import ExecutionResult
from atoami.tool_setup.handlers.capa import CapaSetupHandler
from atoami.tool_setup.handlers.cyberchef import CyberchefSetupHandler
from atoami.tool_setup.handlers.die import DieSetupHandler
from atoami.tool_setup.handlers.evtx_dump import EvtxDumpSetupHandler
from atoami.tool_setup.handlers.eztools import EZToolsSetupHandler
from atoami.tool_setup.handlers.floss import FlossSetupHandler
from atoami.tool_setup.handlers.hayabusa import HayabusaSetupHandler
from atoami.tool_setup.handlers.memprocfs import MemProcFSSetupHandler
from atoami.tool_setup.handlers.pstrings import PstringsSetupHandler
from atoami.tool_setup.handlers.rg import RgSetupHandler
from atoami.tool_setup.handlers.sevenzip import SevenZipSetupHandler
from atoami.tool_setup.handlers.speakeasy import SpeakeasySetupHandler
from atoami.tool_setup.handlers.volatility3 import Volatility3SetupHandler
from atoami.tool_setup.handlers.yara_forge import YaraForgeSetupHandler
from atoami.tool_setup.handlers.yara_x import YaraXSetupHandler
from atoami.tool_setup.orchestrator import ToolSetupOrchestrator
from atoami.tool_setup.settings import SetupToolsSettings
from atoami.version import get_version
from atoami.vocabulary import ArtifactType, HostOS
from tests.fake_tool import clean_run
from tests.hayabusa_support import write_verbose
from tests.setup_lock_support import FakeUv, write_requirements_file
from tests.subprocess_support import patch_subprocess


def _stale_task_result(host_id: str, artifact_id: str, capability: str, runner: str) -> TaskResult:
    """Build a completed TaskResult standing in for stale status data left by an earlier run."""
    return TaskResult(
        task_id=f"{host_id}-{artifact_id}-{capability}-{runner}",
        runner=runner,
        capability=capability,
        artifact_id=artifact_id,
        host_id=host_id,
        status="completed",
    )


EXPECTED_MAX_WORKERS = 3
EXPECTED_MAX_WORKERS_AUTO = 8
EXPECTED_MAX_WORKERS_CLAMPED = 4
MIN_FORCE_RERUN_COUNT = 2


@pytest.fixture
def host_has_the_os_packages(monkeypatch: pytest.MonkeyPatch) -> None:
    """For a test that stubs every handler: what this host lacks of OS packages (``diec``, a .NET runtime) is not what it is about."""
    monkeypatch.setattr(ToolSetupOrchestrator, "_require_os_packages", lambda _self, _tools: None)


def _create_case_with_single_evtx_artifact(*, cases_dir: Path, case_id: str, evtx_dir: Path) -> None:
    rc_create = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            case_id,
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc_create == 0

    rc_add_host = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc_add_host == 0

    rc_add_artifact = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(evtx_dir),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc_add_artifact == 0


def _parse_z_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def test_cli_version_prints_project_version(capsys: object) -> None:
    rc = main(["version"])

    assert rc == 0
    assert capsys.readouterr().out.strip() == get_version()


def test_cli_top_level_help_has_generic_description(capsys: object) -> None:
    with pytest.raises(SystemExit, match="0"):
        main(["-h"])

    stdout = capsys.readouterr().out
    assert "Manage investigation cases and process supported artifacts." in stdout


def test_cli_top_level_help_has_generic_subcommand_summaries(capsys: object) -> None:
    with pytest.raises(SystemExit, match="0"):
        main(["-h"])

    stdout = " ".join(capsys.readouterr().out.split())
    assert "Create a canonical case manifest (metadata only)." in stdout
    assert "Run case processing for artifacts defined in the case manifest." in stdout


def test_cli_run_help_has_generic_config_description(capsys: object) -> None:
    with pytest.raises(SystemExit, match="0"):
        main(["run", "-h"])

    stdout = " ".join(capsys.readouterr().out.split())
    assert "Path to runtime config.yaml for outputs/capabilities settings." in stdout


def test_cli_run_passes_max_workers_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-MAX-WORKERS"
    rc_create = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc_create == 0

    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")

    captured: dict[str, int] = {}

    def _fake_run_case_schedule(**kwargs: object) -> None:
        captured["max_workers"] = int(kwargs["max_workers"])

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _fake_run_case_schedule)
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: EXPECTED_MAX_WORKERS + 1)

    rc = main(
        [
            "run",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--max-workers",
            str(EXPECTED_MAX_WORKERS),
        ],
    )

    assert rc == 0
    assert captured["max_workers"] == EXPECTED_MAX_WORKERS


def test_cli_run_rejects_invalid_max_workers(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-MAX-WORKERS-INVALID"
    rc_create = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc_create == 0

    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")

    rc = main(
        [
            "run",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--max-workers",
            "0",
        ],
    )

    assert rc == 1


def test_cli_run_fails_when_runtime_config_file_is_missing(tmp_path: Path, capsys: object) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-MISSING-RUNTIME-CONFIG"
    rc_create = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc_create == 0

    missing_config = tmp_path / "missing-config.yaml"
    rc = main(
        [
            "run",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(missing_config),
        ],
    )

    assert rc == 1
    assert "E_CONFIG_FILE_NOT_FOUND" in capsys.readouterr().err


def test_cli_run_fails_when_tools_config_file_is_missing(tmp_path: Path, capsys: object) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-MISSING-TOOLS-CONFIG"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id=case_id, evtx_dir=evtx_dir)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        (
            "capabilities:\n"
            "  event_timeline:\n"
            "    artifact_types: [evtx_dir]\n"
            "    runners:\n"
            "      - class: atoami.runners.evtx.hayabusa.HayabusaRunner\n"
            "        os: [windows]\n"
            "        enabled: true\n"
        ),
        encoding="utf-8",
    )
    missing_tools_config = tmp_path / "missing-tools.yaml"
    rc = main(
        [
            "run",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(missing_tools_config),
        ],
    )

    assert rc == 1
    assert "E_CONFIG_FILE_NOT_FOUND" in capsys.readouterr().err


def test_cli_run_names_the_setting_when_a_required_tool_is_unset(tmp_path: Path, capsys: object) -> None:
    """7章: 欠落時は`missing_tool_error`でfail-fastする。ツールキーだけでは直し方が伝わらない。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-TOOL-UNSET"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id=case_id, evtx_dir=evtx_dir)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        (
            "capabilities:\n"
            "  event_timeline:\n"
            "    artifact_types: [evtx_dir]\n"
            "    runners:\n"
            "      - class: atoami.runners.evtx.hayabusa.HayabusaRunner\n"
            "        os: [windows]\n"
            "        enabled: true\n"
        ),
        encoding="utf-8",
    )
    tools_config = tmp_path / "tools.yaml"
    tools_config.write_text("tools: {}\n", encoding="utf-8")

    rc = main(
        [
            "run",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_config),
        ],
    )

    assert rc == 1
    assert "E_CONFIG_TOOL_HAYABUSA_REQUIRED" in capsys.readouterr().err


def test_cli_run_neither_requires_the_tool_of_nor_runs_a_runner_run_on_excludes(tmp_path: Path) -> None:
    """5章「run時のtools必須条件」・6章: a runner meant for another platform needs no tools key.

    The capability is recorded as skipped for the platform, not as a configuration error:
    the same config.yaml is correct on the platform it names.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-RUN-ON"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id=case_id, evtx_dir=evtx_dir)

    other_platform = "linux" if current_platform() == HostOS.WINDOWS else "windows"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        (
            "capabilities:\n"
            "  event_timeline:\n"
            "    artifact_types: [evtx_dir]\n"
            "    runners:\n"
            "      - class: atoami.runners.evtx.hayabusa.HayabusaRunner\n"
            "        os: [windows]\n"
            f"        run_on: [{other_platform}]\n"
            "        enabled: true\n"
        ),
        encoding="utf-8",
    )
    tools_config = tmp_path / "tools.yaml"
    tools_config.write_text("tools: {}\n", encoding="utf-8")

    rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path), "--tools-config", str(tools_config)])

    assert rc == 0
    result = load_case_status(cases_dir / case_id, case_id).results["host-1"]["evtx-001"]["event_timeline"][
        "atoami.runners.evtx.hayabusa.HayabusaRunner"
    ]
    assert (result.status, result.error_code) == ("skipped", "E_NO_RUNNER_FOR_PLATFORM")


def test_cli_run_uses_auto_max_workers_from_default_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-MAX-WORKERS-AUTO"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id=case_id, evtx_dir=evtx_dir)

    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")

    captured: dict[str, int] = {}

    def _fake_run_case_schedule(**kwargs: object) -> None:
        captured["max_workers"] = int(kwargs["max_workers"])

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _fake_run_case_schedule)
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: 9)

    rc = main(
        [
            "run",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
        ],
    )

    assert rc == 0
    assert captured["max_workers"] == EXPECTED_MAX_WORKERS_AUTO


def test_cli_run_clamps_max_workers_override_to_cpu_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-MAX-WORKERS-CLAMP"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id=case_id, evtx_dir=evtx_dir)

    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")

    captured: dict[str, int] = {}

    def _fake_run_case_schedule(**kwargs: object) -> None:
        captured["max_workers"] = int(kwargs["max_workers"])

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _fake_run_case_schedule)
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: 4)

    rc = main(
        [
            "run",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--max-workers",
            "64",
        ],
    )

    assert rc == 0
    assert captured["max_workers"] == EXPECTED_MAX_WORKERS_CLAMPED


def test_cli_run_clamps_config_max_workers_to_cpu_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-CLI-MAX-WORKERS-CONFIG-CLAMP"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id=case_id, evtx_dir=evtx_dir)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent("""
    concurrency:
      max_workers: 64
    """).strip()
        + "\n",
        encoding="utf-8",
    )

    captured: dict[str, int] = {}

    def _fake_run_case_schedule(**kwargs: object) -> None:
        captured["max_workers"] = int(kwargs["max_workers"])

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _fake_run_case_schedule)
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: 4)

    rc = main(
        [
            "run",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
        ],
    )

    assert rc == 0
    assert captured["max_workers"] == EXPECTED_MAX_WORKERS_CLAMPED


def test_cli_setup_tools_list_uses_default_sources(capsys: object) -> None:
    rc = main(["setup-tools", "list"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "setup-tools-list"
    assert payload["supported_tools"] == [
        "hayabusa",
        "evtx_dump",
        "pstrings",
        "rg",
        "yara_x",
        "yara_forge",
        "capa",
        "floss",
        "die",
        "cyberchef",
        "eztools",
        "volatility3",
        "speakeasy",
        "memprocfs",
        "sevenzip",
    ]
    assert payload["sources"]["hayabusa"].startswith("https://github.com/Yamato-Security/")
    assert payload["sources"]["evtx_dump"].startswith("https://github.com/omerbenamram/")
    # 11.1節「出力」: a string on Windows, an object naming the zip base URL and the runtime on Linux.
    eztools = payload["sources"]["eztools"]
    eztools_url = eztools if isinstance(eztools, str) else eztools["download_base_url"]
    assert eztools_url.startswith("https://download.ericzimmermanstools.com/")
    assert payload["sources"]["volatility3"]["pip_package"] == "volatility3"
    assert payload["sources"]["volatility3"]["extra_pip_packages"] == ["pycryptodome<4", "yara-python", "capstone", "pypykatz"]
    assert payload["sources"]["speakeasy"]["pip_package"] == "speakeasy-emulator"
    assert payload["sources"]["speakeasy"]["sdist_packages"] == [
        {"name": "lznt1", "version": "0.2", "sha256": "fdc59b57d462003038d572b17e165aa3c8f91a33df68948a344969a2896bc2ea"},
    ]
    assert payload["sources"]["memprocfs"] == {"release_url": "https://github.com/ufrisk/MemProcFS/releases"}


def test_cli_setup_tools_install_dry_run_all(capsys: object) -> None:
    rc = main(["setup-tools", "install", "--all", "--dry-run"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"
    assert payload["action"] == "setup-tools-install"
    assert [step["tool"] for step in payload["steps"]] == [
        "hayabusa",
        "evtx_dump",
        "pstrings",
        "rg",
        "yara_x",
        "yara_forge",
        "capa",
        "floss",
        "die",
        "cyberchef",
        "eztools",
        "volatility3",
        "speakeasy",
        "memprocfs",
        "sevenzip",
    ]
    assert all(step["action"] == "install" for step in payload["steps"])


def test_cli_setup_tools_update_dry_run_all(capsys: object) -> None:
    rc = main(["setup-tools", "update", "--all", "--dry-run"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"
    assert payload["action"] == "setup-tools-update"
    assert [step["tool"] for step in payload["steps"]] == [
        "hayabusa",
        "evtx_dump",
        "pstrings",
        "rg",
        "yara_x",
        "yara_forge",
        "capa",
        "floss",
        "die",
        "cyberchef",
        "eztools",
        "volatility3",
        "speakeasy",
        "memprocfs",
        "sevenzip",
    ]
    assert all(step["action"] == "update" for step in payload["steps"])


def test_cli_setup_tools_install_requires_tool_or_all() -> None:
    rc = main(["setup-tools", "install", "--dry-run"])

    assert rc == 1


def test_cli_setup_tools_update_requires_tool_or_all() -> None:
    rc = main(["setup-tools", "update", "--dry-run"])

    assert rc == 1


def test_cli_setup_tools_list_fails_when_setup_config_file_is_missing(tmp_path: Path, capsys: object) -> None:
    missing_setup_config = tmp_path / "missing-setup.yaml"
    rc = main(
        [
            "setup-tools",
            "list",
            "--setup-config",
            str(missing_setup_config),
        ],
    )

    assert rc == 1
    assert "E_SETUP_CONFIG_NOT_FOUND" in capsys.readouterr().err


def test_cli_setup_tools_install_fails_when_setup_config_file_is_missing(tmp_path: Path, capsys: object) -> None:
    missing_setup_config = tmp_path / "missing-setup.yaml"
    rc = main(
        [
            "setup-tools",
            "install",
            "--tool",
            "volatility3",
            "--setup-config",
            str(missing_setup_config),
            "--dry-run",
        ],
    )

    assert rc == 1
    assert "E_SETUP_CONFIG_NOT_FOUND" in capsys.readouterr().err


def test_cli_setup_tools_install_dry_run_ignores_missing_tools_config(tmp_path: Path, capsys: object) -> None:
    setup_config = tmp_path / "setup-tools.yaml"
    setup_config.write_text("{}\n", encoding="utf-8")

    missing_tools_config = tmp_path / "missing-tools.yaml"
    rc = main(
        [
            "setup-tools",
            "install",
            "--tool",
            "volatility3",
            "--setup-config",
            str(setup_config),
            "--tools-config",
            str(missing_tools_config),
            "--dry-run",
        ],
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"


def test_cli_setup_tools_install_without_dry_run_applies(capsys: object, monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_execute(
        _self: object,
        operation: str,
        tools: list[str],
        *,
        tools_root: Path,
        config_path: Path,
    ) -> list[ExecutionResult]:
        _ = (tools_root, config_path)
        assert operation == "install"
        assert tools == ["volatility3"]
        return [
            ExecutionResult(
                tool="volatility3",
                action="install",
                status="success",
                installed_path="tools/volatility3/venv/Scripts/vol.py",
                details="package=volatility3; linux_symbols=deferred",
                sources={
                    "pip_package": "volatility3",
                    "extra_pip_packages": "pycryptodome,yara-python",
                    "linux_symbols_url": "https://example.invalid/symbols",
                },
            ),
        ]

    monkeypatch.setattr("atoami.tool_setup.ToolSetupOrchestrator.execute", _fake_execute)

    rc = main(["setup-tools", "install", "--tool", "volatility3"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "apply"
    assert payload["results"][0]["tool"] == "volatility3"
    assert payload["results"][0]["sources"]["pip_package"] == "volatility3"
    assert payload["results"][0]["sources"]["extra_pip_packages"] == "pycryptodome,yara-python"


def test_cli_setup_tools_update_without_dry_run_applies(capsys: object, monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_execute(
        _self: object,
        operation: str,
        tools: list[str],
        *,
        tools_root: Path,
        config_path: Path,
    ) -> list[ExecutionResult]:
        _ = (tools_root, config_path)
        assert operation == "update"
        assert tools == ["volatility3"]
        return [
            ExecutionResult(
                tool="volatility3",
                action="update",
                status="success",
                installed_path="tools/volatility3/venv/Scripts/vol.py",
                details="package=volatility3; linux_symbols=deferred",
                sources={
                    "pip_package": "volatility3",
                    "extra_pip_packages": "pycryptodome,yara-python",
                    "linux_symbols_url": "https://example.invalid/symbols",
                },
            ),
        ]

    monkeypatch.setattr("atoami.tool_setup.ToolSetupOrchestrator.execute", _fake_execute)

    rc = main(["setup-tools", "update", "--tool", "volatility3"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "apply"
    assert payload["action"] == "setup-tools-update"
    assert payload["results"][0]["tool"] == "volatility3"
    assert payload["results"][0]["sources"]["linux_symbols_url"] == "https://example.invalid/symbols"


def test_cli_setup_tools_install_forwards_verbose_flag(capsys: object, monkeypatch: pytest.MonkeyPatch) -> None:
    captured_verbose: dict[str, bool] = {"enabled": False}

    def _fake_execute(
        _self: object,
        operation: str,
        tools: list[str],
        *,
        tools_root: Path,
        config_path: Path,
        verbose_setup_logs: bool = False,
    ) -> list[ExecutionResult]:
        _ = (tools_root, config_path)
        assert operation == "install"
        assert tools == ["volatility3"]
        captured_verbose["enabled"] = verbose_setup_logs
        return [
            ExecutionResult(
                tool="volatility3",
                action="install",
                status="success",
                installed_path="tools/volatility3/venv/Scripts/vol.py",
                details="package=volatility3; linux_symbols=deferred",
                sources={
                    "pip_package": "volatility3",
                    "extra_pip_packages": "pycryptodome,yara-python",
                    "linux_symbols_url": "https://example.invalid/symbols",
                },
            ),
        ]

    monkeypatch.setattr("atoami.tool_setup.ToolSetupOrchestrator.execute", _fake_execute)

    rc = main(["setup-tools", "install", "--tool", "volatility3", "--verbose-setup-logs"])

    assert rc == 0
    assert captured_verbose["enabled"] is True
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "apply"
    assert payload["results"][0]["tool"] == "volatility3"


def test_cli_setup_tools_update_applies_with_real_orchestrator(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")

    FakeUv(monkeypatch)
    requirements = write_requirements_file(tmp_path / "volatility3-requirements.txt").path

    rc = main(
        [
            "setup-tools",
            "update",
            "--tool",
            "volatility3",
            "--volatility3-requirements",
            str(requirements),
            "--tools-root",
            str(tools_root),
            "--tools-config",
            str(config_path),
        ],
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "setup-tools-update"
    assert payload["results"][0]["tool"] == "volatility3"
    assert payload["results"][0]["action"] == "update"
    assert payload["results"][0]["sources"]["requirements"] == requirements.as_posix()

    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["tools"]["volatility3"].endswith("/tools/volatility3/venv/bin/vol")


@pytest.mark.usefixtures("host_has_the_os_packages")
def test_cli_setup_tools_update_all_applies_in_fixed_order(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    calls: list[str] = []

    def _fake_update(tool: str, tool_key: str, relative_path: str, details: str, sources: dict[str, str]) -> object:
        def _update(_self: object, *, tools_root: Path, config_path: Path) -> ExecutionResult:
            calls.append(tool)
            executable = tools_root.joinpath(*relative_path.split("/"))
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.write_text("dummy", encoding="utf-8")
            save_tool_path(config_path, tool_key, executable)
            return ExecutionResult(
                tool=tool,
                action="update",
                status="success",
                installed_path=executable.as_posix(),
                details=details,
                sources=sources,
            )

        return _update

    # Each handler is replaced by a stub so the assertions below observe the
    # orchestrator's ordering rather than any tool's real install behaviour.
    fakes = (
        (
            HayabusaSetupHandler,
            _fake_update(
                "hayabusa",
                "hayabusa",
                "hayabusa/1.0.0/hayabusa.exe",
                "version=1.0.0; update-rules=ok",
                {"download_url": "https://example.invalid/hayabusa.zip"},
            ),
        ),
        (
            EvtxDumpSetupHandler,
            _fake_update(
                "evtx_dump",
                "evtx_dump",
                "evtx/0.11.2/evtx_dump-v0.11.2.exe",
                "version=0.11.2",
                {"download_url": "https://example.invalid/evtx_dump-v0.11.2.exe"},
            ),
        ),
        (
            PstringsSetupHandler,
            _fake_update(
                "pstrings",
                "pstrings",
                "pstrings/0.1.46/pstrings.exe",
                "version=0.1.46",
                {"download_url": "https://example.invalid/pstrings.zip"},
            ),
        ),
        (
            RgSetupHandler,
            _fake_update(
                "rg",
                "rg",
                "rg/15.2.0/rg.exe",
                "version=15.2.0",
                {"download_url": "https://example.invalid/ripgrep.zip"},
            ),
        ),
        (
            YaraXSetupHandler,
            _fake_update(
                "yara_x",
                "yara_x",
                "yara_x/1.23.0/yr.exe",
                "version=1.23.0",
                {"download_url": "https://example.invalid/yara-x.zip"},
            ),
        ),
        (
            YaraForgeSetupHandler,
            _fake_update(
                "yara_forge",
                "yara_forge",
                "yara_forge/20261115",
                "version=20261115",
                {"download_url": "https://example.invalid/yara-forge.zip"},
            ),
        ),
        (
            CapaSetupHandler,
            _fake_update("capa", "capa", "capa/10.0.0/capa.exe", "version=10.0.0", {"download_url": "https://example.invalid/capa.zip"}),
        ),
        (
            FlossSetupHandler,
            _fake_update("floss", "floss", "floss/3.2.0/floss.exe", "version=3.2.0", {"download_url": "https://example.invalid/floss.zip"}),
        ),
        (
            DieSetupHandler,
            _fake_update("die", "die", "die/4.0.0/diec.exe", "version=4.0.0", {"download_url": "https://example.invalid/die.zip"}),
        ),
        (
            CyberchefSetupHandler,
            _fake_update(
                "cyberchef",
                "node",
                "cyberchef/11.5.0",
                "node=26.13.1;cyberchef=11.5.0",
                {"download_url": "https://example.invalid/node.tar.xz"},
            ),
        ),
        (
            EZToolsSetupHandler,
            _fake_update(
                "eztools",
                "pecmd",
                "eztools/PECmd.exe",
                "updated_tools=pecmd",
                {"download_url": "https://example.invalid/Get-ZimmermanTools.zip"},
            ),
        ),
        (
            Volatility3SetupHandler,
            _fake_update(
                "volatility3",
                "volatility3",
                "volatility3/venv/Scripts/vol.py",
                "package=volatility3; linux_symbols=deferred",
                {
                    "pip_package": "volatility3",
                    "extra_pip_packages": "pycryptodome,yara-python",
                    "linux_symbols_url": "https://example.invalid/symbols",
                },
            ),
        ),
    )
    for handler_class, fake in fakes:
        monkeypatch.setattr(handler_class, "update", fake)
    monkeypatch.setattr(
        SevenZipSetupHandler,
        "update",
        _fake_update("sevenzip", "sevenzip", "sevenzip/26.06/7zz", "version=26.06", {"download_url": "https://example.invalid/7z.tar.xz"}),
    )
    monkeypatch.setattr(
        SpeakeasySetupHandler,
        "update",
        _fake_update(
            "speakeasy",
            "speakeasy",
            "speakeasy/venv/bin/speakeasy",
            "packages=speakeasy-emulator==2.1.0",
            {"requirements": "speakeasy-requirements.txt"},
        ),
    )
    # speakeasy reads its requirements file and memprocfs its release archive, which the real update would install from.
    monkeypatch.setattr(
        MemProcFSSetupHandler,
        "update",
        _fake_update("memprocfs", "memprocfs", "memprocfs/venv/bin/python", "version=5.19.5", {"uv": "uv-fake"}),
    )

    # No handler of the orchestrator is left real: one that is would fetch from the network and start what it fetched.
    handlers = ToolSetupOrchestrator(SetupToolsSettings())._handlers.values()  # noqa: SLF001
    assert all(type(handler).update.__name__ == "_update" for handler in handlers)

    rc = main(
        [
            "setup-tools",
            "update",
            "--all",
            "--tools-root",
            str(tools_root),
            "--tools-config",
            str(config_path),
        ],
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "setup-tools-update"
    assert [result["tool"] for result in payload["results"]] == [
        "hayabusa",
        "evtx_dump",
        "pstrings",
        "rg",
        "yara_x",
        "yara_forge",
        "capa",
        "floss",
        "die",
        "cyberchef",
        "eztools",
        "volatility3",
        "speakeasy",
        "memprocfs",
        "sevenzip",
    ]
    assert all(result["action"] == "update" for result in payload["results"])
    assert payload["results"][0]["sources"]["download_url"] == "https://example.invalid/hayabusa.zip"
    assert payload["results"][1]["sources"]["download_url"] == "https://example.invalid/evtx_dump-v0.11.2.exe"
    assert payload["results"][2]["sources"]["download_url"] == "https://example.invalid/pstrings.zip"
    assert payload["results"][3]["sources"]["download_url"] == "https://example.invalid/ripgrep.zip"
    assert payload["results"][4]["sources"]["download_url"] == "https://example.invalid/yara-x.zip"
    assert payload["results"][5]["sources"]["download_url"] == "https://example.invalid/yara-forge.zip"
    assert payload["results"][6]["sources"]["download_url"] == "https://example.invalid/capa.zip"
    assert payload["results"][7]["sources"]["download_url"] == "https://example.invalid/floss.zip"
    assert payload["results"][8]["sources"]["download_url"] == "https://example.invalid/die.zip"
    assert payload["results"][9]["sources"]["download_url"] == "https://example.invalid/node.tar.xz"
    assert payload["results"][10]["sources"]["download_url"] == "https://example.invalid/Get-ZimmermanTools.zip"
    assert payload["results"][11]["sources"]["pip_package"] == "volatility3"
    assert payload["results"][11]["sources"]["extra_pip_packages"] == "pycryptodome,yara-python"
    assert calls == [
        "hayabusa",
        "evtx_dump",
        "pstrings",
        "rg",
        "yara_x",
        "yara_forge",
        "capa",
        "floss",
        "die",
        "cyberchef",
        "eztools",
        "volatility3",
        "speakeasy",
        "memprocfs",
        "sevenzip",
    ]
    assert payload["results"][13]["sources"] == {"uv": "uv-fake"}

    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["tools"]["hayabusa"].endswith("/tools/hayabusa/1.0.0/hayabusa.exe")
    assert loaded["tools"]["evtx_dump"].endswith("/tools/evtx/0.11.2/evtx_dump-v0.11.2.exe")
    assert loaded["tools"]["pecmd"].endswith("/tools/eztools/PECmd.exe")
    assert loaded["tools"]["volatility3"].endswith("/tools/volatility3/venv/Scripts/vol.py")


@pytest.mark.usefixtures("host_has_the_os_packages")
def test_cli_setup_tools_update_all_stops_on_mid_failure(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    calls: list[str] = []

    def _fake_hayabusa_update(_self: HayabusaSetupHandler, *, tools_root: Path, config_path: Path) -> ExecutionResult:
        calls.append("hayabusa")
        executable = tools_root / "hayabusa" / "1.0.0" / "hayabusa.exe"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_text("dummy", encoding="utf-8")
        save_tool_path(config_path, "hayabusa", executable)
        return ExecutionResult(
            tool="hayabusa",
            action="update",
            status="success",
            installed_path=executable.as_posix(),
            details="version=1.0.0; update-rules=ok",
            sources={"download_url": "https://example.invalid/hayabusa.zip"},
        )

    def _fake_evtx_dump_update(
        self: EvtxDumpSetupHandler,
        *,
        tools_root: Path,
        config_path: Path,
    ) -> ExecutionResult:
        _ = (self, tools_root, config_path)
        calls.append("evtx_dump")
        msg = "E_SETUP_INSTALL_FAILED: simulated evtx_dump update failure"
        raise RuntimeError(msg)

    def _fake_eztools_update(_self: EZToolsSetupHandler, *, tools_root: Path, config_path: Path) -> ExecutionResult:
        _ = (tools_root, config_path)
        calls.append("eztools")
        msg = "eztools should not run after evtx_dump failure"
        raise RuntimeError(msg)

    def _fake_volatility3_update(
        _self: Volatility3SetupHandler,
        *,
        tools_root: Path,
        config_path: Path,
    ) -> ExecutionResult:
        _ = (_self, tools_root, config_path)
        calls.append("volatility3")
        msg = "volatility3 should not run after eztools failure"
        raise AssertionError(msg)

    monkeypatch.setattr(HayabusaSetupHandler, "update", _fake_hayabusa_update)
    monkeypatch.setattr(EvtxDumpSetupHandler, "update", _fake_evtx_dump_update)
    monkeypatch.setattr(EZToolsSetupHandler, "update", _fake_eztools_update)
    monkeypatch.setattr(Volatility3SetupHandler, "update", _fake_volatility3_update)

    rc = main(
        [
            "setup-tools",
            "update",
            "--all",
            "--tools-root",
            str(tools_root),
            "--tools-config",
            str(config_path),
        ],
    )

    assert rc == 1
    assert calls == ["hayabusa", "evtx_dump"]
    captured = capsys.readouterr()
    assert "E_SETUP_INSTALL_FAILED" in captured.err
    assert "simulated evtx_dump update failure" in captured.err

    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["tools"]["hayabusa"].endswith("/tools/hayabusa/1.0.0/hayabusa.exe")
    assert "evtx_dump" not in loaded["tools"]
    assert "pecmd" not in loaded["tools"]
    assert "volatility3" not in loaded["tools"]


@pytest.mark.usefixtures("host_has_the_os_packages")
def test_cli_setup_tools_install_all_stops_on_mid_failure(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    calls: list[str] = []

    def _fake_hayabusa_install(_self: HayabusaSetupHandler, *, tools_root: Path, config_path: Path) -> ExecutionResult:
        calls.append("hayabusa")
        executable = tools_root / "hayabusa" / "1.0.0" / "hayabusa.exe"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_text("dummy", encoding="utf-8")
        save_tool_path(config_path, "hayabusa", executable)
        return ExecutionResult(
            tool="hayabusa",
            action="install",
            status="success",
            installed_path=executable.as_posix(),
            details="version=1.0.0; update-rules=ok",
            sources={"download_url": "https://example.invalid/hayabusa.zip"},
        )

    def _fake_evtx_dump_install(
        self: EvtxDumpSetupHandler,
        *,
        tools_root: Path,
        config_path: Path,
    ) -> ExecutionResult:
        _ = (self, tools_root, config_path)
        calls.append("evtx_dump")
        msg = "E_SETUP_INSTALL_FAILED: simulated evtx_dump install failure"
        raise RuntimeError(msg)

    def _fake_eztools_install(_self: EZToolsSetupHandler, *, tools_root: Path, config_path: Path) -> ExecutionResult:
        _ = (tools_root, config_path)
        calls.append("eztools")
        msg = "eztools should not run after evtx_dump failure"
        raise RuntimeError(msg)

    def _fake_volatility3_install(
        _self: Volatility3SetupHandler,
        *,
        tools_root: Path,
        config_path: Path,
    ) -> ExecutionResult:
        _ = (_self, tools_root, config_path)
        calls.append("volatility3")
        msg = "volatility3 should not run after eztools failure"
        raise AssertionError(msg)

    monkeypatch.setattr(HayabusaSetupHandler, "install", _fake_hayabusa_install)
    monkeypatch.setattr(EvtxDumpSetupHandler, "install", _fake_evtx_dump_install)
    monkeypatch.setattr(EZToolsSetupHandler, "install", _fake_eztools_install)
    monkeypatch.setattr(Volatility3SetupHandler, "install", _fake_volatility3_install)

    rc = main(
        [
            "setup-tools",
            "install",
            "--all",
            "--tools-root",
            str(tools_root),
            "--tools-config",
            str(config_path),
        ],
    )

    assert rc == 1
    assert calls == ["hayabusa", "evtx_dump"]
    captured = capsys.readouterr()
    assert "E_SETUP_INSTALL_FAILED" in captured.err
    assert "simulated evtx_dump install failure" in captured.err

    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["tools"]["hayabusa"].endswith("/tools/hayabusa/1.0.0/hayabusa.exe")
    assert "evtx_dump" not in loaded["tools"]
    assert "pecmd" not in loaded["tools"]
    assert "volatility3" not in loaded["tools"]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_create_case_and_run_single_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              event_timeline:
                artifact_types: [evtx_dir]
                runners:
                  - class: atoami.runners.evtx.hayabusa.HayabusaRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path)

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-2026-001", evtx_dir=evtx_dir)

    log_db = cases_dir / "IR-2026-001" / "operations_log.sqlite"
    assert log_db.exists()

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    rc_run = main(
        [
            "run",
            "--case-id",
            "IR-2026-001",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run == 0
    with sqlite3.connect(log_db) as conn:
        start_count = conn.execute(
            "SELECT COUNT(*) FROM operation_entries WHERE event_type = 'case_run_start'",
        ).fetchone()[0]
    assert start_count == 1

    base = cases_dir / "IR-2026-001" / "host-1" / "evtx-001" / "event_timeline"
    normalized_db = base / "normalized.sqlite"
    raw_output = base / "raw" / "hayabusa" / "hayabusa_timeline.jsonl"
    compat_json = base / "normalized.json"

    assert normalized_db.exists()
    assert raw_output.exists()
    assert not compat_json.exists()

    with sqlite3.connect(normalized_db) as conn:
        timeline_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    assert timeline_count == 1


def test_cli_run_requires_hayabusa_path_in_config(tmp_path: Path) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text("outputs:\n  export_normalized_json: false\n", encoding="utf-8")

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-2026-002", evtx_dir=evtx_dir)

    rc_run = main(
        [
            "run",
            "--case-id",
            "IR-2026-002",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(config_path),
        ],
    )
    assert rc_run == 1


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_run_is_idempotent_for_same_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              event_timeline:
                artifact_types: [evtx_dir]
                runners:
                  - class: atoami.runners.evtx.hayabusa.HayabusaRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path)

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-2026-003", evtx_dir=evtx_dir)

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    rc_run_1 = main(
        [
            "run",
            "--case-id",
            "IR-2026-003",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run_1 == 0

    rc_run_2 = main(
        [
            "run",
            "--case-id",
            "IR-2026-003",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run_2 == 0

    normalized_db = cases_dir / "IR-2026-003" / "host-1" / "evtx-001" / "event_timeline" / "normalized.sqlite"
    assert normalized_db.exists()

    with sqlite3.connect(normalized_db) as conn:
        timeline_count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    assert timeline_count == 1


def test_cli_add_host_and_add_artifact(tmp_path: Path) -> None:
    memory_path = tmp_path / "memory"
    memory_path.mkdir()
    (memory_path / "memory.raw").write_bytes(b"memory-bytes")
    cases_dir = tmp_path / "cases"

    rc_create = main(
        [
            "create-case",
            "--case-id",
            "IR-2026-010",
            "--name",
            "IR-2026-010",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc_create == 0

    case_path = cases_dir / "IR-2026-010" / "case.yaml"
    case_manifest = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    created_at = _parse_z_datetime(case_manifest["created_at"])
    first_updated_at = _parse_z_datetime(case_manifest["updated_at"])
    assert first_updated_at == created_at

    rc_add_host = main(
        [
            "add-host",
            "--case-id",
            "IR-2026-010",
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-2",
            "--os",
            "linux",
        ],
    )
    assert rc_add_host == 0

    case_manifest = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    second_updated_at = _parse_z_datetime(case_manifest["updated_at"])
    assert second_updated_at >= first_updated_at

    rc_add_artifact = main(
        [
            "add-artifact",
            "--case-id",
            "IR-2026-010",
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-2",
            "--type",
            "memory_dir",
            "--path",
            str(memory_path),
        ],
    )
    assert rc_add_artifact == 0

    case_manifest = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    third_updated_at = _parse_z_datetime(case_manifest["updated_at"])
    assert third_updated_at >= second_updated_at

    host_ids = [host["host_id"] for host in case_manifest["hosts"]]
    assert host_ids == ["host-2"]
    host_2 = next(host for host in case_manifest["hosts"] if host["host_id"] == "host-2")
    assert len(host_2["artifacts"]) == 1
    assert host_2["artifacts"][0]["type"] == "memory_dir"
    assert host_2["artifacts"][0]["artifact_id"] == "memory_dir-001"


def _artifact_ids_by_host(case_path: Path) -> dict[str, list[str]]:
    case_manifest = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    return {host["host_id"]: [artifact["artifact_id"] for artifact in host["artifacts"]] for host in case_manifest["hosts"]}


def _add_artifact(*, cases_dir: Path, case_id: str, host_id: str, artifact_type: str, path: Path) -> int:
    return main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            host_id,
            "--type",
            artifact_type,
            "--path",
            str(path),
        ],
    )


def _create_case_with_host(*, cases_dir: Path, case_id: str, host_ids: list[str]) -> Path:
    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0
    for host_id in host_ids:
        assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", host_id, "--os", "windows"]) == 0
    return cases_dir / case_id / "case.yaml"


def _operation_rows_in(case_dir: Path, columns: str) -> list[tuple]:
    """Read the operations log wherever it currently sits -- a case, or an archive.

    During ``create-case`` that is the staging directory, which is the only place the
    log exists until the case is published (4.1節); after a deletion it is the audit
    archive generation the case's log was copied into (4.7節).

    ``closing`` matters here: ``sqlite3``'s own context manager commits without closing,
    and on Windows the leaked handle would keep the publish from renaming the directory
    out from under it.
    """
    with closing(sqlite3.connect(case_dir / "operations_log.sqlite")) as conn:
        return conn.execute(f"SELECT {columns} FROM operation_entries ORDER BY id").fetchall()


def _operation_rows(cases_dir: Path, case_id: str, columns: str) -> list[tuple]:
    return _operation_rows_in(cases_dir / case_id, columns)


def _generation(cases_dir: Path, case_id: str) -> str:
    """Which case is at the name: the ``creation_operation_id`` its ``case.yaml`` records (ADR-0021).

    Every creation gets an operation ID of its own, so two cases that held the name one after the
    other differ in it and one case keeps it. The directory's inode is no such identity: a
    filesystem is free to give a removed directory's number to the next one it creates (ext4
    does), which makes ``!=`` fail for a case that really was replaced and ``==`` pass for one that
    was replaced too.
    """
    return load_case_manifest(cases_dir / case_id / "case.yaml").creation_operation_id


def test_cli_create_case_records_case_create_in_operations_log(tmp_path: Path) -> None:
    """4.1: ログDBの生成とcase_createの記録はcreate-caseの完了条件。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-LOG-001"

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert (cases_dir / case_id / "operations_log.sqlite").exists()
    assert _operation_rows(cases_dir, case_id, "event_type, result_status, actor_origin") == [("case_create", "success", "cli")]


def test_cli_create_case_records_the_creating_operation_in_the_manifest(tmp_path: Path) -> None:
    """4.1節手順3: `case.yaml`の`creation_operation_id`は同じ操作の`case_create`と同一値。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-INCARNATION-001"

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    manifest = yaml.safe_load((cases_dir / case_id / "case.yaml").read_text(encoding="utf-8"))
    [(logged_operation_id,)] = _operation_rows(cases_dir, case_id, "operation_id")
    assert manifest["creation_operation_id"] == logged_operation_id


def test_cli_recreating_a_deleted_case_gives_it_a_new_creation_operation_id(tmp_path: Path) -> None:
    """3.3節: 同じ`case_id`・`name`で作り直したケースは、`creation_operation_id`だけで前のケースと区別できる。

    Every other value `list_cases` returns is identical before and after, which is what
    let a cursor issued against the old case continue over the new one (F-0051).
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-REUSED-001"

    assert main(["create-case", "--case-id", case_id, "--name", "Same Name", "--cases-dir", str(cases_dir)]) == 0
    before = yaml.safe_load((cases_dir / case_id / "case.yaml").read_text(encoding="utf-8"))
    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0
    assert main(["create-case", "--case-id", case_id, "--name", "Same Name", "--cases-dir", str(cases_dir)]) == 0
    after = yaml.safe_load((cases_dir / case_id / "case.yaml").read_text(encoding="utf-8"))

    assert (before["case_id"], before["name"]) == (after["case_id"], after["name"])
    assert before["creation_operation_id"] != after["creation_operation_id"]


def test_cli_definition_edits_keep_the_creation_operation_id(tmp_path: Path) -> None:
    """3.3節: 作成後のどの管理操作でも`creation_operation_id`は書き換わらない。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-STABLE-001"

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    created = yaml.safe_load((cases_dir / case_id / "case.yaml").read_text(encoding="utf-8"))
    assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"]) == 0
    edited = yaml.safe_load((cases_dir / case_id / "case.yaml").read_text(encoding="utf-8"))

    assert edited["hosts"] != created["hosts"]
    assert edited["creation_operation_id"] == created["creation_operation_id"]


def test_cli_create_case_on_existing_case_is_rejected_and_logged(tmp_path: Path) -> None:
    """4.1: 既存case_idは拒否し、拒否も既存ケースのログへ残す。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-LOG-002"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    manifest_before = (cases_dir / case_id / "case.yaml").read_text(encoding="utf-8")

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    assert (cases_dir / case_id / "case.yaml").read_text(encoding="utf-8") == manifest_before
    assert _operation_rows(cases_dir, case_id, "event_type, result_status, error_code")[-1] == (
        "case_create",
        "rejected",
        "E_CASE_ALREADY_EXISTS",
    )


def test_cli_create_case_refuses_an_existing_directory_that_holds_no_case(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.1「生成の排他性と失敗時の巻き戻し」: 判定対象はディレクトリの存在であって内容ではない。

    Testing for `case.yaml` let a stale or empty directory be adopted as a brand new
    case, mixing whatever results, status and logs it still held into it.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-STALE-001"
    stale_dir = cases_dir / case_id
    (stale_dir / "DC01" / "evtx-001" / "event_timeline").mkdir(parents=True)
    (stale_dir / "status.json").write_text("{}", encoding="utf-8")

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    assert "E_CASE_ALREADY_EXISTS" in capsys.readouterr().err
    assert not (stale_dir / "case.yaml").exists()
    # 4.1: the rejection path generates neither a directory nor a log.
    assert not (stale_dir / "operations_log.sqlite").exists()


def test_cli_create_case_removes_what_it_made_when_the_audit_record_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.1: `case_create`の記録は完了条件であり、warningへ格下げしてはならない。

    A half-created case cannot persist: the creator and creation time are recoverable
    from nothing else in it, and leaving the directory blocks the retry with
    E_CASE_ALREADY_EXISTS.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ROLLBACK-001"

    def _log_unavailable(**_kwargs: object) -> None:
        message = "disk is full"
        raise sqlite3.Error(message)

    monkeypatch.setattr(case_commands, "append_operation_entry", _log_unavailable)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    assert "E_STATE_AUDIT_LOG_FAILED" in capsys.readouterr().err
    assert not (cases_dir / case_id).exists()


def test_cli_create_case_can_be_retried_after_a_rolled_back_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rollback exists so the retry is not refused by its own leftovers."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-ROLLBACK-002"
    failures = iter([True])

    real_append = case_commands.append_operation_entry

    def _fail_once(**kwargs: object) -> str | None:
        if next(failures, False):
            message = "disk is full"
            raise sqlite3.Error(message)
        return real_append(**kwargs)

    monkeypatch.setattr(case_commands, "append_operation_entry", _fail_once)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert (cases_dir / case_id / "case.yaml").exists()
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [("case_create", "success")]


def test_cli_create_case_is_built_where_no_command_can_reach_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """4.1「生成の排他性と失敗時の巻き戻し」: ケースはpublishの瞬間に初めて存在する。

    A case is addressed by its directory, so a half-built one under its own name is
    reachable -- and claimable -- by every command that resolves a case from `case_id`.
    Building it elsewhere is what removes the window rather than narrowing it.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-001"
    observed: dict[str, object] = {}
    real_save = case_commands.save_case_manifest

    def _observe_then_save(manifest: object, manifest_path: Path) -> None:
        observed["case_dir_existed"] = (cases_dir / case_id).exists()
        observed["built_in"] = manifest_path.parent.name
        observed["logged_before_publish"] = _operation_rows_in(manifest_path.parent, "event_type, result_status")
        real_save(manifest, manifest_path)

    monkeypatch.setattr(case_commands, "save_case_manifest", _observe_then_save)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert observed["case_dir_existed"] is False, "the case directory was reachable before the case existed"
    assert str(observed["built_in"]).startswith(case_commands.STAGING_DIR_PREFIX)
    # The mandatory record is already in place when the manifest is written, and both
    # of them arrive at the case's own name together.
    assert observed["logged_before_publish"] == [("case_create", "success")]
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [("case_create", "success")]
    assert list(cases_dir.iterdir()) == [cases_dir / case_id], "the staging directory outlived the publish"


def test_cli_no_other_command_can_enter_the_case_before_its_manifest_is_published(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The widest window there is: interleave a second command right before the publish.

    Ordering the manifest last is what closes it. While the directory holds no
    `case.yaml` the case is not open, so no other writer can record a success into it
    -- and the creator's rollback therefore destroys nobody else's work.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-002"
    interleaved: dict[str, object] = {}
    real_save = case_commands.save_case_manifest

    def _interleave_then_save(manifest: object, manifest_path: Path) -> None:
        interleaved["exit_code"] = main(
            ["add-host", "--case-id", case_id, "--host-id", "DC01", "--os", "windows", "--cases-dir", str(cases_dir)],
        )
        real_save(manifest, manifest_path)

    monkeypatch.setattr(case_commands, "save_case_manifest", _interleave_then_save)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert interleaved["exit_code"] == 1
    assert load_case_manifest(cases_dir / case_id / "case.yaml").hosts == []
    # case_create is first in the log, and the host that tried to slip in is not a success.
    rows = _operation_rows(cases_dir, case_id, "event_type, result_status")
    assert rows[0] == ("case_create", "success")
    assert ("host_add", "success") not in rows


def _attempted_delete_case(cases_dir: Path, case_id: str) -> str:
    """Run ``delete-case`` from inside another command and report how it ended.

    ``main`` re-raises FileNotFoundError for the deletion commands rather than turning
    it into an exit code, and here that would surface as the *creator* failing.
    """
    try:
        return f"exit={main(['delete-case', '--case-id', case_id, '--cases-dir', str(cases_dir), '--confirm'])}"
    except FileNotFoundError as exc:
        return str(exc)


def _assert_whole_case(cases_dir: Path, case_id: str) -> None:
    """The case that was created is whole, and its creation left nothing else behind."""
    assert (cases_dir / case_id / "case.yaml").exists()
    assert (cases_dir / case_id / "operations_log.sqlite").exists()
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [("case_create", "success")]
    # Nothing was archived on the way, so no half-deleted generation is left behind,
    # and no staging directory outlived the publish.
    assert list(cases_dir.iterdir()) == [cases_dir / case_id]


def test_cli_delete_case_finds_nothing_to_delete_while_a_case_is_being_built(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4.1: 未完成のケースは、削除できる対象としても存在しない。

    `delete-case` resolves a case by its directory and looks no further, so a directory
    under the case's own name was enough for it to archive and remove work still in
    progress. There is no such directory to find any more.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-004"
    interleaved: dict[str, object] = {}
    real_save = case_commands.save_case_manifest

    def _interleave_then_save(manifest: object, manifest_path: Path) -> None:
        interleaved["outcome"] = _attempted_delete_case(cases_dir, case_id)
        real_save(manifest, manifest_path)

    monkeypatch.setattr(case_commands, "save_case_manifest", _interleave_then_save)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert "E_INPUT_NOT_FOUND" in str(interleaved["outcome"])
    _assert_whole_case(cases_dir, case_id)


def test_cli_a_case_that_was_never_created_is_never_archived_as_deleted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CR-020の窓: 生成がディレクトリを見せた瞬間に`delete-case`が到着する。

    The interleave hangs off the first directory creation under the cases root, which
    is where the window used to open: creation made `{cases_dir}/{case_id}/` visible
    and only afterwards took ownership of it. A `delete-case` arriving in between
    archived and removed a case that had never existed, and the creator then destroyed
    the lock the deletion was holding.

    The archive is the evidence. It is the record of cases that were deleted, and a
    case that was never published has no business appearing in it.
    """
    from pathlib import Path as RuntimePath  # noqa: PLC0415 -- patched here, not merely annotated

    cases_dir = tmp_path / "cases"
    cases_dir.mkdir(parents=True)
    case_id = "IR-ORDER-006"
    interleaved: list[str] = []
    real_mkdir = RuntimePath.mkdir

    def _mkdir_then_interleave(self: Path, *args: object, **kwargs: object) -> None:
        real_mkdir(self, *args, **kwargs)
        if self.parent == cases_dir and not interleaved:
            interleaved.append(_attempted_delete_case(cases_dir, case_id))

    monkeypatch.setattr(RuntimePath, "mkdir", _mkdir_then_interleave)
    exit_code = main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)])
    monkeypatch.undo()

    assert interleaved, "the interleave never ran; the seam it hangs off has moved"
    assert exit_code == 0
    assert not (cases_dir / "_audit_archive").exists(), "a case that never existed was archived as deleted"
    _assert_whole_case(cases_dir, case_id)


def test_cli_the_staging_directory_cannot_be_addressed_as_a_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.1: ステージング名はすべてのcase-ID解決境界で拒否する。

    Building the case out of reach is only worth anything if the place it is built
    cannot be named. The staging directory holds a complete case just before it is
    published, `case.yaml` included, so a command that reached it by its real basename
    found something that looked like a case and took it -- archiving and deleting a
    creation still in progress.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-007"
    interleaved: dict[str, object] = {}
    real_publish = case_commands._publish_staged_case

    def _interleave_then_publish(**kwargs: object) -> None:
        staging_id = kwargs["staging_dir"].name
        interleaved["staging_id"] = staging_id
        # The real basename, read off the filesystem the way an operator could.
        interleaved["outcome"] = _attempted_delete_case(cases_dir, staging_id)
        interleaved["stderr"] = capsys.readouterr().err
        real_publish(**kwargs)

    monkeypatch.setattr(case_commands, "_publish_staged_case", _interleave_then_publish)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert str(interleaved["staging_id"]).startswith(case_commands.STAGING_DIR_PREFIX)
    assert "E_CASE_SCHEMA_INVALID" in str(interleaved["stderr"])
    _assert_whole_case(cases_dir, case_id)


def test_cli_the_staging_directory_cannot_be_addressed_under_another_casing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.1: 予約名の一致はファイルシステムの名前解決に合わせる。

    The reservation is on the name, and Windows resolves `.CREATING-abc` onto the same
    directory as `.creating-abc`. Comparing the strings exactly let that alias past the
    reservation, and `delete-case` took the case being built -- removing it and filing
    the unpublished generation into the audit archive as a deleted case.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-029"
    interleaved: dict[str, object] = {}
    real_publish = case_commands._publish_staged_case

    def _interleave_then_publish(**kwargs: object) -> None:
        staging_id = kwargs["staging_dir"].name
        # The real basename an operator could read off the filesystem, upper-cased:
        # one name to Windows, two to a string comparison.
        alias = staging_id.upper()
        interleaved["alias"] = alias
        interleaved["outcome"] = _attempted_delete_case(cases_dir, alias)
        interleaved["stderr"] = capsys.readouterr().err
        interleaved["staging_survived"] = kwargs["staging_dir"].exists()
        real_publish(**kwargs)

    monkeypatch.setattr(case_commands, "_publish_staged_case", _interleave_then_publish)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert str(interleaved["alias"]).startswith(case_commands.STAGING_DIR_PREFIX.upper())
    assert "E_CASE_SCHEMA_INVALID" in str(interleaved["stderr"])
    assert interleaved["staging_survived"] is True, "the alias reached the case being built"
    # The creation finished whole, and nothing was archived as a deleted case.
    _assert_whole_case(cases_dir, case_id)


@pytest.mark.parametrize(
    "case_id",
    [
        pytest.param(".CREATING-0123456789ABCDEF", id="staging-upper"),
        pytest.param(".Creating-0123456789abcdef", id="staging-mixed"),
        pytest.param("_AUDIT_ARCHIVE", id="archive-upper"),
        pytest.param("_Audit_Archive", id="archive-mixed"),
    ],
)
def test_cli_reserved_names_are_refused_in_any_casing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    case_id: str,
) -> None:
    """The reserved namespace covers every spelling the holding filesystem may merge."""
    cases_dir = tmp_path / "cases"

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    assert not cases_dir.exists() or list(cases_dir.iterdir()) == []


@pytest.mark.parametrize(
    "command",
    [
        ["status"],
        ["delete-case", "--confirm"],
        ["unlock", "--confirm"],
        ["add-host", "--os", "windows"],
        ["run", "--background"],
    ],
    ids=["status", "delete-case", "unlock", "add-host", "run-background"],
)
def test_cli_every_command_refuses_the_staging_namespace(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    """Including the handlers that compose `cases_dir / case_id` without the path helper."""
    cases_dir = tmp_path / "cases"
    staging_id = f"{case_commands.STAGING_DIR_PREFIX}0123456789abcdef"
    (cases_dir / staging_id).mkdir(parents=True)
    (cases_dir / staging_id / "case.yaml").write_text("schema_version: '1.0'\n", encoding="utf-8")

    assert main([*command, "--case-id", staging_id, "--cases-dir", str(cases_dir)]) == 1

    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    assert (cases_dir / staging_id / "case.yaml").exists(), "the refused command still reached the staging directory"


def test_cli_create_case_refuses_an_existing_empty_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.1: 判定対象はディレクトリの存在であって内容ではない。

    `os.rename` refuses any existing destination on Windows but replaces an empty
    directory on Unix, so the rename alone made this rule hold on one platform only.
    An empty leftover is refused here on every platform.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-008"
    (cases_dir / case_id).mkdir(parents=True)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    assert "E_CASE_ALREADY_EXISTS" in capsys.readouterr().err
    # Refused, not adopted: the leftover is untouched and no case was published into it.
    assert list((cases_dir / case_id).iterdir()) == []
    assert list(cases_dir.iterdir()) == [cases_dir / case_id]


def _emulated_no_replace_renamer(refuse_with: int | None = None):
    """A stand-in for the platform's no-replace rename, with its contract.

    Lets the POSIX publication path run end to end on a host whose own rename has
    different semantics: it reports EEXIST for a destination that is already there
    rather than replacing it, which is exactly what the real call guarantees.
    """

    def _rename(source: Path, destination: Path) -> int:
        if refuse_with is not None:
            return refuse_with
        if destination.exists():
            return errno.EEXIST
        source.rename(destination)
        return 0

    return _rename


def test_cli_create_case_refuses_an_occupied_name_that_appears_at_the_last_instant(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.1: 排他性は「見てから動く」ではなく、名前を取る操作そのものの失敗で決まる。

    A destination created after a separate look slipped past it, and POSIX `rename(2)`
    replaces a destination that is an empty directory -- so the leftover was adopted,
    along with whatever ownership, ACLs and extended attributes it carried.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-010"
    real_publish = case_commands._publish_atomically
    interleaved: dict[str, object] = {}

    def _let_a_destination_appear_first(**kwargs: object) -> None:
        # As late as it can possibly arrive: inside the publishing step, after every
        # decision the creator could have made about the name.
        destination = kwargs["case_dir"]
        destination.mkdir(parents=True)
        (destination / "not-ours.txt").write_text("another producer", encoding="utf-8")
        interleaved["appeared"] = True
        real_publish(**kwargs)

    monkeypatch.setattr(case_commands, "_publish_atomically", _let_a_destination_appear_first)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    monkeypatch.undo()
    assert interleaved["appeared"] is True
    assert "E_CASE_ALREADY_EXISTS" in capsys.readouterr().err
    # The directory that was already there is untouched, and nothing was published into it.
    assert (cases_dir / case_id / "not-ours.txt").read_text(encoding="utf-8") == "another producer"
    assert not (cases_dir / case_id / "case.yaml").exists()
    assert list(cases_dir.iterdir()) == [cases_dir / case_id]


@pytest.mark.parametrize("on_windows", [False, True], ids=["posix", "windows"])
def test_cli_delete_case_finds_nothing_while_a_case_is_being_published(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    on_windows: bool,
) -> None:
    """4.1: 未完成のものがケース名の位置に現れてはならない。

    Both branches, because a claim taken at the case's own name was once how POSIX
    published: `delete-case` needs no manifest to act, so it archived and removed that
    claim as though it were the case while the creation published behind it.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-015"
    interleaved: dict[str, object] = {}
    monkeypatch.setattr(case_commands, "_IS_WINDOWS", on_windows)
    monkeypatch.setattr(case_commands, "_no_replace_renamer", _emulated_no_replace_renamer)
    real_publish = case_commands._publish_atomically

    def _interleave_then_publish(**kwargs: object) -> None:
        # Everything is ready; the case's name has still never been written to.
        interleaved["before_publish"] = _attempted_delete_case(cases_dir, case_id)
        real_publish(**kwargs)

    monkeypatch.setattr(case_commands, "_publish_atomically", _interleave_then_publish)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    monkeypatch.undo()
    assert "E_INPUT_NOT_FOUND" in str(interleaved["before_publish"])
    assert not (cases_dir / "_audit_archive").exists(), "a case that was never published was archived as deleted"
    _assert_whole_case(cases_dir, case_id)


def test_cli_create_case_never_makes_a_directory_at_the_case_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """4.1: ケース名の位置には、完成したケースだけが公開によって現れる。

    The invariant, stated without reference to how publication is done: nothing creates
    a directory at the case's own name. A claim taken there would be one, and every
    command that resolves a case from `case_id` would find it -- which is how a
    `delete-case` came to archive and remove a case that had never been published.

    Forced onto the POSIX branch, which is where a claim would have had to go.
    """
    from pathlib import Path as RuntimePath  # noqa: PLC0415 -- patched here, not merely annotated

    cases_dir = tmp_path / "cases"
    cases_dir.mkdir(parents=True)
    case_id = "IR-ORDER-018"
    monkeypatch.setattr(case_commands, "_IS_WINDOWS", False)
    monkeypatch.setattr(case_commands, "_no_replace_renamer", _emulated_no_replace_renamer)
    made_at_the_case_name: list[str] = []
    real_mkdir = RuntimePath.mkdir

    def _record_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        if self == cases_dir / case_id:
            made_at_the_case_name.append(str(self))
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(RuntimePath, "mkdir", _record_mkdir)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    monkeypatch.undo()
    assert made_at_the_case_name == [], "an incomplete directory appeared at the case's own name"
    _assert_whole_case(cases_dir, case_id)


def test_cli_posix_publication_refuses_a_destination_the_kernel_reports_as_taken(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The POSIX contract: the no-replace rename reports EEXIST and nothing is replaced.

    Driven through an emulation of that call, because this host's own rename has
    different semantics. What it covers is the branch's handling of the answer -- the
    guarantee itself belongs to the kernel.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-019"
    occupied = cases_dir / case_id
    occupied.mkdir(parents=True)
    (occupied / "not-ours.txt").write_text("another producer", encoding="utf-8")
    monkeypatch.setattr(case_commands, "_IS_WINDOWS", False)
    monkeypatch.setattr(case_commands, "_no_replace_renamer", _emulated_no_replace_renamer)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    monkeypatch.undo()
    assert "E_CASE_ALREADY_EXISTS" in capsys.readouterr().err
    assert (occupied / "not-ours.txt").read_text(encoding="utf-8") == "another producer"
    assert not (occupied / "case.yaml").exists()
    assert list(cases_dir.iterdir()) == [occupied], "the staging directory outlived the refusal"


@pytest.mark.parametrize(
    "renamer",
    [lambda: None, lambda: _emulated_no_replace_renamer(refuse_with=errno.ENOSYS)],
    ids=["no-such-call", "filesystem-refuses-the-flag"],
)
def test_cli_create_case_refuses_to_publish_where_no_no_replace_rename_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    renamer,
) -> None:
    """Publishing without the guarantee is not the safer default; refusing is.

    A rename that replaces would take a directory this program did not create, and no
    amount of checking beforehand closes that. Where the platform cannot promise
    otherwise, the case is not published at all.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-020"
    monkeypatch.setattr(case_commands, "_IS_WINDOWS", False)
    monkeypatch.setattr(case_commands, "_no_replace_renamer", renamer)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    monkeypatch.undo()
    assert "E_STATE_PUBLISH_UNSUPPORTED" in capsys.readouterr().err
    assert not (cases_dir / case_id).exists()
    assert list(cases_dir.iterdir()) == [], "the staging directory outlived the refusal"


@pytest.mark.parametrize(
    ("platform", "expected_symbol", "expected_flag"),
    [("linux", "renameat2", 0x1), ("darwin", "renameatx_np", 0x4), ("freebsd13", "renameat2", 0x1)],
    ids=["linux", "macos", "other-posix"],
)
def test_cli_the_no_replace_rename_is_spelled_the_way_the_platform_spells_it(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    expected_symbol: str,
    expected_flag: int,
) -> None:
    """macOS names the call differently and gives the flag a different value."""
    monkeypatch.setattr(case_commands.sys, "platform", platform)

    assert case_commands._no_replace_call_spec() == (expected_symbol, expected_flag)


def test_cli_the_no_replace_rename_names_its_operands_by_directory_descriptor(monkeypatch: pytest.MonkeyPatch) -> None:
    """`AT_FDCWD` is -100 on Linux and -2 on macOS, and the paths here can be relative.

    Passing one platform's constant with a path that is relative to the working
    directory is wrong on the other: the call fails with EBADF, which is not in the
    unsupported set and so escapes as a raw error. A descriptor this process opened on
    the operand's own directory carries neither assumption.
    """
    from pathlib import Path as RuntimePath  # noqa: PLC0415 -- operands are built here, not merely annotated

    calls: list[tuple] = []
    closed: list[int] = []

    def _fake_entry(source_fd: int, source_name: bytes, destination_fd: int, destination_name: bytes, flag: int) -> int:
        calls.append((source_fd, source_name, destination_fd, destination_name, flag))
        return 0

    monkeypatch.setattr(case_commands, "_resolve_no_replace_entry", lambda: (_fake_entry, 0x1))
    monkeypatch.setattr(case_commands, "_open_directory", lambda path: 40 + len(path.name))
    monkeypatch.setattr(case_commands, "_close_directory", closed.append)

    renamer = case_commands._no_replace_renamer()
    assert renamer is not None
    # Deliberately relative, the way the default --cases-dir arrives.
    assert renamer(RuntimePath("cases/.creating-op"), RuntimePath("cases/IR-REL")) == 0

    (source_fd, source_name, destination_fd, destination_name, flag) = calls[0]
    assert (source_fd, destination_fd) == (45, 45), "the operands were not named against their own directory"
    assert (source_name, destination_name) == (b".creating-op", b"IR-REL"), "a path was passed where a base name belongs"
    assert flag == 0x1
    assert sorted(closed) == [45, 45], "a directory descriptor was left open"


def test_cli_the_case_that_refused_a_name_cannot_be_replaced_before_the_refusal_is_filed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.1: 拒否は衝突した世代の監査ログへ記録する。

    Reading the colliding directory's identity after the refusal cannot establish which
    case it was: the refusal and the read are two lookups of the same name, and a
    delete-and-recreate lands between them however early the read is placed. So the
    case at the name is held from before the attempt until the refusal is filed, and
    `delete-case` -- which needs the same lock for its whole operation -- cannot take
    it away in the meantime.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-023"
    # Generation B: the case the second creation will collide with.
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    generation_b = _generation(cases_dir, case_id)
    interleaved: dict[str, object] = {}
    real_publish = case_commands._publish_atomically

    def _try_to_replace_the_case_after_the_collision(**kwargs: object) -> None:
        try:
            real_publish(**kwargs)
        except FileExistsError:
            if "delete" not in interleaved:
                interleaved["delete"] = _attempted_delete_case(cases_dir, case_id)
                interleaved["delete_stderr"] = capsys.readouterr().err
            raise

    monkeypatch.setattr(case_commands, "_publish_atomically", _try_to_replace_the_case_after_the_collision)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    monkeypatch.undo()
    assert interleaved["delete"] == "exit=1", "the case that caused the refusal was removed before it was filed"
    assert "E_STATE_CONFLICT_RUNNING" in str(interleaved["delete_stderr"])
    assert "E_CASE_ALREADY_EXISTS" in capsys.readouterr().err
    # Still generation B, and B's own log carries the refusal it caused.
    assert _generation(cases_dir, case_id) == generation_b
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [
        ("case_create", "success"),
        ("case_create", "rejected"),
    ]


def _rename_raising(error: OSError):
    """Replace ``Path.rename`` so a publication fails with a chosen OS error."""

    def _rename(_self: Path, _target: Path) -> None:
        raise error

    return _rename


@pytest.mark.skipif(sys.platform != "win32", reason="only the Windows branch classifies a rename error by the destination")
def test_cli_an_access_denied_rename_onto_an_existing_case_is_a_collision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.1: 既存ディレクトリとの衝突は、OSがどの形で返しても`E_CASE_ALREADY_EXISTS`とする。

    Windows returns the same collision as ERROR_ALREADY_EXISTS in most orderings and as
    ERROR_ACCESS_DENIED in others, so catching only the first made the contract depend
    on which one the OS happened to pick -- the same race reached the operator as
    `E_CASE_ALREADY_EXISTS` on one run and a raw PermissionError on the next.

    Injected rather than raced, so the test does not depend on that variability.
    """
    from pathlib import Path as RuntimePath  # noqa: PLC0415 -- patched here, not merely annotated

    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-026"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    denied = PermissionError(errno.EACCES, "Access is denied", str(cases_dir / case_id))
    denied.winerror = 5
    monkeypatch.setattr(RuntimePath, "rename", _rename_raising(denied))

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    monkeypatch.undo()
    assert capsys.readouterr().err.startswith("ERROR: E_CASE_ALREADY_EXISTS")
    # The case that held the name is untouched, and it did get the rejection: this
    # creation held it across the attempt.
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [
        ("case_create", "success"),
        ("case_create", "rejected"),
    ]
    assert not (cases_dir / case_id / "run.lock").exists()
    assert list(cases_dir.iterdir()) == [cases_dir / case_id]


@pytest.mark.skipif(sys.platform != "win32", reason="only the Windows branch classifies a rename error by the destination")
def test_cli_an_access_denied_rename_with_no_case_at_the_name_is_reported_as_itself(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A permission problem that is not a collision must not be dressed up as one.

    Nothing ever appears at the name, so every retry gets the same answer and the last
    one is raised as itself once the budget is spent.
    """
    from pathlib import Path as RuntimePath  # noqa: PLC0415 -- patched here, not merely annotated

    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-027"
    cases_dir.mkdir(parents=True)
    denied = PermissionError(errno.EACCES, "Access is denied", str(cases_dir / case_id))
    denied.winerror = 5
    monkeypatch.setattr(RuntimePath, "rename", _rename_raising(denied))

    with pytest.raises(PermissionError):
        main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)])

    monkeypatch.undo()
    assert not (cases_dir / case_id).exists()
    assert list(cases_dir.iterdir()) == [], "the staging directory outlived the failure"


@pytest.mark.skipif(sys.platform != "win32", reason="only the Windows branch classifies a rename error by the destination")
def test_cli_a_collision_deleted_before_the_destination_is_looked_at_is_republished(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4.1: rename先が無いことは何も確定させない。あいまいなエラーは公開のやり直しで解く。

    The destination is consulted only to establish a collision, never to rule one out.
    A case that took the name can be deleted between the ERROR_ACCESS_DENIED and that
    look, and reading the gap as "no collision" handed the operator a raw
    PermissionError for a collision that was real. Publication is retried instead: the
    name did come free, so the case is created -- it arrived, was deleted, then this
    one was made, which is a correct order for all three.
    """
    from pathlib import Path as RuntimePath  # noqa: PLC0415 -- patched here, not merely annotated

    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-028"
    cases_dir.mkdir(parents=True)
    real_rename = RuntimePath.rename
    collided: dict[str, object] = {}

    def _collide_then_vanish(self: Path, target: Path) -> None:
        if collided:
            real_rename(self, target)
            return
        collided["happened"] = True
        # A case takes the name after the hold was attempted -- so this creation never
        # held it -- and Windows reports the collision as ERROR_ACCESS_DENIED...
        assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
        collided["generation"] = _generation(cases_dir, case_id)
        denied = PermissionError(errno.EACCES, "Access is denied", str(cases_dir / case_id))
        denied.winerror = 5
        # ...and is gone again before the destination can be looked at.
        assert _attempted_delete_case(cases_dir, case_id) == "exit=0"
        raise denied

    monkeypatch.setattr(RuntimePath, "rename", _collide_then_vanish)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    monkeypatch.undo()
    # The name holds this creation, published by the retry, carrying its own
    # `case_create` and nothing of the generation it collided with.
    assert _generation(cases_dir, case_id) != collided["generation"]
    assert (cases_dir / case_id / "case.yaml").exists()
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [("case_create", "success")]
    assert not (cases_dir / case_id / "run.lock").exists()
    # Only the deleted generation's archive is beside it: no staging outlived either.
    assert sorted(cases_dir.iterdir()) == sorted([cases_dir / "_audit_archive", cases_dir / case_id])


def test_cli_an_old_generations_delete_leaves_the_next_generations_lock_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """07章「解放は保持者だけが行う」・4.1「衝突相手は、衝突が起きる前から押さえる」。

    `delete-case` removes the case directory while holding its lock and still has the
    archived `case_delete` to write afterwards, so the case's name is free before that
    lock context ends. A case created in the window takes its own `run.lock` at the
    same pathname, and the old context unlinked it by path -- releasing a lock whose
    holder still believed it owned it. A creation that had pinned the case it was about
    to collide with lost the pin that way, leaving the name free to be deleted and
    reused, and its refusal filed against a generation that had no part in it.
    """
    import contextlib  # noqa: PLC0415 -- one test needs a hold that outlives a callback
    import uuid  # noqa: PLC0415 -- ditto, for the holder's own operation ID

    from atoami.core.run_lock import case_run_lock, read_lock_holder  # noqa: PLC0415

    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-030"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    generation_a = _generation(cases_dir, case_id)

    real_append = case_commands.append_operation_entry
    pin_operation_id = uuid.uuid4().hex
    held = contextlib.ExitStack()
    interleaved: dict[str, object] = {}

    def _interleave_a_new_generation(**kwargs: object) -> object:
        if kwargs.get("event_type") != "case_delete" or interleaved:
            return real_append(**kwargs)
        # A's directory is gone by now, but A's delete is still inside its lock block.
        interleaved["reached"] = True
        assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
        interleaved["generation_b"] = _generation(cases_dir, case_id)
        # B is pinned by a creation about to collide with it, exactly as
        # `_held_case_at_this_name` does, and the pin outlives this callback.
        held.enter_context(
            case_run_lock(
                case_dir=cases_dir / case_id,
                case_id=case_id,
                operation="create-case",
                operation_id=pin_operation_id,
                actor_username="tester",
            ),
        )
        return real_append(**kwargs)

    monkeypatch.setattr(case_commands, "append_operation_entry", _interleave_a_new_generation)

    with held:
        assert _attempted_delete_case(cases_dir, case_id) == "exit=0"
        monkeypatch.undo()
        # The pin survived the old generation's cleanup...
        holder = read_lock_holder(cases_dir / case_id) or {}
        assert holder.get("operation_id") == pin_operation_id
        # ...so B cannot be deleted and replaced while the creation still holds it, and
        # the refusal it is about to file can only reach the generation it pinned.
        assert _attempted_delete_case(cases_dir, case_id) == "exit=1"

    assert interleaved["generation_b"] != generation_a, "the new generation is the same directory"
    assert read_lock_holder(cases_dir / case_id) is None, "the pin outlived its own block"


def _archived_generation(cases_dir: Path, case_id: str) -> Path:
    """The single archived generation of a deleted case."""
    generations = sorted((cases_dir / "_audit_archive" / case_id).iterdir())
    assert len(generations) == 1, f"expected one archived generation, found {generations}"
    return generations[0]


def test_cli_a_deletion_lets_nothing_into_the_case_it_is_taking_apart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4.7: 削除はrenameで成立させる。ケース名の位置を空にしてから消さない。

    Deleting the case in place unlinked `run.lock` along with everything else, so from
    that unlink until the final `rmdir` the case's name held a directory that had been
    started on and that nobody was holding. A `create-case` that had seen `case.yaml`
    a moment earlier could take a lock there, and the lock it planted made the `rmdir`
    fail: the archive was then discarded as a deletion that did not happen, and what
    was left at the name was a case with no manifest and no history at all.
    """
    import contextlib  # noqa: PLC0415 -- one test needs a hold that outlives a callback
    import os  # noqa: PLC0415 -- the intrusion is timed on the deletion's own rmdir
    import uuid  # noqa: PLC0415 -- for the intruder's own operation ID

    from atoami.core.run_lock import case_run_lock  # noqa: PLC0415

    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-031"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    case_dir = cases_dir / case_id

    real_rmdir = os.rmdir
    intruder_operation_id = uuid.uuid4().hex
    intruder = contextlib.ExitStack()
    attempted: dict[str, object] = {}

    def _intrude_before_the_last_rmdir(path: object, *args: object, **kwargs: object) -> None:
        if not attempted:
            attempted["rmdir_of"] = str(path)
            # A creation that saw `case.yaml` before this deletion started now reaches
            # the case's name -- the moment it used to be able to plant a lock inside a
            # directory the deletion had already emptied.
            with contextlib.suppress(OSError, RuntimeError):
                intruder.enter_context(
                    case_run_lock(
                        case_dir=case_dir,
                        case_id=case_id,
                        operation="create-case",
                        operation_id=intruder_operation_id,
                        actor_username="tester",
                    ),
                )
                attempted["locked"] = True
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", _intrude_before_the_last_rmdir)

    with intruder:
        assert _attempted_delete_case(cases_dir, case_id) == "exit=0"

    monkeypatch.undo()
    assert "rmdir_of" in attempted, "the deletion never reached an rmdir, so nothing was timed on it"
    assert "locked" not in attempted, "the case being taken apart still answered to its own name"
    # The deletion is complete: no case, no half-emptied directory, no withdrawn tree.
    assert not case_dir.exists()
    assert list(cases_dir.iterdir()) == [cases_dir / "_audit_archive"]
    # And the history the case is survived by is whole.
    assert _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "success"),
    ]
    # The name is free again, and a new case can be created there.
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0


def _withdrawn_residue(cases_dir: Path) -> list[Path]:
    """The case trees a deletion withdrew but did not manage to remove."""
    return [item for item in cases_dir.iterdir() if item.name.startswith(case_commands.WITHDRAWN_DIR_PREFIX) and item.is_dir()]


def _fail_the_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the physical removal fail the way a held file makes it fail."""

    def _removal_fails(target_dir: Path) -> None:
        msg = f"injected removal failure for {target_dir}"
        raise PermissionError(msg)

    monkeypatch.setattr(case_commands, "_remove_directory_with_retry", _removal_fails)


def test_cli_a_deletion_that_cannot_remove_the_bytes_does_not_report_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 名前空間からの撤去と物理消去は別に記録し、物理消去の未完了を成功として返さない。

    The case is out of the namespace, but its results, raw output, normalized databases
    and extracted evidence are all still on disk. Reporting that as a success told an
    automated caller the data was gone while it was not, under a name no command
    accepts -- so nothing could finish the job either.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-032"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)

    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"

    monkeypatch.undo()
    stderr = capsys.readouterr().err
    assert "E_STATE_CASE_PURGE_INCOMPLETE" in stderr
    assert "purge-withdrawn" in stderr, "the operator was not told how to finish the deletion"
    # The case is out of the namespace, and the archive that now holds its only history
    # is kept -- with the two halves of the deletion recorded apart.
    assert not (cases_dir / case_id).exists()
    archived = _archived_generation(cases_dir, case_id)
    assert _operation_rows_in(archived, "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "failed"),
    ]
    recorded = json.loads(dict(_operation_rows_in(archived, "event_type, details"))["case_delete"])
    assert recorded["withdrawn"] is True, "the withdrawal and the removal were not recorded apart"
    assert "injected removal failure" in recorded["deletion_failure"]
    # And the bytes really are still there, under a name no case_id resolves to.
    (residue,) = _withdrawn_residue(cases_dir)
    assert recorded["withdrawn_dir"] == str(residue)
    assert (residue / "case.yaml").exists()
    assert main(["delete-case", "--case-id", residue.name, "--cases-dir", str(cases_dir), "--confirm"]) == 1
    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err


def test_cli_purge_withdrawn_finishes_a_deletion_that_could_not_remove_the_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 残った撤去先は`purge-withdrawn`で回収する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-033"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)
    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"
    monkeypatch.undo()
    capsys.readouterr()

    (residue,) = _withdrawn_residue(cases_dir)
    operation_id = residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)

    # The preview names what it would remove without touching it.
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["case_id"] == case_id
    assert preview["withdrawn_dir"] == str(residue)
    assert preview["impact"]["would_delete_bytes"] > 0
    assert residue.exists()

    # Without --confirm nothing is removed either.
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir)]) == 1
    assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
    assert residue.exists()

    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    assert "Deletion of case" in capsys.readouterr().out
    assert _withdrawn_residue(cases_dir) == [], "the bytes the deletion left are still there"
    assert list(cases_dir.iterdir()) == [cases_dir / "_audit_archive"], "the withdrawal record outlived what it recorded"
    # The history now carries the whole deletion: attempted, failed, then completed.
    assert _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "failed"),
        ("case_delete", "success"),
    ]


def test_cli_purge_withdrawn_still_works_when_the_failure_could_not_be_recorded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 撤去の記録は撤去の完了条件であり、監査への追記とは別に永続化する。

    Appending to the archive is best effort -- a failed write is returned as a warning,
    not raised. Authorising the recovery on that entry meant a deletion could withdraw
    the case, fail to remove it, fail to record the failure, and leave a tree the
    recovery command then refused as unaccounted for: the very failure that made
    recovery necessary was the one that made it impossible.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-034"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)
    monkeypatch.setattr(case_commands, "append_operation_entry", lambda **_kwargs: "W_OPERATION_LOG_WRITE_FAILED: injected")

    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"

    monkeypatch.undo()
    stderr = capsys.readouterr().err
    assert "E_STATE_CASE_PURGE_INCOMPLETE" in stderr
    assert "could not be recorded" in stderr, "the operator was not told the audit entry is missing"
    # Nothing recorded the failure, so the archive holds only the creation...
    archived = _archived_generation(cases_dir, case_id)
    assert _operation_rows_in(archived, "event_type, result_status") == [("case_create", "success")]
    # ...and the recovery the operator was handed still works on that evidence alone.
    (residue,) = _withdrawn_residue(cases_dir)
    operation_id = residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    capsys.readouterr()
    assert _withdrawn_residue(cases_dir) == []
    assert list(cases_dir.iterdir()) == [cases_dir / "_audit_archive"]
    assert _operation_rows_in(archived, "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "success"),
    ]


def test_cli_purge_withdrawn_reports_a_repeated_failure_as_the_same_domain_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The condition that needed recovering usually has not gone away yet.

    A retry that fails the same way has to reach the caller as a return code, not as a
    raw OSError out of the CLI boundary, and it must leave the residue and the archive
    exactly as they were so a later retry still has something to finish.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-035"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)
    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"
    capsys.readouterr()
    (residue,) = _withdrawn_residue(cases_dir)
    operation_id = residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)

    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1

    monkeypatch.undo()
    assert "E_STATE_CASE_PURGE_INCOMPLETE" in capsys.readouterr().err
    # The residue, its record and the archive are all still there to try again on.
    assert _withdrawn_residue(cases_dir) == [residue]
    assert _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "failed"),
        ("case_delete", "failed"),
    ]
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0
    assert _withdrawn_residue(cases_dir) == []


def test_cli_purge_withdrawn_refuses_a_directory_no_archive_accounts_for(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 撤去の記録が無い撤去先は回収しない。

    The name being the right shape is not why a directory may be deleted. Only the
    record a withdrawal wrote before it moved the case shows this is a withdrawal of
    ours to finish rather than someone else's directory.
    """
    cases_dir = tmp_path / "cases"
    operation_id = "0123456789abcdef0123456789abcdef"
    planted = cases_dir / f"{case_commands.WITHDRAWN_DIR_PREFIX}{operation_id}"
    planted.mkdir(parents=True)
    (planted / "case.yaml").write_text("schema_version: '1.0'\n", encoding="utf-8")

    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1

    assert "E_STATE_WITHDRAWN_UNRECORDED" in capsys.readouterr().err
    assert (planted / "case.yaml").exists(), "an unaccounted-for directory was removed anyway"


def test_cli_purge_withdrawn_reports_a_missing_target_as_not_found(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Nothing to finish is a not-found, not a silent success."""
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir(parents=True)

    assert main(["purge-withdrawn", "--operation-id", "0123456789abcdef0123456789abcdef", "--cases-dir", str(cases_dir), "--confirm"]) == 1

    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err
    assert list(cases_dir.iterdir()) == []


def _withdrawal_record_of(cases_dir: Path, operation_id: str) -> Path:
    """The record a withdrawal wrote before it took the case out of its name."""
    return cases_dir / f"{case_commands.WITHDRAWN_DIR_PREFIX}{operation_id}.json"


def _operation_of_the_residue(cases_dir: Path) -> str:
    """The operation that withdrew the single case tree still left under the root."""
    (residue,) = _withdrawn_residue(cases_dir)
    return residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)


def test_cli_purge_withdrawn_finishes_the_deletion_in_the_archive_the_case_already_has(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 回収は撤去時の記録に依り、その記録は退避先を世代で名指す。

    A path in the record only means what it meant from the directory that wrote it.
    Deleting with a relative ``--cases-dir`` and finishing the deletion from somewhere
    else resolved the same string against a different root: the residue was removed
    correctly, but the completion was appended to an archive created next to the new
    working directory, while the case's own archive still said the deletion had failed.
    One deletion, two histories, neither of them complete.
    """
    deleted_from = tmp_path / "deleted-from"
    recovered_from = tmp_path / "recovered-from"
    deleted_from.mkdir()
    recovered_from.mkdir()
    case_id = "IR-ORDER-036"

    monkeypatch.chdir(deleted_from)
    assert main(["create-case", "--case-id", case_id, "--cases-dir", "cases"]) == 0
    _fail_the_removal(monkeypatch)
    assert main(["delete-case", "--case-id", case_id, "--cases-dir", "cases", "--confirm"]) == 1
    monkeypatch.undo()
    capsys.readouterr()

    cases_dir = deleted_from / "cases"
    operation_id = _operation_of_the_residue(cases_dir)

    # The same cases root, named the other way, from a directory that is not its parent.
    monkeypatch.chdir(recovered_from)
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    capsys.readouterr()
    assert _withdrawn_residue(cases_dir) == []
    assert list(recovered_from.iterdir()) == [], "the completion was recorded next to the working directory"
    assert _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "failed"),
        ("case_delete", "success"),
    ]


def _fail_the_record_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make dropping the withdrawal record fail the way a held file makes it fail."""
    unlink = Path.unlink

    def _unlink_fails(self: Path, *args: object, **kwargs: object) -> None:
        if self.name.startswith(case_commands.WITHDRAWN_DIR_PREFIX) and self.suffix == ".json":
            msg = f"injected record cleanup failure for {self}"
            raise PermissionError(msg)
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _unlink_fails)


def test_cli_a_deletion_whose_record_outlives_it_is_still_a_completed_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 記録の後始末の失敗は、完了した削除を失敗として返す理由にならない。

    Dropping the record is the last step of a deletion and the only one whose failure
    destroys nothing: the tree is gone and the archive says so. Raising there ended a
    completed deletion in a traceback out of the CLI, so the caller could not tell from
    the result that the data really was gone -- and the record it left behind was not
    recoverable through any command either.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-037"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_record_cleanup(monkeypatch)
    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    output = capsys.readouterr()
    assert "deleted successfully" in output.out
    assert "the deletion itself is complete" in output.err.casefold(), "the caller was not told the deletion stands"
    # The case is gone and its history is complete; only the spent record is left.
    assert not (cases_dir / case_id).exists()
    assert _withdrawn_residue(cases_dir) == []
    archived = _archived_generation(cases_dir, case_id)
    assert _operation_rows_in(archived, "event_type, result_status") == [("case_create", "success"), ("case_delete", "success")]
    (leftover,) = [item for item in cases_dir.iterdir() if item.is_file()]
    operation_id = leftover.stem.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)
    assert leftover == _withdrawal_record_of(cases_dir, operation_id)

    # While the same condition holds, the recovery says so rather than reporting success.
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1
    assert "E_STATE_CASE_PURGE_INCOMPLETE" in capsys.readouterr().err
    assert leftover.exists()

    # Once it lifts, the same command clears the residue without recording a second deletion.
    monkeypatch.undo()
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    assert "is recorded as complete" in capsys.readouterr().out
    assert list(cases_dir.iterdir()) == [cases_dir / "_audit_archive"]
    assert _operation_rows_in(archived, "event_type, result_status") == [("case_create", "success"), ("case_delete", "success")]


def test_cli_a_purge_whose_record_cleanup_fails_still_completed_the_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The recovery removes the bytes and records it; the record is spent either way."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-038"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)
    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"
    monkeypatch.undo()
    capsys.readouterr()
    operation_id = _operation_of_the_residue(cases_dir)

    _fail_the_record_cleanup(monkeypatch)
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    output = capsys.readouterr()
    assert "is complete" in output.out
    assert "the deletion itself is complete" in output.err.casefold()
    assert _withdrawn_residue(cases_dir) == [], "the bytes the deletion left are still there"
    assert _withdrawal_record_of(cases_dir, operation_id).exists()
    assert _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "failed"),
        ("case_delete", "success"),
    ]

    monkeypatch.undo()
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0
    capsys.readouterr()
    assert list(cases_dir.iterdir()) == [cases_dir / "_audit_archive"]


def test_cli_purge_withdrawn_refuses_a_record_that_does_not_state_a_whole_withdrawal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 記録に裏づけられない撤去先は回収しない。

    Being a JSON object was as far as the check went, so a record missing what a
    withdrawal has to state got through on its syntax alone and the missing field
    raised out of the CLI instead of refusing the recovery. A ``case_id`` that is not a
    name would address something other than this case's own archive, and a record
    naming another operation is not a record of this withdrawal however it got there.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-039"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)
    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"
    monkeypatch.undo()
    capsys.readouterr()

    (residue,) = _withdrawn_residue(cases_dir)
    operation_id = residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)
    record_path = _withdrawal_record_of(cases_dir, operation_id)
    intact = json.loads(record_path.read_text(encoding="utf-8"))

    unusable = [
        {"case_id": case_id},
        {**intact, "audit_archive_generation": None},
        {**intact, "withdrawn_at": ""},
        {**intact, "operation_id": "0123456789abcdef"},
        {**intact, "case_id": f"..{os.sep}{case_id}"},
        {**intact, "audit_archive_generation": ".."},
    ]
    for payload in unusable:
        record_path.write_text(json.dumps(payload), encoding="utf-8")

        assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1, payload

        assert "E_STATE_WITHDRAWN_UNRECORDED" in capsys.readouterr().err, payload
        assert (residue / "case.yaml").exists(), f"a tree was removed on {payload}"

    # The intact record still authorises the recovery it was written for.
    record_path.write_text(json.dumps(intact), encoding="utf-8")
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0
    capsys.readouterr()
    assert _withdrawn_residue(cases_dir) == []


def _audit_archive_tree(cases_dir: Path) -> list[Path]:
    """Every path under the audit archive, so a write anywhere in it can be detected."""
    return sorted((cases_dir / "_audit_archive").rglob("*"))


def test_cli_purge_withdrawn_refuses_a_record_whose_name_windows_resolves_to_another(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 記録の値がそのまま1つのディレクトリ名であることまで確かめる。

    Being one path segment was the whole check, and Windows resolves a name after
    dropping surrounding whitespace and a trailing dot: ``"IR-1 "`` passed as a name of
    its own and then opened the existing ``IR-1``. ``purge-withdrawn`` takes no
    ``--case-id``, so the CLI's pre-dispatch validator never sees this value, and the
    record's ``case_id`` is what decides which case's archive a completion is appended
    to. A record altered that way authorised removing the withdrawn tree and recording
    the deletion through an aliased path -- provenance that reads as sound and does not
    name the case it came from.

    A reserved device name resolves away from the filesystem entirely, and the archive
    generation is a composed name rather than an operator's, so it is held to what the
    deletion that wrote it could have produced.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ALIAS-041"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)
    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"
    monkeypatch.undo()
    capsys.readouterr()

    (residue,) = _withdrawn_residue(cases_dir)
    operation_id = residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)
    record_path = _withdrawal_record_of(cases_dir, operation_id)
    intact = json.loads(record_path.read_text(encoding="utf-8"))
    generation = intact["audit_archive_generation"]
    archive_before = _audit_archive_tree(cases_dir)
    rows_before = _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status")

    aliased = [
        # Windows drops these when it resolves the name, so each one addresses the
        # canonical directory of a spelling that is not what the record states.
        {**intact, "case_id": f"{case_id} "},
        {**intact, "case_id": f" {case_id}"},
        {**intact, "case_id": f"{case_id}."},
        {**intact, "case_id": "CON"},
        {**intact, "audit_archive_generation": f"{generation} "},
        {**intact, "audit_archive_generation": f"{generation}."},
        # A generation the composing deletion could not have named (9章).
        {**intact, "audit_archive_generation": "20260908T101010Z-not-a-uuid4-hex"},
    ]
    for payload in aliased:
        record_path.write_text(json.dumps(payload), encoding="utf-8")

        assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1, payload

        assert "E_STATE_WITHDRAWN_UNRECORDED" in capsys.readouterr().err, payload
        assert (residue / "case.yaml").exists(), f"a tree was removed on {payload}"
        assert _audit_archive_tree(cases_dir) == archive_before, f"an archive was written through {payload}"
        assert _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status") == rows_before, (
            f"a completion was recorded through {payload}"
        )

    # The record the withdrawal actually wrote still authorises the recovery.
    record_path.write_text(json.dumps(intact), encoding="utf-8")
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0
    capsys.readouterr()
    assert _withdrawn_residue(cases_dir) == []
    assert _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status") == [
        *rows_before,
        ("case_delete", "success"),
    ]


def test_cli_purge_withdrawn_refuses_an_operation_id_that_addresses_another_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 撤去のoperation IDは、記録にも撤去先にも解決される前に確立する。

    The record's own fields were held to their writers, but the operation ID naming the
    withdrawal was only held to what a cancellation request file can carry, which admits
    a trailing dot. The two things composed from it do not alias alike: Windows resolves
    ``.deleting-<id>.`` to the existing ``.deleting-<id>``, while ``.deleting-<id>..json``
    and ``.deleting-<id>.json`` stay two distinct files. A copied record that agreed with
    itself under the aliased spelling therefore authorised removing another operation's
    tree and filed the completion under an ID that named no withdrawal -- leaving the
    real record behind, so the canonical retry recorded the same physical deletion again.

    Equality between a record and its caller cannot establish this: both sides were the
    alias. The spelling has to be settled before either path is composed.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-OP-ALIAS-041"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)
    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"
    monkeypatch.undo()
    capsys.readouterr()

    (residue,) = _withdrawn_residue(cases_dir)
    operation_id = residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)
    record_path = _withdrawal_record_of(cases_dir, operation_id)
    intact = json.loads(record_path.read_text(encoding="utf-8"))
    archive_before = _audit_archive_tree(cases_dir)
    rows_before = _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status")

    # A record of its own, naming the alias, consistent with itself in every field.
    alias = f"{operation_id}."
    _withdrawal_record_of(cases_dir, alias).write_text(json.dumps({**intact, "operation_id": alias}), encoding="utf-8")
    if sys.platform == "win32":
        assert (cases_dir / f"{case_commands.WITHDRAWN_DIR_PREFIX}{alias}").samefile(residue), (
            "the alias no longer reaches the original tree, so this asserts nothing"
        )

    assert main(["purge-withdrawn", "--operation-id", alias, "--cases-dir", str(cases_dir), "--confirm"]) == 1

    assert "E_INPUT_INVALID" in capsys.readouterr().err
    assert (residue / "case.yaml").exists(), "another operation's tree was removed"
    assert record_path.exists(), "the withdrawal that owns the tree lost its record"
    assert _audit_archive_tree(cases_dir) == archive_before, "an archive was written through the alias"
    assert _operation_rows_in(_archived_generation(cases_dir, case_id), "event_type, result_status") == rows_before

    # The deletion is still finishable, and finishing it is recorded once.
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0
    capsys.readouterr()
    assert _withdrawn_residue(cases_dir) == []
    completions = [
        row
        for row in _operation_rows_in(_archived_generation(cases_dir, case_id), "operation_id, event_type, result_status")
        if row[1:] == ("case_delete", "success")
    ]
    assert completions == [(operation_id, "case_delete", "success")], "one physical deletion, one completion"


def test_cli_purge_withdrawn_refuses_a_record_naming_another_operations_archive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 記録は、撤去先と退避先が同じ削除operationのものであることまで述べる。

    A generation is composed from a UTC second and the deleting operation's ID, so the
    archive a record names states which operation wrote it. Checking only that the name
    is well formed and the directory is there leaves a record that describes two
    deletions at once: the same case deleted twice has a second generation that is real,
    and a record pointing at it appended this deletion's completion to the other one's
    history -- both deletions in one archive, and none in the other.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-OP-GEN-041"

    # A first deletion, completed, leaving a real generation of its own.
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0
    (finished,) = sorted((cases_dir / "_audit_archive" / case_id).iterdir())

    # A second deletion of the same case ID that cannot remove the bytes.
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    _fail_the_removal(monkeypatch)
    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"
    monkeypatch.undo()
    capsys.readouterr()

    (residue,) = _withdrawn_residue(cases_dir)
    operation_id = residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)
    record_path = _withdrawal_record_of(cases_dir, operation_id)
    intact = json.loads(record_path.read_text(encoding="utf-8"))
    assert intact["audit_archive_generation"] != finished.name
    finished_rows_before = _operation_rows_in(finished, "event_type, result_status")

    # Well formed, present on disk, and the archive of the other deletion.
    record_path.write_text(json.dumps({**intact, "audit_archive_generation": finished.name}), encoding="utf-8")

    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1

    assert "E_STATE_WITHDRAWN_UNRECORDED" in capsys.readouterr().err
    assert (residue / "case.yaml").exists(), "the tree was removed on another operation's authority"
    assert _operation_rows_in(finished, "event_type, result_status") == finished_rows_before, (
        "a completion was appended to the other deletion's history"
    )


def test_cli_purge_withdrawn_refuses_when_the_archive_the_record_names_is_gone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Completing a deletion means appending it to the history the withdrawal set aside.

    With that archive gone there is nothing to append to, and creating one here would
    leave a lone completion beside a case whose deletion is recorded nowhere. What is
    wrong is the account of the case, not its bytes, so the bytes stay.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-040"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _fail_the_removal(monkeypatch)
    assert _attempted_delete_case(cases_dir, case_id) == "exit=1"
    monkeypatch.undo()
    capsys.readouterr()

    (residue,) = _withdrawn_residue(cases_dir)
    operation_id = residue.name.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)
    shutil.rmtree(_archived_generation(cases_dir, case_id))

    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1

    assert "E_STATE_WITHDRAWN_UNRECORDED" in capsys.readouterr().err
    assert (residue / "case.yaml").exists(), "the tree was removed with nowhere to record it"
    assert list((cases_dir / "_audit_archive" / case_id).iterdir()) == [], "an archive was created to record the completion in"


def _stop_before_recording_the_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    """End the process between removing the tree and recording that it is gone."""

    def _stops(**_kwargs: object) -> str | None:
        raise SystemExit(1)

    monkeypatch.setattr(case_commands, "append_operation_entry", _stops)


def test_cli_purge_withdrawn_records_a_deletion_interrupted_before_it_was_recorded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 撤去先が無い回復では、記録済みの削除と未記録の削除を区別する。

    Removing the tree and recording that it is gone are two durable steps, and stopping
    between them leaves a case that is deleted and a history that does not say so. The
    record is the only remaining evidence it happened. Treating an absent tree as proof
    that the record was spent deleted that evidence and appended nothing, which lost
    the deletion from the audit history for good.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-041"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _stop_before_recording_the_completion(monkeypatch)
    with pytest.raises(SystemExit):
        main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"])
    monkeypatch.undo()
    capsys.readouterr()

    # The case is gone, its tree is gone, and nothing in the archive says so yet.
    assert not (cases_dir / case_id).exists()
    assert _withdrawn_residue(cases_dir) == []
    archive = _archived_generation(cases_dir, case_id)
    assert _operation_rows_in(archive, "event_type, result_status") == [("case_create", "success")]
    (record,) = [item for item in cases_dir.iterdir() if item.is_file()]
    operation_id = record.stem.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)

    # The preview says what is left to do without doing it.
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["case_withdrawn"] is True
    assert preview["deletion_recorded"] is False
    assert preview["impact"]["would_delete_count"] == 0
    assert record.exists()

    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    assert "is recorded as complete" in capsys.readouterr().out
    # The completion is in the case's own history, and only then is the record spent.
    assert _operation_rows_in(archive, "event_type, result_status") == [("case_create", "success"), ("case_delete", "success")]
    assert list(cases_dir.iterdir()) == [cases_dir / "_audit_archive"]

    # Running it again is a not-found, not a second completion.
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1
    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err
    assert _operation_rows_in(archive, "event_type, result_status") == [("case_create", "success"), ("case_delete", "success")]


def test_cli_two_recoveries_of_one_unrecorded_deletion_record_it_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One deletion gets one completion, however many recoveries run at once.

    Asking the archive whether the completion is there and then appending it are two
    statements, and two recoveries of the same withdrawal both read the same absence
    before either wrote. Both appended, and one deletion ended up with two completion
    events -- so the question is carried by the append itself, and the write lock
    decides between them.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-044"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    _stop_before_recording_the_completion(monkeypatch)
    with pytest.raises(SystemExit):
        main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"])
    monkeypatch.undo()
    capsys.readouterr()

    archive = _archived_generation(cases_dir, case_id)
    assert _operation_rows_in(archive, "event_type, result_status") == [("case_create", "success")]
    (record,) = [item for item in cases_dir.iterdir() if item.is_file()]
    operation_id = record.stem.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)

    # Hold both recoveries at the append, so they reach it together rather than by luck.
    appending = threading.Barrier(2, timeout=30)
    append = case_commands.append_operation_entry

    def _append_together(**kwargs: object) -> str | None:
        appending.wait()
        return append(**kwargs)

    monkeypatch.setattr(case_commands, "append_operation_entry", _append_together)

    outcomes: list[object] = []

    def _recover() -> None:
        try:
            outcomes.append(main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]))
        except BaseException as exc:  # noqa: BLE001 -- reported as the thread's outcome
            outcomes.append(exc)

    recoveries = [threading.Thread(target=_recover) for _ in range(2)]
    for thread in recoveries:
        thread.start()
    for thread in recoveries:
        thread.join(timeout=60)
        assert not thread.is_alive(), "a recovery never finished"
    monkeypatch.undo()
    capsys.readouterr()

    assert outcomes == [0, 0], outcomes
    assert _operation_rows_in(archive, "event_type, result_status") == [("case_create", "success"), ("case_delete", "success")]
    assert not record.exists(), "the withdrawal record outlived the completion it was waiting for"
    assert list(cases_dir.iterdir()) == [cases_dir / "_audit_archive"]


def test_cli_a_deletion_that_could_not_record_its_completion_keeps_its_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failed append loses the deletion from the history exactly as an interruption does.

    Appending is best effort, so the entry can simply not be written. Dropping the
    record afterwards leaves the same unrecorded deletion with nothing left to record
    it from, so the record is kept until the archive holds the completion.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-042"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    monkeypatch.setattr(case_commands, "append_operation_entry", lambda **_kwargs: "W_OPERATION_LOG_WRITE_FAILED: injected")
    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    monkeypatch.undo()
    output = capsys.readouterr()
    assert "deleted successfully" in output.out
    assert "the completion could not be recorded" in output.err
    assert "purge-withdrawn" in output.err, "the operator was not told how to finish the history"
    archive = _archived_generation(cases_dir, case_id)
    assert _operation_rows_in(archive, "event_type, result_status") == [("case_create", "success")]
    (record,) = [item for item in cases_dir.iterdir() if item.is_file()]
    operation_id = record.stem.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)

    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    capsys.readouterr()
    assert _operation_rows_in(archive, "event_type, result_status") == [("case_create", "success"), ("case_delete", "success")]
    assert list(cases_dir.iterdir()) == [cases_dir / "_audit_archive"]


def test_cli_a_rollback_that_leaves_its_record_does_not_report_the_case_deleted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: rename前の失敗では、ケースが削除されていないことを報告する。

    The same leftover record on the other side of the rename means the opposite thing.
    Here the case never left its name: it is whole, nothing was archived, nothing was
    removed. Reporting it with the wording used after a completed deletion told the
    operator the case was gone while they still had it -- the one direction a recovery
    decision must never be wrong in.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-043"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    def _withdrawal_fails(**_kwargs: object) -> Path:
        msg = "injected withdrawal failure"
        raise PermissionError(msg)

    monkeypatch.setattr(case_commands, "_withdraw_case_directory", _withdrawal_fails)
    _fail_the_record_cleanup(monkeypatch)

    # The rollback re-raises the failure that stopped the withdrawal, unchanged.
    with pytest.raises(PermissionError, match="injected withdrawal failure"):
        main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"])

    monkeypatch.undo()
    stderr = capsys.readouterr().err
    assert "was not deleted and is intact" in stderr
    assert "the deletion itself is complete" not in stderr.casefold(), "a live case was reported as deleted"
    # The case really is whole, and nothing was withdrawn or archived.
    assert (cases_dir / case_id / "case.yaml").exists()
    assert _withdrawn_residue(cases_dir) == []
    assert list((cases_dir / "_audit_archive" / case_id).iterdir()) == [], "a deletion that did not happen kept an archive"
    (record,) = [item for item in cases_dir.iterdir() if item.is_file()]
    operation_id = record.stem.removeprefix(case_commands.WITHDRAWN_DIR_PREFIX)

    # The recovery drops that record without claiming a deletion happened.
    assert main(["purge-withdrawn", "--operation-id", operation_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    assert "was never withdrawn" in capsys.readouterr().out
    assert not record.exists()
    assert (cases_dir / case_id / "case.yaml").exists(), "the live case was touched by the recovery"
    assert list((cases_dir / "_audit_archive" / case_id).iterdir()) == [], "a completion was recorded for a case never deleted"


def test_cli_a_rejection_that_cannot_be_recorded_is_still_a_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.1: 記録はbest effortであり、拒否そのものはbest effortではない。

    Appending the refusal creates the log's parent and can touch the case warnings, so
    a filesystem error reaches this path. Letting it out in place of the refusal
    replaces a domain rejection with a raw exception: the case is already there whether
    or not that can be written down.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-025"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    def _audit_write_fails(**_kwargs: object) -> None:
        msg = "injected rejection audit failure"
        raise OSError(msg)

    monkeypatch.setattr(case_commands, "record_case_operation", _audit_write_fails)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    monkeypatch.undo()
    stderr = capsys.readouterr().err
    assert stderr.startswith("ERROR: E_CASE_ALREADY_EXISTS"), "the audit failure displaced the refusal"
    # The operator still learns the entry is missing.
    assert "could not be recorded" in stderr
    assert "injected rejection audit failure" in stderr
    # The existing case is untouched, and neither the hold nor the staging outlived it.
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [("case_create", "success")]
    assert not (cases_dir / case_id / "run.lock").exists()
    assert list(cases_dir.iterdir()) == [cases_dir / case_id]


def test_cli_a_late_arriving_collision_is_refused_without_a_per_case_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.1: 相手を証明できない衝突は、どのケースのログにも記録しない。

    A case that appears only after the hold was attempted was never held, so which
    generation refused this creation cannot be shown. Writing the refusal into whatever
    now holds the name would attribute it to a case that may not be the one, so it goes
    nowhere -- the refusal itself still stands.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-024"
    cases_dir.mkdir(parents=True)
    real_publish = case_commands._publish_atomically

    def _let_a_case_arrive_first(**kwargs: object) -> None:
        # The name was free when the hold was attempted; this is the case that takes it
        # in between, from a path this command never held.
        monkeypatch.setattr(case_commands, "_publish_atomically", real_publish)
        assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
        real_publish(**kwargs)

    monkeypatch.setattr(case_commands, "_publish_atomically", _let_a_case_arrive_first)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    monkeypatch.undo()
    assert "E_CASE_ALREADY_EXISTS" in capsys.readouterr().err
    # The case that arrived keeps a log of its own creation and nothing else.
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [("case_create", "success")]
    assert list(cases_dir.iterdir()) == [cases_dir / case_id], "the refused creation left something behind"


def test_cli_a_publish_that_fails_for_another_reason_reports_it_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unrelated rename failure is reported as itself, not as a name collision."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-021"
    monkeypatch.setattr(case_commands, "_IS_WINDOWS", False)
    monkeypatch.setattr(case_commands, "_no_replace_renamer", lambda: _emulated_no_replace_renamer(refuse_with=errno.EROFS))

    with pytest.raises(OSError) as excinfo:
        main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)])

    monkeypatch.undo()
    assert excinfo.value.errno == errno.EROFS
    assert not (cases_dir / case_id).exists()
    assert list(cases_dir.iterdir()) == [], "the staging directory outlived the failure"


def test_cli_a_rejection_does_not_recreate_a_case_deleted_alongside_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4.1: 拒否の記録が、同時に削除されたケースのパスを作り直してはならない。

    Appending to the operations log creates its parent directory, so checking that the
    case was there and then recording the refusal rebuilt the path of a case that
    `delete-case` had finished removing in between -- leaving a directory holding only
    an `operations_log.sqlite`, which blocked every later creation.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-009"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    interleaved: dict[str, object] = {}
    real_record = case_commands.record_case_operation

    def _delete_then_record(**kwargs: object) -> None:
        if kwargs.get("result_status") == "rejected" and "deleted" not in interleaved:
            interleaved["deleted"] = _attempted_delete_case(cases_dir, case_id)
        real_record(**kwargs)

    monkeypatch.setattr(case_commands, "record_case_operation", _delete_then_record)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 1

    monkeypatch.undo()
    # Whether the deletion got in or was locked out, the rejection left no path behind.
    if (cases_dir / case_id).exists():
        assert (cases_dir / case_id / "case.yaml").exists(), "the rejection recreated a deleted case path"
    # And creation is possible again rather than blocked by a manifest-less leftover.
    if not (cases_dir / case_id).exists():
        assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
        _assert_whole_case(cases_dir, case_id)


def test_cli_delete_case_interleaved_at_the_publish_instant_changes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last moment before the case exists, which is where the window used to be.

    Creation used to make the directory visible and only then take ownership of it, so
    a `delete-case` arriving in between claimed the directory the creator was filling.
    Both commands then failed over each other: the creator deleted the competitor's
    lock along with the directory, and what survived was a manifest-less directory that
    blocked every retry with E_CASE_ALREADY_EXISTS.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-005"
    interleaved: dict[str, object] = {}
    real_publish = case_commands._publish_staged_case

    def _interleave_then_publish(**kwargs: object) -> None:
        interleaved["outcome"] = _attempted_delete_case(cases_dir, case_id)
        interleaved["staging_survived"] = kwargs["staging_dir"].exists()
        real_publish(**kwargs)

    monkeypatch.setattr(case_commands, "_publish_staged_case", _interleave_then_publish)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert "E_INPUT_NOT_FOUND" in str(interleaved["outcome"])
    # The staging directory is the creator's alone: no other command can reach it, so
    # nothing it holds -- the audit log included -- can be taken out from under it.
    assert interleaved["staging_survived"] is True
    _assert_whole_case(cases_dir, case_id)


def test_cli_a_background_operation_cannot_reserve_a_case_that_is_still_being_created(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Background launch gates on the manifest too, or the claim is not the creator's alone.

    It reserves the run lock and spawns a worker before reading anything, so gating on
    the directory would put a reservation and a log directory inside state the creator
    still owns and discards on failure.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-ORDER-003"
    interleaved: dict[str, object] = {}
    real_save = case_commands.save_case_manifest

    def _interleave_then_save(manifest: object, manifest_path: Path) -> None:
        interleaved["exit_code"] = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--background"])
        real_save(manifest, manifest_path)

    monkeypatch.setattr(case_commands, "save_case_manifest", _interleave_then_save)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert interleaved["exit_code"] == 1
    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err
    assert not (cases_dir / case_id / "run.lock").exists()


def test_cli_rejects_case_yaml_with_unsupported_schema_version(tmp_path: Path) -> None:
    """3.3: 読込経路でも非対応majorを拒否し、case.yamlを書き換えない。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-SV-001"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    case_path = cases_dir / case_id / "case.yaml"
    case_path.write_text(case_path.read_text(encoding="utf-8").replace("schema_version: '1.0'", "schema_version: '2.0'"), encoding="utf-8")
    before = case_path.read_text(encoding="utf-8")

    assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"]) == 1

    assert case_path.read_text(encoding="utf-8") == before


def test_cli_missing_case_reports_input_not_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.9: ケース不在は E_INPUT_NOT_FOUND に統一する。"""
    assert main(["add-host", "--case-id", "NOPE", "--cases-dir", str(tmp_path / "cases"), "--host-id", "host-1", "--os", "windows"]) == 1
    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_delete_host_dry_run_reports_impact_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.5: 巻き込むアーティファクト数と削除規模を提示する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DRYRUN-001"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(_EVTX_RUN_CONFIG, encoding="utf-8")
    tools_path = _write_tools_config(tmp_path)
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_bytes(b"EVIDENCE")

    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])
    assert _add_evtx_artifact(cases_dir, case_id, evtx_dir) == 0
    _install_fake_hayabusa(monkeypatch, {"value": "Rule-A"})
    assert main(_run_argv(cases_dir, case_id, config_path, tools_path)) == 0
    capsys.readouterr()  # setup output is not part of the payload under test

    assert main(["delete-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--dry-run"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"
    assert payload["impact"]["would_delete_count"] == 1
    assert payload["impact"]["would_delete_artifact_count"] == 1
    assert payload["impact"]["would_delete_bytes"] > 0


def test_cli_delete_host_dry_run_reports_zero_bytes_before_any_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.5: 解析未実行でホストディレクトリが無い場合は0バイトとする。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DRYRUN-002"
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])
    capsys.readouterr()

    assert main(["delete-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--dry-run"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["impact"] == {"would_delete_count": 1, "would_delete_artifact_count": 0, "would_delete_bytes": 0}


def test_cli_add_host_rejects_a_leftover_host_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.2: 採番/指定したhost_idのディレクトリが残っていたら登録を拒否する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-HOST-LEFTOVER"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    (cases_dir / case_id / "windows-host-001" / "evtx_dir-001").mkdir(parents=True)

    assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--os", "windows"]) == 1

    assert "E_STATE_RESULT_DIR_EXISTS" in capsys.readouterr().err
    manifest = yaml.safe_load((cases_dir / case_id / "case.yaml").read_text(encoding="utf-8"))
    assert manifest["hosts"] == []


def test_cli_delete_host_without_confirm_reports_input_confirm_required(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.9: --confirm欠落は E_INPUT_CONFIRM_REQUIRED に統一する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-CONFIRM-001"
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])

    assert main(["delete-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1"]) == 1
    assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err


def test_cli_add_artifact_does_not_reuse_a_gap_between_existing_ids(tmp_path: Path) -> None:
    """AID-009: 既存IDの間に空いた欠番を再利用せず max+1 で採番する。

    採番は現存IDのmaxのみを見るため、最大値を削除した場合はその番号が再び採番される。
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-AID-009"
    case_path = _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])

    for index in range(3):
        memory = tmp_path / f"memory-{index}"
        memory.mkdir()
        (memory / "memory.raw").write_bytes(f"memory-bytes-{index}".encode())
        assert _add_artifact(cases_dir=cases_dir, case_id=case_id, host_id="host-1", artifact_type="memory_dir", path=memory) == 0
    assert _artifact_ids_by_host(case_path)["host-1"] == ["memory_dir-001", "memory_dir-002", "memory_dir-003"]

    rc_delete = main(
        [
            "delete-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--artifact-id",
            "memory_dir-002",
            "--confirm",
        ],
    )
    assert rc_delete == 0

    fresh = tmp_path / "memory-fresh"
    fresh.mkdir()
    (fresh / "memory.raw").write_bytes(b"memory-bytes-fresh")
    assert _add_artifact(cases_dir=cases_dir, case_id=case_id, host_id="host-1", artifact_type="memory_dir", path=fresh) == 0

    assert _artifact_ids_by_host(case_path)["host-1"] == ["memory_dir-001", "memory_dir-003", "memory_dir-004"]


def test_cli_add_artifact_continues_from_manually_assigned_high_id(tmp_path: Path) -> None:
    """AID-004: 手動指定 memory_dir-010 の次は memory_dir-011。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AID-004"
    case_path = _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])

    manual = tmp_path / "memory-manual"
    manual.mkdir()
    (manual / "memory.raw").write_bytes(b"memory-bytes-manual")
    auto = tmp_path / "memory-auto"
    auto.mkdir()
    (auto / "memory.raw").write_bytes(b"memory-bytes-auto")

    rc_manual = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "memory_dir",
            "--path",
            str(manual),
            "--artifact-id",
            "memory_dir-010",
        ],
    )
    assert rc_manual == 0
    assert _add_artifact(cases_dir=cases_dir, case_id=case_id, host_id="host-1", artifact_type="memory_dir", path=auto) == 0

    assert _artifact_ids_by_host(case_path)["host-1"] == ["memory_dir-010", "memory_dir-011"]


def test_cli_add_artifact_records_the_numbering_audit_trail(tmp_path: Path) -> None:
    """13.1「監査記録」: 自動採番値・衝突回数・最終決定値を残す。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AID-AUDIT"
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])

    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "memory.raw").write_bytes(b"memory-bytes")
    assert _add_artifact(cases_dir=cases_dir, case_id=case_id, host_id="host-1", artifact_type="memory_dir", path=memory) == 0

    with sqlite3.connect(cases_dir / case_id / "operations_log.sqlite") as conn:
        details = conn.execute("SELECT details FROM operation_entries WHERE event_type = 'artifact_add'").fetchone()[0]
    assert json.loads(details)["artifact_id_assignment"] == {
        "candidate": "memory_dir-001",
        "collision_count": 0,
        "assigned": "memory_dir-001",
    }


def test_cli_add_artifact_auto_numbers_sequentially_within_host(tmp_path: Path) -> None:
    """AID-001/AID-002: sequence continues per type within one host, independently across types."""
    cases_dir = tmp_path / "cases"
    case_path = _create_case_with_host(cases_dir=cases_dir, case_id="IR-AID-001", host_ids=["host-1"])

    first_memory = tmp_path / "memory-1"
    first_memory.mkdir()
    (first_memory / "memory.raw").write_bytes(b"memory-bytes-1")
    second_memory = tmp_path / "memory-2"
    second_memory.mkdir()
    (second_memory / "memory.raw").write_bytes(b"memory-bytes-2")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()

    assert _add_artifact(cases_dir=cases_dir, case_id="IR-AID-001", host_id="host-1", artifact_type="memory_dir", path=first_memory) == 0
    assert _add_artifact(cases_dir=cases_dir, case_id="IR-AID-001", host_id="host-1", artifact_type="memory_dir", path=second_memory) == 0
    assert _add_artifact(cases_dir=cases_dir, case_id="IR-AID-001", host_id="host-1", artifact_type="evtx_dir", path=evtx_dir) == 0

    assert _artifact_ids_by_host(case_path) == {"host-1": ["evtx_dir-001", "memory_dir-001", "memory_dir-002"]}


def test_cli_add_artifact_auto_numbering_is_scoped_per_host(tmp_path: Path) -> None:
    """AID-003: each host restarts the per-type sequence at 001."""
    cases_dir = tmp_path / "cases"
    case_path = _create_case_with_host(cases_dir=cases_dir, case_id="IR-AID-003", host_ids=["host-1", "host-2"])

    first_memory = tmp_path / "memory-1"
    first_memory.mkdir()
    (first_memory / "memory.raw").write_bytes(b"memory-bytes-1")
    second_memory = tmp_path / "memory-2"
    second_memory.mkdir()
    (second_memory / "memory.raw").write_bytes(b"memory-bytes-2")

    assert _add_artifact(cases_dir=cases_dir, case_id="IR-AID-003", host_id="host-1", artifact_type="memory_dir", path=first_memory) == 0
    assert _add_artifact(cases_dir=cases_dir, case_id="IR-AID-003", host_id="host-2", artifact_type="memory_dir", path=second_memory) == 0

    assert _artifact_ids_by_host(case_path) == {"host-1": ["memory_dir-001"], "host-2": ["memory_dir-001"]}


def test_cli_add_artifact_auto_numbering_skips_manually_assigned_id(tmp_path: Path) -> None:
    """A manually assigned auto-format id is never handed out again by the auto sequence."""
    cases_dir = tmp_path / "cases"
    case_path = _create_case_with_host(cases_dir=cases_dir, case_id="IR-AID-005", host_ids=["host-1"])

    manual_memory = tmp_path / "memory-manual"
    manual_memory.mkdir()
    (manual_memory / "memory.raw").write_bytes(b"memory-bytes-manual")
    auto_memory = tmp_path / "memory-auto"
    auto_memory.mkdir()
    (auto_memory / "memory.raw").write_bytes(b"memory-bytes-auto")

    rc_manual = main(
        [
            "add-artifact",
            "--case-id",
            "IR-AID-005",
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "memory_dir",
            "--path",
            str(manual_memory),
            "--artifact-id",
            "memory_dir-001",
        ],
    )
    assert rc_manual == 0
    assert _add_artifact(cases_dir=cases_dir, case_id="IR-AID-005", host_id="host-1", artifact_type="memory_dir", path=auto_memory) == 0

    assert _artifact_ids_by_host(case_path) == {"host-1": ["memory_dir-001", "memory_dir-002"]}


def test_cli_add_artifact_rejects_unsupported_type(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-AID-TYPE"
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])

    memory_path = tmp_path / "memory"
    memory_path.mkdir()
    (memory_path / "memory.raw").write_bytes(b"memory-bytes")

    assert _add_artifact(cases_dir=cases_dir, case_id=case_id, host_id="host-1", artifact_type="not_a_type", path=memory_path) == 1

    with sqlite3.connect(cases_dir / case_id / "operations_log.sqlite") as conn:
        row = conn.execute(
            "SELECT event_type, result_status, error_code FROM operation_entries ORDER BY timestamp DESC LIMIT 1",
        ).fetchone()
    assert row == ("artifact_add", "failed", "E_CASE_SCHEMA_INVALID")


_EVTX_RUN_CONFIG = dedent(
    """
    capabilities:
      event_timeline:
        artifact_types: [evtx_dir]
        runners:
          - class: atoami.runners.evtx.hayabusa.HayabusaRunner
            os: [windows]
            enabled: true
    """,
).strip()

_HAYABUSA_TOOLS_CONFIG = "tools:\n  hayabusa: C:/Tools/Hayabusa/hayabusa.exe\n"


def _write_tools_config(directory: Path, body: str = _HAYABUSA_TOOLS_CONFIG) -> Path:
    """Write the tool paths to their own file.

    config.yaml carries outputs/concurrency/capabilities only, and a ``tools`` key
    there is rejected as unknown (5章「未知キーの扱い」), so the two cannot share one
    file even in a test.
    """
    tools_path = directory / "tools.yaml"
    tools_path.write_text(body, encoding="utf-8")
    return tools_path


def _install_fake_hayabusa(monkeypatch: pytest.MonkeyPatch, rule_title: dict[str, str]) -> None:
    """Replace the external tool call with a writer whose output tracks ``rule_title``."""

    def _fake_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "Timestamp": "2026-03-31T23:13:04.893666Z",
            "RuleTitle": rule_title["value"],
            "Level": "info",
            "Computer": "h1",
            "Channel": "Security",
            "EventID": 1,
            "RuleID": "rid-1",
            "Details": {},
        }
        write_verbose(output_path, evtx_dir, json.dumps(record) + "\n", encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_run)


def _run_argv(cases_dir: Path, case_id: str, config_path: Path, tools_path: Path) -> list[str]:
    return [
        "run",
        "--case-id",
        case_id,
        "--cases-dir",
        str(cases_dir),
        "--config",
        str(config_path),
        "--tools-config",
        str(tools_path),
        "--no-export-normalized-json",
        "--max-workers",
        "1",
    ]


def _add_evtx_artifact(cases_dir: Path, case_id: str, evtx_dir: Path) -> int:
    return _add_artifact(cases_dir=cases_dir, case_id=case_id, host_id="host-1", artifact_type="evtx_dir", path=evtx_dir)


def _analyzed_rule_titles(cases_dir: Path, case_id: str, artifact_id: str) -> list[str]:
    normalized = cases_dir / case_id / "host-1" / artifact_id / "event_timeline" / "normalized.sqlite"
    with sqlite3.connect(normalized) as conn:
        return [row[0] for row in conn.execute("SELECT rule_title FROM records")]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_delete_artifact_removes_results_and_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """4.6: 定義だけでなく解析結果ディレクトリと status.json のエントリも実削除する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DEL-ART"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(_EVTX_RUN_CONFIG, encoding="utf-8")
    tools_path = _write_tools_config(tmp_path)
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_bytes(b"EVIDENCE")

    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])
    assert _add_evtx_artifact(cases_dir, case_id, evtx_dir) == 0
    _install_fake_hayabusa(monkeypatch, {"value": "Rule-A"})
    assert main(_run_argv(cases_dir, case_id, config_path, tools_path)) == 0

    result_dir = cases_dir / case_id / "host-1" / "evtx_dir-001"
    assert result_dir.exists()

    rc_delete = main(
        [
            "delete-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx_dir-001",
            "--confirm",
        ],
    )
    assert rc_delete == 0

    assert not result_dir.exists()
    status_doc = json.loads((cases_dir / case_id / "status.json").read_text(encoding="utf-8"))
    assert status_doc["results"] == {}


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_delete_host_removes_host_directory_and_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """4.5: ホスト配下の解析結果ディレクトリごと実削除する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DEL-HOST"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(_EVTX_RUN_CONFIG, encoding="utf-8")
    tools_path = _write_tools_config(tmp_path)
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_bytes(b"EVIDENCE")

    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])
    assert _add_evtx_artifact(cases_dir, case_id, evtx_dir) == 0
    _install_fake_hayabusa(monkeypatch, {"value": "Rule-A"})
    assert main(_run_argv(cases_dir, case_id, config_path, tools_path)) == 0

    host_dir = cases_dir / case_id / "host-1"
    assert host_dir.exists()

    rc_delete = main(
        ["delete-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--confirm"],
    )
    assert rc_delete == 0

    assert not host_dir.exists()
    status_doc = json.loads((cases_dir / case_id / "status.json").read_text(encoding="utf-8"))
    assert status_doc["results"] == {}


def test_cli_add_artifact_rejects_a_leftover_result_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.3-6: 採番したIDの結果ディレクトリが残っていたら登録を拒否する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-LEFTOVER"
    case_path = _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])
    (cases_dir / case_id / "host-1" / "memory_dir-001" / "event_timeline").mkdir(parents=True)

    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "memory.raw").write_bytes(b"memory-bytes")
    assert _add_artifact(cases_dir=cases_dir, case_id=case_id, host_id="host-1", artifact_type="memory_dir", path=memory) == 1

    assert "E_STATE_RESULT_DIR_EXISTS" in capsys.readouterr().err
    assert _artifact_ids_by_host(case_path)["host-1"] == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_reregistered_artifact_id_is_analyzed_from_scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """削除→別証拠の登録で同じIDが再交付されても、旧証拠の解析結果を引き継がない。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-REUSE"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(_EVTX_RUN_CONFIG, encoding="utf-8")
    tools_path = _write_tools_config(tmp_path)
    old_evidence = tmp_path / "evtx_old"
    old_evidence.mkdir()
    (old_evidence / "Security.evtx").write_bytes(b"OLD-EVIDENCE")
    new_evidence = tmp_path / "evtx_new"
    new_evidence.mkdir()
    (new_evidence / "Security.evtx").write_bytes(b"NEW-EVIDENCE-IS-DIFFERENT")

    rule_title = {"value": "Rule-FROM-OLD-EVIDENCE"}
    _install_fake_hayabusa(monkeypatch, rule_title)
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])
    assert _add_evtx_artifact(cases_dir, case_id, old_evidence) == 0
    assert main(_run_argv(cases_dir, case_id, config_path, tools_path)) == 0
    assert _analyzed_rule_titles(cases_dir, case_id, "evtx_dir-001") == ["Rule-FROM-OLD-EVIDENCE"]

    rc_delete = main(
        [
            "delete-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx_dir-001",
            "--confirm",
        ],
    )
    assert rc_delete == 0

    rule_title["value"] = "Rule-FROM-NEW-EVIDENCE"
    assert _add_evtx_artifact(cases_dir, case_id, new_evidence) == 0
    assert main(_run_argv(cases_dir, case_id, config_path, tools_path)) == 0

    assert _analyzed_rule_titles(cases_dir, case_id, "evtx_dir-001") == ["Rule-FROM-NEW-EVIDENCE"]


def test_cli_add_artifact_noop_does_not_update_case_yaml_updated_at(tmp_path: Path) -> None:
    memory_path = tmp_path / "memory"
    memory_path.mkdir()
    (memory_path / "memory.raw").write_bytes(b"memory-bytes")
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-018"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0
    assert (
        main(
            [
                "add-host",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-1",
                "--os",
                "windows",
            ],
        )
        == 0
    )

    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-1",
                "--type",
                "memory_dir",
                "--path",
                str(memory_path),
                "--artifact-id",
                "memory_dir-002",
            ],
        )
        == 0
    )

    case_path = cases_dir / case_id / "case.yaml"
    manifest_before = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    updated_before = manifest_before["updated_at"]

    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-1",
                "--type",
                "memory_dir",
                "--path",
                str(memory_path),
            ],
        )
        == 0
    )

    manifest_after = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    assert manifest_after["updated_at"] == updated_before


def test_cli_add_artifact_type_list_prints_supported_types(capsys: object) -> None:
    rc = main(["add-artifact", "--type", "list"])

    assert rc == 0
    output_lines = capsys.readouterr().out.splitlines()
    expected_types = sorted(
        artifact_type.value for artifact_type in ArtifactType if artifact_type not in {ArtifactType.DERIVED_FILES, ArtifactType.UNALLOCATED_STRINGS}
    )
    assert output_lines == expected_types


def test_cli_add_artifact_type_list_skips_case_path_interactions(tmp_path: Path) -> None:
    unused_cases_dir = tmp_path / "unused-cases"

    rc = main(
        [
            "add-artifact",
            "--type",
            "list",
            "--cases-dir",
            str(unused_cases_dir),
        ],
    )

    assert rc == 0
    assert not unused_cases_dir.exists()


def test_cli_add_artifact_requires_case_host_path_for_non_list(capsys: object) -> None:
    rc = main(["add-artifact", "--type", "memory_dir"])

    assert rc == 1
    error_output = capsys.readouterr().err
    assert "E_INPUT_INVALID: add-artifact requires" in error_output
    assert "--case-id" in error_output
    assert "--host-id" in error_output
    assert "--path" in error_output


def test_cli_add_host_auto_assign_first_host(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-AUTO-HOST-01"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    rc_add_host = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "windows",
        ],
    )
    assert rc_add_host == 0

    case_path = cases_dir / case_id / "case.yaml"
    case_manifest = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    host_ids = [host["host_id"] for host in case_manifest["hosts"]]
    assert host_ids == ["windows-host-001"]
    assert len(case_manifest["hosts"]) == 1
    assert case_manifest["hosts"][0]["os"] == "windows"


def test_cli_add_host_auto_assign_sequential_numbering(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-AUTO-HOST-02"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    rc_add_host_1 = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "windows",
        ],
    )
    assert rc_add_host_1 == 0

    rc_add_host_2 = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "windows",
        ],
    )
    assert rc_add_host_2 == 0

    case_path = cases_dir / case_id / "case.yaml"
    case_manifest = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    host_ids = [host["host_id"] for host in case_manifest["hosts"]]
    assert host_ids == ["windows-host-001", "windows-host-002"]


def test_cli_add_host_auto_assign_os_isolated_counters(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-AUTO-HOST-03"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    rc_add_host_1 = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "windows",
        ],
    )
    assert rc_add_host_1 == 0

    rc_add_host_2 = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "linux",
        ],
    )
    assert rc_add_host_2 == 0

    rc_add_host_3 = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "windows",
        ],
    )
    assert rc_add_host_3 == 0

    case_path = cases_dir / case_id / "case.yaml"
    case_manifest = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    host_ids = [host["host_id"] for host in case_manifest["hosts"]]
    assert host_ids == ["linux-host-001", "windows-host-001", "windows-host-002"]


def test_cli_add_host_explicit_id_overrides_auto_assign(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-AUTO-HOST-04"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    rc_add_host_explicit = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "my-custom-host",
            "--os",
            "windows",
        ],
    )
    assert rc_add_host_explicit == 0

    rc_add_host_auto = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "windows",
        ],
    )
    assert rc_add_host_auto == 0

    case_path = cases_dir / case_id / "case.yaml"
    case_manifest = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    host_ids = [host["host_id"] for host in case_manifest["hosts"]]
    assert host_ids == ["my-custom-host", "windows-host-001"]


def test_cli_add_host_auto_assign_duplicate_detection(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-AUTO-HOST-05"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    rc_add_host_1 = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "windows",
        ],
    )
    assert rc_add_host_1 == 0

    # Auto-assign should never produce duplicates — second call gets windows-host-002
    rc_add_host_2 = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--os",
            "windows",
        ],
    )
    assert rc_add_host_2 == 0

    # Explicit duplicate of auto-assigned ID should still be rejected
    rc_duplicate = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "windows-host-001",
            "--os",
            "linux",
        ],
    )
    assert rc_duplicate == 1

    with sqlite3.connect(cases_dir / case_id / "operations_log.sqlite") as conn:
        row = conn.execute(
            "SELECT event_type, result_status, host_id FROM operation_entries ORDER BY timestamp DESC LIMIT 1",
        ).fetchone()
    assert row == ("host_add", "failed", "windows-host-001")


def test_cli_add_host_hostname_default_omitted(tmp_path: Path) -> None:
    """When --hostname is omitted, it defaults to the assigned host_id value."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-HOSTNAME-01"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    # Add host without --hostname (should default to auto-assigned host_id)
    assert (
        main(
            [
                "add-host",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--os",
                "windows",
            ],
        )
        == 0
    )

    case_yaml_path = cases_dir / case_id / "case.yaml"
    with case_yaml_path.open(encoding="utf-8") as f:
        manifest_data = yaml.safe_load(f)

    assert len(manifest_data["hosts"]) == 1
    host = manifest_data["hosts"][0]
    assert host["host_id"] == "windows-host-001"
    assert host["hostname"] == "windows-host-001"  # hostname should default to host_id


def test_cli_add_host_hostname_explicit_overrides_default(tmp_path: Path) -> None:
    """When --hostname is explicitly provided, it should be used instead of host_id."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-HOSTNAME-02"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    # Add host with explicit --hostname
    assert (
        main(
            [
                "add-host",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--os",
                "windows",
                "--hostname",
                "SUSPECT-PC-001",
            ],
        )
        == 0
    )

    case_yaml_path = cases_dir / case_id / "case.yaml"
    with case_yaml_path.open(encoding="utf-8") as f:
        manifest_data = yaml.safe_load(f)

    assert len(manifest_data["hosts"]) == 1
    host = manifest_data["hosts"][0]
    assert host["host_id"] == "windows-host-001"
    assert host["hostname"] == "SUSPECT-PC-001"  # hostname should be the explicit value


def test_cli_add_host_hostname_with_explicit_host_id(tmp_path: Path) -> None:
    """When both --host-id and --hostname are omitted, hostname should default to explicit host_id."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-HOSTNAME-03"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    # Add host with explicit --host-id but no --hostname
    assert (
        main(
            [
                "add-host",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--os",
                "linux",
                "--host-id",
                "linux-forensics-01",
            ],
        )
        == 0
    )

    case_yaml_path = cases_dir / case_id / "case.yaml"
    with case_yaml_path.open(encoding="utf-8") as f:
        manifest_data = yaml.safe_load(f)

    assert len(manifest_data["hosts"]) == 1
    host = manifest_data["hosts"][0]
    assert host["host_id"] == "linux-forensics-01"
    assert host["hostname"] == "linux-forensics-01"  # hostname should default to explicit host_id


def test_cli_add_artifact_failure_is_logged(tmp_path: Path) -> None:
    memory_path = tmp_path / "memory"
    memory_path.mkdir()
    (memory_path / "memory.raw").write_bytes(b"memory-bytes")
    cases_dir = tmp_path / "cases"
    case_id = "IR-2026-020"

    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0

    rc_missing_host = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "missing-host",
            "--type",
            "memory_dir",
            "--path",
            str(memory_path),
        ],
    )
    assert rc_missing_host == 1

    with sqlite3.connect(cases_dir / case_id / "operations_log.sqlite") as conn:
        row = conn.execute(
            "SELECT event_type, result_status, host_id, error_code FROM operation_entries ORDER BY timestamp DESC LIMIT 1",
        ).fetchone()
    assert row == ("artifact_add", "failed", "missing-host", "E_INPUT_NOT_FOUND")


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_status_reports_completed_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              event_timeline:
                artifact_types: [evtx_dir]
                runners:
                  - class: atoami.runners.evtx.hayabusa.HayabusaRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path)

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-2026-011", evtx_dir=evtx_dir)

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    rc_run = main(
        [
            "run",
            "--case-id",
            "IR-2026-011",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run == 0

    capsys.readouterr()

    rc_status = main(
        [
            "status",
            "--case-id",
            "IR-2026-011",
            "--cases-dir",
            str(cases_dir),
            "--json",
        ],
    )
    assert rc_status == 0

    status_doc = json.loads(capsys.readouterr().out)
    assert status_doc["status"] == "completed"
    assert status_doc["status_counts"]["completed"] >= 1
    runner = status_doc["results"]["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert runner["status"] == "completed"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_run_force_reruns_completed_meta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              event_timeline:
                artifact_types: [evtx_dir]
                runners:
                  - class: atoami.runners.evtx.hayabusa.HayabusaRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path)

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-2026-012", evtx_dir=evtx_dir)

    calls = {"count": 0}

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    rc_run_1 = main(
        [
            "run",
            "--case-id",
            "IR-2026-012",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run_1 == 0

    rc_run_2 = main(
        [
            "run",
            "--case-id",
            "IR-2026-012",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--force",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run_2 == 0
    assert calls["count"] >= MIN_FORCE_RERUN_COUNT


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_run_prefetch_only_works_with_pecmd_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    (prefetch_dir / "CMD.EXE-12345ABC.pf").write_text("dummy", encoding="utf-8")
    cases_dir = tmp_path / "cases"
    case_dir = cases_dir / "IR-2026-013"
    case_dir.mkdir(parents=True)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              prefetch_execution:
                artifact_types: [prefetch_dir]
                runners:
                  - class: atoami.runners.prefetch.pecmd.PECmdRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path, "tools:\n  pecmd: C:/Tools/EZTools/PECmd.exe\n")

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-2026-013",
            "name": "IR-2026-013",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "pf-001",
                            "type": "prefetch_dir",
                            "path": str(prefetch_dir),
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )
    save_case_manifest(manifest, case_dir / "case.yaml")

    def _fake_pecmd_run(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
        _ = (pecmd_path, prefetch_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '[{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,"LastRun":"2026-04-15 01:29:30","Volume0Name":"\\\\\\\\Device\\\\\\\\HarddiskVolume3","Hash":"ABCD1234"}]',
            encoding="utf-8",
        )
        return clean_run()

    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", _fake_pecmd_run)

    rc_run = main(
        [
            "run",
            "--case-id",
            "IR-2026-013",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run == 0

    base = cases_dir / "IR-2026-013" / "host-1" / "pf-001" / "prefetch_execution"
    normalized_db = base / "normalized.sqlite"
    raw_output = base / "raw" / "pecmd" / "pecmd_output.json"

    assert normalized_db.exists()
    assert raw_output.exists()

    with sqlite3.connect(normalized_db) as conn:
        count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    assert count == 1


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_run_mixed_evtx_and_prefetch_executes_both_runners(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    prefetch_dir = tmp_path / "prefetch"
    prefetch_dir.mkdir(parents=True)
    (prefetch_dir / "CMD.EXE-12345ABC.pf").write_text("dummy", encoding="utf-8")

    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              event_timeline:
                artifact_types: [evtx_dir]
                runners:
                  - class: atoami.runners.evtx.hayabusa.HayabusaRunner
                    os: [windows]
                    enabled: true
              prefetch_execution:
                artifact_types: [prefetch_dir]
                runners:
                  - class: atoami.runners.prefetch.pecmd.PECmdRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path, "tools:\n  hayabusa: C:/Tools/Hayabusa/hayabusa.exe\n  pecmd: C:/Tools/EZTools/PECmd.exe\n")

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-2026-014", evtx_dir=evtx_dir)

    rc_add = main(
        [
            "add-artifact",
            "--case-id",
            "IR-2026-014",
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "prefetch_dir",
            "--path",
            str(prefetch_dir),
            "--artifact-id",
            "pf-001",
        ],
    )
    assert rc_add == 0

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{}}\n',
            encoding="utf-8",
        )

    def _fake_pecmd_run(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
        _ = (pecmd_path, prefetch_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '[{"ExecutableName":"cmd.exe","SourceFilename":"CMD.EXE-12345ABC.pf","RunCount":1,"LastRun":"2026-04-15 01:29:30","Volume0Name":"\\\\\\\\Device\\\\\\\\HarddiskVolume3","Hash":"ABCD1234"}]',
            encoding="utf-8",
        )
        return clean_run()

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)
    monkeypatch.setattr("atoami.runners.prefetch.pecmd.run_pecmd_on_prefetch_dir", _fake_pecmd_run)

    rc_run = main(
        [
            "run",
            "--case-id",
            "IR-2026-014",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run == 0

    evtx_db = cases_dir / "IR-2026-014" / "host-1" / "evtx-001" / "event_timeline" / "normalized.sqlite"
    prefetch_db = cases_dir / "IR-2026-014" / "host-1" / "pf-001" / "prefetch_execution" / "normalized.sqlite"

    assert evtx_db.exists()
    assert prefetch_db.exists()

    capsys.readouterr()

    rc_status = main(
        [
            "status",
            "--case-id",
            "IR-2026-014",
            "--cases-dir",
            str(cases_dir),
            "--json",
        ],
    )
    assert rc_status == 0

    status_doc = json.loads(capsys.readouterr().out)
    evtx_runner = status_doc["results"]["host-1"]["evtx-001"]["event_timeline"]["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    prefetch_runner = status_doc["results"]["host-1"]["pf-001"]["prefetch_execution"]["atoami.runners.prefetch.pecmd.PECmdRunner"]

    assert evtx_runner["normalized_output_path"] == ("host-1/evtx-001/event_timeline/normalized.sqlite")
    assert evtx_runner["raw_output_paths"] == [
        "host-1/evtx-001/event_timeline/raw/hayabusa",
        "host-1/evtx-001/event_timeline/raw/hayabusa/hayabusa_timeline.jsonl",
    ]
    assert prefetch_runner["normalized_output_path"] == ("host-1/pf-001/prefetch_execution/normalized.sqlite")
    assert prefetch_runner["raw_output_paths"] == [
        "host-1/pf-001/prefetch_execution/raw/pecmd",
    ]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_cli_run_uses_capabilities_mapping_from_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        (
            "capabilities:\n"
            "  event_timeline:\n"
            "    artifact_types: [evtx_dir]\n"
            "    runners:\n"
            "      - class: atoami.runners.evtx.hayabusa.HayabusaRunner\n"
            "        os: [windows]\n"
            "        enabled: true\n"
        ),
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path)

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-2026-015", evtx_dir=evtx_dir)

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","Details":{}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    rc_run = main(
        [
            "run",
            "--case-id",
            "IR-2026-015",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc_run == 0

    timeline_db = cases_dir / "IR-2026-015" / "host-1" / "evtx-001" / "event_timeline" / "normalized.sqlite"
    assert timeline_db.exists()

    # config lists only HayabusaRunner, so EvtxDumpRunner must not have contributed rows
    # even though the shipped config.yaml enables it for the same capability.
    with sqlite3.connect(timeline_db) as conn:
        sources = {row[0] for row in conn.execute("SELECT DISTINCT _source FROM records")}
    assert sources == {"atoami.runners.evtx.hayabusa.HayabusaRunner"}


def test_cli_run_fails_when_enabled_runner_not_implemented(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        (
            "capabilities:\n"
            "  event_timeline:\n"
            "    artifact_types: [evtx_dir]\n"
            "    runners:\n"
            "      - class: atoami.runners.evtx.hayabusa.HayabusaCompatRunner\n"
            "        os: [windows]\n"
            "        enabled: true\n"
        ),
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path)

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-2026-016", evtx_dir=evtx_dir)

    rc_run = main(
        [
            "run",
            "--case-id",
            "IR-2026-016",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
        ],
    )

    assert rc_run == 1
    assert "E_CONFIG_RUNNER_NOT_IMPLEMENTED" in capsys.readouterr().err


def test_cli_create_case_creates_metadata_only_manifest(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"

    rc_create = main(
        [
            "create-case",
            "--case-id",
            "IR-2026-017",
            "--name",
            "IR-2026-017",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc_create == 0

    manifest = yaml.safe_load((cases_dir / "IR-2026-017" / "case.yaml").read_text(encoding="utf-8"))
    assert manifest["hosts"] == []


def test_delete_host_removes_host(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DELHOST-001"
    # Create case and add two hosts
    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0
    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0
    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-2",
            "--os",
            "linux",
        ],
    )
    assert rc == 0
    # Delete host-1
    rc = main(
        [
            "delete-host",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 0
    # Only host-2 remains
    manifest_path = cases_dir / case_id / "case.yaml"
    with manifest_path.open(encoding="utf-8") as f:
        manifest = yaml.safe_load(f)
    host_ids = [h["host_id"] for h in manifest["hosts"]]
    assert host_ids == ["host-2"]


def test_delete_host_not_found(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DELHOST-002"
    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0
    with pytest.raises(FileNotFoundError):
        main(
            [
                "delete-host",
                "--case-id",
                case_id,
                "--host-id",
                "no-such-host",
                "--cases-dir",
                str(cases_dir),
                "--confirm",
            ],
        )


def test_delete_artifact_removes_artifact(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DELART-001"
    artifact_dir_1 = tmp_path / "artifacts" / "a1"
    artifact_dir_2 = tmp_path / "artifacts" / "a2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)
    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0
    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0
    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "a1",
        ],
    )
    assert rc == 0
    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_2),
            "--artifact-id",
            "a2",
        ],
    )
    assert rc == 0
    # Delete artifact a1
    rc = main(
        [
            "delete-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "a1",
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 0
    manifest_path = cases_dir / case_id / "case.yaml"
    with manifest_path.open(encoding="utf-8") as f:
        manifest = yaml.safe_load(f)
    arts = manifest["hosts"][0]["artifacts"]
    assert len(arts) == 1
    assert arts[0]["artifact_id"] == "a2"


def test_delete_artifact_not_found(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DELART-002"
    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0
    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0
    with pytest.raises(FileNotFoundError):
        main(
            [
                "delete-artifact",
                "--case-id",
                case_id,
                "--host-id",
                "host-1",
                "--artifact-id",
                "no-such-art",
                "--cases-dir",
                str(cases_dir),
                "--confirm",
            ],
        )


def test_delete_case_removes_directory(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DELCASE-001"
    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0
    case_dir = cases_dir / case_id
    assert case_dir.exists()
    rc = main(
        [
            "delete-case",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 0
    assert not case_dir.exists()


def test_delete_case_not_found(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DELCASE-002"
    with pytest.raises(FileNotFoundError):
        main(
            [
                "delete-case",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--confirm",
            ],
        )


def test_replace_artifact_dry_run_preview(tmp_path: Path) -> None:
    """replace-artifact --dry-run should return preview without modifying data."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-001"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_2 = tmp_path / "artifacts" / "v2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    output = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx-001",
            "--path",
            str(artifact_dir_2),
            "--cases-dir",
            str(cases_dir),
            "--dry-run",
        ],
    )
    assert output == 0

    manifest_path = cases_dir / case_id / "case.yaml"
    with manifest_path.open(encoding="utf-8") as f:
        manifest = yaml.safe_load(f)
    arts = manifest["hosts"][0]["artifacts"]
    assert len(arts) == 1
    assert arts[0]["artifact_id"] == "evtx-001"


def test_replace_artifact_requires_confirm(tmp_path: Path) -> None:
    """replace-artifact without --confirm should return error code 1."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-002"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_2 = tmp_path / "artifacts" / "v2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    # Without --confirm, should return error code 1 (not raise exception)
    rc = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx-001",
            "--path",
            str(artifact_dir_2),
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 1


def test_replace_artifact_not_found(tmp_path: Path) -> None:
    """replace-artifact with non-existent host/artifact should raise FileNotFoundError."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-003"

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    with pytest.raises(FileNotFoundError) as exc_info:
        main(
            [
                "replace-artifact",
                "--case-id",
                case_id,
                "--host-id",
                "no-such-host",
                "--artifact-id",
                "evtx-001",
                "--path",
                str(tmp_path / "nonexistent"),
                "--cases-dir",
                str(cases_dir),
                "--confirm",
            ],
        )
    assert "host_id not found" in str(exc_info.value)


def test_replace_artifact_type_mismatch_file_vs_dir(tmp_path: Path) -> None:
    """replace-artifact with wrong structure (file vs dir) should return error code 1."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-004"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_file = tmp_path / "artifact.txt"
    artifact_dir_1.mkdir(parents=True)
    artifact_file.write_text("test")

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    # Wrong structure should return error code 1 (not raise exception)
    rc = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx-001",
            "--path",
            str(artifact_file),
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 1


def test_replace_artifact_accepts_a_directory_for_amcache(tmp_path: Path) -> None:
    """3.1.5節: amcache is the hive plus its transaction logs, so the path is a directory.

    While the type was file-structured, this rejected every amcache artifact the
    extract stage produces -- the operator could not correct one without deleting it.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-006"
    first = tmp_path / "artifacts" / "amcache-v1"
    second = tmp_path / "artifacts" / "amcache-v2"
    for directory, payload in ((first, b"hive-v1"), (second, b"hive-v2")):
        directory.mkdir(parents=True)
        (directory / "Amcache.hve").write_bytes(payload)
        (directory / "Amcache.hve.LOG1").write_bytes(b"log")

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"]) == 0
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-1",
                "--type",
                "amcache_dir",
                "--path",
                str(first),
                "--artifact-id",
                "amcache_dir-001",
            ],
        )
        == 0
    )

    rc = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "amcache_dir-001",
            "--path",
            str(second),
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )

    assert rc == 0


def test_replace_artifact_success_updates_manifest(tmp_path: Path) -> None:
    """replace-artifact --confirm should update manifest path and sha256."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-005"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_2 = tmp_path / "artifacts" / "v2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx-001",
            "--path",
            str(artifact_dir_2),
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 0

    manifest_path = cases_dir / case_id / "case.yaml"
    with manifest_path.open(encoding="utf-8") as f:
        manifest = yaml.safe_load(f)
    arts = manifest["hosts"][0]["artifacts"]
    assert len(arts) == 1
    assert arts[0]["artifact_id"] == "evtx-001"
    assert str(arts[0]["path"]) == str(artifact_dir_2)


def test_replace_artifact_keeps_manifest_loadable(tmp_path: Path) -> None:
    """The sha256 written by replace-artifact must match what load_case_manifest recomputes.

    A second sha256 implementation in the CLI hashed directories differently from
    core.case, so every later command that reloads the manifest failed with
    E_INPUT_HASH_MISMATCH for directory-typed artifacts.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-RELOAD"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_2 = tmp_path / "artifacts" / "v2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)
    (artifact_dir_1 / "a.evtx").write_bytes(b"AAA")
    (artifact_dir_2 / "b.evtx").write_bytes(b"BBB")

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"]) == 0
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-1",
                "--type",
                "evtx_dir",
                "--path",
                str(artifact_dir_1),
                "--artifact-id",
                "evtx-001",
            ],
        )
        == 0
    )
    assert (
        main(
            [
                "replace-artifact",
                "--case-id",
                case_id,
                "--host-id",
                "host-1",
                "--artifact-id",
                "evtx-001",
                "--path",
                str(artifact_dir_2),
                "--cases-dir",
                str(cases_dir),
                "--confirm",
            ],
        )
        == 0
    )

    manifest = load_case_manifest(cases_dir / case_id / "case.yaml")
    assert manifest.hosts[0].artifacts[0].path == artifact_dir_2


def test_replace_artifact_deletes_old_results(tmp_path: Path) -> None:
    """4.4節-4: 旧結果は差し替え後の定義と対応しないため退避せず実削除する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-006"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_2 = tmp_path / "artifacts" / "v2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    host_artifact_dir = cases_dir / case_id / "host-1" / "evtx-001"
    capability_dir = host_artifact_dir / "evtx_dump"
    capability_dir.mkdir(parents=True)
    (capability_dir / "_meta.json").write_text('{"test": true}')

    rc = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx-001",
            "--path",
            str(artifact_dir_2),
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 0

    # 旧結果が残ると _meta.json の完了判定で再解析がスキップされ、新入力に旧結果が提示される
    assert not (cases_dir / case_id / "host-1" / "evtx-001").exists()
    assert list((cases_dir / case_id).rglob("_meta.json")) == []
    # 退避領域は設けない（9章「旧解析結果の扱い」）
    assert not (cases_dir / case_id / ".archived").exists()


def test_replace_artifact_new_path_not_found(tmp_path: Path) -> None:
    """replace-artifact with non-existent new path should raise FileNotFoundError."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-007"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_1.mkdir(parents=True)

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    with pytest.raises(FileNotFoundError) as exc_info:
        main(
            [
                "replace-artifact",
                "--case-id",
                case_id,
                "--host-id",
                "host-1",
                "--artifact-id",
                "evtx-001",
                "--path",
                str(tmp_path / "nonexistent" / "path"),
                "--cases-dir",
                str(cases_dir),
                "--confirm",
            ],
        )
    assert "does not exist" in str(exc_info.value)


def test_replace_artifact_removes_old_status_entries(tmp_path: Path) -> None:
    """replace-artifact should remove stale status entries before re-analysis runs.

    The cleanup removes old runner entries so re-analysis starts from a clean state,
    preventing double-counting of completed runners in status_counts.
    """
    from atoami.core.store import load_case_status

    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-008"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_2 = tmp_path / "artifacts" / "v2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    # Simulate existing status entries for the artifact (stale data)
    case_dir = cases_dir / case_id
    state = load_case_status(case_dir, case_id)
    host_results = state.results.setdefault("host-1", {})
    host_results["evtx-001"] = {
        "evtx_dump": {"runner_1": _stale_task_result("host-1", "evtx-001", "evtx_dump", "runner_1")},
    }
    # Recalculate counts to reflect the stale data before writing
    from atoami.atomic_io import atomic_write_json

    state.status_counts = {
        "pending": 0,
        "running": 0,
        "completed": 1,
        "failed": 0,
        "canceled": 0,
        "skipped": 0,
    }
    state.status = TaskStatus.COMPLETED
    atomic_write_json(case_dir / "status.json", state.model_dump(mode="json"))

    # Verify stale status is in place before replacement
    pre_state = load_case_status(case_dir, case_id)
    assert pre_state.status_counts["completed"] == 1

    rc = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx-001",
            "--path",
            str(artifact_dir_2),
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 0

    # After replacement, evtx-001 is absent from status because remove_artifact_status
    # removed the stale entries. There is no re-analysis to repopulate them.
    updated_state = load_case_status(case_dir, case_id)
    host_results = updated_state.results.get("host-1", {})
    assert "evtx-001" not in host_results, "Artifact should be absent from status after removal"


def test_replace_artifact_recalculates_status_counts(tmp_path: Path) -> None:
    """replace-artifact should recalculate status counts after removing stale entries.

    After replacement + re-analysis, the artifact has fresh runner entries from new input.
    This verifies that stale counts are not double-counted with new ones.
    """
    from atoami.core.store import load_case_status

    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-009"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_2 = tmp_path / "artifacts" / "v2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    # Simulate status with multiple completed runners for the artifact (stale data)
    case_dir = cases_dir / case_id
    state = load_case_status(case_dir, case_id)
    host_results = state.results.setdefault("host-1", {})
    host_results["evtx-001"] = {
        "evtx_dump": {"runner_1": _stale_task_result("host-1", "evtx-001", "evtx_dump", "runner_1")},
        "hayabusa": {"runner_2": _stale_task_result("host-1", "evtx-001", "hayabusa", "runner_2")},
    }
    # Recalculate counts to reflect the stale data before writing
    from atoami.atomic_io import atomic_write_json

    state.status_counts = {
        "pending": 0,
        "running": 0,
        "completed": 2,
        "failed": 0,
        "canceled": 0,
        "skipped": 0,
    }
    state.status = TaskStatus.COMPLETED
    atomic_write_json(case_dir / "status.json", state.model_dump(mode="json"))

    # Verify stale counts before replacement
    pre_state = load_case_status(case_dir, case_id)
    assert pre_state.status_counts["completed"] == 2

    rc = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx-001",
            "--path",
            str(artifact_dir_2),
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 0

    # After replacement without re-analysis, all stale entries were removed and nothing
    # new was added, so completed count should be zero.
    updated_state = load_case_status(case_dir, case_id)
    total_completed = updated_state.status_counts["completed"]
    assert total_completed == 0, f"Expected zero completions (no re-analysis); got {total_completed}"


def test_replace_artifact_handles_missing_status_host(tmp_path: Path) -> None:
    """replace-artifact should succeed even if host doesn't exist in status results.

    The cleanup is a no-op when the artifact has no entries, and re-analysis
    populates fresh entries from the new input path.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-REPLACE-010"
    artifact_dir_1 = tmp_path / "artifacts" / "v1"
    artifact_dir_2 = tmp_path / "artifacts" / "v2"
    artifact_dir_1.mkdir(parents=True)
    artifact_dir_2.mkdir(parents=True)

    rc = main(
        [
            "create-case",
            "--case-id",
            case_id,
            "--name",
            "TestCase",
            "--cases-dir",
            str(cases_dir),
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-host",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--os",
            "windows",
        ],
    )
    assert rc == 0

    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(artifact_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    # Don't create any status entries - host doesn't exist in results
    rc = main(
        [
            "replace-artifact",
            "--case-id",
            case_id,
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx-001",
            "--path",
            str(artifact_dir_2),
            "--cases-dir",
            str(cases_dir),
            "--confirm",
        ],
    )
    assert rc == 0

    # Verify replacement succeeded and status does not contain evtx-001 (removed, no re-analysis).
    from atoami.core.store import load_case_status

    case_dir = cases_dir / case_id
    updated_state = load_case_status(case_dir, case_id)
    host_results = updated_state.results.get("host-1", {})
    # Artifact may have fresh entries from re-analysis of new input path.
    # The key invariant: no stale runner names exist (cleanup was a no-op).
    if "evtx-001" in host_results:
        evtx_dump = host_results["evtx-001"].get("evtx_dump", {})
        for runner_name in evtx_dump:
            assert runner_name != "runner_1", f"No stale runners should exist; found '{runner_name}'"


# === reanalyze tests ===


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_reanalyze_whole_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that reanalyze without filters processes all tasks."""
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              event_timeline:
                artifact_types: [evtx_dir]
                runners:
                  - class: atoami.runners.evtx.hayabusa.HayabusaRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path)

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-REANALYZE-WHOLE", evtx_dir=evtx_dir)

    calls = {"count": 0}

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, '{"Timestamp":"2026-03-31T23:13:04.893666Z"}\n', encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    rc = main(
        [
            "run",
            "--case-id",
            "IR-REANALYZE-WHOLE",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc == 0
    initial_count = calls["count"]
    assert initial_count == 1

    calls["count"] = 0
    rc = main(
        [
            "reanalyze",
            "--case-id",
            "IR-REANALYZE-WHOLE",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc == 0
    assert calls["count"] == 1


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_reanalyze_host_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that reanalyze with --host-id filters to only that host."""
    evtx_dir_1 = tmp_path / "evtx1"
    evtx_dir_1.mkdir(parents=True)
    evtx_dir_2 = tmp_path / "evtx2"
    evtx_dir_2.mkdir(parents=True)
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              event_timeline:
                artifact_types: [evtx_dir]
                runners:
                  - class: atoami.runners.evtx.hayabusa.HayabusaRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = _write_tools_config(tmp_path)

    rc = main(["create-case", "--case-id", "IR-REANALYZE-HOST", "--name", "IR-REANALYZE-HOST", "--cases-dir", str(cases_dir)])
    assert rc == 0
    rc = main(["add-host", "--case-id", "IR-REANALYZE-HOST", "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"])
    assert rc == 0
    rc = main(["add-host", "--case-id", "IR-REANALYZE-HOST", "--cases-dir", str(cases_dir), "--host-id", "host-2", "--os", "windows"])
    assert rc == 0
    rc = main(
        [
            "add-artifact",
            "--case-id",
            "IR-REANALYZE-HOST",
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "evtx_dir",
            "--path",
            str(evtx_dir_1),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0
    rc = main(
        [
            "add-artifact",
            "--case-id",
            "IR-REANALYZE-HOST",
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-2",
            "--type",
            "evtx_dir",
            "--path",
            str(evtx_dir_2),
            "--artifact-id",
            "evtx-001",
        ],
    )
    assert rc == 0

    calls = {"count": 0}

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["count"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, '{"Timestamp":"2026-03-31T23:13:04.893666Z"}\n', encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    rc = main(
        [
            "run",
            "--case-id",
            "IR-REANALYZE-HOST",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--max-workers",
            "1",
        ],
    )
    assert rc == 0

    calls["count"] = 0
    rc = main(
        [
            "reanalyze",
            "--case-id",
            "IR-REANALYZE-HOST",
            "--cases-dir",
            str(cases_dir),
            "--config",
            str(config_path),
            "--tools-config",
            str(tools_path),
            "--no-export-normalized-json",
            "--host-id",
            "host-1",
            "--max-workers",
            "1",
        ],
    )
    assert rc == 0
    assert calls["count"] >= 1
    assert calls["count"] < 2


def test_reanalyze_artifact_without_host_fails(tmp_path: Path) -> None:
    """Test that --artifact-id without --host-id returns error."""
    cases_dir = tmp_path / "cases"
    rc = main(["create-case", "--case-id", "IR-REANALYZE-BAD", "--name", "IR-REANALYZE-BAD", "--cases-dir", str(cases_dir)])
    assert rc == 0

    rc = main(["reanalyze", "--case-id", "IR-REANALYZE-BAD", "--cases-dir", str(cases_dir), "--artifact-id", "evtx-001"])
    assert rc == 1


def test_reanalyze_invalid_host_returns_error(tmp_path: Path, capsys: object) -> None:
    """Test that reanalyze with non-existent host returns error."""
    cases_dir = tmp_path / "cases"
    rc = main(["create-case", "--case-id", "IR-REANALYZE-NOTFOUND", "--name", "IR-REANALYZE-NOTFOUND", "--cases-dir", str(cases_dir)])
    assert rc == 0

    rc = main(["reanalyze", "--case-id", "IR-REANALYZE-NOTFOUND", "--cases-dir", str(cases_dir), "--host-id", "nonexistent-host"])
    assert rc == 1
    stderr = capsys.readouterr().err
    assert "E_INPUT_NOT_FOUND" in stderr or "not found" in stderr.lower()


def test_reanalyze_unknown_capability_fails_before_launching_anything(tmp_path: Path, capsys: object) -> None:
    """RDG-007: an unrecognised --capability name is rejected before any task starts."""
    cases_dir = tmp_path / "cases"
    rc = main(["create-case", "--case-id", "IR-REANALYZE-BADCAP", "--name", "IR-REANALYZE-BADCAP", "--cases-dir", str(cases_dir)])
    assert rc == 0

    rc = main(["reanalyze", "--case-id", "IR-REANALYZE-BADCAP", "--cases-dir", str(cases_dir), "--capability", "not_a_real_capability"])

    assert rc == 1
    stderr = capsys.readouterr().err
    assert "E_INPUT_NOT_FOUND" in stderr
    assert "not_a_real_capability" in stderr


def _create_case_with_evtx_and_registry_artifacts(*, cases_dir: Path, case_id: str, evtx_dir: Path, hive_path: Path) -> None:
    """One host with an evtx_dir artifact (event_timeline) and a registry_hive artifact (registry_entries)."""
    assert main(["create-case", "--case-id", case_id, "--name", case_id, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"]) == 0
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-1",
                "--type",
                "evtx_dir",
                "--path",
                str(evtx_dir),
                "--artifact-id",
                "evtx-001",
            ],
        )
        == 0
    )
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-1",
                "--type",
                "registry_hive",
                "--path",
                str(hive_path),
                "--artifact-id",
                "reg-001",
            ],
        )
        == 0
    )


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_reanalyze_capability_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RDG-007/008: --capability narrows the forced scope to one Capability's Runner, independent of --host-id/--artifact-id."""
    import struct

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    hive_path = tmp_path / "SOFTWARE"
    # A minimal, clean (matching sequence numbers) placeholder hive, as the registry runner's own tests
    # use for a hive whose content does not matter (tests/test_recmd_runner.py).
    hive_path.write_bytes(b"regf" + struct.pack("<II", 1, 1) + bytes(500))
    cases_dir = tmp_path / "cases"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        dedent(
            """
            capabilities:
              event_timeline:
                artifact_types: [evtx_dir]
                runners:
                  - class: atoami.runners.evtx.hayabusa.HayabusaRunner
                    os: [windows]
                    enabled: true
              registry_entries:
                artifact_types: [registry_hive]
                runners:
                  - class: atoami.runners.registry.recmd.RECmdRunner
                    os: [windows]
                    enabled: true
            """,
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    tools_path = tmp_path / "tools.yaml"
    tools_path.write_text("tools:\n  hayabusa: C:/Tools/Hayabusa/hayabusa.exe\n  recmd: C:/Tools/RECmd/RECmd.exe\n", encoding="utf-8")

    _create_case_with_evtx_and_registry_artifacts(cases_dir=cases_dir, case_id="IR-REANALYZE-CAPABILITY", evtx_dir=evtx_dir, hive_path=hive_path)

    calls = {"hayabusa": 0, "recmd": 0}

    def _fake_hayabusa(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        calls["hayabusa"] += 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, '{"Timestamp":"2026-03-31T23:13:04.893666Z"}\n', encoding="utf-8")

    def _fake_recmd(*, recmd_path, registry_input, output_dir, batch_filenames):
        _ = (recmd_path, batch_filenames)
        calls["recmd"] += 1
        from atoami.runners.registry.recmd import BatchRun

        output_dir.mkdir(parents=True, exist_ok=True)
        output = output_dir / "DFIRBatch.json"
        event = {
            "HivePath": str(registry_input),
            "HiveType": "Software",
            "Category": "Software",
            "Description": "Test row",
            "KeyPath": "Software\\Example",
            "ValueName": "ExampleValue",
            "ValueType": "RegSz",
            "ValueData": "example",
            "LastWriteTimestamp": "2026-06-25 06:41:44.3845289",
        }
        output.write_text(json.dumps(event), encoding="utf-8")
        return [BatchRun(batch="DFIRBatch.reb", output_path=output, log_path=output_dir / "DFIRBatch.log")]

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa)
    monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_recmd)

    def _reanalyze(*extra: str) -> None:
        rc = main(
            [
                "reanalyze",
                "--case-id",
                "IR-REANALYZE-CAPABILITY",
                "--cases-dir",
                str(cases_dir),
                "--config",
                str(config_path),
                "--tools-config",
                str(tools_path),
                "--no-export-normalized-json",
                "--max-workers",
                "1",
                *extra,
            ],
        )
        assert rc == 0

    _reanalyze()  # baseline: both capabilities run once
    assert calls == {"hayabusa": 1, "recmd": 1}

    _reanalyze("--capability", "event_timeline")
    assert calls == {"hayabusa": 2, "recmd": 1}  # only Hayabusa reran

    _reanalyze("--capability", "registry_entries")
    assert calls == {"hayabusa": 2, "recmd": 2}  # only RECmd reran

    _reanalyze()  # no --capability: back to the full, unfiltered force
    assert calls == {"hayabusa": 3, "recmd": 3}


LOG_WRITE_WARNING = "W_OPERATION_LOG_WRITE_FAILED"


def _fail_the_operation_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the best-effort operation log report that it could not record the entry."""
    monkeypatch.setattr(
        "atoami.core.operation_log.append_operation_entry",
        lambda **_kwargs: f"{LOG_WRITE_WARNING}: injected",
    )


@pytest.mark.parametrize(
    ("label", "argv_tail"),
    [
        ("add-host", ["add-host", "--host-id", "host-2", "--os", "windows"]),
        ("delete-artifact", ["delete-artifact", "--host-id", "host-1", "--artifact-id", "evtx-001", "--confirm"]),
        ("delete-host", ["delete-host", "--host-id", "host-1", "--confirm"]),
        ("unlock", ["unlock", "--confirm"]),
    ],
)
def test_a_case_operation_surfaces_a_failed_log_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    argv_tail: list[str],
) -> None:
    """An operation whose audit record is missing must not look clean in status.json.

    The failure also reaches stderr, but ``run`` and ``extract`` can be detached with
    ``--background``, where stderr goes to a log file nobody is watching
    (docs/design/03-data-model.md 3.5節 運用規約).
    """
    _ = label
    cases_dir = tmp_path / "cases"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-LOGFAIL", evtx_dir=evtx_dir)
    case_dir = cases_dir / "IR-LOGFAIL"
    if argv_tail[0] == "unlock":
        reserve_run_lock(case_dir=case_dir, case_id="IR-LOGFAIL", operation="run", operation_id="op-1", actor_username="tester")

    _fail_the_operation_log(monkeypatch)
    head, tail = argv_tail[0], argv_tail[1:]

    assert main([head, "--case-id", "IR-LOGFAIL", "--cases-dir", str(cases_dir), *tail]) == 0

    warnings = load_case_status(case_dir, "IR-LOGFAIL").case_warnings
    assert any(warning.startswith(LOG_WRITE_WARNING) for warning in warnings), warnings


def test_delete_case_leaves_no_status_file_in_the_audit_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one entry that cannot aggregate: the case it belongs to is already gone.

    ``case_delete`` is recorded into the audit archive (4.7節), so a failed append has
    no status.json to land in -- writing one into the archive would corrupt it.
    """
    cases_dir = tmp_path / "cases"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-LOGFAIL-DEL", evtx_dir=evtx_dir)

    _fail_the_operation_log(monkeypatch)

    assert main(["delete-case", "--case-id", "IR-LOGFAIL-DEL", "--cases-dir", str(cases_dir), "--confirm"]) == 0

    archive = cases_dir / "_audit_archive" / "IR-LOGFAIL-DEL"
    archived = sorted(path.name for generation in archive.iterdir() for path in generation.iterdir())
    assert "status.json" not in archived, archived


def _reanalyze_scope_case(tmp_path: Path, case_id: str) -> Path:
    """Build a case with one evtx host and one host whose only artifact yields no task."""
    cases_dir = tmp_path / "cases"
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    image_path = tmp_path / "disk.raw"
    image_path.write_bytes(b"\x00" * 16)

    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    for host_id in ("host-1", "host-2"):
        assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", host_id, "--os", "windows"]) == 0
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-1",
                "--type",
                "evtx_dir",
                "--path",
                str(evtx_dir),
                "--artifact-id",
                "evtx_dir-001",
            ],
        )
        == 0
    )
    # disk_image maps to no capability, so host-2 produces neither a runnable nor a
    # skipped task (atoami/core/resolver.py).
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                case_id,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                "host-2",
                "--type",
                "disk_image",
                "--path",
                str(image_path),
                "--artifact-id",
                "disk_image-001",
            ],
        )
        == 0
    )
    return cases_dir


def test_reanalyze_names_the_artifact_id_when_only_that_is_wrong(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A bad --artifact-id under a real host must not be reported as a missing host."""
    cases_dir = _reanalyze_scope_case(tmp_path, "IR-SCOPE-ARTIFACT")

    rc = main(
        [
            "reanalyze",
            "--case-id",
            "IR-SCOPE-ARTIFACT",
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--artifact-id",
            "evtx_dir-999",
        ],
    )

    assert rc == 1
    stderr = capsys.readouterr().err
    assert "E_INPUT_NOT_FOUND: artifact_id not found: evtx_dir-999" in stderr
    assert "host_id not found" not in stderr


def test_reanalyze_rejects_an_artifact_id_belonging_to_another_host(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """artifact_id is unique per host (design 13.1), so the scope check is host-relative."""
    cases_dir = _reanalyze_scope_case(tmp_path, "IR-SCOPE-CROSS")

    rc = main(
        [
            "reanalyze",
            "--case-id",
            "IR-SCOPE-CROSS",
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--artifact-id",
            "disk_image-001",
        ],
    )

    assert rc == 1
    assert "E_INPUT_NOT_FOUND: artifact_id not found: disk_image-001" in capsys.readouterr().err


def test_reanalyze_accepts_a_host_whose_artifacts_resolve_to_no_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Scope existence comes from case.yaml, so a registered host is never "not found".

    host-2 holds only a disk_image, which maps to no capability and therefore appears
    in neither task list; deciding existence from the tasks would reject it.
    """
    cases_dir = _reanalyze_scope_case(tmp_path, "IR-SCOPE-NOTASK")
    scheduled: dict[str, object] = {}

    def _fake_run_case_schedule(**kwargs: object) -> None:
        scheduled["runnable"] = list(kwargs["resolved_runnable_tasks"] or [])

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _fake_run_case_schedule)

    rc = main(["reanalyze", "--case-id", "IR-SCOPE-NOTASK", "--cases-dir", str(cases_dir), "--host-id", "host-2"])

    assert rc == 0
    assert "not found" not in capsys.readouterr().err
    assert scheduled["runnable"] == []


def _reserve_for_worker(cases_dir: Path, case_id: str, evtx_dir: Path, operation_id: str) -> Path:
    """Build a case and reserve its lock the way the launching CLI does, then exit."""
    from atoami.core.run_lock import reserve_run_lock

    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id=case_id, evtx_dir=evtx_dir)
    case_dir = cases_dir / case_id
    reserve_run_lock(
        case_dir=case_dir,
        case_id=case_id,
        operation="reanalyze",
        operation_id=operation_id,
        actor_username="tester",
    )
    return case_dir


def test_background_worker_releases_its_reservation_when_it_exits_non_zero(tmp_path: Path) -> None:
    """A worker that rejects its arguments hands the case back rather than blocking it.

    reanalyze reports an unknown --host-id by returning 1, not by raising, and its
    launcher has already exited. Without the release the case stays reserved by a
    process that is not running (docs/design/07-job-scheduler.md「バックグラウンド実行」).
    """
    from atoami.core.run_lock import read_lock_holder

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    case_dir = _reserve_for_worker(tmp_path / "cases", "IR-BG-RETURN", evtx_dir, "operation-1")

    rc = main(
        [
            "reanalyze",
            "--case-id",
            "IR-BG-RETURN",
            "--cases-dir",
            str(tmp_path / "cases"),
            "--host-id",
            "no-such-host",
            "--_background-worker",
            "--_operation-id",
            "operation-1",
        ],
    )

    assert rc == 1
    assert read_lock_holder(case_dir) is None


def test_background_worker_releases_its_reservation_on_an_unhandled_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The release does not depend on the exception being one main() handles."""
    import atoami.cli as cli_module
    from atoami.core.run_lock import read_lock_holder

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    case_dir = _reserve_for_worker(tmp_path / "cases", "IR-BG-RAISE", evtx_dir, "operation-1")

    def _explode(_args: object) -> int:
        msg = "disk went away"
        raise PermissionError(msg)

    monkeypatch.setattr(cli_module, "run_case", _explode)

    with pytest.raises(PermissionError):
        main(
            [
                "run",
                "--case-id",
                "IR-BG-RAISE",
                "--cases-dir",
                str(tmp_path / "cases"),
                "--_background-worker",
                "--_operation-id",
                "operation-1",
            ],
        )

    assert read_lock_holder(case_dir) is None


def test_background_worker_leaves_a_reservation_made_for_another_operation(tmp_path: Path) -> None:
    """Only this worker's own reservation is released, never someone else's lock."""
    from atoami.core.run_lock import read_lock_holder

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    case_dir = _reserve_for_worker(tmp_path / "cases", "IR-BG-OTHER", evtx_dir, "operation-other")

    rc = main(
        [
            "reanalyze",
            "--case-id",
            "IR-BG-OTHER",
            "--cases-dir",
            str(tmp_path / "cases"),
            "--host-id",
            "no-such-host",
            "--_background-worker",
            "--_operation-id",
            "operation-1",
        ],
    )

    assert rc == 1
    holder = read_lock_holder(case_dir)
    assert holder is not None
    assert holder["operation_id"] == "operation-other"


def test_background_launcher_keeps_the_reservation_it_made_for_its_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The launching CLI must not release what it just reserved on the worker's behalf.

    It exits normally right after spawning, so the release path has to distinguish the
    launcher from the worker rather than firing for every invocation.
    """
    import atoami.cli.background as background_module
    from atoami.core.run_lock import read_lock_holder

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    cases_dir = tmp_path / "cases"
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-BG-LAUNCH", evtx_dir=evtx_dir)

    class _FakeProcess:
        pid = 4242

        def poll(self) -> int | None:
            """Still running: the launcher leaves a live worker's reservation alone.

            A process observed to have exited has its reservation reclaimed instead
            (docs/design/07-job-scheduler.md 「バックグラウンド実行」).
            """
            return None

    spawned: dict[str, list[str]] = {}

    def _fake_popen(command: list[str], **_kwargs: object) -> _FakeProcess:
        spawned["command"] = command
        return _FakeProcess()

    patch_subprocess(monkeypatch, background_module, "Popen", _fake_popen)
    # No real worker adopts the reservation here, so the launcher would otherwise wait
    # out its full deadline before reporting the operation without a PID.
    monkeypatch.setattr(background_module, "_ADOPTION_WAIT_SECONDS", 0.1)

    rc = main(["run", "--case-id", "IR-BG-LAUNCH", "--cases-dir", str(cases_dir), "--background"])

    assert rc == 0
    assert "--_background-worker" in spawned["command"]
    holder = read_lock_holder(cases_dir / "IR-BG-LAUNCH")
    assert holder is not None
    assert holder["state"] == "reserved"


def test_background_launcher_detaches_the_worker_from_its_console(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The terminal that started the worker must not be able to stop it.

    Console control events are delivered to every process attached to the console
    and the attachment outlives the launcher, so a worker that inherits it is still
    killed by Ctrl+C, Ctrl+Break or closing the window for the whole run
    (docs/design/07-job-scheduler.md 「ワーカーの生存境界」).
    """
    import subprocess
    import sys

    import atoami.cli.background as background_module

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    cases_dir = tmp_path / "cases"
    _create_case_with_single_evtx_artifact(cases_dir=cases_dir, case_id="IR-BG-DETACH", evtx_dir=evtx_dir)

    class _FakeProcess:
        pid = 4242

        def poll(self) -> int | None:
            """Still running: the launcher leaves a live worker's reservation alone.

            A process observed to have exited has its reservation reclaimed instead
            (docs/design/07-job-scheduler.md 「バックグラウンド実行」).
            """
            return None

    spawned: dict[str, object] = {}

    def _fake_popen(_command: list[str], **kwargs: object) -> _FakeProcess:
        spawned.update(kwargs)
        return _FakeProcess()

    patch_subprocess(monkeypatch, background_module, "Popen", _fake_popen)
    monkeypatch.setattr(background_module, "_ADOPTION_WAIT_SECONDS", 0.1)

    assert main(["run", "--case-id", "IR-BG-DETACH", "--cases-dir", str(cases_dir), "--background"]) == 0

    # The worker runs on a console of its own, so the launcher's input handle would
    # refer to nothing there.
    assert spawned["stdin"] == subprocess.DEVNULL
    if sys.platform == "win32":
        # Deliberately not DETACHED_PROCESS: it leaves the virtualenv relay without a
        # console, and Windows then gives the real interpreter a visible one, whose
        # window an operator can close to kill the worker
        # (docs/adr/0016-detach-background-worker-from-console.md).
        assert spawned["creationflags"] == subprocess.CREATE_NO_WINDOW
    else:
        assert spawned["start_new_session"] is True


def test_background_worker_command_round_trips_the_invocation(tmp_path: Path) -> None:
    """The worker command re-parses to the caller's scope, minus --background."""
    import sys

    from atoami.cli._parser import _build_parser
    from atoami.cli.background import _worker_command

    parser = _build_parser()
    argv = [
        "reanalyze",
        "--case-id",
        "IR-REANALYZE-BACKGROUND",
        "--cases-dir",
        str(tmp_path / "cases"),
        "--config",
        str(tmp_path / "config.yaml"),
        "--tools-config",
        str(tmp_path / "tools.yaml"),
        "--no-export-normalized-json",
        "--max-workers",
        "2",
        "--host-id",
        "host-1",
        "--artifact-id",
        "evtx-001",
        "--background",
    ]
    caller = parser.parse_args(argv)
    caller.invoked_argv = argv

    command = _worker_command(args=caller, operation_id="operation-1")

    assert command[:3] == [sys.executable, "-m", "atoami.cli"]
    worker = parser.parse_args(command[3:])
    assert worker.command == "reanalyze"
    assert (worker.case_id, worker.host_id, worker.artifact_id) == ("IR-REANALYZE-BACKGROUND", "host-1", "evtx-001")
    assert (worker.cases_dir, worker.config, worker.tools_config) == (caller.cases_dir, caller.config, caller.tools_config)
    assert worker.export_normalized_json is False
    assert worker.max_workers == "2"
    # The worker must adopt the reservation rather than spawn a worker of its own.
    assert worker.background is False
    assert worker._background_worker is True
    assert worker._operation_id == "operation-1"


def test_background_worker_command_strips_an_abbreviated_background_flag(tmp_path: Path) -> None:
    """argparse accepts unambiguous abbreviations, so the worker must not inherit one."""
    from atoami.cli._parser import _build_parser
    from atoami.cli.background import _worker_command

    parser = _build_parser()
    argv = ["run", "--case-id", "IR-RUN-BACKGROUND", "--cases-dir", str(tmp_path / "cases"), "--backgr"]
    caller = parser.parse_args(argv)
    caller.invoked_argv = argv

    command = _worker_command(args=caller, operation_id="operation-2")

    assert parser.parse_args(command[3:]).background is False


def _write_minimal_configs(tmp_path: Path, *, tag_categories: list[str]) -> tuple[Path, Path]:
    """Write a config.yaml emitting `execution`/`network` and an mcp.yaml tagging the given set."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "capabilities": {
                    "registry_entries": {
                        "artifact_types": ["registry_hive"],
                        "runners": [
                            {
                                "class": "atoami.runners.registry.recmd.RECmdRunner",
                                "os": ["windows"],
                                "enabled": True,
                                "recmd": {
                                    "maps": [
                                        {"name": "Program Execution", "category": "execution"},
                                        {"name": "Network Shares", "category": "network"},
                                    ],
                                },
                            },
                        ],
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(
        yaml.safe_dump({"registry_category_tags": {category: ["execution"] for category in tag_categories}}, sort_keys=False),
        encoding="utf-8",
    )
    return config_path, mcp_path


def test_cli_validate_config_accepts_shipped_configs(capsys: object) -> None:
    rc = main(["validate-config"])

    assert rc == 0
    stdout = capsys.readouterr().out
    assert "[FAIL]" not in stdout
    assert stdout.count("[OK]") == 4


def test_cli_validate_config_reports_v2_mismatch(tmp_path: Path, capsys: object) -> None:
    config_path, mcp_path = _write_minimal_configs(tmp_path, tag_categories=["execution"])

    rc = main(["validate-config", "--config", str(config_path), "--mcp-config", str(mcp_path)])

    assert rc == 1
    stdout = capsys.readouterr().out
    assert "E_CONFIG_CATEGORY_TAGS_MISMATCH" in stdout
    assert "'network'" in stdout


def test_cli_validate_config_reports_all_checks_when_one_file_is_missing(tmp_path: Path, capsys: object) -> None:
    """A missing config.yaml must not hide the mcp.yaml result (design ch.11)."""
    _, mcp_path = _write_minimal_configs(tmp_path, tag_categories=["execution", "network"])

    rc = main(["validate-config", "--config", str(tmp_path / "missing.yaml"), "--mcp-config", str(mcp_path)])

    assert rc == 1
    stdout = capsys.readouterr().out
    assert "E_CONFIG_FILE_NOT_FOUND" in stdout
    assert "[OK]   V3" in stdout
    assert "[SKIP] V2" in stdout
    assert "[SKIP] V4" in stdout


def _empty_mcp_config(tmp_path: Path) -> Path:
    """An mcp.yaml with no tags: V2 and V3 both compare empty sets and pass."""
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text("{}", encoding="utf-8")
    return mcp_path


def _config_with_artifact_types(tmp_path: Path, artifact_types: list[str]) -> Path:
    """Write a config.yaml whose registry_entries lists the given artifact types."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "capabilities": {
                    "registry_entries": {
                        "artifact_types": artifact_types,
                        "runners": [
                            {
                                "class": "atoami.runners.registry.recmd.RECmdRunner",
                                "os": ["windows"],
                                "enabled": True,
                            },
                        ],
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return config_path


def test_cli_validate_config_reports_v4_unreachable_artifact_type(tmp_path: Path, capsys: object) -> None:
    """An artifact type no enabled runner declares would only ever produce failing tasks."""
    config_path = _config_with_artifact_types(tmp_path, ["registry_dir", "evtx_dir"])
    mcp_path = _empty_mcp_config(tmp_path)

    rc = main(["validate-config", "--config", str(config_path), "--mcp-config", str(mcp_path)])

    assert rc == 1
    stdout = capsys.readouterr().out
    assert "E_CONFIG_ARTIFACT_TYPE_UNREACHABLE" in stdout
    assert "evtx_dir" in stdout
    # registry_dir is declared by RECmdRunner, so it must not be reported.
    assert "'registry_dir'" not in stdout


def test_cli_validate_config_v4_ignores_a_disabled_runner_when_another_runner_is_enabled(tmp_path: Path, capsys: object) -> None:
    """A disabled runner cannot make a type reachable; its tasks are never generated."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "capabilities": {
                    "registry_entries": {
                        "artifact_types": ["registry_dir"],
                        "runners": [
                            {"class": "atoami.runners.registry.recmd.RECmdRunner", "os": ["windows"], "enabled": False},
                            {"class": "atoami.runners.registry.amcache_parser.AmcacheParserRunner", "os": ["windows"], "enabled": True},
                        ],
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    mcp_path = _empty_mcp_config(tmp_path)

    rc = main(["validate-config", "--config", str(config_path), "--mcp-config", str(mcp_path)])

    assert rc == 1
    assert "E_CONFIG_ARTIFACT_TYPE_UNREACHABLE" in capsys.readouterr().out


def test_cli_validate_config_v4_does_not_check_a_capability_whose_runners_are_all_disabled(tmp_path: Path, capsys: object) -> None:
    """The shipped mftscan capabilities are off; with no task generated, none of their types is orphaned."""
    config_path = _config_with_artifact_types(tmp_path, ["evtx_dir"])
    text = config_path.read_text(encoding="utf-8").replace("enabled: true", "enabled: false")
    config_path.write_text(text, encoding="utf-8")
    mcp_path = _empty_mcp_config(tmp_path)

    rc = main(["validate-config", "--config", str(config_path), "--mcp-config", str(mcp_path)])

    assert rc == 0
    assert "E_CONFIG_ARTIFACT_TYPE_UNREACHABLE" not in capsys.readouterr().out


def test_cli_validate_config_v4_accepts_a_union_across_operating_systems(tmp_path: Path, capsys: object) -> None:
    """file_timeline reads ntfs_metadata_dir on Windows and bodyfile on Linux.

    Neither runner accepts both types, so V4 must compare against the union rather
    than requiring every runner to accept every listed type (design ch.5).
    """
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "capabilities": {
                    "file_timeline": {
                        "artifact_types": ["ntfs_metadata_dir", "bodyfile"],
                        "runners": [
                            {"class": "atoami.runners.disk.mftecmd.MFTECmdRunner", "os": ["windows"], "enabled": True},
                            {
                                "class": "atoami.runners.disk.bodyfile_timeline.BodyfileTimelineRunner",
                                "os": ["linux"],
                                "enabled": True,
                            },
                        ],
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    mcp_path = _empty_mcp_config(tmp_path)

    rc = main(["validate-config", "--config", str(config_path), "--mcp-config", str(mcp_path)])

    assert rc == 0
    assert "[OK]   V4" in capsys.readouterr().out


def test_cli_validate_config_v4_rejects_a_runner_that_reads_none_of_its_capabilitys_types(tmp_path: Path, capsys: object) -> None:
    """A runner wired to a capability it cannot read leaves no trace at run time.

    The resolver selects runners by artifact type as well as by OS (design ch.6), so
    such a runner is simply never selected: the capability's other runners carry the
    work and nothing reports the miswiring. V4 is where it has to be caught.
    """
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "capabilities": {
                    "mft_entries": {
                        "artifact_types": ["ntfs_metadata_dir"],
                        "runners": [
                            {"class": "atoami.runners.disk.mftecmd.MFTECmdRunner", "os": ["windows"], "enabled": True},
                            # Reads bodyfile only, so it can never serve this capability.
                            {
                                "class": "atoami.runners.disk.bodyfile_timeline.BodyfileTimelineRunner",
                                "os": ["linux"],
                                "enabled": True,
                            },
                        ],
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    mcp_path = _empty_mcp_config(tmp_path)

    rc = main(["validate-config", "--config", str(config_path), "--mcp-config", str(mcp_path)])

    stdout = capsys.readouterr().out
    assert rc == 1
    assert "E_CONFIG_ARTIFACT_TYPE_UNREACHABLE" in stdout
    assert "BodyfileTimelineRunner" in stdout


def _audit_archive_generations(cases_dir: Path, case_id: str) -> list[Path]:
    return sorted((cases_dir / "_audit_archive" / case_id).iterdir())


def test_delete_case_archives_the_audit_logs_outside_the_case(tmp_path: Path) -> None:
    """4.7節-1: 監査ログは再生成不能なため、ケース削除前にケース外へ退避する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-001"
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])

    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    assert not (cases_dir / case_id).exists()
    generations = _audit_archive_generations(cases_dir, case_id)
    assert len(generations) == 1
    archived_log = generations[0] / "operations_log.sqlite"
    assert archived_log.exists()

    # 退避されたログには、ケース生成から自身の削除までが揃っている
    with sqlite3.connect(archived_log) as conn:
        events = [row[0] for row in conn.execute("SELECT event_type FROM operation_entries ORDER BY rowid")]
    assert events[0] == "case_create"
    assert events[-1] == "case_delete"


def test_delete_case_keeps_each_generation_when_two_are_deleted_in_one_second(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4.7: アーカイブ世代は削除operationごとに一意とし、排他的に作成する。

    A case ID can be deleted and used again, and a generation named only for the second
    it was deleted in collides with the next one when both land in the same UTC second.
    The second deletion's databases then overwrote the first's -- the history of a case
    that no longer exists, and that nothing else records.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-010"
    frozen = datetime(2026, 9, 5, 1, 2, 3, tzinfo=UTC)
    monkeypatch.setattr(case_commands, "utc_now", lambda: frozen)

    operations: list[str] = []
    for _ in range(2):
        assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
        operations.append(_operation_rows(cases_dir, case_id, "operation_id")[0][0])
        assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    monkeypatch.undo()
    generations = _audit_archive_generations(cases_dir, case_id)
    assert len(generations) == 2, "the second deletion landed on the first one's generation"
    # Each generation holds one whole case's history, and only that case's: both
    # creations survive, in separate archives, under the second they share.
    archived = [[row[0] for row in _operation_rows_in(generation, "operation_id")] for generation in generations]
    for generation, rows in zip(generations, archived, strict=True):
        assert generation.name.startswith("20260905T010203Z-")
        assert _operation_rows_in(generation, "event_type") == [("case_create",), ("case_delete",)], generation
        assert len(set(rows)) == 2, generation
    assert {rows[0] for rows in archived} == set(operations)


def test_delete_case_refuses_rather_than_write_over_an_existing_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4.7: 衝突した場合は既存アーカイブを変更せず、ケースを削除する前に停止する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-011"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    real_archive_dir = case_commands._audit_archive_dir
    occupied: dict[str, Path] = {}

    def _point_at_a_generation_that_is_already_there(*args: object, **kwargs: object) -> Path:
        archive_dir = real_archive_dir(*args, **kwargs)
        if "made" not in occupied:
            archive_dir.mkdir(parents=True)
            (archive_dir / "operations_log.sqlite").write_bytes(b"another generation")
            occupied["made"] = archive_dir
        return archive_dir

    monkeypatch.setattr(case_commands, "_audit_archive_dir", _point_at_a_generation_that_is_already_there)
    monkeypatch.setattr("atoami.cli._common._audit_archive_dir", _point_at_a_generation_that_is_already_there)

    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1

    monkeypatch.undo()
    # The case is untouched and the generation that was already there is unchanged.
    assert (cases_dir / case_id / "case.yaml").exists()
    assert occupied["made"].joinpath("operations_log.sqlite").read_bytes() == b"another generation"
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "failed"),
    ]


def test_delete_case_archives_entries_a_reader_is_holding_in_the_wal(tmp_path: Path) -> None:
    """4.7: 監査DBはファイルではなくデータベースとして複製する。

    A reader holding an older snapshot -- the MCP server serving the case is one --
    stops `wal_checkpoint(TRUNCATE)` from moving every frame across, and SQLite reports
    that in the row it returns rather than by failing. Copying the main database file
    afterwards left behind every committed entry still in the `-wal` sidecar, without
    an error anywhere, and the deletion then made the loss permanent.
    """
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-020"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    log_path = cases_dir / case_id / "operations_log.sqlite"

    # A reader pins the snapshot from before the next commit, so the checkpoint that
    # would move it out of the WAL cannot pass it.
    reader = sqlite3.connect(log_path)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM operation_entries").fetchone()
        assert (
            append_operation_entry(
                case_dir=cases_dir / case_id,
                case_id=case_id,
                event_type="host_add",
                result_status="success",
                actor_username="tester",
                actor_origin="cli",
                operation_id="op-wal",
                host_id="host-1",
                message="written while the reader holds its snapshot",
            )
            is None
        )
        source_rows = _operation_rows(cases_dir, case_id, "event_type")
        assert source_rows == [("case_create",), ("host_add",)], "the entry under test never reached the source log"

        archive_dir = _common._archive_case_logs(cases_dir=cases_dir, case_id=case_id, timestamp="20260905T000000Z", operation_id="op-wal-archive")
    finally:
        reader.close()

    assert _operation_rows_in(archive_dir, "event_type") == source_rows, "the archive lost an entry that was only in the WAL"


def test_delete_case_stops_before_touching_the_case_when_a_log_cannot_be_copied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4.7: 複製を完了できない監査DBがある場合は、退避を失敗として扱う。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-021"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    def _backup_fails(_source: Path, _destination: Path) -> None:
        msg = "injected backup failure"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(_common, "_copy_audit_database", _backup_fails)

    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 1

    monkeypatch.undo()
    assert "E_STATE_AUDIT_ARCHIVE_FAILED" in capsys.readouterr().err
    # The case is untouched, and the failure is on its own record.
    assert (cases_dir / case_id / "case.yaml").exists()
    assert _operation_rows(cases_dir, case_id, "event_type, result_status") == [
        ("case_create", "success"),
        ("case_delete", "failed"),
    ]


def test_delete_case_dry_run_reports_impact_and_does_not_delete(tmp_path: Path) -> None:
    """4.7節: dry-runは規模と退避先を提示するだけで、ケースにもアーカイブにも触れない。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-002"
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1", "host-2"])

    rc = main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--dry-run"])
    assert rc == 0

    assert (cases_dir / case_id / "case.yaml").exists()
    assert not (cases_dir / "_audit_archive").exists()


def test_delete_case_dry_run_payload_counts_hosts_and_artifacts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.7節: impactにホスト数・アーティファクト数・バイト数・退避先を含める。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-003"
    evidence = tmp_path / "evtx"
    evidence.mkdir()
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])
    assert _add_artifact(cases_dir=cases_dir, case_id=case_id, host_id="host-1", artifact_type="evtx_dir", path=evidence) == 0
    capsys.readouterr()

    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--dry-run"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["impact"]["would_delete_count"] == 1
    assert payload["impact"]["would_delete_host_count"] == 1
    assert payload["impact"]["would_delete_artifact_count"] == 1
    assert payload["impact"]["would_delete_bytes"] > 0
    assert payload["requires_confirm"] is True
    assert case_id in payload["audit_archive_dir"]


def test_delete_case_requires_confirm(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.7節: 最も破壊範囲が大きい操作であり、--confirmなしでは実行しない。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-004"
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])

    rc = main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir)])

    assert rc == 1
    assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
    assert (cases_dir / case_id / "case.yaml").exists()


def test_delete_case_dry_run_survives_an_unreadable_case_definition(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.7節: 壊れたケースこそ削除対象になるため、定義が読めなくてもdry-runは成功する。"""
    cases_dir = tmp_path / "cases"
    case_id = "IR-AUDIT-005"
    _create_case_with_host(cases_dir=cases_dir, case_id=case_id, host_ids=["host-1"])
    (cases_dir / case_id / "case.yaml").write_text("hosts: [", encoding="utf-8")
    capsys.readouterr()

    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--dry-run"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["impact"]["would_delete_host_count"] is None
    assert payload["impact"]["would_delete_artifact_count"] is None
    assert payload["impact"]["would_delete_bytes"] > 0


def test_create_case_rejects_the_reserved_audit_archive_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """4.1節: `_audit_archive`を許すと、削除時の退避先が削除対象自身の内部になる。"""
    cases_dir = tmp_path / "cases"

    rc = main(["create-case", "--case-id", "_audit_archive", "--cases-dir", str(cases_dir)])

    assert rc == 1
    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    assert not (cases_dir / "_audit_archive").exists()


@pytest.mark.parametrize(
    ("content", "case"),
    [
        pytest.param("capabilities: [", "YAML構文エラー", id="broken-yaml"),
        pytest.param("- a\n- b\n", "マッピングでない", id="not-a-mapping"),
    ],
)
def test_cli_validate_config_reports_all_checks_when_one_file_is_unreadable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: str,
    case: str,
) -> None:
    """5章・11章: 読めないconfig.yamlもコード付きで報告し、mcp.yamlの結果を隠さない。"""
    _, mcp_path = _write_minimal_configs(tmp_path, tag_categories=["execution", "network"])
    broken = tmp_path / "broken.yaml"
    broken.write_text(content, encoding="utf-8")

    rc = main(["validate-config", "--config", str(broken), "--mcp-config", str(mcp_path)])

    assert rc == 1, case
    stdout = capsys.readouterr().out
    assert "E_CONFIG_FILE_INVALID" in stdout
    assert "[OK]   V3" in stdout
    assert "[SKIP] V2" in stdout


def test_cli_a_case_created_again_under_the_same_name_is_another_generation(tmp_path: Path) -> None:
    """The identity the generation tests compare tells a replaced case from the same one, whatever the filesystem does with inode numbers."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-GENERATION-001"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    first = _generation(cases_dir, case_id)

    assert _generation(cases_dir, case_id) == first, "reading the same case twice gave two identities"
    assert main(["delete-case", "--case-id", case_id, "--cases-dir", str(cases_dir), "--confirm"]) == 0
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0

    assert _generation(cases_dir, case_id) != first
