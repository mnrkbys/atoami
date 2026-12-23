# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Acceptance looks for the external tool's executable (ADR-0173, BRF-011).

A path that is set but names no file is refused with ``E_ADHOC_TOOL_UNAVAILABLE`` and nothing is accepted, whichever kind of job asks.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.mcp import adhoc_derivation, adhoc_memory
from tests.test_file_jobs import _arguments as file_arguments
from tests.test_file_jobs import _file_case, _nothing_accepted
from tests.test_mcp_adhoc_derivation import PEDUMP
from tests.test_mcp_adhoc_derivation import _arguments as dump_arguments
from tests.test_mcp_adhoc_memory import _arguments as plugin_arguments
from tests.test_mcp_adhoc_memory import _fast_start_watch, _memory_case, _spawn_with  # noqa: F401 -- an autouse fixture the module needs

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext


def _point(context: McpContext, tmp_path: Path, **tools: str) -> McpContext:
    """The context with ``tools.yaml`` rewritten to exactly ``tools``, paths as given (no stand-in files)."""
    path = tmp_path / "tools-as-given.yaml"
    path.write_text(yaml.safe_dump({"tools": tools}), encoding="utf-8")
    return replace(context, tools_config_path=path)


def _nothing_in(case_dir: Path) -> bool:
    jobs = case_dir / "adhoc"
    return not jobs.exists() or all(entry.name == "accept.lock" for entry in jobs.iterdir())


@pytest.mark.parametrize("where", ["absolute", "relative"])
def test_volatility_jobs_are_refused_when_the_file_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    context, case_dir = _memory_case(tmp_path)
    missing = str(tmp_path / "no-such-vol") if where == "absolute" else "no-such-dir/vol"
    context = _point(context, tmp_path, volatility3=missing)
    workers = _spawn_with(monkeypatch, "start")

    for spec, arguments in (
        (adhoc_memory.START_MEMORY_PLUGIN_TOOL, plugin_arguments()),
        (adhoc_derivation.START_ADHOC_DERIVATION_TOOL, dump_arguments(PEDUMP, {"base": 4096, "pid": [4]})),
    ):
        with pytest.raises(adhoc_memory.ToolFailure) as refused:
            spec.handler(context, arguments)
        assert refused.value.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"

    assert workers == []
    assert _nothing_in(case_dir)


def test_a_file_job_is_refused_when_its_tool_file_is_missing_and_accepted_when_it_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _file_case(tmp_path)
    missing = _point(context, tmp_path, yara_x=str(tmp_path / "no-such-yr"))
    workers = _spawn_with(monkeypatch, "idle")

    with pytest.raises(adhoc_memory.ToolFailure) as refused:
        adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(missing, file_arguments())
    assert refused.value.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert _nothing_accepted(case_dir)
    assert workers == []

    assert adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, file_arguments()).operation_id


def test_a_directory_is_not_an_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _file_case(tmp_path)
    folder = tmp_path / "a-directory"
    folder.mkdir()
    context = _point(context, tmp_path, yara_x=str(folder))
    _spawn_with(monkeypatch, "idle")
    arguments: dict[str, Any] = file_arguments()
    with pytest.raises(adhoc_memory.ToolFailure) as refused:
        adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, arguments)
    assert refused.value.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert _nothing_accepted(case_dir)
