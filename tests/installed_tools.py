# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The external tools a test runs: the ones ``config/tools.yaml`` points at.

``tools/`` can hold several versions of a tool side by side, so a test never picks a directory there by its name.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from atoami.config import DEFAULT_TOOLS_CONFIG_PATH, load_tool_path
from atoami.core.scheduler import get_required_tools_for_runners
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE

REPO = Path(__file__).resolve().parents[1]


def configured_tool(key: str) -> Path | None:
    """What ``config/tools.yaml`` records under ``key``, or ``None`` when it records nothing."""
    try:
        path = load_tool_path(REPO / DEFAULT_TOOLS_CONFIG_PATH, key, missing_error=f"no {key} in tools.yaml")
    except (OSError, ValueError, TypeError):
        return None
    return REPO / path  # a relative entry is relative to the repository; an absolute one stays as it is


def _is_file(path: Path | None) -> bool:
    return path is not None and path.is_file()


requires_tools_config = pytest.mark.skipif(
    not (REPO / DEFAULT_TOOLS_CONFIG_PATH).is_file(), reason="config/tools.yaml is missing (setup-tools install writes it)"
)
requires_volatility = pytest.mark.skipif(not _is_file(configured_tool("volatility3")), reason="the reviewed Volatility is not installed under tools/")


def stub_tools_config(directory: Path) -> Path:
    """A ``tools.yaml`` in ``directory`` that names an empty file for every tool a runner needs.

    For a test that gets as far as the scheduler (``run``, ``reanalyze``) and checks what happens before or around a task, not what a
    tool does: the task itself fails to start its tool, and the test says so or does not look at it.
    """
    stubs = directory / "stub-tools"
    stubs.mkdir(parents=True, exist_ok=True)
    tools: dict[str, str] = {}
    for key in get_required_tools_for_runners(set(RUNNER_DISPATCH_TABLE)):
        stub = stubs / key
        stub.write_text("", encoding="utf-8")
        tools[key] = str(stub)
    path = directory / "tools.yaml"
    path.write_text(yaml.safe_dump({"tools": tools}), encoding="utf-8")
    return path
