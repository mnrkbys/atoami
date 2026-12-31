# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The notes of an ad-hoc tool reach the calls that need them (docs/mcp/07-tool-catalog.md, ADR-0312)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from atoami.mcp import adhoc_memory
from atoami.mcp.adhoc_catalog import ANALYSIS, declaration
from atoami.mcp.errors import ToolFailure

if TYPE_CHECKING:
    from atoami.mcp.adhoc_catalog import AdhocTool

NAME = "windows.vadyarascan.VadYaraScan"


def _tool() -> AdhocTool:
    tool = declaration(ANALYSIS, NAME)
    assert tool is not None
    return tool


def _refusal(field: str) -> ToolFailure:
    return ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message="refused", details={"field": field})


@pytest.mark.parametrize("field", ["args", "yara_string"])
def test_a_refusal_of_the_args_carries_the_usage(field: str) -> None:
    """TDN-011."""
    error = adhoc_memory._with_usage(_refusal(field), ANALYSIS, NAME).error_object  # noqa: SLF001
    assert error.details == {"field": field, "usage": _tool().usage}
    assert error.message.startswith("refused; list_adhoc_tools with tool=")


@pytest.mark.parametrize("field", ["path", "basis", "artifact_id", "input_ref", "input_ref.registry.path"])
def test_a_refusal_of_another_field_stays_as_it_was(field: str) -> None:
    """TDN-011."""
    failure = _refusal(field)
    assert adhoc_memory._with_usage(failure, ANALYSIS, NAME) is failure  # noqa: SLF001
