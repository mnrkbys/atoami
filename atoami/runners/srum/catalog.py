# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading the SRUM table catalog and turning its columns into capability columns (docs/design/10-normalized-schema.md 10.8).

``catalog.yaml`` names each known table of ``SRUDB.dat`` with its columns and their ESE types. Everything a
capability's table needs -- column names, SQL types, the time axis -- follows from those declarations by the
rules in this module, so nothing here is written per capability.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from atoami.runners.memory.catalog.model import RESERVED_COLUMN_NAMES, UNIX_MS_SUFFIX, snake_case
from atoami.vocabulary import catalog_document

CATALOG_PATH = Path(__file__).parent / "catalog.yaml"

#: The columns every provider table starts with, in order, and the names they take (10.8「共通カラムと参照の解決」).
COMMON_SOURCES = ("AutoIncId", "TimeStamp", "AppId", "UserId")
COMMON_NAMES = {"AutoIncId": "auto_inc_id", "TimeStamp": "timestamp", "AppId": "app_id", "UserId": "user_id"}

#: Columns the resolution of ``AppId`` and ``UserId`` adds, and the columns of every SRUM table that are not the table's own.
RESOLVED_COLUMNS = ("app_name", "app_id_type", "user_sid")
PROVENANCE_COLUMNS = ("source_file",)

#: Names a table column may not take after conversion.
RESERVED_NAMES = frozenset({*RESERVED_COLUMN_NAMES, *PROVENANCE_COLUMNS, *RESOLVED_COLUMNS, *COMMON_NAMES.values()})

#: How one ESE column type becomes a column (10.8「列の変換規則」): its kind and its SQL type.
TYPE_RULES: dict[str, tuple[str, str]] = {
    "Bit": ("integer", "INTEGER"),
    "UnsignedByte": ("integer", "INTEGER"),
    "Short": ("integer", "INTEGER"),
    "UnsignedShort": ("integer", "INTEGER"),
    "Long": ("integer", "INTEGER"),
    "UnsignedLong": ("integer", "INTEGER"),
    "LongLong": ("integer", "INTEGER"),
    "Currency": ("integer", "INTEGER"),
    "IEEESingle": ("real", "REAL"),
    "IEEEDouble": ("real", "REAL"),
    "DateTime": ("datetime", "TEXT"),
    "Text": ("text", "TEXT"),
    "LongText": ("text", "TEXT"),
    "Binary": ("hex", "TEXT"),
    "LongBinary": ("hex", "TEXT"),
    "GUID": ("guid", "TEXT"),
}

#: The tables SrumRunner reads without declaring them as a capability's table.
ID_MAP_TABLE = "SruDbIdMapTable"
IGNORED_TABLES = frozenset({"SruDbCheckpointTable"})
ID_MAP_CAPABILITY = "srum_id_map"
OTHER_CAPABILITY = "srum_other_records"
CAPABILITY_PREFIX = "srum_"

#: The host-shared value groups the SRUM runners read (docs/design/08-runner-contract.md「ホスト共通の値」).
GROUP_EXTENSIONS = "srum_extensions"
GROUP_WLAN = "wlan_profiles"

#: The ESE column whose value names a Wi-Fi profile, and the host-derived column that follows it (10.8「Wi-Fiのプロファイル名」).
PROFILE_ID_SOURCE = "L2ProfileId"
SSID_COLUMN = "l2_profile_ssid"


class CatalogError(ValueError):
    """The catalog is inconsistent with itself or with the rules of 10.8."""


@dataclass(frozen=True, slots=True)
class Column:
    """One column of a known table, converted from its declaration."""

    source: str
    ese_type: str
    name: str
    kind: str
    sql_type: str
    #: A Text column whose value is UTF-16LE whatever its code page says (``utf16_columns``).
    utf16: bool = False

    @property
    def unix_ms_name(self) -> str | None:
        """The companion column holding an instant as epoch milliseconds."""
        return f"{self.name}{UNIX_MS_SUFFIX}" if self.kind in {"datetime", "filetime"} else None


@dataclass(frozen=True, slots=True)
class SrumTable:
    """One known table: its ESE name, the capability it feeds and its columns."""

    table: str
    provider: str
    capability: str
    columns: tuple[Column, ...]
    default_fields: tuple[str, ...]

    @property
    def own_columns(self) -> tuple[Column, ...]:
        """The columns that are not the four common ones."""
        return self.columns[len(COMMON_SOURCES) :]

    @property
    def time_columns(self) -> tuple[Column, ...]:
        """The FILETIME columns the table declares (``filetime_columns``): the event times besides ``timestamp``.

        A table that has any holds two or more event times in a row, so its capability is pattern B (ADR-0073).
        """
        return tuple(column for column in self.own_columns if column.kind == "filetime")


@dataclass(frozen=True, slots=True)
class SrumCatalog:
    tables: tuple[SrumTable, ...]

    @property
    def capabilities(self) -> tuple[str, ...]:
        return tuple(table.capability for table in self.tables)

    def by_table(self, name: str) -> SrumTable | None:
        """The known table of that ESE name; GUIDs are matched without regard to case."""
        wanted = name.upper()
        return next((table for table in self.tables if table.table.upper() == wanted), None)

    def by_capability(self, capability: str) -> SrumTable | None:
        return next((table for table in self.tables if table.capability == capability), None)


def _column(source: str, ese_type: str, filetime_columns: frozenset[str], utf16_columns: frozenset[str], table: str) -> Column:
    rule = TYPE_RULES.get(ese_type)
    if rule is None:
        msg = f"{table}: column {source!r} has the type {ese_type!r}, which 10.8 does not convert"
        raise CatalogError(msg)
    kind, sql_type = rule
    if source in filetime_columns:
        if ese_type != "LongLong":
            msg = f"{table}: filetime column {source!r} is {ese_type}, not LongLong"
            raise CatalogError(msg)
        kind, sql_type = "filetime", "TEXT"
    if source in utf16_columns and ese_type not in {"Text", "LongText"}:
        msg = f"{table}: utf16 column {source!r} is {ese_type}, not Text or LongText"
        raise CatalogError(msg)
    name = COMMON_NAMES.get(source) or snake_case(source)
    if name in RESERVED_NAMES and source not in COMMON_NAMES:
        msg = f"{table}: column {source!r} converts to the reserved name {name!r}"
        raise CatalogError(msg)
    return Column(source=source, ese_type=ese_type, name=name, kind=kind, sql_type=sql_type, utf16=source in utf16_columns)


#: The derived SSID column: it has no source, so no ESE column can match :attr:`Column.source`.
_SSID_COLUMN = Column(source="", ese_type="", name=SSID_COLUMN, kind="text", sql_type="TEXT")


def _with_ssid_columns(columns: tuple[Column, ...]) -> tuple[Column, ...]:
    """The declared columns with the derived ``l2_profile_ssid`` right after ``L2ProfileId`` (10.8「Wi-Fiのプロファイル名」).

    The runner fills it from the host-shared values; a table without the profile reference gets no such column.
    """
    if not any(column.source == PROFILE_ID_SOURCE for column in columns):
        return columns
    derived: list[Column] = []
    for column in columns:
        derived.append(column)
        if column.source == PROFILE_ID_SOURCE:
            derived.append(_SSID_COLUMN)
    return tuple(derived)


def _table(entry: dict[str, Any]) -> SrumTable:
    name = str(entry["table"])
    capability = str(entry["capability"])
    if not capability.startswith(CAPABILITY_PREFIX) or capability in {ID_MAP_CAPABILITY, OTHER_CAPABILITY}:
        msg = f"{name}: {capability!r} is not a capability name of a known table"
        raise CatalogError(msg)
    filetime_columns = frozenset(entry.get("filetime_columns") or ())
    declared: dict[str, str] = entry["columns"]
    if tuple(declared)[: len(COMMON_SOURCES)] != COMMON_SOURCES:
        msg = f"{name}: the columns must start with {', '.join(COMMON_SOURCES)}"
        raise CatalogError(msg)
    utf16_columns = frozenset(entry.get("utf16_columns") or ())
    unknown = (filetime_columns | utf16_columns) - declared.keys()
    if unknown:
        msg = f"{name}: filetime_columns or utf16_columns names {sorted(unknown)}, which are not columns"
        raise CatalogError(msg)
    columns = _with_ssid_columns(
        tuple(_column(source, str(ese_type), filetime_columns, utf16_columns, name) for source, ese_type in declared.items())
    )
    names = [column.name for column in columns]
    named = {*names, *(column.unix_ms_name for column in columns if column.unix_ms_name)}
    if len(named) != len(names) + sum(1 for column in columns if column.unix_ms_name):
        msg = f"{name}: two columns convert to the same name"
        raise CatalogError(msg)
    default_fields = tuple(entry.get("default_fields") or ())
    missing = [field for field in default_fields if field not in names]
    if missing:
        msg = f"{name}: default_fields {missing} are not columns"
        raise CatalogError(msg)
    times = [column.name for column in columns if column.kind == "filetime" and column.name in default_fields]
    if times:
        msg = f"{name}: default_fields {times} are event times, which a pattern-B capability keeps in its child rows"
        raise CatalogError(msg)
    return SrumTable(table=name, provider=str(entry["provider"]), capability=capability, columns=columns, default_fields=default_fields)


@cache
def load_catalog() -> SrumCatalog:
    """The catalog in file order, checked against the rules of 10.8."""
    tables = tuple(_table(entry) for entry in catalog_document(CATALOG_PATH)["tables"])
    for label, values in (("table", [table.table.upper() for table in tables]), ("capability", [table.capability for table in tables])):
        duplicates = sorted({value for value in values if values.count(value) > 1})
        if duplicates:
            msg = f"the catalog lists {label} {duplicates} more than once"
            raise CatalogError(msg)
    return SrumCatalog(tables=tables)
