# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The rows of a tool that prints one document, as a result stores them (docs/mcp/06-evidence-access.md「ツールの出力を行にする規則」, ADR-0169).

Each tool of :mod:`atoami.runners.files` turns its document into records of values already of the catalog's
classes. This module is what they share: the columns a job's result declares and the conversion of a record into a row by
the rules every result follows (``get_adhoc_result``): a ``datetime`` carries its ``<name>_unix_ms`` and a boolean is 0 or 1.
An integer is kept as the tool printed it: the conversion of a normalized store holds one to a signed 64-bit value, which a PE's
address need not fit (a dumped PE32+ can have an ``image_base`` of ``0xfffff80000000000``), and a result is JSON.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.runners.memory.catalog.model import Column
from atoami.runners.memory.convert import _fill_columns

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

#: The failure of a document that is not what the tool prints (not the Volatility plugins' ``E_TOOL_OUTPUT_SCHEMA_MISMATCH``).
_E_SCHEMA_MISMATCH = "E_SCHEMA_MISMATCH"

_SQL_TYPES = {"integer": "INTEGER", "boolean": "INTEGER", "real": "REAL", "text": "TEXT", "datetime": "TEXT"}


def result_columns(columns: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
    """The columns a job's result declares: the catalog's, and a ``datetime``'s ``<name>_unix_ms`` after it (06章「結果の取得」)."""
    declared: list[dict[str, str]] = []
    for name, kind in columns:
        declared.append({"name": name, "type": kind})
        if kind == "datetime":
            declared.append({"name": f"{name}_unix_ms", "type": "integer"})
    return declared


def convert(tool: str, columns: tuple[tuple[str, str], ...], records: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """The rows of ``records``, a record being the value of each column by name (a missing key is a missing value).

    A value of another class than its column's, or a ``datetime`` that is not ISO 8601 with a zone, raises
    ``ValueError("E_SCHEMA_MISMATCH: ...")``, from the iteration.
    """
    converted = [(name, kind, Column(source=name, name=name, type=kind, kind=kind, sql_type=_SQL_TYPES[kind])) for name, kind in columns]
    for record in records:
        row: dict[str, Any] = {}
        absent: dict[str, str] = {}
        for name, kind, column in converted:
            value = record.get(name)
            if kind == "integer":
                if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                    msg = f"{_E_SCHEMA_MISMATCH}: {tool}: {name} is declared integer but holds {value!r}"
                    raise ValueError(msg)
                row[name] = value
                continue
            try:
                absent |= _fill_columns(tool, {0: column}, [value], row, multi_time=False)[0]
            except ValueError as exc:
                msg = f"{_E_SCHEMA_MISMATCH}: {tool}: {exc}"
                raise ValueError(msg) from None
        row["details"] = {"absent": absent} if absent else {}
        yield row
