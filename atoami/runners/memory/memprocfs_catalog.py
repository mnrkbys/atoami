# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading the MemProcFS catalog and turning its declared columns into capability columns (docs/design/10-normalized-schema.md 10.12).

``memprocfs_catalog.yaml`` names each CSV MemProcFS's forensic mode writes with its header row and a type for each column. Everything a
capability's table needs -- column names, SQL types, the time axis, the UNIQUE key -- follows from those declarations by the rules in this
module, so nothing here is written per capability (ADR-0141, ADR-0208).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from atoami.runners.memory.catalog.model import (
    CHILD_RECORD_COLUMN_NAMES,
    MULTI_TIME_COLUMNS,
    RESERVED_COLUMN_NAMES,
    UNIX_MS_SUFFIX,
    snake_case,
)
from atoami.vocabulary import MEMPROCFS_CATALOG_PATH, catalog_document

if TYPE_CHECKING:
    from collections.abc import Iterable

CATALOG_PATH: Final = MEMPROCFS_CATALOG_PATH

#: The capability of a CSV is this prefix and the CSV's file name without its extension.
CAPABILITY_PREFIX: Final = "mpfs_"

#: What the catalog may say a column's type is, and how each is stored (10.12「列の変換規則」). ``hex_integer`` is a number MemProcFS writes
#: in hexadecimal without ``0x``; it is read as one and stored as INTEGER, so it is of the same type class as ``integer``.
TYPE_RULES: Final = {
    "text": "TEXT",
    "integer": "INTEGER",
    "hex_integer": "INTEGER",
    "address": "TEXT",
    "datetime": "TEXT",
    "boolean": "INTEGER",
}

#: The kinds whose values are numbers a reader compares as numbers.
INTEGER_KINDS: Final = frozenset({"integer", "hex_integer"})

COVERAGES: Final = frozenset({"full", "detection_filtered", "config_scoped", "class_scoped"})

#: The prefix a column takes when its converted name is a common or reserved column (``Action`` -> ``mpfs_action``).
RESERVED_NAME_PREFIX: Final = "mpfs_"

_CSV_NAME = re.compile(r"[a-z][a-z0-9_]*")

#: A moment the format is checked against: the format must write it and read it back.
_PROBE = datetime(2001, 2, 3, 4, 5, 6)  # noqa: DTZ001 -- a naive probe: only the text layout of the format is exercised


class MemProcFSCatalogError(ValueError):
    """The catalog is inconsistent with itself or with the rules of 10.12."""


@dataclass(frozen=True, slots=True)
class Column:
    """One column of a MemProcFS CSV, converted from its declaration."""

    source: str
    name: str
    kind: str
    sql_type: str
    #: The strptime format of a ``datetime`` column; None for the other kinds.
    time_format: str | None = None
    #: The texts of a ``datetime`` column that mean "no time" (stored as NULL, as an empty value is).
    null_values: tuple[str, ...] = ()
    #: What a ``datetime`` column is, as the catalog says (ADR-0251); None where not declared.
    meaning: str | None = None

    @property
    def unix_ms_name(self) -> str | None:
        """The companion column holding a ``datetime`` as epoch milliseconds."""
        return f"{self.name}{UNIX_MS_SUFFIX}" if self.kind == "datetime" else None


@dataclass(frozen=True, slots=True)
class MemProcFSCapability:
    """One MemProcFS capability: the CSV feeding it and the columns of the CSV."""

    name: str
    csv: str
    coverage: str
    #: True when the pinned version writes no such CSV under some condition; its absence is then an empty capability.
    optional: bool
    columns: tuple[Column, ...]

    @property
    def os(self) -> str:
        """MemProcFS analyzes Windows memory only (ADR-0208)."""
        return "windows"

    @property
    def datetime_columns(self) -> tuple[Column, ...]:
        """The ``datetime`` columns, in order; what the capability's times are decided from."""
        return tuple(column for column in self.columns if column.kind == "datetime")

    @property
    def multi_time(self) -> bool:
        """Whether a row holds two or more times, which makes the capability pattern B: one child row per time (ADR-0082)."""
        return len(self.datetime_columns) >= MULTI_TIME_COLUMNS

    @property
    def time_field(self) -> str | None:
        """The time axis column of a flat capability: its only ``datetime`` column; None when it has none or is pattern B."""
        datetimes = self.datetime_columns
        return datetimes[0].name if len(datetimes) == 1 else None

    @property
    def headers(self) -> tuple[str, ...]:
        """The header row the CSV must have, as the catalog declares it."""
        return tuple(column.source for column in self.columns)


@dataclass(frozen=True, slots=True)
class MemProcFSCatalog:
    """The parsed catalog."""

    capabilities: tuple[MemProcFSCapability, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(capability.name for capability in self.capabilities)

    def capability(self, name: str) -> MemProcFSCapability:
        for capability in self.capabilities:
            if capability.name == name:
                return capability
        msg = f"{name} is not a capability of the MemProcFS catalog"
        raise KeyError(msg)


def capability_name(csv: str) -> str:
    """The capability of a CSV: ``process`` -> ``mpfs_process``."""
    return f"{CAPABILITY_PREFIX}{csv}"


def convert_column_name(header: str) -> str:
    """A header as a column name (10.1「列の変換規則」); a reserved name takes :data:`RESERVED_NAME_PREFIX` (``Action`` -> ``mpfs_action``)."""
    name = snake_case(header)
    return f"{RESERVED_NAME_PREFIX}{name}" if name in RESERVED_COLUMN_NAMES else name


def _meaning_fits(kind: object, meaning: object) -> bool:
    """Whether a column's ``meaning`` is absent, or the non-empty text of a ``datetime`` column."""
    return meaning is None or (kind == "datetime" and isinstance(meaning, str) and bool(meaning.strip()))


def _column(label: str, declaration: object, problems: list[str]) -> Column | None:
    if not isinstance(declaration, dict) or not isinstance(declaration.get("header"), str) or not declaration["header"]:
        problems.append(f"{label}: a column needs a header")
        return None
    header = declaration["header"]
    where = f"{label}: column {header!r}"
    kind = declaration.get("type")
    meaning = declaration.get("meaning")
    if not _meaning_fits(kind, meaning):
        problems.append(f"{where}: meaning is the non-empty text of a datetime column")
    if kind not in TYPE_RULES:
        problems.append(f"{where} has type {kind!r}; the types are {', '.join(TYPE_RULES)}")
        return None
    unknown = sorted(set(declaration) - {"header", "type", "format", "null_values", "meaning"})
    if unknown:
        problems.append(f"{where} has unknown keys {', '.join(unknown)}")
    time_format = declaration.get("format")
    null_values = declaration.get("null_values", [])
    if kind != "datetime":
        if time_format is not None or null_values:
            problems.append(f"{where} is {kind}: only a datetime column has a format and null_values")
        return Column(source=header, name=convert_column_name(header), kind=kind, sql_type=TYPE_RULES[kind])
    return _datetime_column(where, header, declaration, problems)


def _datetime_column(where: str, header: str, declaration: dict[str, Any], problems: list[str]) -> Column | None:
    """The ``datetime`` column a declaration makes: its format, the texts meaning "no time", and its meaning."""
    time_format = declaration.get("format")
    null_values = declaration.get("null_values", [])
    if not isinstance(time_format, str) or not time_format:
        problems.append(f"{where} is a datetime and needs its strptime format")
        return None
    try:
        if datetime.strptime(_PROBE.strftime(time_format), time_format) != _PROBE:  # noqa: DTZ007 -- the format carries no zone; the value is UTC by definition
            problems.append(f"{where}: the format {time_format!r} does not read back what it writes")
    except ValueError as exc:
        problems.append(f"{where}: the format {time_format!r} is not a strptime format: {exc}")
    if not isinstance(null_values, list) or not all(isinstance(value, str) and value for value in null_values):
        problems.append(f"{where}: null_values must be a list of non-empty texts")
        return None
    return Column(
        source=header,
        name=convert_column_name(header),
        kind="datetime",
        sql_type=TYPE_RULES["datetime"],
        time_format=time_format,
        null_values=tuple(null_values),
        meaning=declaration.get("meaning") if isinstance(declaration.get("meaning"), str) else None,
    )


def _column_name_problems(label: str, columns: tuple[Column, ...]) -> list[str]:
    """Names the columns produce that a table cannot hold: a duplicate (which includes a header that collides with a prefixed one), an empty one, or a child table's column."""
    problems: list[str] = []
    pattern_b = sum(1 for column in columns if column.kind == "datetime") >= MULTI_TIME_COLUMNS
    names: set[str] = set()
    for column in columns:
        for produced in (column.name, *([column.unix_ms_name] if column.unix_ms_name else [])):
            if not produced:
                problems.append(f"{label}: column {column.source!r} converts to an empty name")
            elif pattern_b and produced in CHILD_RECORD_COLUMN_NAMES:
                problems.append(f"{label}: column {column.source!r} converts to {produced}, which the child table of a pattern-B capability holds")
            elif produced in names:
                problems.append(f"{label}: column {column.source!r} converts to {produced}, which another column already has")
            names.add(produced)
    return problems


def build_catalog(entries: Iterable[object]) -> MemProcFSCatalog:
    """Check the catalog's entries and build the capabilities (10.12).

    Raises :class:`MemProcFSCatalogError` listing every problem found, so that one run of the check shows all of them.
    """
    problems: list[str] = []
    capabilities: list[MemProcFSCapability] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("csv"), str) or not _CSV_NAME.fullmatch(entry["csv"]):
            problems.append(f"an entry needs a csv name of lower-case letters, digits and underscores: {entry!r}")
            continue
        csv = entry["csv"]
        name = capability_name(csv)
        if name in seen:
            problems.append(f"{name}: the CSV is listed twice")
        seen.add(name)
        if not set(entry) <= {"csv", "coverage", "optional", "columns"}:
            problems.append(f"{name}: unknown keys {', '.join(sorted(set(entry) - {'csv', 'coverage', 'optional', 'columns'}))}")
        if entry.get("coverage") not in COVERAGES:
            problems.append(f"{name}: coverage must be one of {', '.join(sorted(COVERAGES))}, not {entry.get('coverage')!r}")
        if not isinstance(entry.get("optional", False), bool):
            problems.append(f"{name}: optional must be true or false")
        declared = entry.get("columns")
        if not isinstance(declared, list) or not declared:
            problems.append(f"{name}: columns is empty")
            continue
        columns = tuple(column for item in declared if (column := _column(name, item, problems)) is not None)
        if len(columns) != len(declared):
            continue
        headers = [column.source for column in columns]
        problems.extend(f"{name}: the header {header!r} is listed twice" for header in sorted({h for h in headers if headers.count(h) > 1}))
        problems.extend(_column_name_problems(name, columns))
        capabilities.append(
            MemProcFSCapability(
                name=name,
                csv=csv,
                coverage=str(entry.get("coverage", "")),
                optional=bool(entry.get("optional", False)),
                columns=columns,
            )
        )
    if problems:
        msg = "the MemProcFS catalog is inconsistent:\n  " + "\n  ".join(problems)
        raise MemProcFSCatalogError(msg)
    return MemProcFSCatalog(capabilities=tuple(capabilities))


def catalog_entries(document: Any) -> list[object]:  # noqa: ANN401 -- a YAML document is dynamic; the entries are checked by build_catalog
    """The ``csvs`` list of a catalog document."""
    entries = document.get("csvs") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        msg = "the MemProcFS catalog has no csvs list"
        raise MemProcFSCatalogError(msg)
    return entries


@cache
def load_memprocfs_catalog() -> MemProcFSCatalog:
    """The MemProcFS catalog of this installation, checked on first use."""
    return build_catalog(catalog_entries(catalog_document(Path(CATALOG_PATH))))
