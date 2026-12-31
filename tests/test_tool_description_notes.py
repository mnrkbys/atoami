# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the tool descriptions are the catalog's own Japanese strings
"""The notes the tool descriptions carry for the readers who misread them in blind runs (docs/mcp/07-tool-catalog.md, 06-evidence-access.md)."""

from __future__ import annotations

import pytest

from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result
from atoami.mcp.case_status import GET_CASE_STATUS_TOOL
from atoami.mcp.query_records import QUERY_RECORDS_TOOL
from atoami.mcp.server import TOOLS

AND_NOTE = "複数の演算子を書くとAND結合"


def test_get_case_status_says_how_to_read_the_status_against_the_task_states() -> None:
    """TDN-001: ``failed`` is the heaviest outcome of any task and does not make the case's data unusable."""
    description = GET_CASE_STATUS_TOOL.description
    assert "最も重い結末" in description
    assert "1つのタスクの失敗でも付き" in description
    assert "`status_counts`" in description


def test_the_memory_plugin_arguments_explain_utf16_and_zero_hits_for_vadregexscan() -> None:
    """TDN-002: a pattern is a byte regex; UTF-16LE needs ``\\x00`` or ``VadYaraScan`` with ``wide``; zero hits are not absence."""
    note = adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["args"]["description"]
    line = next(entry for entry in note.split("\n") if entry.startswith("- windows.vadregexscan.VadRegExScan"))
    assert "\\x00" in line
    assert "VadYaraScan" in line
    assert "wide" in line
    assert "ASCII" in line
    assert "\\xNN" in line
    assert "1 GiB" in line
    assert "証明ではない" in line


def test_the_memory_plugin_arguments_say_what_a_match_value_holds_and_when_not_to_rely_on_it() -> None:
    """TDN-008: values are hexadecimal, VadRegExScan's come from a 128-byte reread, and a value unlike the search term is no evidence."""
    note = adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["args"]["description"]
    lines = {entry.split(":")[0]: entry for entry in note.split("\n") if entry.startswith("- windows.vad")}
    regex = lines["- windows.vadregexscan.VadRegExScan"]
    assert "16進" in regex
    assert "128バイト" in regex
    assert "maxsize" not in regex
    yara = lines["- windows.vadyarascan.VadYaraScan"]
    assert "16進" in yara
    assert "根拠にせず" in yara


def test_start_adhoc_derivation_shows_the_input_ref_shapes_start_adhoc_analysis_shows() -> None:
    """TDN-003: both ``input_ref`` arguments carry the one shared text of the ``record`` / ``adhoc`` / ``registry`` shapes."""
    for spec in (adhoc_derivation.START_ADHOC_DERIVATION_TOOL, adhoc_memory.START_MEMORY_PLUGIN_TOOL):
        assert adhoc_memory.INPUT_REF_SHAPES in spec.properties["input_ref"]["description"]
    for shape in ('{"record":', '{"adhoc":', '{"registry":'):
        assert shape in adhoc_memory.INPUT_REF_SHAPES


def test_the_where_descriptions_say_that_operators_on_one_column_are_anded() -> None:
    """TDN-004: ``query_records`` and ``get_adhoc_result`` both say it, with the range example."""
    for properties in (QUERY_RECORDS_TOOL.properties, adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.properties):
        description = properties["where"]["description"]
        assert AND_NOTE in description
        assert '"gte"' in description
        assert '"lt"' in description


def test_the_pedump_arguments_show_pid_as_an_array_for_one_process() -> None:
    """TDN-005: ``pid`` stays an array; the description shows ``{"pid": [4]}``."""
    note = adhoc_derivation.START_ADHOC_DERIVATION_TOOL.properties["args"]["description"]
    line = next(entry for entry in note.split("\n") if entry.startswith("- windows.pedump.PEDump"))
    assert '{"pid": [4]}' in line


@pytest.mark.parametrize("tool", ["windows.vadinfo.VadInfo", "memprocfs.vad_dump"])
def test_the_region_dump_arguments_say_pid_is_one_integer(tool: str) -> None:
    """TDN-007: not an array, one request per region."""
    note = adhoc_derivation.START_ADHOC_DERIVATION_TOOL.properties["args"]["description"]
    line = next(entry for entry in note.split("\n") if entry.startswith(f"- {tool}:"))
    assert "整数1つ" in line
    assert "1回依頼" in line


def test_each_plugin_of_the_arguments_note_starts_its_own_line_and_vadyarascan_has_no_max_size() -> None:
    """TDN-006: the VadYaraScan entry ends with a real line break (a raw string once left a literal ``\\n``) and names no ``max_size``."""
    note = adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["args"]["description"]
    lines = note.split("\n")
    yara = next(entry for entry in lines if entry.startswith("- windows.vadyarascan.VadYaraScan"))
    assert "\\n" not in note
    assert any(entry.startswith("- windows.mftscan.ADS") for entry in lines)
    assert "max_size" not in yara.split("ヒット0件")[0]


def test_no_tool_description_is_long_enough_for_a_client_to_cut_it() -> None:
    """TDN-009: Claude Code cuts a tool description after 4,096 characters; the arguments' descriptions are not cut."""
    lengths = {spec.name: len(spec.description.encode("utf-16-le")) // 2 for spec in TOOLS}
    too_long = {name: length for name, length in lengths.items() if length > 3600}
    assert not too_long
