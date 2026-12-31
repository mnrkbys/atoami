# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the tool descriptions are the catalog's own Japanese strings
"""The notes the tool descriptions carry for the readers who misread them in blind runs (docs/mcp/07-tool-catalog.md, 06-evidence-access.md)."""

from __future__ import annotations

import json
import re

import pytest

from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result
from atoami.mcp.adhoc_catalog import ANALYSIS, CATALOG, DERIVATION, AdhocTool, declaration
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


def _analysis(name: str) -> AdhocTool:
    tool = declaration(ANALYSIS, name)
    assert tool is not None
    return tool


def _derivation(name: str) -> AdhocTool:
    tool = declaration(DERIVATION, name)
    assert tool is not None
    return tool


def test_the_vadregexscan_texts_explain_utf16_and_zero_hits() -> None:
    """TDN-002: a pattern is a byte regex; UTF-16LE needs ``\\x00`` or ``VadYaraScan`` with ``wide``; zero hits are not absence."""
    tool = _analysis("windows.vadregexscan.VadRegExScan")
    for token in ("\\x00", "VadYaraScan", "wide", "ASCII", "\\xNN"):
        assert token in tool.usage
    assert "存在しないことの証明ではない" in str(tool.result_notes) or "無かったことだけを表す" in str(tool.result_notes)


def test_the_vad_notes_say_what_a_match_value_holds_and_when_not_to_rely_on_it() -> None:
    """TDN-008 and TDN-013: each of the two tools' notes are complete on their own."""
    regex = str(_analysis("windows.vadregexscan.VadRegExScan").result_notes)
    assert "16進" in regex
    assert "128バイト" in regex
    assert "根拠にせず" in regex
    assert "windows.vadinfo.VadInfo" in regex
    yara = str(_analysis("windows.vadyarascan.VadYaraScan").result_notes)
    assert "16進" in yara
    assert "根拠にせず" in yara
    assert "memprocfs.yara" in yara
    assert "1 GiB" in yara
    assert "0で埋め" in yara
    imports = _analysis("yara_x.pe_imports")
    assert "`image`" in str(imports.result_notes)
    assert "根拠にならない" in str(imports.result_notes)
    assert "windows.pedump.PEDump" in imports.usage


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


def test_the_pedump_usage_shows_pid_as_an_array_for_one_process() -> None:
    """TDN-005: ``pid`` stays an array; the usage shows ``{"pid": [4]}``."""
    assert '{"pid": [4]}' in _derivation("windows.pedump.PEDump").usage


@pytest.mark.parametrize("tool", ["windows.vadinfo.VadInfo", "memprocfs.vad_dump"])
def test_the_region_dump_usage_says_pid_is_one_integer(tool: str) -> None:
    """TDN-007: not an array, one request per region."""
    usage = _derivation(tool).usage
    assert "整数1つ" in usage
    assert "1回依頼" in usage


def test_the_vadyarascan_usage_has_no_max_size() -> None:
    """TDN-006: no literal ``\\n`` (a raw string once left one) and no ``max_size``."""
    usage = _analysis("windows.vadyarascan.VadYaraScan").usage
    assert "\\n" not in usage
    assert "max_size" not in usage


def test_every_declaration_has_a_usage_and_its_texts_are_short() -> None:
    """TDN-010: one tool's texts fit one response."""
    for tool in CATALOG:
        assert tool.usage
        assert len(tool.usage) + len(tool.result_notes or "") <= 4000, tool.name


def test_no_tool_description_or_input_schema_is_large_enough_for_a_client_to_cut_it() -> None:
    """TDN-009: Claude Code cuts a tool description after 4,096 characters; Codex drops every description of a schema over 5,000 bytes."""
    descriptions = {spec.name: len(spec.description.encode("utf-16-le")) // 2 for spec in TOOLS}
    assert not {name: length for name, length in descriptions.items() if length > 4096}
    schemas = {
        spec.name: len(
            json.dumps(
                {"type": "object", "properties": spec.properties, "required": list(spec.required)}, ensure_ascii=False, separators=(",", ":")
            ).encode()
        )
        for spec in TOOLS
    }
    assert "query_records" in schemas
    assert not {name: size for name, size in schemas.items() if size > 5000}


def test_a_usage_read_alone_names_its_keys_choices_and_what_the_asterisk_means() -> None:
    """TDN-014: no usage sends the reader to another tool's text."""
    owner = _analysis("memprocfs.string_owner").usage
    for token in ("{file, file_offset}", "10000", "path を file に", "`*` の付く引数は必須"):
        assert token in owner
    extract = _derivation("sevenzip.extract").usage
    assert "cp932" in extract
    assert "iso-8859-1" in extract
    for tool in CATALOG:
        assert not re.search(r"と同じ(形|）|サーバ|（)", tool.usage), tool.name
        assert ("`*` の付く引数は必須" in tool.usage) is ("*（" in tool.usage)
