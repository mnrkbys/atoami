# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Turning a MemProcFS CSV into normalized records (docs/design/10-normalized-schema.md 10.12「列の変換規則」, ADR-0208).

The conversion looks at a column's declared type, its time format and its no-time texts, and nothing else: it never knows which CSV it is reading.
A cell that cannot be read as its declared type is not a failure: the column becomes NULL and the text is kept in ``details.unparsed``. What does
fail is the shape of the file (the header, the number of cells in a row), which is checked before the first row is stored.
"""

from __future__ import annotations

import csv
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from atoami.runners.common import _utc_timestamp_and_unix_ms

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.memory.memprocfs_catalog import Column, MemProcFSCapability

E_SCHEMA_MISMATCH = "E_TOOL_OUTPUT_SCHEMA_MISMATCH"

_INT64_LIMIT = 1 << 63
_UINT64_LIMIT = 1 << 64

#: A cell can be a whole event payload; the csv module's default limit of 131072 characters would fail the file.
_FIELD_LIMIT = 1 << 30

_DECIMAL = re.compile(r"[+-]?\d+")
_HEX = re.compile(r"(0[xX])?[0-9A-Fa-f]+")

#: The cells that stand for a boolean in a column MemProcFS writes as a flag.
_BOOLEANS = {"0": 0, "1": 1}


def _mismatch(name: str, detail: str) -> ValueError:
    return ValueError(f"{E_SCHEMA_MISMATCH}: {name}: {detail}")


@contextmanager
def _open(path: Path) -> Iterator[Iterator[list[str]]]:
    """The CSV's rows. Evidence strings may hold bytes that are not UTF-8; they become U+FFFD rather than ending the task."""
    csv.field_size_limit(_FIELD_LIMIT)
    with path.open(encoding="utf-8", errors="replace", newline="") as stream:
        yield csv.reader(stream, strict=True)


def check_shape(capability: MemProcFSCapability, path: Path) -> None:
    """Fail unless the file's first row is the catalog's header and every row has as many cells as it.

    Nothing is stored before this passes, so a CSV whose columns changed (a new MemProcFS version) or that is cut short contributes no row.
    """
    expected = capability.headers
    try:
        _check_rows(capability, path, expected)
    except csv.Error as exc:
        # strict: a quoted cell left open at the end of the file, or a quote in the middle of one, is a cut or damaged file, not a cell.
        msg = f"the CSV is not well formed: {exc}"
        raise _mismatch(capability.name, msg) from exc


def _check_rows(capability: MemProcFSCapability, path: Path, expected: tuple[str, ...]) -> None:
    with _open(path) as rows:
        header = next(rows, None)
        if header is None:
            msg = "the CSV has no header row"
            raise _mismatch(capability.name, msg)
        if tuple(header) != expected:
            added = [name for name in header if name not in expected]
            removed = [name for name in expected if name not in header]
            msg = (
                f"the header differs from the catalog (added or changed: {added or 'none'}; missing or changed: {removed or 'none'}"
                f"{'; same columns in another order' if not added and not removed else ''}); update the catalog"
            )
            raise _mismatch(capability.name, msg)
        for row_index, row in enumerate(rows):
            if len(row) != len(expected):
                msg = f"row {row_index} has {len(row)} cells; the header has {len(expected)}"
                raise _mismatch(capability.name, msg)


def _read_integer(text: str, *, base: int) -> int | None:
    pattern = _DECIMAL if base == 10 else _HEX  # noqa: PLR2004 -- the two bases a MemProcFS number is written in
    if not pattern.fullmatch(text):
        return None
    try:
        value = int(text, base)
    except ValueError:  # a digit string longer than Python's limit; it does not fit 64 bits either
        return None
    return value if -_INT64_LIMIT <= value < _INT64_LIMIT else None


def _read_address(text: str) -> str | None:
    if not _HEX.fullmatch(text):
        return None
    try:
        value = int(text, 16)
    except ValueError:
        return None
    return f"0x{value:016x}" if value < _UINT64_LIMIT else None


def _read_instant(column: Column, text: str) -> tuple[str, int] | None:
    """A time as UTC ISO 8601 text and epoch milliseconds; None when the text is not in the column's declared format."""
    assert column.time_format is not None  # noqa: S101 -- the catalog check gives every datetime column a format
    try:
        parsed = datetime.strptime(text, column.time_format).replace(tzinfo=UTC)
    except ValueError:
        return None
    return _utc_timestamp_and_unix_ms(parsed.isoformat(), require_tz=True)


def convert_cell(column: Column, text: str) -> tuple[Any, bool]:
    """The stored value of one cell and whether it was unreadable: an empty cell, or a datetime's no-time text, is NULL and readable."""
    if text == "":
        return None, False
    kind = column.kind
    if kind == "text":
        return text, False
    if kind == "datetime":
        if text in column.null_values:
            return None, False
        instant = _read_instant(column, text)
        return (instant, False) if instant is not None else (None, True)
    value: Any
    if kind == "integer":
        value = _read_integer(text, base=10)
    elif kind == "hex_integer":
        value = _read_integer(text, base=16)
    elif kind == "address":
        value = _read_address(text)
    else:  # boolean
        value = _BOOLEANS.get(text)
    return (value, value is None)


def convert_rows(*, capability: MemProcFSCapability, path: Path, provenance: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The CSV's rows as records, one at a time. ``check_shape`` has passed; ``provenance`` is copied into every record.

    A pattern-B capability's ``datetime`` cells are not columns: each readable, non-empty one is an ``events`` entry named by its column.
    """
    multi_time = capability.multi_time
    with _open(path) as rows:
        next(rows)
        for row_index, cells in enumerate(rows):
            record: dict[str, Any] = {**provenance, "row_index": row_index, "action": None}
            events: list[tuple[None, str, str]] = []
            unparsed: dict[str, str] = {}
            for column, text in zip(capability.columns, cells, strict=True):
                value, unreadable = convert_cell(column, text)
                if unreadable:
                    unparsed[column.name] = text
                if column.kind == "datetime" and multi_time:
                    if value is not None:
                        events.append((None, value[0], column.name))
                elif column.kind == "datetime":
                    record[column.name], record[column.unix_ms_name] = value if value is not None else (None, None)  # type: ignore[index]
                else:
                    record[column.name] = value
            if multi_time:
                record["events"] = events
            record["details"] = {"unparsed": unparsed} if unparsed else {}
            yield record
