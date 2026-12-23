# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``address`` type class of ``where`` (ADR-0173, BRF-010, CQP-017): a ``Hex`` column takes any spelling of a number.

Stores are written the way the runner writes them: ``0x`` and 16 lowercase digits.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from atoami.mcp.hex_values import format_address, parse_address, parse_hex_integer
from atoami.mcp.query_profile import FILTERABLE_OPERATORS, TYPE_ADDRESS, query_profile
from atoami.runners.schema import HEX_COLUMNS
from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_store

CAPABILITY = "vol_windows_malware_malfind"
PROFILE_DOC = (Path(__file__).resolve().parents[1] / "docs" / "mcp" / "08-capability-query-profile.md").read_text(encoding="utf-8")

# Three regions; the second holds ADDRESS.
ADDRESS = 0x1C69D8D1070
REGIONS = [(0x1C69D8C0000, 0x1C69D8CFFFF), (0x1C69D8D0000, 0x1C69D8DFFFF), (0x1C69D8E0000, 0x1C69D8EFFFF)]


@pytest.fixture
def context(tmp_path: Path):
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("MEM01", artifacts=(("mem-001", "memory_dir"),))])
    rows = [
        {
            "source_plugin": "windows.malware.malfind.Malfind",
            "row_index": index,
            "pid": 100 + index,
            "start_vpn": format_address(start),
            "end_vpn": format_address(end),
        }
        for index, (start, end) in enumerate(REGIONS)
    ]
    write_store(case_dir, "MEM01", "mem-001", CAPABILITY, rows, source="atoami.runners.memory.volatility.VolatilityRunner")
    return make_context(cases)


def _pids(context, where: dict[str, Any]) -> list[int]:
    body = ok(context, "query_records", {"case_id": "IR-1", "capability": CAPABILITY, "where": where, "fields": ["pid"]})
    return sorted(item["pid"] for item in body["items"])


def test_the_hex_columns_are_the_address_class() -> None:
    profile = query_profile(CAPABILITY)
    assert {name for name, type_class in profile.field_types.items() if type_class == TYPE_ADDRESS} == set(HEX_COLUMNS[CAPABILITY])
    assert profile.filterable["start_vpn"] == FILTERABLE_OPERATORS[TYPE_ADDRESS]
    assert "start_vpn" not in profile.summarizable_fields


def test_every_spelling_of_one_address_matches_the_same_row(context) -> None:
    start = REGIONS[1][0]
    for spelling in (hex(start), f"0X{start:X}", format_address(start), start):
        assert _pids(context, {"start_vpn": {"eq": spelling}}) == [101], spelling
    assert _pids(context, {"start_vpn": {"in": [hex(start), REGIONS[2][0]]}}) == [101, 102]
    assert _pids(context, {"start_vpn": {"not_in": [hex(start)]}}) == [100, 102]


def test_the_region_holding_an_address_is_found_by_a_range(context) -> None:
    for spelling in (ADDRESS, hex(ADDRESS), format_address(ADDRESS)):
        assert _pids(context, {"start_vpn": {"lte": spelling}, "end_vpn": {"gte": spelling}}) == [101]
    assert _pids(context, {"start_vpn": {"gt": hex(REGIONS[0][0])}}) == [101, 102]


@pytest.mark.parametrize("operator", ["prefix", "not_prefix", "contains", "not_contains"])
def test_text_operators_are_refused_on_an_address(context, operator: str) -> None:
    body = error(context, "query_records", {"case_id": "IR-1", "capability": CAPABILITY, "where": {"start_vpn": {operator: "0x0000"}}})
    assert body["error_code"] == "E_QUERY_FILTER_UNSUPPORTED"
    assert body["details"]["supported_operators"] == list(FILTERABLE_OPERATORS[TYPE_ADDRESS])


@pytest.mark.parametrize("value", ["10", "1c69", "0x", "0xZZ", "0x" + "1" * 17, -1, 2**64, 1.5, True, None])
def test_a_value_that_is_not_an_address_is_invalid(context, value: object) -> None:
    body = error(context, "query_records", {"case_id": "IR-1", "capability": CAPABILITY, "where": {"start_vpn": {"eq": value}}})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"


def test_the_shared_reading_of_a_hex_number() -> None:
    assert parse_hex_integer("0x1c69d8d1070") == parse_hex_integer("0X1C69D8D1070") == ADDRESS
    assert parse_hex_integer("0x" + "f" * 16) == 2**64 - 1
    assert all(parse_hex_integer(text) is None for text in ("1c69", "0x", "-0x1", "0x" + "f" * 17, " 0x1", "0x1 ", "10"))
    assert parse_address(2**64 - 1) == 2**64 - 1
    assert parse_address(bool(1)) is None
    assert format_address(0x1C69D8D0000) == "0x000001c69d8d0000"


def test_the_chapters_operator_table_is_the_packaged_one() -> None:
    """CQP-017: the table under ``### `filterable``` in chapter 08 is ``FILTERABLE_OPERATORS``."""
    section = PROFILE_DOC.split("### `filterable`", 1)[1].split("\n### ", 1)[0]
    rows = re.findall(r"^\| `(\w+)`\s*\| (.+?)\s*\|$", section, re.MULTILINE)
    chapter = {name: tuple(re.findall(r"`(\w+)`", cell)) for name, cell in rows}  # the ``json`` row says なし: no operator
    assert chapter == dict(FILTERABLE_OPERATORS)
