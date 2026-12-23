# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Column and value conversion of the memory capabilities (docs/design/14-quality-and-ops.md 14.14 VOL-003 to VOL-006).

The conversion looks at declared types only, so these tests build a small catalog of their own instead of reading the
shipped one; the shipped catalog is checked in test_volatility_catalog.py.
"""

from __future__ import annotations

from typing import Any

import pytest

from atoami.runners.memory.catalog.model import (
    DeclaredColumn,
    MemoryCapability,
    build_catalog,
    snake_case,
)
from atoami.runners.memory.convert import check_header, convert_rows

FORMAT_HINTS = "volatility3.framework.renderers.format_hints"
RENDERERS = "volatility3.framework.renderers"

PLUGIN = "windows.example.Example"

PROVENANCE = {"_source": "runner", "_artifact_id": "A-1", "_host_id": "H-1"}


def _declared(*columns: tuple[str, str]) -> tuple[DeclaredColumn, ...]:
    return tuple(DeclaredColumn(name=name, type=type_name) for name, type_name in columns)


def _capability(declared: tuple[DeclaredColumn, ...], *, plugins: tuple[str, ...] = (PLUGIN,), **entry: object) -> MemoryCapability:
    entries = [{"os": "windows", "plugins": list(plugins), "coverage": "full", "name": "vol_windows_example", **entry}]
    catalog = build_catalog(entries, "0", dict.fromkeys(plugins, declared))
    return catalog.capabilities[0]


def _convert(
    declared: tuple[DeclaredColumn, ...],
    rows: list[list[Any]],
    *,
    depths: list[int] | None = None,
    plugin: str = PLUGIN,
) -> list[dict[str, Any]]:
    capability = _capability(declared)
    header = {"columns": [{"name": column.name, "type": column.type} for column in declared]}
    lines = [header, *({"depth": (depths[i] if depths else 1), "values": row} for i, row in enumerate(rows))]
    return list(convert_rows(plugin=plugin, lines=lines, capability=capability, declared=declared, provenance=PROVENANCE))


# --- VOL-003 ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("PID", "pid"),
        ("ImageFileName", "image_file_name"),
        ("Offset(V)", "offset_v"),
        ("Binary (Registry)", "binary_registry"),
        ("Start VPN", "start_vpn"),
        ("HandleValue", "handle_value"),
        ("Wow64", "wow64"),
        ("SessionId", "session_id"),
        ("PPID", "ppid"),
        ("CreateTime", "create_time"),
    ],
)
def test_column_names_become_snake_case(column: str, expected: str) -> None:
    assert snake_case(column) == expected


@pytest.mark.parametrize(
    ("column", "expected"),
    [("Action", "vol_action"), ("ID", "vol_id"), ("Details", "vol_details"), ("Row Index", "vol_row_index"), ("Source Plugin", "vol_source_plugin")],
)
def test_a_column_named_like_a_common_column_gets_the_vol_prefix(column: str, expected: str) -> None:
    capability = _capability(_declared((column, "builtins.str"), ("Other", "builtins.str")))

    assert [c.name for c in capability.columns] == [expected, "other"]
    [record] = _convert(_declared((column, "builtins.str")), [["x"]])
    assert record[expected] == "x"
    assert record["action"] is None
    assert record["details"] == {}


def test_the_unix_ms_companion_of_a_prefixed_datetime_is_made_from_the_prefixed_name() -> None:
    declared = _declared(("Action", "datetime.datetime"))

    [column] = _capability(declared).columns
    [record] = _convert(declared, [["2026-08-19T01:39:20+00:00"]])

    assert (column.name, column.unix_ms_name) == ("vol_action", "vol_action_unix_ms")
    assert record["vol_action"] == "2026-08-19T01:39:20.000000Z"
    assert record["vol_action_unix_ms"] == 1787103560000


def test_a_prefixed_name_that_collides_with_another_column_is_refused() -> None:
    from atoami.runners.memory.catalog.model import CatalogError  # noqa: PLC0415

    with pytest.raises(CatalogError, match="another column already has"):
        _capability(_declared(("Action", "builtins.str"), ("Vol Action", "builtins.str")))


def test_the_file_output_column_is_the_only_one_left_out() -> None:
    declared = _declared(("PID", "builtins.int"), ("File output", "builtins.str"), ("Constant", "builtins.str"))

    capability = _capability(declared)

    assert [column.name for column in capability.columns] == ["pid", "constant"]


# --- VOL-004 ---------------------------------------------------------------------------------------------------------


def test_each_declared_type_converts_by_the_rule_of_its_type() -> None:
    declared = _declared(
        ("Int", "builtins.int"),
        ("Address", f"{FORMAT_HINTS}.Hex"),
        ("Mask", f"{FORMAT_HINTS}.Bin"),
        ("Flag", "builtins.bool"),
        ("Ratio", "builtins.float"),
        ("Text", "builtins.str"),
        ("When", "datetime.datetime"),
        ("Raw", "builtins.bytes"),
        ("Hexed", f"{FORMAT_HINTS}.HexBytes"),
        ("Layer", f"{RENDERERS}.LayerData"),
        ("Code", f"{RENDERERS}.Disassembly"),
        ("Multi", f"{FORMAT_HINTS}.MultiTypeData"),
    )
    capability = _capability(declared)

    assert {column.name: column.sql_type for column in capability.columns} == {
        "int": "INTEGER",
        "address": "TEXT",
        "mask": "TEXT",
        "flag": "INTEGER",
        "ratio": "REAL",
        "text": "TEXT",
        "when": "TEXT",
        "raw": "TEXT",
        "hexed": "TEXT",
        "layer": "TEXT",
        "code": "TEXT",
        "multi": "TEXT",
    }
    unix_ms_columns = [column.unix_ms_name for column in capability.columns if column.unix_ms_name]
    assert unix_ms_columns == ["when_unix_ms"]

    [record] = _convert(
        declared,
        [[7, 169917373022272, 5, True, 0.5, "N/A", "2026-08-19T01:39:20+00:00", "ab", "cd", "ef", "nop", "text"]],
    )

    assert record["int"] == 7
    assert record["address"] == "0x00009a89f8a90040"
    assert record["flag"] == 1
    assert record["ratio"] == 0.5
    # A string the plugin chose to print is kept as it is.
    assert record["text"] == "N/A"
    assert (record["raw"], record["hexed"], record["layer"], record["code"], record["multi"]) == ("ab", "cd", "ef", "nop", "text")


@pytest.mark.parametrize(
    ("value", "stored"),
    [
        (0, "0x0000000000000000"),
        (0x1000, "0x0000000000001000"),
        (2**63 - 1, "0x7fffffffffffffff"),
        (2**63, "0x8000000000000000"),
        (0xFFFFD0012345A000, "0xffffd0012345a000"),
        (2**64 - 1, "0xffffffffffffffff"),
    ],
)
def test_a_hex_value_is_stored_as_16_lowercase_digits_so_that_text_order_is_numeric_order(value: int, stored: str) -> None:
    """An unsigned 64-bit address does not fit SQLite's signed INTEGER, so Hex and Bin columns are text."""
    [record] = _convert(_declared(("Address", f"{FORMAT_HINTS}.Hex"), ("Mask", f"{FORMAT_HINTS}.Bin")), [[value, value]])

    assert record["address"] == record["mask"] == stored
    assert int(stored, 16) == value


def test_hex_text_sorts_like_the_numbers() -> None:
    values = [0, 15, 16, 4096, 2**32, 2**63 - 1, 2**63, 0xFFFFD0012345A000, 2**64 - 1]
    records = _convert(_declared(("Address", f"{FORMAT_HINTS}.Hex")), [[v] for v in values])

    texts = [record["address"] for record in records]
    assert texts == sorted(texts)
    assert [int(t, 16) for t in sorted(texts, reverse=True)] == sorted(values, reverse=True)


@pytest.mark.parametrize("value", [2**64, -1])
def test_a_hex_value_outside_the_unsigned_64_bits_fails_the_plugin(value: int) -> None:
    with pytest.raises(ValueError, match=r"E_PARSE_FAILED: .*'Address'"):
        _convert(_declared(("Address", f"{FORMAT_HINTS}.Hex")), [[value]])


@pytest.mark.parametrize(("value", "fits"), [(2**63 - 1, True), (-(2**63), True), (0, True), (2**63, False), (-(2**63) - 1, False), (2**64, False)])
def test_a_plain_integer_must_fit_in_a_signed_64_bit_integer(value: int, fits: bool) -> None:
    declared = _declared(("Count", "builtins.int"))
    if fits:
        [record] = _convert(declared, [[value]])
        assert record["count"] == value
    else:
        with pytest.raises(ValueError, match=r"E_PARSE_FAILED: .*'Count'"):
            _convert(declared, [[value]])


@pytest.mark.parametrize(
    ("value", "iso", "unix_ms"),
    [
        ("2026-08-19T01:39:20+00:00", "2026-08-19T01:39:20.000000Z", 1787103560000),
        ("2026-08-19T01:39:20.250000+00:00", "2026-08-19T01:39:20.250000Z", 1787103560250),
        ("2026-08-19T10:39:20+09:00", "2026-08-19T01:39:20.000000Z", 1787103560000),
    ],
)
def test_a_datetime_becomes_utc_with_a_unix_ms_companion(value: str, iso: str, unix_ms: int) -> None:
    [record] = _convert(_declared(("When", "datetime.datetime")), [[value]])

    assert record["when"] == iso
    assert record["when_unix_ms"] == unix_ms


def test_a_datetime_without_a_time_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="E_PARSE_DATETIME_TZ_UNKNOWN"):
        _convert(_declared(("When", "datetime.datetime")), [["2026-08-19T01:39:20"]])


def test_a_value_that_does_not_fit_its_declared_type_is_refused() -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        _convert(_declared(("Count", "builtins.int")), [["many"]])
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        _convert(_declared(("Flag", "builtins.bool")), [[1]])


# --- VOL-005 ---------------------------------------------------------------------------------------------------------


def test_each_kind_of_absent_value_is_null_and_recorded_in_details() -> None:
    declared = _declared(
        ("Handles", "builtins.int"),
        ("SessionId", "builtins.int"),
        ("Name", "builtins.str"),
        ("Owner", "builtins.str"),
        ("ExitTime", "datetime.datetime"),
        ("Module", "builtins.str"),
    )

    [record] = _convert(
        declared,
        [
            [
                {"absent": "UnreadableValue"},
                {"absent": "NotApplicableValue"},
                {"absent": "UnparsableValue"},
                {"absent": "NotAvailableValue"},
                {"absent": "NotApplicableValue"},
                {"absent": "BaseAbsentValue"},
            ],
        ],
    )

    assert (record["handles"], record["session_id"], record["name"], record["owner"], record["exit_time"], record["module"]) == (None,) * 6
    # The unix_ms companion is null as well but is not listed: the column it derives from is.
    assert record["exit_time_unix_ms"] is None
    assert record["details"] == {
        "absent": {
            "handles": "Unreadable",
            "session_id": "NotApplicable",
            "name": "Unparsable",
            "owner": "NotAvailable",
            "exit_time": "NotApplicable",
            "module": "BaseAbsent",
        },
    }


def test_a_row_with_no_absent_value_has_empty_details() -> None:
    [record] = _convert(_declared(("PID", "builtins.int")), [[4]])

    assert record["details"] == {}


def test_a_plain_null_is_not_an_absent_value() -> None:
    [record] = _convert(_declared(("Name", "builtins.str")), [[None]])

    assert record["name"] is None
    assert record["details"] == {}


def test_an_unknown_marker_is_refused() -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        _convert(_declared(("Name", "builtins.str")), [[{"absent": "Mystery"}]])


# --- VOL-006 ---------------------------------------------------------------------------------------------------------


def test_a_flat_output_numbers_its_rows_from_zero() -> None:
    records = _convert(_declared(("PID", "builtins.int")), [[4], [8], [12]])

    assert [(r["row_index"], r["tree_depth"], r["parent_row_index"]) for r in records] == [(0, 0, None), (1, 0, None), (2, 0, None)]
    assert {record["source_plugin"] for record in records} == {PLUGIN}
    assert {record["action"] for record in records} == {None}
    assert records[0]["_source"] == "runner"


def test_a_tree_gets_its_depth_and_the_nearest_shallower_row_as_parent() -> None:
    depths = [1, 2, 3, 3, 2, 1, 2, 3, 4, 5, 1]
    records = _convert(_declared(("PID", "builtins.int")), [[i] for i in range(len(depths))], depths=depths)

    assert [r["tree_depth"] for r in records] == [d - 1 for d in depths]
    #            row: 0     1  2  3  4  5     6  7  8  9  10
    assert [r["parent_row_index"] for r in records] == [None, 0, 1, 1, 0, None, 5, 6, 7, 8, None]


def test_the_depth_can_return_by_more_than_one_level() -> None:
    depths = [1, 2, 3, 4, 2]
    records = _convert(_declared(("PID", "builtins.int")), [[i] for i in range(len(depths))], depths=depths)

    assert records[4]["parent_row_index"] == 0


def test_a_row_that_skips_a_level_is_refused() -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        _convert(_declared(("PID", "builtins.int")), [[0], [1]], depths=[1, 3])


def test_a_capability_of_two_plugins_lists_them_in_the_catalog_order() -> None:
    declared = _declared(("PID", "builtins.int"))
    second = "windows.example.Other"
    capability = _capability(declared, plugins=(PLUGIN, second))
    header = {"columns": [{"name": "PID", "type": "builtins.int"}]}

    rows = [
        record
        for plugin in capability.plugins
        for record in convert_rows(
            plugin=plugin,
            lines=[header, {"depth": 1, "values": [1]}, {"depth": 1, "values": [2]}],
            capability=capability,
            declared=declared,
            provenance=PROVENANCE,
        )
    ]

    assert [(r["source_plugin"], r["row_index"]) for r in rows] == [(PLUGIN, 0), (PLUGIN, 1), (second, 0), (second, 1)]


# --- VOL-008 (the header check) -------------------------------------------------------------------------------------


EXPECTED = _declared(("PID", "builtins.int"), ("Name", "builtins.str"))


def _header(*columns: tuple[str, str]) -> dict[str, Any]:
    return {"columns": [{"name": name, "type": type_name} for name, type_name in columns]}


def test_a_matching_header_passes() -> None:
    check_header(PLUGIN, _header(("PID", "builtins.int"), ("Name", "builtins.str")), EXPECTED)


@pytest.mark.parametrize(
    "header",
    [
        pytest.param(_header(("Pid", "builtins.int"), ("Name", "builtins.str")), id="renamed"),
        pytest.param(_header(("PID", "builtins.str"), ("Name", "builtins.str")), id="retyped"),
        pytest.param(_header(("PID", "builtins.int"), ("Name", "builtins.str"), ("Extra", "builtins.int")), id="added"),
        pytest.param(_header(("PID", "builtins.int")), id="removed"),
        pytest.param(_header(("Name", "builtins.str"), ("PID", "builtins.int")), id="reordered"),
        pytest.param(None, id="no-header"),
        pytest.param({"depth": 1, "values": [4, "System"]}, id="a-row-instead-of-a-header"),
    ],
)
def test_a_header_that_differs_from_the_catalog_is_refused(header: object) -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        check_header(PLUGIN, header, EXPECTED)


def test_nothing_is_produced_when_the_header_differs() -> None:
    capability = _capability(EXPECTED)
    lines = [_header(("PID", "builtins.int")), {"depth": 1, "values": [4]}]

    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        next(convert_rows(plugin=PLUGIN, lines=lines, capability=capability, declared=EXPECTED, provenance=PROVENANCE))


def test_a_header_with_no_rows_converts_to_nothing() -> None:
    capability = _capability(EXPECTED)

    rows = list(
        convert_rows(
            plugin=PLUGIN,
            lines=[_header(("PID", "builtins.int"), ("Name", "builtins.str"))],
            capability=capability,
            declared=EXPECTED,
            provenance=PROVENANCE,
        ),
    )

    assert rows == []
