# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading the browser catalog and turning its columns into capability columns (docs/design/10-normalized-schema.md 10.11).

``catalog.yaml`` names each browser capability with its source files, tables and columns. Everything a capability's
table needs -- column names, SQL types, the time axis -- follows from those declarations by the rules in this module,
so nothing here is written per capability.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from atoami.runners.memory.catalog.model import RESERVED_COLUMN_NAMES, UNIX_MS_SUFFIX, snake_case
from atoami.vocabulary import catalog_document

CATALOG_PATH = Path(__file__).parent / "catalog.yaml"

ENGINES = ("chromium", "firefox", "ie")
FORMATS = (
    "sqlite",
    "json",
    "mozlz4",
    "snss",
    "leveldb",
    "blockfile",
    "simple",
    "cache2",
    "firefox_idb",
    "firefox_ls",
    "url_search",
    "autofill_profiles",
    "msiecf",
    "webcache",
)
#: The formats that read a SQLite table (``url_search`` reads the tables of the visits and keeps the rows that match a search rule;
#: ``autofill_profiles`` reads the address table of Web Data version 112 and earlier with the tables that hang off it by ``guid``).
SQL_FORMATS = ("sqlite", "url_search", "autofill_profiles")
AUTOFILL_PROFILES_FORMAT = "autofill_profiles"
WEBCACHE_FORMAT = "webcache"
#: The formats whose rows the runner's code builds, so a column names no source.
BINARY_FORMATS = ("snss", "leveldb", "blockfile", "simple", "cache2", "firefox_idb", "firefox_ls", "msiecf")
SCOPES = ("profile", "root")

#: The encodings of an instant a column may declare (10.11「列の変換規則」).
TIME_FORMATS = ("webkit_us", "webkit_ms", "unix_us", "unix_ms", "unix_s", "filetime")
#: The declared types and the SQL type each becomes. A BLOB is kept as hexadecimal text.
SQL_TYPES = {"INTEGER": "INTEGER", "REAL": "REAL", "TEXT": "TEXT", "BLOB": "TEXT"}

#: Columns every browser row has besides the catalog's (10.11「共通カラム」), and the names a catalog column may not take.
COMMON_COLUMNS = ("browser", "profile", "source_file", "source_table", "db_version", "row_id")
CHILD_RECORD_NAMES = ("timestamp", f"timestamp{UNIX_MS_SUFFIX}", "time_kind")
RESERVED_NAMES = frozenset({*RESERVED_COLUMN_NAMES, *COMMON_COLUMNS, *CHILD_RECORD_NAMES})

#: A capability with this many time columns keeps them in child rows (pattern B, ADR-0082).
MULTI_TIME_COLUMNS = 2


def numeric_version(db_version: str | None) -> int | None:
    """The file's version as a number; ``None`` for a version that is missing or not an ASCII decimal (``str.isdigit`` accepts ``²``)."""
    return int(db_version) if db_version is not None and db_version.isascii() and db_version.isdecimal() else None


class CatalogError(ValueError):
    """The catalog is inconsistent with itself or with the rules of 10.11."""


@dataclass(frozen=True, slots=True)
class Column:
    """One column of a capability, converted from its declaration."""

    #: The SQLite column or the JSON key path; ``None`` for a column the runner derives.
    source: str | None
    name: str
    declared_type: str
    sql_type: str
    #: The encoding of the instant the column holds; ``None`` for a column that is not a time.
    time: str | None = None
    #: The joined table the column comes from; ``None`` for the main table.
    join: str | None = None
    #: A TEXT column holding a JSON object or array.
    json: bool = False
    #: ``(version, format)``: the encoding of a file whose ``db_version`` is below ``version``; ``None`` when it never changed.
    time_before: tuple[int, str] | None = None
    #: What a time column is, in one line (ADR-0252); ``None`` where the catalog declares none.
    meaning: str | None = None

    @property
    def is_time(self) -> bool:
        return self.time is not None

    def time_format(self, db_version: str | None) -> str | None:
        """The encoding of this column's instant in a file of ``db_version``; a file without a numeric version uses ``time``."""
        number = numeric_version(db_version)
        if self.time_before is not None and number is not None and number < self.time_before[0]:
            return self.time_before[1]
        return self.time

    @property
    def unix_ms_name(self) -> str | None:
        """The companion column holding a time as epoch milliseconds."""
        return f"{self.name}{UNIX_MS_SUFFIX}" if self.time else None


@dataclass(frozen=True, slots=True)
class Join:
    """A left join of another table of the database: the row whose ``remote`` equals the main row's ``local``."""

    table: str
    local: str
    remote: str


@dataclass(frozen=True, slots=True)
class BrowserCapability:
    """One browser capability: where it is read from and the columns it has."""

    capability: str
    engine: str
    scope: str
    files: tuple[str, ...]
    format: str
    table: str | None
    joins: tuple[Join, ...]
    columns: tuple[Column, ...]
    default_fields: tuple[str, ...]
    summarizable_fields: tuple[str, ...]
    #: The tables of the same shape that are all read, in this order (ADR-0144); empty for a capability that reads ``table``.
    tables: tuple[str, ...] = ()
    #: ``(since, before)``: the ``db_version`` range whose files have the tables; either end is ``None`` when open (ADR-0144).
    table_versions: tuple[int | None, int | None] | None = None
    #: Whether a file without the table is normal, because the browser decides whether it has it (Edge's own tables, ADR-0148).
    table_optional: bool = False

    @property
    def has_source_table(self) -> bool:
        """Whether a row names the table it was read from, which also makes the table part of the row's identity (ADR-0144)."""
        return bool(self.tables) or self.format in (AUTOFILL_PROFILES_FORMAT, WEBCACHE_FORMAT)

    @property
    def table_names(self) -> tuple[str, ...]:
        """The tables a SQLite capability reads, in the order it reads them."""
        return self.tables or ((self.table,) if self.table else ())

    def expects_tables(self, db_version: str | None) -> bool:
        """Whether a file of ``db_version`` lacking the tables is at fault: never for an optional table, and for a versioned one only inside the range.

        A file whose version is unknown, or a catalog item without a range, expects its tables.
        """
        if self.table_optional:
            return False
        number = numeric_version(db_version)
        if self.table_versions is None or number is None:
            return True
        since, before = self.table_versions
        return (since is None or number >= since) and (before is None or number < before)

    @property
    def time_columns(self) -> tuple[Column, ...]:
        return tuple(column for column in self.columns if column.is_time)

    @property
    def multi_time(self) -> bool:
        """Whether the rows hold two or more times, which makes the capability pattern B (ADR-0082)."""
        return len(self.time_columns) >= MULTI_TIME_COLUMNS

    @property
    def data_columns(self) -> tuple[Column, ...]:
        """The columns the main table keeps: all of them for pattern A, the non-time ones for pattern B."""
        return tuple(column for column in self.columns if not (self.multi_time and column.is_time))


@dataclass(frozen=True, slots=True)
class BrowserCatalog:
    capabilities: tuple[BrowserCapability, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(capability.capability for capability in self.capabilities)

    def get(self, name: str) -> BrowserCapability | None:
        return next((capability for capability in self.capabilities if capability.capability == name), None)


def _column(entry: dict[str, Any], label: str, joins: frozenset[str]) -> Column:
    source = entry.get("source")
    declared_type = str(entry.get("type", ""))
    if declared_type not in SQL_TYPES:
        msg = f"{label}: column {source or entry.get('name')!r} has the type {declared_type!r}, which is none of {sorted(SQL_TYPES)}"
        raise CatalogError(msg)
    name = entry.get("name") or (snake_case(source.rsplit(".", 1)[-1]) if source else None)
    if not name:
        msg = f"{label}: a column without a source needs a name"
        raise CatalogError(msg)
    time = entry.get("time")
    if time is not None and time not in TIME_FORMATS:
        msg = f"{label}: column {name!r} declares the time format {time!r}, which is none of {list(TIME_FORMATS)}"
        raise CatalogError(msg)
    time_before = _time_before(entry.get("time_before"), label, name, time)
    is_json = bool(entry.get("json", False))
    if is_json and declared_type != "TEXT":
        msg = f"{label}: json column {name!r} is {declared_type}, not TEXT"
        raise CatalogError(msg)
    join = entry.get("join")
    if join is not None and join not in joins:
        msg = f"{label}: column {name!r} comes from {join!r}, which is not in joins"
        raise CatalogError(msg)
    meaning = entry.get("meaning")
    if meaning is not None and (time is None or not isinstance(meaning, str) or not meaning.strip()):
        msg = f"{label}: column {name!r} declares a meaning, which is the non-empty text of a time column"
        raise CatalogError(msg)
    return Column(
        source=str(source) if source else None,
        name=str(name),
        declared_type=declared_type,
        sql_type="TEXT" if time else SQL_TYPES[declared_type],
        time=time,
        join=str(join) if join else None,
        json=is_json,
        time_before=time_before,
        meaning=meaning,
    )


def _time_before(declared: Any, label: str, name: object, time: str | None) -> tuple[int, str] | None:  # noqa: ANN401 -- a catalog value is YAML
    """The ``time_before: {version: N, time: <format>}`` of a time column (10.11「カタログ」)."""
    if declared is None:
        return None
    version, older = (declared.get("version"), declared.get("time")) if isinstance(declared, dict) else (None, None)
    if time is None or not isinstance(version, int) or isinstance(version, bool) or older not in TIME_FORMATS:
        msg = f"{label}: column {name!r} declares time_before {declared!r}, which needs a time column and {{version: <integer>, time: one of {list(TIME_FORMATS)}}}"
        raise CatalogError(msg)
    return version, str(older)


def _table_versions(declared: Any, name: str) -> tuple[int | None, int | None] | None:  # noqa: ANN401 -- a catalog value is YAML
    """The ``table_versions: {since: N, before: M}`` of a capability (10.11「カタログ」)."""
    if declared is None:
        return None
    valid = isinstance(declared, dict) and declared and set(declared) <= {"since", "before"}
    if not valid or any(not isinstance(value, int) or isinstance(value, bool) for value in declared.values()):
        msg = f"{name}: table_versions {declared!r} must be {{since: <integer>}}, {{before: <integer>}} or both"
        raise CatalogError(msg)
    return declared.get("since"), declared.get("before")


def _sql_tables(entry: dict[str, Any], name: str, file_format: str) -> tuple[Any, tuple[str, ...], tuple[int | None, int | None] | None]:
    """The ``table``, ``tables`` and ``table_versions`` of an entry, checked against each other and the format (10.11「カタログ」)."""
    table = entry.get("table")
    tables = tuple(str(value) for value in entry.get("tables") or ())
    if table and tables:
        msg = f"{name}: table and tables are exclusive"
        raise CatalogError(msg)
    if (file_format in SQL_FORMATS) != bool(table or tables):
        msg = f"{name}: table is required for sqlite and url_search and only for them"
        raise CatalogError(msg)
    if tables and entry.get("joins"):
        msg = f"{name}: tables cannot be combined with joins"
        raise CatalogError(msg)
    table_versions = _table_versions(entry.get("table_versions"), name)
    if table_versions is not None and not (table or tables):
        msg = f"{name}: table_versions needs table or tables"
        raise CatalogError(msg)
    return table, tables, table_versions


def _table_optional(entry: dict[str, Any], name: str) -> bool:
    """The ``table_optional`` flag of an entry: a boolean, and only for an item that reads a table."""
    declared = entry.get("table_optional", False)
    if not isinstance(declared, bool) or (declared and not (entry.get("table") or entry.get("tables"))):
        msg = f"{name}: table_optional must be true or false and needs table or tables"
        raise CatalogError(msg)
    return declared


def _check_binary(name: str, file_format: str, columns: list[dict[str, Any]]) -> None:
    if file_format in BINARY_FORMATS and any(column.get("source") for column in columns):
        msg = f"{name}: a column of an {file_format} capability has no source; its reader fills it by the name"
        raise CatalogError(msg)


def _capability(entry: dict[str, Any]) -> BrowserCapability:
    name = str(entry["capability"])
    engine = str(entry["engine"])
    if engine not in ENGINES or not name.startswith(f"{engine}_"):
        msg = f"{name}: the name must start with the engine ({', '.join(ENGINES)}) it is read from, and engine is {engine!r}"
        raise CatalogError(msg)
    scope = str(entry.get("scope", "profile"))
    file_format = str(entry["format"])
    if scope not in SCOPES or file_format not in FORMATS:
        msg = f"{name}: scope {scope!r} or format {file_format!r} is not one of {list(SCOPES)} / {list(FORMATS)}"
        raise CatalogError(msg)
    table, tables, table_versions = _sql_tables(entry, name, file_format)
    table_optional = _table_optional(entry, name)
    files = tuple(str(path) for path in entry["files"])
    _check_binary(name, file_format, entry["columns"])
    joins = tuple(Join(table=str(j["table"]), local=str(j["local"]), remote=str(j["remote"])) for j in entry.get("joins") or ())
    columns = tuple(_column(column, name, frozenset(join.table for join in joins)) for column in entry["columns"])
    names = [column.name for column in columns]
    unix_ms = [column.unix_ms_name for column in columns if column.unix_ms_name]
    taken = [*names, *unix_ms]
    duplicates = sorted({value for value in taken if taken.count(value) > 1})
    if duplicates:
        msg = f"{name}: two columns convert to the same name {duplicates}"
        raise CatalogError(msg)
    reserved = sorted(set(names) & RESERVED_NAMES)
    if reserved:
        msg = f"{name}: columns {reserved} take a name the common or child columns have"
        raise CatalogError(msg)
    capability = BrowserCapability(
        capability=name,
        engine=engine,
        scope=scope,
        files=files,
        format=file_format,
        table=str(table) if table else None,
        joins=joins,
        columns=columns,
        default_fields=tuple(entry["default_fields"]),
        summarizable_fields=tuple(entry["summarizable_fields"]),
        tables=tables,
        table_versions=table_versions,
        table_optional=table_optional,
    )
    # A pattern-B capability keeps its times in the child rows (``timestamp`` and ``time_kind``), so the fields may name them.
    allowed = {column.name for column in capability.data_columns}
    if capability.multi_time:
        allowed |= {"timestamp", "time_kind"}
    json_names = {column.name for column in columns if column.json}
    for label, fields in (("default_fields", capability.default_fields), ("summarizable_fields", capability.summarizable_fields)):
        missing = [field for field in fields if field not in allowed]
        if missing:
            msg = f"{name}: {label} {missing} are not columns"
            raise CatalogError(msg)
        # The MCP leaves JSON columns out of the default projection and offers no filter or axis on them.
        in_json = [field for field in fields if field in json_names]
        if in_json:
            msg = f"{name}: {label} {in_json} are json columns"
            raise CatalogError(msg)
    return capability


@cache
def load_catalog() -> BrowserCatalog:
    """The catalog in file order, checked against the rules of 10.11."""
    capabilities = tuple(_capability(entry) for entry in catalog_document(CATALOG_PATH)["capabilities"])
    names = [capability.capability for capability in capabilities]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        msg = f"the catalog lists capability {duplicates} more than once"
        raise CatalogError(msg)
    return BrowserCatalog(capabilities=capabilities)
