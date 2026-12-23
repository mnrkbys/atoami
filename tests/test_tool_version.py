# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""TVR-001 to TVR-007: the external tool's version in the results of a run (docs/design/14-quality-and-ops.md 14.51, ADR-0165)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from atoami.core.case import CaseManifest, canonicalize_case_request
from atoami.core.scheduler import _read_tool_versions, run_case_schedule
from atoami.core.store import load_case_status
from atoami.runners import base
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.prefetch.scca import SccaPrefetchRunner
from tests.fake_tool import patch_tool_launch
from tests.installed_tools import requires_tools_config
from tests.test_pstrings_scheduler import RUNNER, TOOL, _line, _mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE_ID = "IR-PSTR"


def _two_image_case(tmp_path: Path) -> tuple[Path, CaseManifest]:
    """One host with two memory images: two binary_strings tasks of one runner class."""
    artifacts = []
    for artifact_id in ("mem-001", "mem-002"):
        directory = tmp_path / "evidence" / artifact_id
        directory.mkdir(parents=True)
        (directory / "mem.raw").write_bytes(b"image")
        artifacts.append({"artifact_id": artifact_id, "type": "memory_dir", "path": str(directory)})
    manifest = canonicalize_case_request(
        {"schema_version": "1.0", "case_id": CASE_ID, "name": CASE_ID, "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": artifacts}]},
        creation_operation_id="op-create",
    )
    case_dir = tmp_path / "cases" / CASE_ID
    case_dir.mkdir(parents=True)
    return case_dir, manifest


class _Tool:
    """The stand-in tool: it prints ``version`` for ``--version`` (or fails the way ``mode`` says) and one string for a scan."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, version: str = "pstrings 1.0") -> None:
        self.version = version
        self.mode = "ok"
        self.version_asks = 0
        patch_tool_launch(monkeypatch, self._launch)

    def _launch(self, command: list[str], _stdout: object) -> tuple[int, str, str]:
        if command[-1] == "--version":
            self.version_asks += 1
            if self.mode == "fail":
                return 3, "", "no version for you"
            if self.mode == "silent":
                return 0, "", ""
            return 0, f"{self.version}\n", ""
        Path(command[command.index("-o") + 1]).write_text(_line(10, "text"), encoding="utf-8")
        return 0, "", ""


def _run(case_dir: Path, manifest: CaseManifest, *, force: bool = False) -> None:
    run_case_schedule(
        case_id=CASE_ID,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths={"pstrings": TOOL},
        capability_mapping=_mapping(enabled=True),
        export_normalized_json=True,
        force=force,
    )


def _status_versions(case_dir: Path) -> dict[str, str | None]:
    status = load_case_status(case_dir, CASE_ID)
    return {artifact: results["binary_strings"][RUNNER].tool_version for artifact, results in status.results["host-1"].items()}


def _meta_version(case_dir: Path, artifact_id: str) -> str | None:
    meta = json.loads((case_dir / "host-1" / artifact_id / "binary_strings" / "_meta.json").read_text(encoding="utf-8"))
    (entry,) = [item for item in meta["runners"] if item["runner"] == RUNNER]
    return entry["tool_version"]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_completed_runner_records_the_version_the_tool_printed_and_it_is_asked_once_per_runner_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TVR-001, TVR-003: both tasks of one runner get the tool's version; the tool is asked for it once."""
    tool = _Tool(monkeypatch)
    case_dir, manifest = _two_image_case(tmp_path)

    _run(case_dir, manifest)

    assert _status_versions(case_dir) == {"mem-001": "pstrings 1.0", "mem-002": "pstrings 1.0"}
    assert _meta_version(case_dir, "mem-001") == _meta_version(case_dir, "mem-002") == "pstrings 1.0"
    assert tool.version_asks == 1


def test_a_runner_without_an_external_tool_has_no_version_and_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """TVR-002: no tool is started for it and the answer is null."""
    asked: list[str] = []
    monkeypatch.setattr(base, "run_tool", lambda *_args, **_kwargs: asked.append("started"))
    task = SimpleNamespace(runner_name="atoami.runners.prefetch.scca.SccaPrefetchRunner")

    assert _read_tool_versions(SimpleNamespace(resolved_tool_paths={}), [task]) == {}  # type: ignore[arg-type]
    assert SccaPrefetchRunner.read_tool_version(tool_path=TOOL, dotnet_path=None) is None
    assert asked == []


@pytest.mark.parametrize("mode", ["fail", "silent"])
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_version_that_cannot_be_read_is_null_and_the_task_still_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """TVR-004: a tool that exits non-zero or prints nothing leaves null; the rows are stored all the same."""
    tool = _Tool(monkeypatch)
    tool.mode = mode
    case_dir, manifest = _two_image_case(tmp_path)

    _run(case_dir, manifest)

    assert _status_versions(case_dir) == {"mem-001": None, "mem-002": None}
    assert _meta_version(case_dir, "mem-001") is None
    assert all(result.status == "completed" for result in load_case_status(case_dir, CASE_ID).results["host-1"]["mem-001"]["binary_strings"].values())


def test_a_tool_that_does_not_answer_in_time_or_cannot_start_gives_null(monkeypatch: pytest.MonkeyPatch) -> None:
    """TVR-004: the timeout and the start failure of the attempt are both an unreadable version, not an error."""
    for failure in (RuntimeError("E_TOOL_TIMEOUT: no answer"), OSError("cannot start")):

        def raising(*_args: object, _failure: Exception = failure, **_kwargs: object) -> None:
            raise _failure

        monkeypatch.setattr(base, "run_tool", raising)
        assert RUNNER_DISPATCH_TABLE[RUNNER].runner_class.read_tool_version(tool_path=TOOL, dotnet_path=None) is None


def test_the_attempt_is_stopped_after_thirty_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    """TVR-004: the limit passed to the tool launch is 30 seconds, not the task's."""
    seen: list[float | None] = []

    def recording(_command: list[str], *, tool_name: str, timeout_seconds: float | None = None) -> Any:  # noqa: ANN401, ARG001
        seen.append(timeout_seconds)
        return SimpleNamespace(stdout="x 1\n", stderr="")

    monkeypatch.setattr(base, "run_tool", recording)
    assert RUNNER_DISPATCH_TABLE[RUNNER].runner_class.read_tool_version(tool_path=TOOL, dotnet_path=None) == "x 1"
    assert seen == [30]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_changed_tool_version_neither_reruns_nor_changes_what_was_recorded_until_a_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TVR-005, TVR-006: a later run skips the completed tasks and does not even ask; a forced run records the new version."""
    tool = _Tool(monkeypatch)
    case_dir, manifest = _two_image_case(tmp_path)
    _run(case_dir, manifest)

    tool.version = "pstrings 2.0"
    tool.version_asks = 0
    _run(case_dir, manifest)

    assert tool.version_asks == 0  # nothing to execute, so the tool is not started
    assert _status_versions(case_dir) == {"mem-001": "pstrings 1.0", "mem-002": "pstrings 1.0"}
    assert _meta_version(case_dir, "mem-001") == "pstrings 1.0"

    _run(case_dir, manifest, force=True)

    assert tool.version_asks == 1
    assert _status_versions(case_dir) == {"mem-001": "pstrings 2.0", "mem-002": "pstrings 2.0"}
    assert _meta_version(case_dir, "mem-002") == "pstrings 2.0"


def test_every_runner_that_starts_an_external_tool_declares_how_to_get_its_version() -> None:
    """TVR-007 (declaration): the dispatch table's tool-driving runners declare it; the others do not."""
    for name, spec in RUNNER_DISPATCH_TABLE.items():
        declared = spec.runner_class.tool_version_args is not None
        assert declared is (spec.required_tool_key is not None), name


@requires_tools_config
def test_the_installed_tools_answer_with_a_version() -> None:
    """TVR-007 (installed tools): each tool that config/tools.yaml points at and that exists returns a non-empty string."""
    configured = yaml.safe_load((REPO_ROOT / "config" / "tools.yaml").read_text(encoding="utf-8"))["tools"]
    dotnet = REPO_ROOT / configured["dotnet"] if "dotnet" in configured else None
    checked = 0
    for spec in RUNNER_DISPATCH_TABLE.values():
        key = spec.required_tool_key
        if key is None or key not in configured or not (REPO_ROOT / configured[key]).is_file():
            continue
        path = REPO_ROOT / configured[key]
        if path.suffix == ".dll" and (dotnet is None or not dotnet.is_file()):
            continue
        version = spec.runner_class.read_tool_version(tool_path=path, dotnet_path=dotnet)
        assert version, f"{spec.runner_name} ({path}) printed no readable version"
        checked += 1
    if checked == 0:
        pytest.skip("no external tool is installed in this environment")
