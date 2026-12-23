# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""AJC-001 and AJC-003: the ad-hoc tool catalog and the removal of the old tool names (docs/design/14-quality-and-ops.md 14.50)."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from atoami.core.adhoc_jobs import adhoc_dir
from atoami.core.operation_log import operation_log_path
from atoami.mcp.adhoc_catalog import ANALYSIS, CATALOG, DERIVATION, tool_names
from atoami.mcp.server import TOOLS
from atoami.vocabulary import Capability
from tests.mcp_harness import with_client
from tests.test_mcp_adhoc_memory import _arguments, _memory_case

if TYPE_CHECKING:
    from pathlib import Path

MEMMAP = "windows.memmap.Memmap"


def test_every_declaration_is_unique_by_kind_and_name_and_never_a_capability() -> None:
    """AJC-001: a (kind, name) pair is declared once and no tool name is a ``Capability`` value."""
    assert [count for count in Counter((declaration.kind, declaration.name) for declaration in CATALOG).values() if count > 1] == []
    capabilities = {capability.value for capability in Capability}
    assert {declaration.name for declaration in CATALOG}.isdisjoint(capabilities)


def test_each_start_tool_enumerates_only_its_own_kind() -> None:
    """AJC-001: Memmap, declared for both kinds, appears in both enumerations; a one-kind tool in one."""
    by_name = {tool.name: tool for tool in TOOLS}
    analysis = by_name["start_adhoc_analysis"].properties["tool"]["enum"]
    derivation = by_name["start_adhoc_derivation"].properties["tool"]["enum"]
    assert analysis == tool_names(ANALYSIS)
    assert derivation == tool_names(DERIVATION)
    assert MEMMAP in analysis
    assert MEMMAP in derivation
    assert "windows.mftscan.MFTScan" in analysis
    assert "windows.mftscan.MFTScan" not in derivation
    assert "windows.pedump.PEDump" in derivation
    assert "windows.pedump.PEDump" not in analysis


@pytest.mark.parametrize("old_name", ["start_memory_plugin", "get_memory_plugin_result", "start_memory_dump"])
def test_the_old_tool_names_are_gone(old_name: str) -> None:
    """AJC-003: no alias is kept."""
    assert old_name not in {tool.name for tool in TOOLS}


@pytest.mark.parametrize(
    ("tool", "other_kind_name"),
    [
        ("start_adhoc_analysis", "windows.pedump.PEDump"),
        ("start_adhoc_analysis", "windows.vadinfo.VadInfo"),
        ("start_adhoc_derivation", "windows.mftscan.MFTScan"),
        ("start_adhoc_derivation", "pe_headers.PEHeaders"),
    ],
)
def test_a_tool_of_the_other_job_kind_is_refused_by_the_input_schema_over_mcp(tmp_path: Path, tool: str, other_kind_name: str) -> None:
    """AJC-002 (MCP path): the schema's enumeration is the kind's own, so the call fails as a protocol error and accepts nothing."""
    context, case_dir = _memory_case(tmp_path)

    async def scenario(client: object) -> MCPError:
        with pytest.raises(MCPError) as caught:
            await client.call_tool(tool, _arguments(tool=other_kind_name, args={}))  # type: ignore[attr-defined]
        return caught.value

    refused = with_client(context, scenario)

    assert refused.code == types.INVALID_PARAMS
    assert not operation_log_path(case_dir).exists()
    assert not adhoc_dir(case_dir).exists() or not any(adhoc_dir(case_dir).glob("*/"))
