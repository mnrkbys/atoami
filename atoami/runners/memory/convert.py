# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Turning a plugin's ``typedjsonl`` output into normalized records (docs/design/10-normalized-schema.md 10.1).

The conversion looks at a column's declared type and nothing else: it never knows which plugin it is reading.
The one value it rejects is a date before 1601, which no FILETIME can hold (ADR-0275). The output is read one line at a time and the only state kept is the stack of
parent rows, one entry per level of the tree.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from atoami.runners.common import _utc_timestamp_and_unix_ms
from atoami.runners.memory.catalog.model import ABSENT_KINDS, EXCLUDED_COLUMN, Column, DeclaredColumn

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from atoami.runners.memory.catalog.model import MemoryCapability

E_SCHEMA_MISMATCH = "E_TOOL_OUTPUT_SCHEMA_MISMATCH"

#: SQLite stores an INTEGER as a signed 64-bit number. A plain integer column therefore has to fit in it, and an
#: address or other ``Hex`` value, which Volatility reports as an unsigned 64-bit number (``0xffffd0012345a000``), is
#: stored as text instead: ``0x`` and 16 lowercase hex digits, whose string order is the unsigned numeric order.
_INT64_LIMIT = 1 << 63
_UINT64_LIMIT = 1 << 64

#: FILETIME counts from 1601-01-01 UTC and is unsigned, so an earlier instant is some other value read as a time
#: (ADR-0275). Compared with the normalized UTC text, whose four-digit year orders as text.
_FIRST_FILETIME_DATE = "1601"

#: A time zone designator at the end of an ISO 8601 date-time: ``Z`` or ``+09:00`` / ``-0500``.
_TIME_ZONE_SUFFIX = re.compile(r"(Z|[+-]\d{2}(:?\d{2})?)$")


def _mismatch(plugin: str, detail: str) -> ValueError:
    return ValueError(f"{E_SCHEMA_MISMATCH}: {plugin}: {detail}")


def check_header(plugin: str, header: object, expected: tuple[DeclaredColumn, ...]) -> None:
    """Fail unless the first output line declares exactly the columns the catalog recorded (name, type, order)."""
    if not isinstance(header, dict) or not isinstance(header.get("columns"), list):
        msg = "the output has no column declaration on its first line"
        raise _mismatch(plugin, msg)
    try:
        actual = tuple(DeclaredColumn(name=column["name"], type=column["type"]) for column in header["columns"])
    except (KeyError, TypeError):
        msg = "the column declaration is malformed"
        raise _mismatch(plugin, msg) from None
    if actual != expected:
        added = [column.name for column in actual if column not in expected]
        removed = [column.name for column in expected if column not in actual]
        msg = (
            f"the columns differ from the plugin catalog (added or changed: {added or 'none'}; missing or changed: {removed or 'none'}"
            f"{'; same columns in another order' if not added and not removed else ''}); regenerate the catalog"
        )
        raise _mismatch(plugin, msg)


def _utc_instant(value: str) -> tuple[str, int]:
    """A date-time with a time zone as UTC ISO 8601 text and epoch milliseconds; one without a zone is refused (10.1 "型")."""
    if not _TIME_ZONE_SUFFIX.search(value.strip()):
        msg = f"E_PARSE_DATETIME_TZ_UNKNOWN: timezone offset is required: {value!r}"
        raise ValueError(msg)
    return _utc_timestamp_and_unix_ms(value, require_tz=True)


def _integer(plugin: str, column: Column, value: int) -> int:
    """A plain integer, which must fit in SQLite's signed 64 bits."""
    if -_INT64_LIMIT <= value < _INT64_LIMIT:
        return value
    msg = f"E_PARSE_FAILED: {plugin}: column {column.source!r} holds {value}, which does not fit in a signed 64-bit integer"
    raise ValueError(msg)


def _address(plugin: str, column: Column, value: int) -> str:
    """A ``Hex`` value as ``0x`` and 16 lowercase hex digits; one outside the unsigned 64 bits is refused."""
    if 0 <= value < _UINT64_LIMIT:
        return f"0x{value:016x}"
    msg = f"E_PARSE_FAILED: {plugin}: column {column.source!r} holds {value}, which does not fit in an unsigned 64-bit address"
    raise ValueError(msg)


def convert_value(plugin: str, column: Column, value: object) -> tuple[Any, str | None]:
    """The stored value for one cell, and the kind of absence when the plugin reported none (10.1 "欠けた値")."""
    if isinstance(value, dict):
        absent = value.get("absent")
        if len(value) == 1 and absent in ABSENT_KINDS:
            return None, ABSENT_KINDS[absent]
        msg = f"column {column.source!r} holds a value that is neither a scalar nor a known absent marker: {value!r}"
        raise _mismatch(plugin, msg)
    if value is None:
        return None, None
    kind = column.kind
    if kind in {"integer", "address"} and isinstance(value, int) and not isinstance(value, bool):
        return (_integer if kind == "integer" else _address)(plugin, column, value), None
    if kind == "boolean" and isinstance(value, bool):
        return int(value), None
    if kind == "real" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), None
    if kind in {"text", "display", "hex", "datetime"} and isinstance(value, str):
        return value, None
    msg = f"column {column.source!r} is declared {column.type} but holds {value!r}"
    raise _mismatch(plugin, msg)


def _fill_columns(
    plugin: str, converted: dict[int, Column], values: list[Any], record: dict[str, Any], *, multi_time: bool
) -> tuple[dict[str, str], list[tuple[None, str, str]]]:
    """Put one row's converted cells into ``record``; return the kinds of absence and, for pattern B, the row's times.

    In a pattern-B capability the ``datetime`` cells are not columns: each non-empty one is a time named by its column
    (docs/design/10-normalized-schema.md 10.1「時刻を2つ以上持つCapability」), and a missing one is none.
    """
    absent: dict[str, str] = {}
    events: list[tuple[None, str, str]] = []
    for index, column in converted.items():
        value, absence = convert_value(plugin, column, values[index])
        instant = _utc_instant(value) if column.kind == "datetime" and value is not None else None
        if instant and instant[0] < _FIRST_FILETIME_DATE:
            value, absence, instant = None, ABSENT_KINDS["UnparsableValue"], None
        if absence:
            absent[column.name] = absence
        if column.kind == "datetime" and multi_time:
            if instant:
                events.append((None, instant[0], column.name))
        elif instant:
            record[column.name], record[column.unix_ms_name] = instant  # type: ignore[index]
        else:
            record[column.name] = value
            if column.unix_ms_name:
                record[column.unix_ms_name] = None
    return absent, events


def convert_rows(
    *,
    plugin: str,
    lines: Iterable[dict[str, Any]],
    capability: MemoryCapability,
    declared: tuple[DeclaredColumn, ...],
    provenance: dict[str, Any],
) -> Iterator[dict[str, Any]]:
    """Convert one plugin's output lines into records.

    ``lines`` starts with the column declaration, which is checked against the catalog before the first
    record is produced, so a plugin whose columns changed contributes no row. ``provenance`` is copied into
    every record (``_source``, ``_artifact_id``, ``_host_id``).
    """
    iterator = iter(lines)
    check_header(plugin, next(iterator, None), declared)

    # What the declared columns convert to; the declaration excludes columns the capability does not carry.
    kept = [(index, column) for index, column in enumerate(declared) if column.name != EXCLUDED_COLUMN]
    converted = dict(zip((index for index, _ in kept), capability.columns, strict=True))
    parents: list[int] = []

    for row_index, line in enumerate(iterator):
        depth, values = line.get("depth"), line.get("values")
        if not isinstance(depth, int) or isinstance(depth, bool) or depth < 1 or not isinstance(values, list) or len(values) != len(declared):
            msg = f"row {row_index} does not hold a depth and {len(declared)} values"
            raise _mismatch(plugin, msg)
        if depth > len(parents) + 1:
            msg = f"row {row_index} sits at depth {depth} below a tree that is only {len(parents)} deep"
            raise _mismatch(plugin, msg)
        del parents[depth - 1 :]
        parent_row_index = parents[-1] if parents else None
        parents.append(row_index)

        record: dict[str, Any] = {
            **provenance,
            "source_plugin": plugin,
            "row_index": row_index,
            "tree_depth": depth - 1,
            "parent_row_index": parent_row_index,
            "action": None,
        }
        absent, events = _fill_columns(plugin, converted, values, record, multi_time=capability.multi_time)
        if capability.multi_time:
            record["events"] = events
        record["details"] = {"absent": absent} if absent else {}
        yield record
