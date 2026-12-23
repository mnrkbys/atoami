# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The capabilities whose declarations are produced from a catalog or a table of columns (ADR-0141).

Memory, SRUM, browser, UAL and Amcache capabilities are not written out one by one: each source has a catalog (or, for UAL, a small
table) of columns, and the rules of docs/design/10-normalized-schema.md (10.1, 10.8, 10.11, 10.9, 10.3) turn it into the capability's
:class:`CapabilitySpec`. Adding a capability to a catalog adds it to the write side and the read side together.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, TypedDict

from atoami.runners.browser.catalog import BrowserCapability
from atoami.runners.browser.catalog import load_catalog as load_browser_catalog
from atoami.runners.capability_spec import CapabilitySpec, FlatSchema
from atoami.runners.child_table import (
    INTEGER,
    JSON_OBJECT,
    NULLABLE_INTEGER,
    NULLABLE_JSON_OBJECT,
    NULLABLE_REAL,
    NULLABLE_TEXT,
    TEXT,
    TIME_EVENTS,
    TIME_KIND,
    ChildTableSpec,
    ParentColumn,
    UniqueIndex,
)
from atoami.runners.memory.catalog.model import UNIX_MS_SUFFIX, load_catalog
from atoami.runners.memory.memprocfs_catalog import INTEGER_KINDS, load_memprocfs_catalog
from atoami.runners.registry import amcache_catalog
from atoami.runners.srum.catalog import ID_MAP_CAPABILITY, OTHER_CAPABILITY, SSID_COLUMN, SrumTable
from atoami.runners.srum.catalog import load_catalog as load_srum_catalog

if TYPE_CHECKING:
    from atoami.runners.memory.catalog.model import MemoryCapability
    from atoami.runners.memory.memprocfs_catalog import MemProcFSCapability

_JSON_AND_DETAILS = frozenset({"_partition", "details"})


_MEMORY_PROVENANCE_COLUMNS = MappingProxyType(
    {
        "_partition": "TEXT",
        "source_plugin": "TEXT",
        "row_index": "INTEGER",
        "tree_depth": "INTEGER",
        "parent_row_index": "INTEGER",
    },
)


def _memory_columns(capability: MemoryCapability) -> MappingProxyType[str, str]:
    columns = dict(_MEMORY_PROVENANCE_COLUMNS)
    for column in capability.columns:
        columns[column.name] = column.sql_type
        if column.unix_ms_name:
            columns[column.unix_ms_name] = "INTEGER"
    columns["details"] = "TEXT"
    return MappingProxyType(columns)


_MEMORY_PARENT_KINDS = {"INTEGER": NULLABLE_INTEGER, "REAL": NULLABLE_REAL, "TEXT": NULLABLE_TEXT}


def _memory_child_spec(capability: MemoryCapability) -> ChildTableSpec:
    """The pattern-B declaration of a memory capability whose rows hold two or more times (10.1「時刻を2つ以上持つCapability」, ADR-0082).

    The parent keeps the plugin's row without its ``datetime`` columns; each non-empty one is a child row named by ``time_kind``.
    """
    columns = {
        "_partition": NULLABLE_JSON_OBJECT,
        "source_plugin": TEXT,
        "row_index": INTEGER,
        "tree_depth": INTEGER,
        "parent_row_index": NULLABLE_INTEGER,
    }
    columns.update({column.name: _MEMORY_PARENT_KINDS[column.sql_type] for column in capability.columns if column.kind != "datetime"})
    return ChildTableSpec(
        parent_table="mem_rows",
        link_column="mem_row_id",
        parent_columns=MappingProxyType({**columns, "details": JSON_OBJECT}),
        events=TIME_EVENTS,
        unique_indexes=(UniqueIndex(name="ux_mem_rows", columns=("_host_id", "_artifact_id", "_source", "source_plugin", "row_index")),),
        order_by=("p._source", "p.source_plugin", "p.row_index", "r.timestamp_unix_ms", "r.time_kind"),
        record_columns=TIME_KIND,
    )


_SRUM_COMMON_COLUMNS = {
    "_partition": "TEXT",
    "source_file": "TEXT",
}


_SRUM_REFERENCE_COLUMNS = {
    "timestamp": "TEXT",
    "timestamp_unix_ms": "INTEGER",
    "auto_inc_id": "INTEGER",
    "app_id": "INTEGER",
    "app_name": "TEXT",
    "app_id_type": "TEXT",
    "user_id": "INTEGER",
    "user_sid": "TEXT",
}


def _srum_columns(table: SrumTable) -> MappingProxyType[str, str]:
    columns = {**_SRUM_COMMON_COLUMNS, **_SRUM_REFERENCE_COLUMNS}
    for column in table.own_columns:
        columns[column.name] = column.sql_type
        if column.unix_ms_name:
            columns[column.unix_ms_name] = "INTEGER"
    columns["details"] = "TEXT"
    return MappingProxyType(columns)


_SRUM_PARENT_REFERENCE_COLUMNS = {
    "source_file": TEXT,
    "auto_inc_id": NULLABLE_INTEGER,
    "app_id": NULLABLE_INTEGER,
    "app_name": NULLABLE_TEXT,
    "app_id_type": NULLABLE_TEXT,
    "user_id": NULLABLE_INTEGER,
    "user_sid": NULLABLE_TEXT,
}


_SRUM_PARENT_KINDS = {"integer": NULLABLE_INTEGER, "real": NULLABLE_REAL}


def _srum_child_spec(table: SrumTable) -> ChildTableSpec:
    """The pattern-B declaration of a SRUM table with FILETIME columns (10.8「時刻を2つ以上持つ記録」, ADR-0073).

    The parent keeps the record without its times (``timestamp`` and the FILETIME columns, with their ``*_unix_ms``);
    each of those times is one child row.
    """
    columns = {"_partition": NULLABLE_JSON_OBJECT, **_SRUM_PARENT_REFERENCE_COLUMNS}
    for column in table.own_columns:
        if column.kind == "filetime":
            continue
        columns[column.name] = _SRUM_PARENT_KINDS.get(column.kind, NULLABLE_TEXT)
        if column.unix_ms_name:
            columns[column.unix_ms_name] = NULLABLE_INTEGER
    return ChildTableSpec(
        parent_table="srum_rows",
        link_column="srum_row_id",
        parent_columns=MappingProxyType({**columns, "details": JSON_OBJECT}),
        events=TIME_EVENTS,
        unique_indexes=(UniqueIndex(name="ux_srum_rows", columns=("_host_id", "_artifact_id", "_source", "source_file", "auto_inc_id")),),
        record_columns=TIME_KIND,
    )


_BROWSER_ROW_COLUMNS = {
    "_partition": "TEXT",
    "browser": "TEXT",
    "profile": "TEXT",
    "source_file": "TEXT",
    "db_version": "TEXT",
    "row_id": "INTEGER",
}


def _browser_columns(capability: BrowserCapability) -> MappingProxyType[str, str]:
    columns = dict(_BROWSER_ROW_COLUMNS)
    if capability.has_source_table:
        columns["source_table"] = "TEXT"
    for column in capability.columns:
        columns[column.name] = column.sql_type
        if column.unix_ms_name:
            columns[column.unix_ms_name] = "INTEGER"
    columns["details"] = "TEXT"
    return MappingProxyType(columns)


_BROWSER_PARENT_KINDS = {"INTEGER": NULLABLE_INTEGER, "REAL": NULLABLE_REAL}


def _browser_child_spec(capability: BrowserCapability) -> ChildTableSpec:
    """The pattern-B declaration of a browser capability with two or more time columns (10.11, ADR-0082).

    The parent keeps the row without its times; each of them is one child row named by ``time_kind``.
    """
    columns = {
        "_partition": NULLABLE_JSON_OBJECT,
        "browser": NULLABLE_TEXT,
        # Internet Explorer has no profiles, so its rows hold none (10.11「共通カラム」).
        "profile": NULLABLE_TEXT if capability.engine == "ie" else TEXT,
        "source_file": TEXT,
        "db_version": NULLABLE_TEXT,
        "row_id": INTEGER,
    }
    if capability.has_source_table:
        columns["source_table"] = TEXT
    for column in capability.data_columns:
        columns[column.name] = NULLABLE_JSON_OBJECT if column.json else _BROWSER_PARENT_KINDS.get(column.sql_type, NULLABLE_TEXT)
    return ChildTableSpec(
        parent_table="browser_rows",
        link_column="browser_row_id",
        parent_columns=MappingProxyType({**columns, "details": JSON_OBJECT}),
        events=TIME_EVENTS,
        unique_indexes=(UniqueIndex(name="ux_browser_rows", columns=_browser_row_key(capability)),),
        record_columns=TIME_KIND,
    )


#: The UAL capabilities are written by hand because UAL's tables do not vary by version (docs/design/10-normalized-schema.md 10.9,
#: ADR-0072): ``ual_dns`` and ``ual_chained_databases`` are pattern A, the other four pattern B.
_UAL_ROW_COLUMNS = {"_partition": "TEXT", "source_file": "TEXT", "row_index": "INTEGER"}


_UAL_ROW_KEY = ("_host_id", "_artifact_id", "_source", "source_file", "row_index")


def _ual_spec(
    parent_table: str,
    link_column: str,
    columns: dict[str, ParentColumn],
    record_columns: MappingProxyType[str, ParentColumn] = TIME_KIND,
) -> ChildTableSpec:
    return ChildTableSpec(
        parent_table=parent_table,
        link_column=link_column,
        parent_columns=MappingProxyType(
            {"_partition": NULLABLE_JSON_OBJECT, "source_file": TEXT, "row_index": INTEGER, **columns, "details": JSON_OBJECT}
        ),
        events=TIME_EVENTS,
        unique_indexes=(UniqueIndex(name=f"ux_{parent_table}", columns=_UAL_ROW_KEY),),
        record_columns=record_columns,
    )


#: The UAL capabilities that hold two or more times in a row (docs/design/10-normalized-schema.md 10.9, ADR-0073).
_UAL_CLIENT_TABLE_SPEC = _ual_spec(
    "ual_clients",
    "ual_client_id",
    {
        "year": NULLABLE_INTEGER,
        "role_guid": TEXT,
        "role_name": NULLABLE_TEXT,
        "product_name": NULLABLE_TEXT,
        "tenant_id": TEXT,
        "total_accesses": NULLABLE_INTEGER,
        "address": NULLABLE_TEXT,
        "authenticated_user_name": NULLABLE_TEXT,
        "client_name": NULLABLE_TEXT,
    },
    # ``accesses`` is the day's count; the other times of the row have none.
    record_columns=MappingProxyType({"time_kind": TEXT, "accesses": NULLABLE_INTEGER}),
)


_UAL_ROLE_TABLE_SPEC = _ual_spec(
    "ual_roles",
    "ual_role_id",
    {"role_guid": TEXT, "role_name": NULLABLE_TEXT, "product_name": NULLABLE_TEXT},
)


_UAL_VM_TABLE_SPEC = _ual_spec(
    "ual_virtual_machines",
    "ual_virtual_machine_id",
    {"vm_guid": NULLABLE_TEXT, "bios_guid": NULLABLE_TEXT, "serial_number": NULLABLE_TEXT},
)


_UAL_SYSTEM_IDENTITY_TABLE_SPEC = _ual_spec(
    "ual_system_identities",
    "ual_system_identity_id",
    {
        **dict.fromkeys(
            (
                "physical_processor_count",
                "cores_per_physical_processor",
                "logical_processors_per_physical_processor",
                "maximum_memory",
                "os_major",
                "os_minor",
                "os_build_number",
                "os_platform_id",
                "service_pack_major",
                "service_pack_minor",
                "os_suite_mask",
                "os_product_type",
                "os_current_time_zone",
                "os_daylight_in_effect",
            ),
            NULLABLE_INTEGER,
        ),
        **dict.fromkeys(
            (
                "system_manufacturer",
                "system_product_name",
                "system_smbiosuuid",
                "system_serial_number",
                "system_dns_host_name",
                "system_domain_name",
                "os_serial_number",
                "os_country_code",
            ),
            NULLABLE_TEXT,
        ),
    },
)


def _amcache_flat_columns(table: amcache_catalog.AmcacheTable) -> dict[str, str]:
    """A pattern-A Amcache table: the CSV's columns, its one time as text and ``_unix_ms``, a date as text (10.3)."""
    columns = {"_partition": "TEXT", "source_file": "TEXT", "row_index": "INTEGER"}
    for column in table.columns:
        if column.kind == amcache_catalog.TIME:
            columns[column.name] = "TEXT"
            columns[f"{column.name}{UNIX_MS_SUFFIX}"] = "INTEGER"
        else:
            columns[column.name] = "INTEGER" if column.kind in {amcache_catalog.INTEGER, amcache_catalog.BOOL} else "TEXT"
    columns["details"] = "TEXT"
    return columns


_AMCACHE_PARENT_KINDS = {
    amcache_catalog.TEXT: NULLABLE_TEXT,
    amcache_catalog.EXTENSION: NULLABLE_TEXT,
    amcache_catalog.INTEGER: NULLABLE_INTEGER,
    amcache_catalog.BOOL: NULLABLE_INTEGER,
    amcache_catalog.DATE: NULLABLE_TEXT,
}


def _amcache_child_spec(table: amcache_catalog.AmcacheTable, *, parent_table: str, link_column: str) -> ChildTableSpec:
    """The pattern-B declaration of an Amcache capability: a CSV row is a parent and each of its times a child (10.3, ADR-0135).

    The parent keeps the CSV's columns without the times. A file entry is told apart by its CSV as well as by its position.
    """
    columns: dict[str, ParentColumn] = {"_partition": NULLABLE_JSON_OBJECT, "source_file": TEXT, "row_index": INTEGER}
    key = ["_host_id", "_artifact_id", "_source", "source_file", "row_index"]
    if any(csv.is_associated is not None for csv in table.csvs):
        columns["is_associated"] = INTEGER
        key.insert(-1, "is_associated")
    for column in table.columns:
        if column.kind != amcache_catalog.TIME:
            columns[column.name] = _AMCACHE_PARENT_KINDS[column.kind]
    return ChildTableSpec(
        parent_table=parent_table,
        link_column=link_column,
        parent_columns=MappingProxyType({**columns, "details": JSON_OBJECT}),
        events=TIME_EVENTS,
        unique_indexes=(UniqueIndex(name=f"ux_{parent_table}", columns=tuple(key)),),
        order_by=("p._source", "p.source_file", "p.row_index", "r.timestamp_unix_ms", "r.time_kind"),
        record_columns=TIME_KIND,
    )


_BROWSER_ROW_KEY = ("_host_id", "_artifact_id", "_source", "source_file", "row_id")


def _browser_row_key(capability: BrowserCapability) -> tuple[str, ...]:
    """The identity of a browser row: a capability that reads several tables of a file adds the table, since their rowids collide (ADR-0144)."""
    if not capability.has_source_table:
        return _BROWSER_ROW_KEY
    return (*_BROWSER_ROW_KEY[:-1], "source_table", "row_id")


#: Memory (docs/design/10-normalized-schema.md 10.1)


def _memory_time_field(capability: MemoryCapability | MemProcFSCapability) -> tuple[str, ...]:
    """The time axis: the only ``datetime`` column, the child's ``timestamp`` for a pattern-B capability, none otherwise."""
    if capability.multi_time:
        return ("timestamp", f"timestamp{UNIX_MS_SUFFIX}")
    return (capability.time_field, f"{capability.time_field}{UNIX_MS_SUFFIX}") if capability.time_field else ()


#: The keys of a ``summarize_records`` group besides its axis values (``tests/test_mcp_summarize_records.py`` checks them against the result). A column named
#: like one cannot be an axis: the group's own value would overwrite it (docs/mcp/08「Memory系Capabilityのプロファイル」, ADR-0180).
SUMMARIZE_RESULT_KEYS = frozenset({"count", "first_seen", "last_seen", "by_source"})


def memory_specs() -> list[CapabilitySpec]:
    """One declaration per plugin of the memory catalog: pattern B where the rows hold two or more times, pattern A otherwise."""
    specs = []
    for capability in load_catalog().capabilities:
        hex_columns = frozenset(column.name for column in capability.columns if column.kind == "address")
        # The columns of the ``text`` type class: TEXT storage that is neither an instant nor a ``Hex`` number.
        text_columns = [
            column.name for column in capability.columns if column.sql_type == "TEXT" and column.kind != "datetime" and column.name not in hex_columns
        ]
        specs.append(
            CapabilitySpec(
                name=capability.name,
                flat=None
                if capability.multi_time
                else FlatSchema(
                    columns=_memory_columns(capability),
                    unique_key=("_host_id", "_artifact_id", "_source", "source_plugin", "row_index"),
                    json_columns=_JSON_AND_DETAILS,
                ),
                child=_memory_child_spec(capability) if capability.multi_time else None,
                # A pattern-B capability keeps its times in the child rows, as the child's ``timestamp``.
                timestamp_text_columns=frozenset({"timestamp"})
                if capability.multi_time
                else frozenset(column.name for column in capability.datetime_columns),
                boolean_columns=frozenset(column.name for column in capability.columns if column.kind == "boolean"),
                hex_columns=hex_columns,
                time_field=_memory_time_field(capability),
                # Every plugin column is projected by default: the plugins declare 3 to 13 columns and each is an observation, so there
                # is no rule for which to leave out. The `*_unix_ms` companions and `details` need an explicit request.
                default_fields=(
                    # A pattern-B capability's times are child rows: they lead, in place of the ``datetime`` columns.
                    *(("timestamp", "time_kind") if capability.multi_time else ()),
                    "source_plugin",
                    *(column.name for column in capability.columns if not capability.multi_time or column.kind != "datetime"),
                ),
                # Hex values (addresses, offsets, handles) differ on nearly every row and are not an axis; an integer column may be one (a PID, a port),
                # and the group cap refuses one that is not (ADR-0026, ADR-0180). ``*_unix_ms`` and a column named like a result key are left out.
                summarizable_fields=(
                    "source_plugin",
                    *(("time_kind",) if capability.multi_time else ()),
                    *(
                        column.name
                        for column in capability.columns
                        if column.name in text_columns
                        or column.kind == "boolean"
                        or (column.kind == "integer" and not column.name.endswith(UNIX_MS_SUFFIX) and column.name not in SUMMARIZE_RESULT_KEYS)
                    ),
                ),
                evidence_derived=bool(text_columns),
            )
        )
    return specs


#: MemProcFS (10.12)

_MPFS_ROW_KEY = ("_host_id", "_artifact_id", "_source", "row_index")


def _mpfs_columns(capability: MemProcFSCapability) -> MappingProxyType[str, str]:
    columns = {"_partition": "TEXT", "row_index": "INTEGER"}
    for column in capability.columns:
        columns[column.name] = column.sql_type
        if column.unix_ms_name:
            columns[column.unix_ms_name] = "INTEGER"
    columns["details"] = "TEXT"
    return MappingProxyType(columns)


def _mpfs_child_spec(capability: MemProcFSCapability) -> ChildTableSpec:
    """The pattern-B declaration of a MemProcFS capability whose rows hold two or more times (10.12, ADR-0082).

    The parent keeps the CSV's row without its ``datetime`` columns; each non-empty one is a child row named by ``time_kind``.
    """
    columns = {"_partition": NULLABLE_JSON_OBJECT, "row_index": INTEGER}
    columns.update({column.name: _MEMORY_PARENT_KINDS[column.sql_type] for column in capability.columns if column.kind != "datetime"})
    return ChildTableSpec(
        parent_table="mpfs_rows",
        link_column="mpfs_row_id",
        parent_columns=MappingProxyType({**columns, "details": JSON_OBJECT}),
        events=TIME_EVENTS,
        unique_indexes=(UniqueIndex(name="ux_mpfs_rows", columns=_MPFS_ROW_KEY),),
        order_by=("p._source", "p.row_index", "r.timestamp_unix_ms", "r.time_kind"),
        record_columns=TIME_KIND,
    )


def mpfs_specs() -> list[CapabilitySpec]:
    """One declaration per CSV of the MemProcFS catalog: pattern B where the rows hold two or more times, pattern A otherwise.

    The rules are those of the Volatility capabilities (``memory_specs``) except that a CSV has no plugin and no tree, so the rows carry
    no ``source_plugin``, ``tree_depth`` or ``parent_row_index`` and are told apart by their position in the CSV (docs/mcp/08).
    """
    specs = []
    for capability in load_memprocfs_catalog().capabilities:
        hex_columns = frozenset(column.name for column in capability.columns if column.kind == "address")
        text_columns = [
            column.name for column in capability.columns if column.sql_type == "TEXT" and column.kind != "datetime" and column.name not in hex_columns
        ]
        specs.append(
            CapabilitySpec(
                name=capability.name,
                flat=None
                if capability.multi_time
                else FlatSchema(columns=_mpfs_columns(capability), unique_key=_MPFS_ROW_KEY, json_columns=_JSON_AND_DETAILS),
                child=_mpfs_child_spec(capability) if capability.multi_time else None,
                timestamp_text_columns=frozenset({"timestamp"})
                if capability.multi_time
                else frozenset(column.name for column in capability.datetime_columns),
                boolean_columns=frozenset(column.name for column in capability.columns if column.kind == "boolean"),
                hex_columns=hex_columns,
                time_field=_memory_time_field(capability),
                default_fields=(
                    *(("timestamp", "time_kind") if capability.multi_time else ()),
                    *(column.name for column in capability.columns if not capability.multi_time or column.kind != "datetime"),
                ),
                summarizable_fields=(
                    *(("time_kind",) if capability.multi_time else ()),
                    *(
                        column.name
                        for column in capability.columns
                        if column.name in text_columns
                        or column.kind == "boolean"
                        or (column.kind in INTEGER_KINDS and column.name not in SUMMARIZE_RESULT_KEYS)
                    ),
                ),
                evidence_derived=bool(text_columns),
            )
        )
    return specs


#: SRUM (10.8)

_SRUM_PROVENANCE = ("_host_id", "_artifact_id", "_source", "source_file")


def srum_specs() -> list[CapabilitySpec]:
    """One declaration per known SRUM table, plus the two capabilities no known table feeds (the id map and the other tables)."""
    specs = []
    for table in load_srum_catalog().tables:
        multi_time = bool(table.time_columns)
        time_kind = ("time_kind",) if multi_time else ()
        specs.append(
            CapabilitySpec(
                name=table.capability,
                flat=None
                if multi_time
                else FlatSchema(
                    columns=_srum_columns(table),
                    unique_key=(*_SRUM_PROVENANCE, "auto_inc_id"),
                    json_columns=_JSON_AND_DETAILS,
                ),
                child=_srum_child_spec(table) if multi_time else None,
                # A pattern-B table keeps its FILETIME columns in the child rows, as the child's ``timestamp``.
                timestamp_text_columns=frozenset({"timestamp", *(c.name for c in table.own_columns if c.kind == "datetime")}),
                time_field=("timestamp", "timestamp_unix_ms"),
                default_fields=("timestamp", *time_kind, "app_name", "app_id_type", "user_sid", *table.default_fields),
                # A table that reads its Wi-Fi profile name summarizes by it too (docs/mcp/08「summarizable_fields」).
                summarizable_fields=(
                    "source_file",
                    *time_kind,
                    "app_name",
                    "app_id_type",
                    "user_sid",
                    *((SSID_COLUMN,) if any(column.name == SSID_COLUMN for column in table.columns) else ()),
                ),
            )
        )
    specs.append(
        CapabilitySpec(
            name=ID_MAP_CAPABILITY,
            flat=FlatSchema(
                columns={**_SRUM_COMMON_COLUMNS, "id_index": "INTEGER", "id_type": "TEXT", "value": "TEXT", "id_blob": "TEXT"},
                unique_key=(*_SRUM_PROVENANCE, "id_index"),
                json_columns=frozenset({"_partition"}),
            ),
            default_fields=("id_index", "id_type", "value"),
            summarizable_fields=("source_file", "id_type"),
        )
    )
    specs.append(
        CapabilitySpec(
            name=OTHER_CAPABILITY,
            flat=FlatSchema(
                columns={
                    **_SRUM_COMMON_COLUMNS,
                    "table_name": "TEXT",
                    "provider_name": "TEXT",
                    "provider_dll": "TEXT",
                    "row_index": "INTEGER",
                    **_SRUM_REFERENCE_COLUMNS,
                    "details": "TEXT",
                },
                unique_key=(*_SRUM_PROVENANCE, "table_name", "row_index"),
                json_columns=_JSON_AND_DETAILS,
            ),
            timestamp_text_columns=frozenset({"timestamp"}),
            time_field=("timestamp", "timestamp_unix_ms"),
            # ``details`` holds the columns of the table, but the default projection leaves the JSON columns out (docs/mcp/08).
            default_fields=("table_name", "provider_name", "timestamp", "app_name", "user_sid"),
            summarizable_fields=("source_file", "table_name", "provider_name", "app_name", "user_sid"),
        )
    )
    return specs


#: Browsers (10.11)


def browser_specs() -> list[CapabilitySpec]:
    """One declaration per browser capability: pattern B where it has two or more time columns, pattern A otherwise."""
    specs = []
    for capability in load_browser_catalog().capabilities:
        time_kind = ("time_kind",) if capability.multi_time else ()
        time_field: tuple[str, ...]
        if capability.multi_time:
            time_field = ("timestamp", "timestamp_unix_ms")
        elif capability.time_columns:
            first = capability.time_columns[0]
            assert first.unix_ms_name is not None  # noqa: S101 -- a time column always has its epoch-milliseconds companion
            time_field = (first.name, first.unix_ms_name)
        else:
            time_field = ()
        source_table = ("source_table",) if capability.has_source_table else ()
        specs.append(
            CapabilitySpec(
                name=capability.capability,
                flat=None
                if capability.multi_time
                else FlatSchema(
                    columns=_browser_columns(capability),
                    unique_key=_browser_row_key(capability),
                    json_columns=frozenset({"_partition", "details", *(column.name for column in capability.columns if column.json)}),
                ),
                child=_browser_child_spec(capability) if capability.multi_time else None,
                # A pattern-B capability keeps its times in the child rows, as the child's ``timestamp``.
                timestamp_text_columns=frozenset({"timestamp"}) if capability.multi_time else frozenset(c.name for c in capability.time_columns),
                time_field=time_field,
                default_fields=("browser", "profile", *source_table, *capability.default_fields),
                summarizable_fields=("browser", "profile", "source_file", *source_table, *time_kind, *capability.summarizable_fields),
            )
        )
    return specs


#: UAL (10.9) and Amcache (10.3): written by hand, one table of columns each


#: What MCP reads of the UAL and Amcache capabilities: the time axis, the default projection and the aggregation axes.
class _Reads(TypedDict):
    """The three read-side declarations of a capability, which ``CapabilitySpec`` takes as keywords."""

    time_field: tuple[str, ...]
    default_fields: tuple[str, ...]
    summarizable_fields: tuple[str, ...]


_READS: dict[str, _Reads] = {
    "ual_dns": {
        "time_field": ("last_seen", "last_seen_unix_ms"),
        "default_fields": ("last_seen", "address", "host_name"),
        "summarizable_fields": ("source_file", "address", "host_name"),
    },
    "ual_chained_databases": {
        "time_field": (),
        "default_fields": ("year", "file_name"),
        "summarizable_fields": ("source_file", "year"),
    },
    "ual_client_access": {
        "time_field": ("timestamp", "timestamp_unix_ms"),
        "default_fields": ("timestamp", "time_kind", "accesses", "address", "authenticated_user_name", "role_name", "total_accesses"),
        "summarizable_fields": ("source_file", "time_kind", "year", "role_name", "tenant_id", "address", "authenticated_user_name", "client_name"),
    },
    "ual_role_access": {
        "time_field": ("timestamp", "timestamp_unix_ms"),
        "default_fields": ("timestamp", "time_kind", "role_name"),
        "summarizable_fields": ("source_file", "time_kind", "role_name"),
    },
    "ual_virtual_machines": {
        "time_field": ("timestamp", "timestamp_unix_ms"),
        "default_fields": ("timestamp", "time_kind", "action", "vm_guid", "serial_number"),
        "summarizable_fields": ("source_file", "time_kind", "vm_guid", "serial_number"),
    },
    "ual_system_identity": {
        "time_field": ("timestamp", "timestamp_unix_ms"),
        "default_fields": (
            "timestamp",
            "time_kind",
            "system_dns_host_name",
            "system_domain_name",
            "os_build_number",
            "os_product_type",
            "os_current_time_zone",
        ),
        "summarizable_fields": (
            "source_file",
            "time_kind",
            "system_dns_host_name",
            "system_domain_name",
            "os_build_number",
            "os_product_type",
            "os_current_time_zone",
        ),
    },
    "amcache_file_entries": {
        "time_field": ("timestamp", "timestamp_unix_ms"),
        "default_fields": ("timestamp", "time_kind", "is_associated", "full_path", "sha1", "product_name", "version", "is_os_component"),
        "summarizable_fields": ("time_kind", "is_associated", "application_name", "binary_type", "product_name", "version", "is_os_component"),
    },
    "amcache_driver_binaries": {
        "time_field": ("timestamp", "timestamp_unix_ms"),
        "default_fields": (
            "timestamp",
            "time_kind",
            "key_name",
            "driver_name",
            "driver_company",
            "driver_signed",
            "product",
            "driver_version",
        ),
        "summarizable_fields": ("time_kind", "driver_company", "driver_signed", "driver_in_box", "driver_type", "product"),
    },
    "amcache_device_containers": {
        "time_field": ("key_last_write_timestamp", "key_last_write_timestamp_unix_ms"),
        "default_fields": ("key_last_write_timestamp", "key_name", "friendly_name", "manufacturer", "model_name", "primary_category"),
        "summarizable_fields": ("manufacturer", "model_name", "primary_category", "discovery_method", "is_connected"),
    },
    "amcache_device_pnps": {
        "time_field": ("key_last_write_timestamp", "key_last_write_timestamp_unix_ms"),
        "default_fields": (
            "key_last_write_timestamp",
            "description",
            "bus_reported_description",
            "manufacturer",
            "model",
            "enumerator",
            "container_id",
            "first_install_date",
            "install_date",
        ),
        "summarizable_fields": ("class", "enumerator", "manufacturer", "model", "provider", "service", "driver_name"),
    },
    "amcache_driver_packages": {
        "time_field": ("timestamp", "timestamp_unix_ms"),
        "default_fields": ("timestamp", "time_kind", "key_name", "inf", "provider", "class", "version", "driver_in_box"),
        "summarizable_fields": ("time_kind", "class", "provider", "driver_in_box", "is_active"),
    },
}


def ual_specs() -> list[CapabilitySpec]:
    """The UAL capabilities: ``ual_dns`` and ``ual_chained_databases`` are pattern A, the other four pattern B (10.9, ADR-0072, ADR-0073)."""
    flat = {
        "ual_dns": {
            **_UAL_ROW_COLUMNS,
            "last_seen": "TEXT",
            "last_seen_unix_ms": "INTEGER",
            "address": "TEXT",
            "host_name": "TEXT",
            "details": "TEXT",
        },
        "ual_chained_databases": {**_UAL_ROW_COLUMNS, "year": "INTEGER", "file_name": "TEXT", "details": "TEXT"},
    }
    specs = [
        CapabilitySpec(
            name=name,
            flat=FlatSchema(columns=columns, unique_key=_UAL_ROW_KEY, json_columns=_JSON_AND_DETAILS),
            timestamp_text_columns=frozenset({"last_seen"}) if name == "ual_dns" else frozenset(),
            **_READS[name],
        )
        for name, columns in flat.items()
    ]
    child = {
        "ual_client_access": _UAL_CLIENT_TABLE_SPEC,
        "ual_role_access": _UAL_ROLE_TABLE_SPEC,
        "ual_virtual_machines": _UAL_VM_TABLE_SPEC,
        "ual_system_identity": _UAL_SYSTEM_IDENTITY_TABLE_SPEC,
    }
    specs.extend(
        CapabilitySpec(
            name=name,
            child=spec,
            timestamp_text_columns=frozenset({"timestamp"}),
            boolean_columns=frozenset({"os_daylight_in_effect"}) if name == "ual_system_identity" else frozenset(),
            **_READS[name],
        )
        for name, spec in child.items()
    )
    return specs


_AMCACHE_CHILD_TABLES = {
    "amcache_file_entries": ("amcache_file_entries", "amcache_file_entry_id"),
    "amcache_driver_binaries": ("amcache_driver_binaries", "amcache_driver_binary_id"),
    "amcache_driver_packages": ("amcache_driver_packages", "amcache_driver_package_id"),
}


def amcache_specs() -> list[CapabilitySpec]:
    """The Amcache capabilities, one per AmcacheParser CSV: the two with one time are pattern A, the others pattern B (10.3, ADR-0135, ADR-0136)."""
    specs = []
    for table in amcache_catalog.TABLES.values():
        booleans = frozenset(column.name for column in table.columns if column.kind == amcache_catalog.BOOL)
        if table.pattern_b:
            parent_table, link_column = _AMCACHE_CHILD_TABLES[table.capability]
            specs.append(
                CapabilitySpec(
                    name=table.capability,
                    child=_amcache_child_spec(table, parent_table=parent_table, link_column=link_column),
                    timestamp_text_columns=frozenset({"timestamp"}),
                    boolean_columns=booleans | {"is_associated"} if table is amcache_catalog.FILE_ENTRIES else booleans,
                    **_READS[table.capability],
                )
            )
        else:
            specs.append(
                CapabilitySpec(
                    name=table.capability,
                    flat=FlatSchema(
                        columns=_amcache_flat_columns(table),
                        unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
                        json_columns=_JSON_AND_DETAILS,
                    ),
                    timestamp_text_columns=frozenset({"key_last_write_timestamp"}),
                    boolean_columns=booleans,
                    **_READS[table.capability],
                )
            )
    return specs
