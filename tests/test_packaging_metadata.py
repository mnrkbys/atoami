# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101

"""Distribution metadata must state the contracts the runtime actually depends on.

``requires-python`` is what lets an installer refuse an unsupported interpreter before
it resolves dependencies. Without it, the refusal moves to the first import of
``enum.StrEnum`` or ``typing.Self``, long after the install reported success.

The MCP SDK range is the same kind of contract. docs/mcp/01-api-overview.md is written
against one SDK major, and a major bump changes both the protocol revisions the server
negotiates and the shape of a tool result. Whoever bumps the dependency will not
re-read the chapter, so the two declarations are compared here instead
(docs/design/14-quality-and-ops.md 14.8 PROTO-001).
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

PYPROJECT_PATH = Path(__file__).resolve().parent.parent / "pyproject.toml"
API_OVERVIEW_PATH = Path(__file__).resolve().parent.parent / "docs" / "mcp" / "01-api-overview.md"

#: The chapter states the range as one code span, e.g. `mcp>=2.0.0,<3.0.0`.
_MCP_REQUIREMENT = re.compile(r"`(mcp[<>=!,.0-9\s]+)`")


def _pyproject() -> dict:
    return tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))


def test_project_declares_requires_python() -> None:
    assert _pyproject()["project"]["requires-python"] == ">=3.12,<3.14"


def test_requires_python_matches_the_ruff_target_version() -> None:
    """The two declarations of the same contract must not drift apart."""
    pyproject = _pyproject()
    target_version = pyproject["tool"]["ruff"]["target-version"]
    assert target_version.startswith("py")
    digits = target_version.removeprefix("py")
    expected = f">={digits[0]}.{digits[1:]}"
    assert pyproject["project"]["requires-python"].split(",")[0] == expected


def test_running_interpreter_satisfies_requires_python() -> None:
    lower, upper = _pyproject()["project"]["requires-python"].split(",")
    minimum = tuple(int(part) for part in lower.removeprefix(">=").split("."))
    exclusive_maximum = tuple(int(part) for part in upper.removeprefix("<").split("."))
    assert minimum <= sys.version_info[: len(minimum)] < exclusive_maximum


def _declared_mcp_requirement() -> str:
    for requirement in _pyproject()["project"]["dependencies"]:
        if re.match(r"^mcp\b", requirement):
            return requirement
    msg = "pyproject declares no MCP SDK dependency"
    raise AssertionError(msg)


def test_project_declares_the_mcp_sdk() -> None:
    """A server that claims MCP compliance has to install an SDK to be compliant with."""
    assert _declared_mcp_requirement()


def test_mcp_sdk_major_is_bounded() -> None:
    """An open upper bound lets a major bump change the wire contract on a reinstall."""
    assert "<" in _declared_mcp_requirement()


def test_mcp_sdk_range_matches_the_api_overview() -> None:
    """PROTO-001: the chapter and pyproject state one range, checked rather than remembered."""
    chapter = API_OVERVIEW_PATH.read_text(encoding="utf-8")
    stated = _MCP_REQUIREMENT.findall(chapter)
    assert stated, f"no `mcp...` requirement span found in {API_OVERVIEW_PATH}"
    declared = _declared_mcp_requirement().replace(" ", "")
    assert [span.replace(" ", "") for span in stated] == [declared] * len(stated)
